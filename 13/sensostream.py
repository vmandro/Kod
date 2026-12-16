import socket

HOST = "0.0.0.0" # ""192.168.1.92" #"127.0.0.1"
PORT = 8123

with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((HOST, PORT))
    server.listen()

    print(f"Listening on {HOST}:{PORT}...")
    try:
        while True:
            conn, address = server.accept()
            print(f"\nConnected: {address}")

            with conn:
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    print(data.decode("utf-8", errors="replace"), end="", flush=True)

            print(f"\nDisconnected: {address}")
    except KeyboardInterrupt:
        print("\nServer stopped.")
