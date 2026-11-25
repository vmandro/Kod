import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit

// Obmedzenie počtu súbežných požiadaviek
suspend fun <T, R> mapWithLimit(items: List<T>, limit: Int, transform: suspend (T) -> R): List<R> =
    coroutineScope {
        require(limit > 0)
        val semaphore = Semaphore(limit)
        items.map { item ->
            async {
                semaphore.withPermit {
                    transform(item)
                }
            }
        }.awaitAll()
    }
fun main() = runBlocking {
    val items = (1..10).toList()
    val results = mapWithLimit(items, limit = 3) { item ->
        delay(1000L) // Simulate some work
        println("item: $item")
        item * item
    }
    println("Results: $results")
}