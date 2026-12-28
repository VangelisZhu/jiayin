package com.eddyizm.tempus.jiayin.core

import androidx.annotation.Keep

/** Decisions are made before creating either a URI or a cache key. */
object PlaybackCompatibility {
    fun needsMp3(track: Track): Boolean =
        listOf(track.format.orEmpty(), track.path.substringAfterLast('.', "")).any {
            it.trim().trimStart('.').lowercase() in setOf("wma", "asf", "ape", "audio/x-ms-wma", "audio/x-monkeys-audio")
        }

    fun stream(track: Track, format: String, rate: String, rescue: Boolean): Pair<String, String> {
        if (!rescue && !needsMp3(track)) return format to rate
        return "mp3" to (rate.toIntOrNull()?.takeIf { it in 1..256 } ?: 256).toString()
    }

    // Only a failure after real playback, very close to a known end, can count as an ending.
    fun nearEnd(durationMs: Long, positionMs: Long, heardMs: Long) =
        heardMs >= 2000 && durationMs >= 15000 && durationMs - positionMs in -1000L..minOf(6500L, durationMs / 10)
}

@Keep data class PlaybackIncident(
    val id: String, val time: Long, val song: String, val position: Long,
    val category: String, val source: String, val action: String
)
@Keep data class IncidentHistory(val items: List<PlaybackIncident> = emptyList()) {
    fun add(item: PlaybackIncident) = IncidentHistory((listOf(item) + items).take(50))
}
