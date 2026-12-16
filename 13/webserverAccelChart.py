"""LAN accelerometer receiver and live chart.

Run with: python webserver.py
Open from another computer: http://<server-ip>:8000/data
POST the sensor JSON to /data.
"""

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
import threading

HOST = "0.0.0.0"  # Required for connections from other computers on the LAN.
PORT = 8001
MAX_BODY_SIZE = 1_000_000
MAX_SAMPLES_PER_SENSOR = 3000

lock = threading.Lock()
event_subscribers = set()
samples = {}  # sensor name -> list of {time, x, y, z}
maxima = {}   # sensor name -> largest positive value seen on each axis
received_at = None

PAGE = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Accelerometer data</title>
  <style>
    body { font: 16px system-ui, sans-serif; max-width: 1000px; margin: 24px auto; padding: 0 16px; color: #17202a; }
    h1 { margin-bottom: 6px; }
    .meta { color: #566573; margin-bottom: 18px; }
    canvas { width: 100%; height: 440px; border: 1px solid #ccd1d1; border-radius: 8px; }
    .controls { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin: 14px 0; }
    table { border-collapse: collapse; margin-top: 12px; }
    th, td { padding: 8px 18px 8px 8px; border-bottom: 1px solid #d5d8dc; text-align: right; }
    th:first-child, td:first-child { text-align: left; }
    .x { color: #e74c3c; } .y { color: #27ae60; } .z { color: #2874a6; }
    #status { color: #566573; }
  </style>
</head>
<body>
  <h1>Accelerometer data</h1>
  <div class="meta">Live X/Y/Z chart · Y-axis starts at −10 to 10 m/s² and expands when new readings exceed that range</div>
  <div class="controls">
    <label for="sensor">Sensor:</label>
    <select id="sensor"><option>Waiting for data…</option></select>
    <span id="status">Waiting for incoming data…</span>
  </div>
  <canvas id="plot" aria-label="Line chart for X, Y, and Z acceleration"></canvas>
  <h2>Maximum values received</h2>
  <table>
    <thead><tr><th>Axis</th><th>Maximum (m/s²)</th><th>Largest absolute value (m/s²)</th></tr></thead>
    <tbody>
      <tr><td class="x">X</td><td id="max-x">—</td><td id="abs-x">—</td></tr>
      <tr><td class="y">Y</td><td id="max-y">—</td><td id="abs-y">—</td></tr>
      <tr><td class="z">Z</td><td id="max-z">—</td><td id="abs-z">—</td></tr>
    </tbody>
  </table>
  <script>
    const canvas = document.getElementById('plot');
    const ctx = canvas.getContext('2d');
    const selector = document.getElementById('sensor');
    const colors = {x: '#e74c3c', y: '#27ae60', z: '#2874a6'};
    let sensorNames = [];
    let axisLimit = 10;

    function niceLimit(value) {
      const padded = Math.max(10, value * 1.08);
      const power = 10 ** Math.floor(Math.log10(padded));
      const scaled = padded / power;
      const step = [1, 2, 2.5, 5, 10].find(candidate => scaled <= candidate) || 10;
      return Math.max(10, step * power);
    }

    function fmt(v) { return Number.isFinite(v) ? v.toFixed(3) : '—'; }

    function draw(points, axisLimit) {
      const dpr = window.devicePixelRatio || 1;
      const rect = canvas.getBoundingClientRect();
      canvas.width = Math.max(1, Math.round(rect.width * dpr));
      canvas.height = Math.max(1, Math.round(rect.height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const w = rect.width, h = rect.height;
      const left = 48, right = 12, top = 14, bottom = 28;
      const pw = w - left - right, ph = h - top - bottom;
      ctx.clearRect(0, 0, w, h);
      ctx.font = '12px system-ui';
      ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
      for (let tick = -5; tick <= 5; tick++) {
        const val = tick * axisLimit / 5;
        const y = top + (axisLimit - val) / (2 * axisLimit) * ph;
        ctx.strokeStyle = val === 0 ? '#85929e' : '#e5e7e9';
        ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(w - right, y); ctx.stroke();
        ctx.fillStyle = '#566573'; ctx.fillText(Number.isInteger(val) ? String(val) : val.toFixed(1), left - 8, y);
      }
      ctx.textAlign = 'center'; ctx.textBaseline = 'top';
      ctx.fillText('oldest', left, h - bottom + 7);
      ctx.fillText('newest', w - right, h - bottom + 7);
      for (const axis of ['x', 'y', 'z']) {
        ctx.strokeStyle = colors[axis]; ctx.lineWidth = 2; ctx.beginPath();
        points.forEach((p, i) => {
          const x = left + (points.length <= 1 ? pw : i / (points.length - 1) * pw);
          const value = Math.max(-axisLimit, Math.min(axisLimit, p[axis]));
          const y = top + (axisLimit - value) / (2 * axisLimit) * ph;
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.stroke();
        if (points.length === 1) {
          const value = Math.max(-axisLimit, Math.min(axisLimit, points[0][axis]));
          const x = left + pw;
          const y = top + (axisLimit - value) / (2 * axisLimit) * ph;
          ctx.fillStyle = colors[axis];
          ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fill();
        }
      }
      if (!points.length) {
        ctx.fillStyle = '#566573'; ctx.textAlign = 'center';
        ctx.fillText('No samples for this sensor yet', left + pw / 2, top + ph / 2);
      }
    }

    async function refresh(autoZoom = false) {
      try {
        const response = await fetch('/api/data', {cache: 'no-store'});
        const data = await response.json();
        const names = data.sensor_names;
        if (names.join('|') !== sensorNames.join('|')) {
          const previous = selector.value;
          sensorNames = names;
          selector.replaceChildren(...names.map(name => new Option(name, name)));
          if (names.includes(previous)) selector.value = previous;
          else if (names.includes('accelerometer')) selector.value = 'accelerometer';
        }
        const name = selector.value;
        const points = data.samples[name] || [];
        const max = data.maxima[name] || {};
        const visible = points.slice(-600);
        const visiblePeak = visible.reduce((peak, point) =>
          Math.max(peak, Math.abs(point.x), Math.abs(point.y), Math.abs(point.z)), 0);
        if (autoZoom && visiblePeak > axisLimit) axisLimit = niceLimit(visiblePeak);
        draw(visible, axisLimit);
        document.querySelector('.meta').textContent =
          `Live X/Y/Z chart · current Y-axis: −${axisLimit} to ${axisLimit} m/s²`;
        for (const axis of ['x', 'y', 'z']) {
          document.getElementById('max-' + axis).textContent = fmt(max[axis]?.max);
          document.getElementById('abs-' + axis).textContent = fmt(max[axis]?.abs_peak);
        }
        document.getElementById('status').textContent = data.received_at
          ? `${data.sample_count} samples · last received ${data.received_at}`
          : 'Waiting for incoming data…';
      } catch (e) {
        document.getElementById('status').textContent = 'Could not read data from server';
      }
    }
    selector.addEventListener('change', () => { axisLimit = 10; refresh(true); });
    window.addEventListener('resize', () => refresh(false));
    refresh();
    const stream = new EventSource('/events');
    stream.onmessage = () => refresh(true);
    stream.onerror = () => {
      document.getElementById('status').textContent = 'Live updates reconnecting…';
    };
  </script>
</body>
</html>"""


def parse_samples(raw_data):
    """Extract accelerometer records from the supplied JSON payload."""
    try:
        document = json.loads(raw_data)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Body must be JSON ({exc})") from exc

    if isinstance(document, dict) and isinstance(document.get("payload"), list):
        records = document["payload"]
    elif isinstance(document, list):
        records = document
    elif isinstance(document, dict):
        records = [document]
    else:
        raise ValueError("Expected an object or array of sensor records")

    parsed = []
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("values"), dict):
            continue
        values = record["values"]
        if not all(axis in values for axis in ("x", "y", "z")):
            continue
        try:
            point = {axis: float(values[axis]) for axis in ("x", "y", "z")}
        except (TypeError, ValueError):
            continue
        point["time"] = record.get("time")
        name = str(record.get("name", "unknown"))
        parsed.append((name, point))
    return parsed


class DataHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def send_body(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self):
        # Allow a sender hosted in another web app to POST from the browser.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path in ("/", "/data"):
            self.send_body(200, "text/html; charset=utf-8", PAGE.encode("utf-8"))
            return
        if self.path == "/api/data":
            with lock:
                response = {
                    "sensor_names": sorted(samples),
                    "samples": {name: values[-1000:] for name, values in samples.items()},
                    "maxima": json.loads(json.dumps(maxima)),
                    "sample_count": sum(len(values) for values in samples.values()),
                    "received_at": received_at,
                }
            body = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_body(200, "application/json; charset=utf-8", body)
            return
        if self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            subscriber = queue.Queue()
            with lock:
                event_subscribers.add(subscriber)
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        event = subscriber.get(timeout=15)
                        message = json.dumps(event).encode("utf-8")
                        self.wfile.write(b"data: " + message + b"\n\n")
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with lock:
                    event_subscribers.discard(subscriber)
            return
        self.send_error(404, "Open /data or /api/data")

    def do_POST(self):
        global received_at
        if self.path not in ("/data", "/api/data"):
            self.send_error(404, "POST data to /data")
            return

        try:
            raw_bytes = self.read_request_body()
        except ValueError as exc:
            self.send_error(400, str(exc))
            return
        except OverflowError as exc:
            self.send_error(413, str(exc))
            return

        raw_data = raw_bytes.decode("utf-8", errors="replace")
        try:
            parsed = parse_samples(raw_data)
        except ValueError as exc:
            self.send_error(400, str(exc))
            return
        if not parsed:
            self.send_error(400, "JSON contained no records with numeric x, y, and z values")
            return

        timestamp = datetime.now(timezone.utc).isoformat()
        with lock:
            received_at = timestamp
            for name, point in parsed:
                sensor_samples = samples.setdefault(name, [])
                sensor_samples.append(point)
                del sensor_samples[:-MAX_SAMPLES_PER_SENSOR]
                sensor_max = maxima.setdefault(name, {
                    axis: {"max": None, "abs_peak": None} for axis in ("x", "y", "z")
                })
                for axis in ("x", "y", "z"):
                    value = point[axis]
                    axis_max = sensor_max[axis]
                    if axis_max["max"] is None or value > axis_max["max"]:
                        axis_max["max"] = value
                    if axis_max["abs_peak"] is None or abs(value) > axis_max["abs_peak"]:
                        axis_max["abs_peak"] = abs(value)
            subscribers = tuple(event_subscribers)

        event = {"received": len(parsed), "received_at": timestamp}
        for subscriber in subscribers:
            subscriber.put_nowait(event)

        print(f"\n[{timestamp}] Received {len(parsed)} samples from {self.client_address[0]}:")
        for name in sorted({name for name, _ in parsed}):
            print(f"  {name}: {sum(1 for sample_name, _ in parsed if sample_name == name)} samples")
        print(flush=True)

        response = json.dumps(event).encode("utf-8")
        self.send_body(200, "application/json; charset=utf-8", response)

    def read_request_body(self):
        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower()
        if "chunked" not in transfer_encoding:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ValueError("Invalid Content-Length") from exc
            if length <= 0:
                raise ValueError("Request body is empty")
            if length > MAX_BODY_SIZE:
                raise OverflowError("Body is larger than 1 MB")
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("Request body ended before Content-Length bytes arrived")
            return body

        chunks = bytearray()
        while True:
            size_line = self.rfile.readline(128).strip().split(b";", 1)[0]
            try:
                chunk_size = int(size_line, 16)
            except ValueError as exc:
                raise ValueError("Invalid chunked request body") from exc
            if chunk_size == 0:
                # Consume optional trailer headers and their final blank line.
                while self.rfile.readline(8192).strip():
                    pass
                return bytes(chunks)
            if len(chunks) + chunk_size > MAX_BODY_SIZE:
                raise OverflowError("Body is larger than 1 MB")
            chunk = self.rfile.read(chunk_size)
            if len(chunk) != chunk_size or self.rfile.read(2) != b"\r\n":
                raise ValueError("Invalid chunked request body")
            chunks.extend(chunk)

    def log_message(self, format_string, *args):
        print(f"{self.client_address[0]} - {format_string % args}")


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), DataHandler)
    print(f"Dashboard: http://<server-ip>:{PORT}/data")
    print(f"Data endpoint: POST http://<server-ip>:{PORT}/data")
    print("Dashboard Y-axis starts at +/-10 m/s^2 and expands on new POST data.")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        server.server_close()
