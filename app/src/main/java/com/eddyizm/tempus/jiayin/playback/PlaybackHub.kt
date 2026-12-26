package com.eddyizm.tempus.jiayin.playback

import com.eddyizm.tempus.jiayin.core.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

data class PlaybackState(
    val queue: QueueState = QueueState(), val current: Track? = null,
    val playing: Boolean = false, val buffering: Boolean = false,
    val cause: PauseCause = PauseCause.RESTORED, val error: String? = null,
    val ready: Boolean = false, val sleepUntil: Long = 0,
    val discoveryNotice: String? = null,
    val wantsPlay: Boolean = playing,
    val durationMs: Long = (current?.duration ?: 0) * 1000L,
    val seekable: Boolean = durationMs > 0,

)
object PlaybackHub {
    // Only pass the opaque ID over Binder. A superseded tap can never install its queue.
    data class Start(val id: String, val account: String, val generation: Long?, val queue: QueueState, val tracks: Map<String, Track>)
    @Volatile var requested: String? = null
    @Volatile var staged: Start? = null
    fun reset() { staged = null; requested = null; mutable.value = PlaybackState() }
    val libraryRevision = kotlinx.coroutines.flow.MutableStateFlow(0L)
    val metadataRevision = kotlinx.coroutines.flow.MutableStateFlow(0L)
    const val FAVORITE = "jiayin.favorite"
    internal val mutable = MutableStateFlow(PlaybackState())
    val state = mutable.asStateFlow()
    const val COMMAND = "jiayin.action"
}
