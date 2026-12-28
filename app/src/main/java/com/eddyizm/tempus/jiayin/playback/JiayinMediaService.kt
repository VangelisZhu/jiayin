package com.eddyizm.tempus.jiayin.playback

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.Network
import android.os.Bundle
import android.os.SystemClock
import androidx.core.content.ContextCompat
import androidx.media3.common.*
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.session.*
import androidx.media3.session.MediaLibraryService.MediaLibrarySession
import com.eddyizm.tempus.jiayin.JiayinActivity
import com.eddyizm.tempus.jiayin.core.*
import com.eddyizm.tempus.jiayin.data.JiayinRepository
import com.eddyizm.tempus.jiayin.data.AccountDownloads
import com.eddyizm.tempus.service.QueuePreloader
import com.eddyizm.tempus.subsonic.models.Child
import com.eddyizm.tempus.util.MappingUtil
import com.eddyizm.tempus.util.MusicUtil
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.SettableFuture
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.util.concurrent.atomic.AtomicLong

@UnstableApi
class JiayinMediaService : MediaLibraryService() {
    private var quiescing = false
    private var resourcesOpen = false
    private var lifecycleEpoch = 0L
    companion object {
        @Volatile private var active: JiayinMediaService? = null
        suspend fun stopForSwitch(context: Context) = withTimeout(15_000) {
            val old = withContext(Dispatchers.Main.immediate) { active }
            if (old != null) {
                withContext(Dispatchers.Main.immediate) {
                    old.repo.cancelRequests()
                    old.commands.withLock {
                        if (!old.resourcesOpen || active !== old) return@withLock
                        old.pause(PauseCause.USER)
                        old.sleepJob?.cancel(); old.sleepUntil = 0
                        old.quiescing = true; old.commandNumber.incrementAndGet(); old.generation++
                        old.retryJob?.cancel(); old.preloader?.cancel(); QueuePreloader.cancel()
                        old.storage.launch { }.join()
                        old.player.stop(); old.focus.abandon()
                        // The system notification controller can keep a bound service alive.
                        // Disconnect it after the snapshot, before waiting for destruction.
                        old.releaseSession()
                        old.stopForeground(STOP_FOREGROUND_REMOVE)
                        old.getSystemService(android.app.NotificationManager::class.java).cancel(1001)
                        old.disposePlayback()
                    }
                    context.stopService(Intent(context, JiayinMediaService::class.java))
                }
                // SystemUI may retain a browser binding for media resumption. Completion means
                // all account resources are closed, not that Android destroyed a bound Service.
            }
            PlaybackHub.reset()
        }
    }
    private var preloader: com.eddyizm.tempus.jiayin.playback.AccountPreloader? = null
    private fun preload() { if (!quiescing && player.isPlaying) preloader?.preload(player) }

    private var scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var storage = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(1))
    private val commands = Mutex()
    private lateinit var repo: JiayinRepository
    private lateinit var player: ExoPlayer
    private lateinit var audioEffects: AudioEffectController
    private lateinit var controls: SessionPlayer
    private var pendingSeek: Pair<String, Long>? = null
    private var seekTask: Job? = null
    private lateinit var session: MediaLibrarySession
    private var sessionReleased = false
    private fun releaseSession() {
        if (sessionReleased || !::session.isInitialized) return
        sessionReleased = true
        // A connection can be cancelled before Media3 registers the session.
        if (sessions.any { it === session }) removeSession(session)
        session.release()
    }
    private lateinit var focus: AudioFocusCoordinator
    private val resumeGate = ResumeGate()
    private var videoResumeJob: Job? = null
    private var videoDeadline: Long? = null
    private val resumePreferences = android.content.SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
        scope.launch {
            if (key == "auto-resume" && !repo.settings.getBoolean(key, false)) cancelResume("automatic-disabled")
            if (key == "video-resume-compat" && !repo.settings.getBoolean(key, false)) { resumeGate.clearVideo(); videoResumeJob?.cancel(); videoDeadline = null }
        }
    }
    private fun cancelResume(reason: String) {
        if (resumeGate.eligible) RecoveryDiagnostics.record("cancel=$reason")
        resumeGate.cancel(); videoResumeJob?.cancel(); videoDeadline = null
    }
    private fun updateVideoRecovery() {
        if (!resumeGate.eligible) return
        val monitor = VideoResumeHub.state.value
        if (!repo.settings.getBoolean("auto-resume", false) || !repo.settings.getBoolean("video-resume-compat", false) || !monitor.ready) {
            resumeGate.clearVideo(); videoResumeJob?.cancel(); videoDeadline = null; return
        }
        val deadline = resumeGate.observe(monitor.sessions, SystemClock.elapsedRealtime())
        if (deadline == videoDeadline) return
        videoResumeJob?.cancel(); videoDeadline = deadline
        if (deadline == null) return
        val ticket = resumeGate.serial
        videoResumeJob = scope.launch {
            delay((deadline - SystemClock.elapsedRealtime()).coerceAtLeast(0))
            commands.withLock {
                val current = VideoResumeHub.state.value
                if (quiescing || !repo.currentSession() || cause != PauseCause.FOCUS || !current.ready ||
                    !repo.settings.getBoolean("auto-resume", false) || !repo.settings.getBoolean("video-resume-compat", false)) return@withLock
                resumeGate.observe(current.sessions, SystemClock.elapsedRealtime())
                if (resumeGate.consumeVideo(ticket, SystemClock.elapsedRealtime())) {
                    videoDeadline = null
                    RecoveryDiagnostics.record("resume=video-paused")
                    play()
                }
            }
        }
    }
    private var state = QueueState()
    private var queueLoaded = false
    private var tracks: Map<String, Track> = emptyMap()
    private var cause = PauseCause.RESTORED
    private var error: String? = null
    private var installing = false
    private var generation = 0L
    private var rescueKey: String? = null
    private var bufferingSince = 0L
    private var retryCount = 0
    private var retryJob: Job? = null
    private var lastKey: String? = null
    private var heardMs = 0L
    private var heardThisPlay = 0L
    private var lastTick = 0L
    private var windowStart = 0
    private var segmentOriginal: MediaItem? = null
    private var segmentIndex = -1
    private var windowRevision = 0L
    private var lastSnapshot: QueueState? = null
    private var offsetMs = 0L
    private var offsetKey: String? = null
    private var sleepUntil = 0L
    private var sleepJob: Job? = null
    private var goingBack = false
    private var transitionReason = Player.MEDIA_ITEM_TRANSITION_REASON_PLAYLIST_CHANGED
    private var completionKey: String? = null
    private var favoriteButtonState: Pair<String?, Boolean>? = null
    private val commandNumber = AtomicLong()
    private var discoveryJob: Job? = null
    private var discoveryAttempt: String? = null
    private var discoveryNotice: String? = null
    private var pendingDiscoveryNext: String? = null
    private fun control(epoch: Long, block: () -> Unit) { scope.launch { commands.withLock { if (epoch == lifecycleEpoch && !quiescing && repo.currentSession()) block() } } }
    private val noisy = object : BroadcastReceiver() { override fun onReceive(c: Context?, i: Intent?) { pause(PauseCause.HEADSET) } }
    private val network = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) { scope.launch { refreshUpcoming(); if (cause == PauseCause.NETWORK && retryCount < 3 && retryJob?.isActive != true && !quiescing && repo.currentSession()) recover(generation) } }
    }
    override fun onCreate() {
        super.onCreate()
        initializePlayback()
    }
    private fun initializePlayback() {
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        storage = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(1))
        lifecycleEpoch++; val epoch = lifecycleEpoch
        resourcesOpen = true; quiescing = false; sessionReleased = false
        windowStart = 0; segmentOriginal = null; segmentIndex = -1; lastSnapshot = null
        pendingSeek = null; seekTask = null
        state = QueueState(); queueLoaded = false; tracks = emptyMap(); cause = PauseCause.RESTORED; error = null; installing = false
        generation++; lastKey = null; offsetKey = null; offsetMs = 0; heardMs = 0; heardThisPlay = 0; lastTick = 0
        rescueKey = null; bufferingSince = 0
        sleepUntil = 0; sleepJob = null; retryJob = null; retryCount = 0; goingBack = false; completionKey = null
        favoriteButtonState = null; discoveryJob = null; discoveryAttempt = null; discoveryNotice = null; pendingDiscoveryNext = null
        repo = JiayinRepository.get(this).scoped(); repo.bindUpstream(); active = this
        removedEntry = null; RecoveryDiagnostics.clear(); resumeGate.cancel(); repo.settings.registerOnSharedPreferenceChangeListener(resumePreferences)
        preloader = AccountPreloader(this, repo)
        focus = AudioFocusCoordinator(this) { change ->
            if (epoch != lifecycleEpoch || quiescing) return@AudioFocusCoordinator
            RecoveryDiagnostics.record("focus=$change cause=${cause.name} ready=${player.playWhenReady}")
            when (change) {
                AudioManager.AUDIOFOCUS_LOSS, AudioManager.AUDIOFOCUS_LOSS_TRANSIENT -> {
                    if (repo.settings.getBoolean("auto-resume", false)) resumeGate.arm(
                        if (change == AudioManager.AUDIOFOCUS_LOSS) FocusInterruption.PERMANENT else FocusInterruption.TRANSIENT,
                        player.playWhenReady && cause == PauseCause.NONE, SystemClock.elapsedRealtime())
                    pause(PauseCause.FOCUS, abandon = false); updateVideoRecovery()
                }
                AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> player.volume = .2f
                AudioManager.AUDIOFOCUS_GAIN -> {
                    player.volume = 1f
                    if (repo.settings.getBoolean("auto-resume", false) && cause == PauseCause.FOCUS &&
                        resumeGate.interruption == FocusInterruption.TRANSIENT && resumeGate.consumeStandard()) {
                        RecoveryDiagnostics.record("resume=focus-gain"); play()
                    }
                }
            }
        }

        audioEffects = AudioEffectController(this, repo)
        player = ExoPlayer.Builder(this, audioEffects.renderers())
            .setMediaSourceFactory(DefaultMediaSourceFactory(AccountDownloads.playbackFactory(this, repo))
                .setLoadErrorHandlingPolicy(DefaultLoadErrorHandlingPolicy(0))) // retries are bounded here, once
            .setAudioAttributes(AudioAttributes.DEFAULT, false).setHandleAudioBecomingNoisy(false)
            .setWakeMode(C.WAKE_MODE_NETWORK).build()
        player.trackSelectionParameters = player.trackSelectionParameters.buildUpon().setAudioOffloadPreferences(
            TrackSelectionParameters.AudioOffloadPreferences.Builder().setAudioOffloadMode(TrackSelectionParameters.AudioOffloadPreferences.AUDIO_OFFLOAD_MODE_DISABLED).build()).build()
        player.addAnalyticsListener(object : androidx.media3.exoplayer.analytics.AnalyticsListener {
            override fun onAudioInputFormatChanged(eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime, format: Format, decoderReuseEvaluation: androidx.media3.exoplayer.DecoderReuseEvaluation?) {
                if (epoch == lifecycleEpoch && !quiescing) audioEffects.sourceChannels(format.channelCount)
            }
        })
        controls = SessionPlayer(player, {
            SessionPosition((0 until player.mediaItemCount).map { i -> (tracks[player.getMediaItemAt(i).mediaId]?.duration ?: 0) * 1000L },
                (0 until player.mediaItemCount).map { i -> isServerSeek(player.getMediaItemAt(i)) },
                if (state.current?.key == offsetKey) offsetMs else 0,
                pendingSeek?.takeIf { it.first == state.current?.key }?.second, (state.discovery?.enabled == true || state.index < state.entries.lastIndex), (state.index > 0 || state.history.isNotEmpty()))
        }) { action, index, position ->
            val result = SettableFuture.create<Void>()
            scope.launch {
                try {
                    commands.withLock {
                        check(epoch == lifecycleEpoch && !quiescing && repo.currentSession()) { "Session replaced" }
                        if (action == "seek") {
                            if (index in 0 until player.mediaItemCount && index != player.currentMediaItemIndex) {
                                cancelResume("queue-jump")
                                player.seekTo(index, 0)
                            }
                            val seek = seekAbsolute(position)
                            seek.addListener({ try { seek.get(); result.set(null) } catch (e: Exception) { result.setException(e) } }, com.google.common.util.concurrent.MoreExecutors.directExecutor())
                        } else {
                            when (action) { "play" -> play(); "pause" -> pause(PauseCause.USER); "stop" -> { pause(PauseCause.USER); player.stop() }; "next" -> next(); "previous" -> previous() }
                            result.set(null)
                        }
                    }
                } catch (e: Exception) { result.setException(e) }
            }
            result
        }
        val intent = Intent(this, JiayinActivity::class.java).setAction("jiayin.player")
        session = MediaLibrarySession.Builder(this, controls, Callback())
            .setSessionActivity(PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE))
            .build()
        setMediaNotificationProvider(DefaultMediaNotificationProvider.Builder(this)
            .setNotificationId(1001).setChannelId("jiayin-playback").build())
        player.addListener(object : Player.Listener {
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) { if (epoch == lifecycleEpoch) transitionReason = reason }
            override fun onEvents(p: Player, events: Player.Events) {
                if (com.eddyizm.tempus.BuildConfig.DEBUG) android.util.Log.d("JiayinSession", "state=${p.playbackState} ready=${p.playWhenReady} index=${p.currentMediaItemIndex} count=${p.mediaItemCount} metadata=${!p.mediaMetadata.title.isNullOrBlank()}")
                if (installing || quiescing || epoch != lifecycleEpoch) return
                if (events.contains(Player.EVENT_MEDIA_ITEM_TRANSITION)) {
                    val index = windowStart + p.currentMediaItemIndex.coerceAtLeast(0)
                    val key = state.entries.getOrNull(index)?.key
                    if (key != lastKey) {
                        cancelResume("track-change"); pendingSeek = null; seekTask?.cancel()
                        flushListening(completed = transitionReason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO)
                        val history = if (!goingBack && lastKey != null) (state.history + lastKey!!).takeLast(2000) else state.history
                        state = state.copy(index = index, positionMs = 0, history = history)
                        rescueKey = null; bufferingSince = 0; error = null
                        lastKey = key; completionKey = null; heardMs = 0; heardThisPlay = 0; retryCount = 0; retryJob?.cancel()
                        if (key != offsetKey) clearSegment(false)
                        generation++
                        audioEffects.refresh(tracks[state.current?.trackId])
                        refreshUpcoming()
                        if (state.entries.size > 256 && (p.currentMediaItemIndex < 2 && windowStart > 0 ||
                                p.mediaItemCount - p.currentMediaItemIndex < 6 && windowStart + p.mediaItemCount < state.entries.size)) {
                            shiftWindow()
                        }
                        persist()
                    }
                    goingBack = false
                    if (transitionReason == Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT) {
                        flushListening(completed = true); completionKey = null; heardThisPlay = 0
                        if (offsetMs > 0) {
                            clearSegment(true)
                            state = state.copy(positionMs = 0)
                            persist()
                        }
                    }
                }
                if (events.contains(Player.EVENT_IS_PLAYING_CHANGED)) {
                    if (!p.isPlaying) flushListening()
                    lastTick = SystemClock.elapsedRealtime(); persist()
                }
                if (p.playbackState == Player.STATE_ENDED && p.playWhenReady &&
                    (state.index < state.entries.lastIndex || state.repeat == Player.REPEAT_MODE_ALL)) {
                    val expected = generation
                    control(epoch) {
                        if (generation == expected && player.playWhenReady && player.playbackState == Player.STATE_ENDED) {
                            jumpTo(if (state.index < state.entries.lastIndex) state.index + 1 else 0)
                        }
                    }
                    return
                }
                if (p.playbackState == Player.STATE_ENDED && state.repeat == Player.REPEAT_MODE_OFF) {
                    flushListening(completed = true)
                    if (state.discovery?.enabled == true) extendDiscovery()
                    else if (state.discovery == null && repo.settings.getBoolean("recommend-autoplay", false)) continueRecommendations()
                }
                publish()
            }
            override fun onPlayerError(exception: PlaybackException) {
                if (quiescing || epoch != lifecycleEpoch) return
                handleFailure(exception.errorCode)
            }
        })
        ContextCompat.registerReceiver(this, noisy, IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY), ContextCompat.RECEIVER_NOT_EXPORTED)
        getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(network)
        scope.launch { VideoResumeHub.state.collect { updateVideoRecovery() } }
        scope.launch {
            PlaybackHub.metadataRevision.collect {
                if (!quiescing && repo.currentSession()) {
                    val updated = withContext(Dispatchers.IO) { repo.library().tracks.associateBy { it.id } }
                    if (!quiescing && repo.currentSession()) { tracks = updated; publish() }
                }
            }
        }
        scope.launch {
            var sent = false
            while (isActive && repo.currentSession()) {
                if (!repo.offline && !repo.vault.get("${repo.account}.manager-member").isNullOrBlank() && (player.isPlaying || sent)) {
                    val ids = com.google.gson.JsonArray().apply { if (player.isPlaying) state.current?.trackId?.let { add(it) } }
                    try {
                        com.eddyizm.tempus.jiayin.data.ManagerCorrections(repo).request("playback", com.google.gson.JsonObject().apply { add("ids", ids) })
                        sent = player.isPlaying
                    } catch (e: CancellationException) { throw e } catch (_: Exception) { /* Optional companion never interrupts playback. */ }
                }
                delay(15_000)
            }
        }
        scope.launch {
            // Restore and button commands share the same lock. An old paused queue must never
            // supersede a song the user has just chosen while startup IO is still running.
            commands.withLock {
                val restored = withContext(Dispatchers.IO) {
                    val saved = repo.get("queue", "active", QueueState::class.java)
                    val position = repo.get("queue", "position", QueueCheckpoint::class.java)
                    if (saved != null && position != null) position.applyTo(saved) else saved
                }
                if (state.entries.isEmpty() && restored != null) install(restored, false)
                queueLoaded = true
                publish()
            }
            while (isActive) {
                delay(500)
                val now = SystemClock.elapsedRealtime()
                if (player.playbackState != Player.STATE_BUFFERING || !player.playWhenReady ||
                    pendingSeek != null || cause != PauseCause.NONE || quiescing) bufferingSince = 0
                else if (bufferingSince == 0L) bufferingSince = now
                else if (now - bufferingSince >= 15_000 && (canRescue() || atTail(absolutePosition()))) {
                    bufferingSince = 0
                    handleFailure(PlaybackException.ERROR_CODE_TIMEOUT)
                }
                if (player.isPlaying && lastTick > 0) { val elapsed = (now - lastTick).coerceIn(0, 1500); heardMs += elapsed; heardThisPlay += elapsed }
                lastTick = now
                if (player.isPlaying || sleepUntil > 0) {
                    if (player.mediaItemCount > 0) state = state.copy(positionMs = absolutePosition())
                    publish(tick = true)
                }
                if (player.playWhenReady && state.entries.lastIndex - state.index <= 5) extendDiscovery()
                if (player.isPlaying && now / 2000 != (now - 500) / 2000) { persist(); flushListening() }
            }
        }
    }
    private fun ensurePlayback() {
        if (!resourcesOpen) {
            val current = JiayinRepository.get(this).scoped()
            if (current.configured && current.currentSession()) initializePlayback()
        }
    }
    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaLibrarySession? {
        ensurePlayback()
        return if (!resourcesOpen || quiescing || !repo.currentSession()) null else session
    }
    private fun foregroundImmediately() {
        val channel = "jiayin-playback"
        val manager = getSystemService(android.app.NotificationManager::class.java)
        if (android.os.Build.VERSION.SDK_INT >= 26) manager.createNotificationChannel(android.app.NotificationChannel(channel, "音乐播放", android.app.NotificationManager.IMPORTANCE_LOW).apply { setSound(null, null) })
        // Re-enter foreground with the existing Media3 notification. A plain placeholder on
        // every next/play used to temporarily remove the token from OEM media controls.
        val existing = manager.activeNotifications.firstOrNull { it.id == 1001 }?.notification
            ?.takeIf { it.extras.containsKey(android.app.Notification.EXTRA_MEDIA_SESSION) }
        val notification = existing ?: androidx.core.app.NotificationCompat.Builder(this, channel)
            .setSmallIcon(com.eddyizm.tempus.R.drawable.ic_play).setContentTitle(tracks[state.current?.trackId]?.title ?: "家音")
            .setContentText(tracks[state.current?.trackId]?.artist ?: "正在准备播放")
            .setStyle(MediaStyleNotificationHelper.MediaStyle(session)).setSilent(true).setOngoing(true).build()
        androidx.core.app.ServiceCompat.startForeground(this, 1001, notification, android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
    }
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensurePlayback()
        // A queued foreground start can arrive during a switch. Meet the Android deadline
        // synchronously; artwork/network loading must never delay startForeground().
        foregroundImmediately()
        if (quiescing || !repo.currentSession()) { stopSelf(startId); return START_NOT_STICKY }
        return super.onStartCommand(intent, flags, startId)
    }
    override fun onUpdateNotification(session: MediaSession, startInForegroundRequired: Boolean) {
        if (com.eddyizm.tempus.BuildConfig.DEBUG) android.util.Log.d("JiayinSession", "notification foreground=$startInForegroundRequired state=${player.playbackState}")
        if (resourcesOpen && !quiescing && !sessionReleased && session === this.session && repo.currentSession()) super.onUpdateNotification(session, startInForegroundRequired)
    }
    private fun absolutePosition() = pendingSeek?.takeIf { it.first == state.current?.key }?.second
        ?: (player.currentPosition.coerceAtLeast(0) + if (state.current?.key == offsetKey) offsetMs else 0)
    private fun isServerSeek(item: MediaItem?): Boolean {
        val uri = item?.localConfiguration?.uri ?: return false
        return uri.scheme == "jiayin-stream" && uri.getQueryParameter("format")?.let { it != "raw" } == true
    }
    private fun wantsPlayback() = player.playWhenReady || (pendingSeek != null && cause == PauseCause.NONE)
    private fun publish(tick: Boolean = false) {
        if (quiescing || !repo.currentSession()) return
        val track = tracks[state.current?.trackId]
        audioEffects.refresh(track)
        if (!tick) {
            if (::controls.isInitialized) controls.refresh()
            updateFavoriteButton()
        }
        val duration = if (offsetMs == 0L && player.duration > 0) player.duration else (track?.duration ?: 0) * 1000L
        PlaybackHub.mutable.value = PlaybackState(
            state.copy(positionMs = if (player.mediaItemCount > 0) absolutePosition() else state.positionMs), track,
            player.isPlaying, player.playbackState == Player.STATE_BUFFERING || pendingSeek != null,
            cause, error, queueLoaded, sleepUntil, discoveryNotice, wantsPlayback(), duration,
            duration > 0 && (player.isCurrentMediaItemSeekable || isServerSeek(player.currentMediaItem)))
    }

    // A timeOffset URI is a one-pass source. Never leave it attached to the logical queue.
    private fun clearSegment(restart: Boolean) {
        val item = segmentOriginal
        val i = segmentIndex
        segmentOriginal = null; segmentIndex = -1; offsetMs = 0; offsetKey = null
        if (item == null || i !in 0 until player.mediaItemCount) return
        installing = true
        try {
            player.replaceMediaItem(i, item)
            if (restart) player.seekTo(i, 0)
        } finally { installing = false }
    }

    private fun mediaWindow(queue: QueueState): PlaybackWindow =
        if (queue.entries.size <= 256) PlaybackWindow(0, queue.entries.size)
        else PlaybackWindow.around(queue.entries.size, queue.index)

    private fun applyRepeat() {
        player.repeatMode = if (state.repeat == Player.REPEAT_MODE_ALL &&
            player.mediaItemCount < state.entries.size) Player.REPEAT_MODE_OFF else state.repeat
    }

    /** Keep the playing MediaSource (including its decoder and buffer) while changing neighbours. */
    private suspend fun surround(next: QueueState): Boolean {
        val before = state.current?.key
        val expected = generation
        val window = mediaWindow(next)
        val catalog = tracks
        val scoped = repo
        val neighbours = withContext(Dispatchers.IO) {
            fun items(from: Int, to: Int) = next.entries.subList(from, to).map {
                AccountDownloads.mediaItem(this@JiayinMediaService, scoped, catalog.getValue(it.trackId))
            }
            items(window.first, next.index) to items(next.index + 1, window.end)
        }
        if (expected != generation || before != state.current?.key || quiescing || !scoped.currentSession()) return false
        val pos = absolutePosition()
        val current = player.currentMediaItemIndex
        installing = true
        try {
            state = next.copy(positionMs = pos)
            windowStart = window.first
            player.replaceMediaItems(current + 1, player.mediaItemCount, neighbours.second)
            player.replaceMediaItems(0, current, neighbours.first)
            if (segmentOriginal != null) segmentIndex = next.index - window.first
            applyRepeat()
        } finally { installing = false }
        publish(); preload()
        return true
    }

    private fun shiftWindow() {
        val n = ++windowRevision
        scope.launch {
            yield()
            commands.withLock {
                if (n == windowRevision && !quiescing && state.current != null) surround(state)
            }
        }
    }

    private fun jumpTo(index: Int) {
        if (index !in state.entries.indices) return
        if (index == state.index) { seekAbsolute(0); play(); return }
        val local = index - windowStart
        if (local in 0 until player.mediaItemCount) {
            player.seekTo(local, 0)
            play()
        } else {
            val key = state.entries[index].key
            val previous = state.current?.key
            val back = goingBack
            goingBack = false
            val expected = generation
            scope.launch {
                commands.withLock {
                    if (generation != expected || state.entries.getOrNull(index)?.key != key) return@withLock
                    val history = if (previous == null || back) state.history else (state.history + previous).takeLast(2000)
                    install(state.copy(index = index, history = history, positionMs = 0), true, tracks)
                }
            }
        }
    }
    private fun updateFavoriteButton() {
        if (!::session.isInitialized) return
        val t = tracks[state.current?.trackId]
        val key = t?.id to (t?.starred == true)
        if (key == favoriteButtonState) return
        favoriteButtonState = key
        val button = CommandButton.Builder(if (t?.starred == true) CommandButton.ICON_HEART_FILLED else CommandButton.ICON_HEART_UNFILLED)
            .setDisplayName(if (t?.starred == true) "取消喜欢" else "喜欢")
            .setSessionCommand(SessionCommand(PlaybackHub.FAVORITE, Bundle.EMPTY))
            .setSlots(CommandButton.SLOT_OVERFLOW).setEnabled(t != null).build()
        session.setMediaButtonPreferences(listOf(button))
        session.setCustomLayout(listOf(button)) // Compatibility with controllers before Android 13.
    }
    private fun persist() {
        // System pause/shutdown callbacks can arrive before startup IO has restored the queue.
        // The initial empty state is not a user edit and must never replace the saved queue.
        if (!queueLoaded) return
        val snapshot = state.copy(positionMs = if (player.mediaItemCount > 0) absolutePosition() else state.positionMs)
        val target = repo
        val old = lastSnapshot
        val structural = old == null || old.entries !== snapshot.entries || old.index != snapshot.index ||
            old.repeat != snapshot.repeat || old.shuffled != snapshot.shuffled || old.discovery != snapshot.discovery ||
            old.history !== snapshot.history || old.source != snapshot.source
        lastSnapshot = snapshot
        storage.launch {
            if (structural) target.transaction {
                target.put("queue", "active", snapshot)
                target.dao.delete(target.account, "queue", "position")
            } else snapshot.current?.let {
                target.put("queue", "position", QueueCheckpoint(it.key, snapshot.index, snapshot.positionMs))
            }
        }
    }
    private fun flushListening(completed: Boolean = false, skip: Boolean = false) {
        val id = state.current?.trackId ?: return
        val elapsed = heardMs; heardMs = 0
        val duration = (tracks[id]?.duration ?: 0) * 1000L
        val countCompletion = completed && duration > 0 && heardThisPlay >= duration * .8 && completionKey != state.current?.key
        if (countCompletion) completionKey = state.current?.key
        if (elapsed > 0 || countCompletion || skip) storage.launch { repo.record(id, elapsed, countCompletion, skip) }
    }
    private fun child(track: Track) = Child(track.id, title = track.title, album = track.album, artist = track.artist, coverArtId = track.cover.ifBlank { null }, duration = track.duration, genre = track.genre, albumId = track.albumId, artistId = track.artistId)
    private suspend fun install(next: QueueState, start: Boolean, catalog: Map<String, Track>? = null, ticket: String? = null) {
        removedEntry = null; cancelResume("new-queue"); pendingSeek = null; seekTask?.cancel()
        discoveryAttempt = null; discoveryNotice = null; pendingDiscoveryNext = null
        val request = commandNumber.incrementAndGet()
        val scoped = repo
        val map = catalog ?: withContext(Dispatchers.IO) { scoped.library().tracks.associateBy { it.id } }
        val filtered = withContext(Dispatchers.Default) {
            val valid = next.entries.filter { it.trackId in map }
            val key = next.current?.key
            val target = valid.indexOfFirst { it.key == key }
            next.copy(entries = valid, index = target.coerceAtLeast(0), positionMs = if (target < 0) 0 else next.positionMs)
        }
        val window = mediaWindow(filtered)
        val targetIndex = filtered.index - window.first
        val items = withContext(Dispatchers.IO) {
            filtered.entries.subList(window.first, window.end).map {
                AccountDownloads.mediaItem(this@JiayinMediaService, scoped, map.getValue(it.trackId))
            }.toMutableList()
        }
        val target = items.getOrNull(targetIndex)
        val offset = if (isServerSeek(target)) filtered.positionMs / 1000 * 1000 else 0
        if (offset > 0) items[targetIndex] = withContext(Dispatchers.IO) {
            AccountDownloads.mediaItem(this@JiayinMediaService, scoped, map.getValue(filtered.current!!.trackId), (offset / 1000).toInt())
        }
        if (request != commandNumber.get() || (ticket != null && PlaybackHub.requested != ticket) || !scoped.currentSession()) return
        flushListening(); installing = true; windowRevision++
        tracks = map; state = filtered; queueLoaded = true; windowStart = window.first
        generation++; rescueKey = null; bufferingSince = 0; retryCount = 0; retryJob?.cancel(); error = null
        if (lastKey != state.current?.key) { heardThisPlay = 0; completionKey = null }
        lastKey = state.current?.key
        offsetMs = if (isServerSeek(items.getOrNull(targetIndex))) offset else 0
        offsetKey = lastKey.takeIf { offsetMs > 0 }
        segmentOriginal = target.takeIf { offsetMs > 0 }; segmentIndex = targetIndex
        player.playWhenReady = false
        if (items.isEmpty()) player.clearMediaItems() else player.setMediaItems(items, targetIndex, state.positionMs - offsetMs)
        applyRepeat(); player.shuffleModeEnabled = false
        if (start) player.prepare(); installing = false
        if (start) play() else focus.abandon()
        persist(); publish(); preload()
    }
    private fun play() {
        if (quiescing || !repo.currentSession() || player.mediaItemCount == 0) return
        cancelResume("play-command")
        retryJob?.cancel(); error = null; retryCount = 0
        // Android 15+ requires a top app or a foreground service to request focus.
        // Reuse Media3's notification rather than creating a second notification.
        runCatching { foregroundImmediately() }.onFailure {
            RecoveryDiagnostics.record("resume=blocked-background"); cause = PauseCause.USER; error = "请打开家音后点播放"; publish(); return
        }
        if (!runCatching { focus.request() }.getOrDefault(false)) { RecoveryDiagnostics.record("resume=focus-denied"); cause = PauseCause.FOCUS; error = "其他应用正在使用声音，稍后再点播放"; publish(); return }
        if (player.playerError != null || player.playbackState == Player.STATE_IDLE) {
            val expected = generation; scope.launch { recover(expected, explicit = true) }; return
        }
        if (player.playbackState == Player.STATE_ENDED) seekAbsolute(0)
        cause = PauseCause.NONE; player.volume = 1f; player.play(); RecoveryDiagnostics.record("play=accepted"); publish(); preload()
    }
    private fun pause(why: PauseCause, abandon: Boolean = true) {
        // Late focus callbacks must never overwrite a deliberate pause/headset loss.
        if (why == PauseCause.FOCUS && !player.playWhenReady && cause != PauseCause.NONE) return
        if (why != PauseCause.FOCUS) cancelResume(why.name)
        pendingSeek = null; seekTask?.cancel()
        RecoveryDiagnostics.record("pause=" + why.name)
        cause = why; pendingDiscoveryNext = null; retryJob?.cancel(); generation++; flushListening(); player.pause()
        if (abandon) focus.abandon()
        persist(); publish()
    }
    private fun next() {
        if (quiescing || !repo.currentSession()) return
        if (state.entries.isEmpty()) return
        flushListening(skip = player.isPlaying)
        if (state.index < state.entries.lastIndex) return jumpTo(state.index + 1)
        else if (state.repeat == Player.REPEAT_MODE_ALL) return jumpTo(0)
        else if (state.discovery?.enabled == true) { discoveryAttempt = null; extendDiscovery(manualNext = true); return }
        else pause(PauseCause.USER)
    }
    private fun previous() {
        if (quiescing || !repo.currentSession()) return
        val key = state.history.lastOrNull()
        val index = state.entries.indexOfFirst { it.key == key }
        if (index >= 0) { state = state.copy(history = state.history.dropLast(1)); goingBack = true; return jumpTo(index) } else seekAbsolute(0)
        play()
    }
    private fun seekAbsolute(position: Long): ListenableFuture<Void?> {
        val key = state.current?.key ?: return Futures.immediateVoidFuture()
        val duration = if (!isServerSeek(player.currentMediaItem) && player.duration > 0) player.duration
            else (tracks[state.current?.trackId]?.duration ?: 0) * 1000L
        val target = position.coerceAtLeast(0).let { if (duration > 0) it.coerceAtMost(duration - 1) else it }
        generation++; val expected = generation; retryJob?.cancel(); seekTask?.cancel()
        val result = SettableFuture.create<Void>()
        val wasPlaying = wantsPlayback()
        if (isServerSeek(player.currentMediaItem)) {
            pendingSeek = key to target; player.pause()
            seekTask = scope.launch {
                try {
                    restartAt(target, wasPlaying, expected)
                    if (generation == expected) { pendingSeek = null; persist(); publish() }
                    result.set(null)
                } catch (e: CancellationException) { result.cancel(false) }
                catch (e: Exception) {
                    if (generation == expected) { pendingSeek = null; error = "跳转失败，请重试"; publish() }
                    result.setException(e)
                }
            }
        } else {
            pendingSeek = null
            player.seekTo((target - if (offsetKey == key) offsetMs else 0).coerceAtLeast(0))
            result.set(null)
        }
        state = state.copy(positionMs = target); persist(); publish()
        return result
    }
    private fun canRescue(): Boolean {
        val uri = player.currentMediaItem?.localConfiguration?.uri ?: return false
        return !repo.offline && state.current?.key != rescueKey &&
            (uri.scheme == "jiayin-stream" && uri.getQueryParameter("format") == "raw" ||
                uri.scheme == "jiayin-download" && uri.getQueryParameter("format") == null)
    }

    private fun atTail(position: Long) = PlaybackCompatibility.nearEnd(
        (tracks[state.current?.trackId]?.duration ?: 0) * 1000L, position, heardThisPlay)

    private fun handleFailure(code: Int) {
        val target = repo
        val entry = state.current ?: return
        if (quiescing || !target.currentSession() || player.currentMediaItem?.mediaId != entry.trackId) return
        val position = absolutePosition()
        val category = when (code) {
            in 3000..4999 -> "decode"
            PlaybackException.ERROR_CODE_TIMEOUT -> "stall"
            PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED, PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT,
            PlaybackException.ERROR_CODE_IO_UNSPECIFIED, PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS -> "network"
            else -> "other"
        }
        val uri = player.currentMediaItem?.localConfiguration?.uri
        val source = when {
            uri?.scheme == "jiayin-download" -> "download"
            isServerSeek(player.currentMediaItem) -> "transcode"
            else -> "raw"
        }
        val resume = wantsPlayback() && cause == PauseCause.NONE
        val tail = resume && category in listOf("decode", "stall") && atTail(position)
        val retry = resume && category == "network" && !target.offline && retryCount < 3
        val rescue = resume && category in listOf("decode", "stall") && canRescue()
        val action = when {
            tail -> "end"
            rescue -> "fallback"
            retry -> "retry"
            else -> "stop"
        }
        val event = PlaybackIncident(java.util.UUID.randomUUID().toString(), System.currentTimeMillis(),
            entry.trackId, position, category, source, action)
        storage.launch { runCatching { target.recordIncident(event) } }
        flushListening(completed = tail)
        val expected = ++generation
        retryJob?.cancel()
        bufferingSince = 0
        val attempts = retryCount
        if (retry) cause = PauseCause.NETWORK
        else if (!tail && !rescue && resume) cause = PauseCause.USER
        error = when (action) {
            "retry" -> "连接中断，正在恢复 ${attempts + 1}/3"
            "fallback" -> "正在切换至兼容音质"
            "end" -> "歌曲末尾异常"
            else -> when {
                target.offline -> "离线文件不可用，请联网后重新下载"
                category == "decode" && source == "transcode" -> "转码无法播放，请检查服务器转码设置"
                else -> "播放失败，点播放重试（$code）"
            }
        }
        if (action == "stop" || retry) player.pause()
        persist(); publish()
        if (action == "stop") return
        retryJob = scope.launch {
            // Leave the error callback before editing the player, and let pause/skip invalidate this request.
            delay(if (retry) (attempts + 1) * 1000L else 1L)
            if (generation != expected || quiescing || !target.currentSession() || state.current?.key != entry.key) return@launch
            try {
                if (tail) {
                    heardThisPlay = 0; completionKey = null
                    when {
                        state.repeat == Player.REPEAT_MODE_ONE ||
                            (state.repeat == Player.REPEAT_MODE_ALL && state.entries.size == 1) -> restartAt(0, true, expected)
                        state.index < state.entries.lastIndex -> jumpTo(state.index + 1)
                        state.repeat == Player.REPEAT_MODE_ALL -> jumpTo(0)
                        state.discovery?.enabled == true -> extendDiscovery(manualNext = true)
                        else -> {
                            state = state.copy(positionMs = 0)
                            restartAt(0, false, expected)
                            if (generation == expected) { focus.abandon(); persist() }
                        }
                    }
                } else if (rescue) {
                    rescueKey = entry.key
                    restartAt(position, true, expected)
                } else recover(expected)
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) {
                if (generation == expected && target.currentSession() && !quiescing) {
                    player.pause(); cause = PauseCause.USER; error = "无法恢复播放，请重试"; publish()
                }
            }
        }
    }

    private suspend fun recover(expected: Long, explicit: Boolean = false) {
        if (generation != expected || (!explicit && cause != PauseCause.NETWORK) || state.current == null) return
        if (!explicit && retryCount >= 3) return
        retryCount++
        restartAt(absolutePosition(), true)
    }
    private suspend fun restartAt(position: Long, resume: Boolean, expected: Long = generation) {
        val key = state.current?.key ?: return
        val index = player.currentMediaItemIndex
        player.currentMediaItem ?: return
        val track = tracks[state.current?.trackId] ?: return
        val scoped = repo
        val rescue = key == rescueKey
        val item = withContext(Dispatchers.IO) { AccountDownloads.mediaItem(this@JiayinMediaService, scoped, track, rescue = rescue) }
        if (generation != expected || state.current?.key != key) return
        val transcoded = isServerSeek(item)
        val start = if (transcoded) (position / 1000) * 1000 else 0
        val adjusted = if (start > 0) withContext(Dispatchers.IO) { AccountDownloads.mediaItem(this@JiayinMediaService, scoped, track, (start / 1000).toInt(), rescue) } else item
        if (generation != expected || state.current?.key != key || quiescing || !scoped.currentSession()) return
        offsetMs = if (isServerSeek(adjusted)) start else 0L
        offsetKey = key.takeIf { offsetMs > 0 }
        segmentOriginal = item.takeIf { offsetMs > 0 }; segmentIndex = index
        installing = true
        try {
            player.pause()
            player.replaceMediaItem(index, adjusted); player.seekTo(index, position - offsetMs); player.prepare()
        } finally { installing = false }
        error = null
        if (resume && runCatching { focus.request() }.getOrDefault(false)) {
            cause = PauseCause.NONE; player.play()
        } else if (resume) {
            cause = PauseCause.FOCUS; error = "其他应用正在使用声音，点播放继续"
        }
        publish()
    }
    private fun refreshUpcoming() {
        val expected = generation
        val indices = (player.currentMediaItemIndex + 1..(player.currentMediaItemIndex + 2).coerceAtMost(player.mediaItemCount - 1)).toList()
        val upcoming = indices.mapNotNull { i -> state.entries.getOrNull(windowStart + i)?.let { e -> tracks[e.trackId]?.let { Triple(i, e.key, it) } } }
        scope.launch {
            val items = withContext(Dispatchers.IO) { upcoming.map { (i, key, t) -> Triple(i, key, AccountDownloads.mediaItem(this@JiayinMediaService, repo, t)) } }
            if (expected != generation) return@launch
            installing = true
            for ((i, key, item) in items) if (state.entries.getOrNull(windowStart + i)?.key == key) player.replaceMediaItem(i, item)
            installing = false
            preload()
        }
    }
    /** Apply queue edits in-place: preserve the current source/buffer and audible position. */
    private suspend fun editQueue(next: QueueState) {
        if (next.current?.key != state.current?.key || next.entries.isEmpty()) { install(next, player.playWhenReady); return }
        if (!surround(next)) { error = "播放进度已变化，请重试队列操作"; publish(); return }
        generation++; persist()
    }
    private fun continueRecommendations() {
        if (scope.coroutineContext[Job]?.isActive != true) return
        scope.launch {
            val rec = withContext(Dispatchers.IO) { RecommendationEngine.recommend(tracks.values.toList(), repo.listening(), System.currentTimeMillis(), from = tracks[state.current?.trackId]).map { it.id }.filterNot { id -> state.entries.any { it.trackId == id } } }
            if (rec.isNotEmpty() && player.playbackState == Player.STATE_ENDED) install(QueueEngine.insert(state, rec, false).copy(index = state.entries.size, positionMs = 0), true)
        }
    }
    private fun extendDiscovery(manualNext: Boolean = false) {
        if (quiescing || !repo.currentSession() || state.discovery?.enabled != true) return
        if (manualNext) pendingDiscoveryNext = state.current?.key
        if (discoveryJob?.isActive == true) return
        val fingerprint = "$generation:${state.current?.key}:${state.entries.lastOrNull()?.key}"
        if (!manualNext && discoveryAttempt == fingerprint) return
        discoveryAttempt = fingerprint
        discoveryJob = scope.launch {
            try {
            commands.withLock {
                if (quiescing || !repo.currentSession() || state.discovery?.enabled != true) return@withLock
                val expected = generation
                val before = state
                val snapshot = withContext(Dispatchers.IO) {
                    val lib = repo.library()
                    val available = if (repo.offline) {
                        val ids = AccountDownloads.completedIds(this@JiayinMediaService, repo.account, lib.tracks)
                        lib.copy(tracks = lib.tracks.filter { it.id in ids })
                    } else lib
                    Triple(available, repo.listening(), com.eddyizm.tempus.jiayin.data.OwnershipRepository(repo).effective())
                }
                val batch = withContext(Dispatchers.Default) {
                    DiscoveryEngine.extend(snapshot.first, snapshot.second, before.discovery!!,
                        before.entries.takeLast(10).map { it.trackId }, before.entries.drop(before.index + 1).map { it.trackId }.toSet(), System.nanoTime(), ownership = snapshot.third)
                }
                val map = snapshot.first.tracks.associateBy { it.id }
                val items = withContext(Dispatchers.IO) { batch.picks.map { AccountDownloads.mediaItem(this@JiayinMediaService, repo, map.getValue(it.id)) } }
                if (quiescing || !repo.currentSession() || generation != expected || state.current?.key != before.current?.key || state.entries != before.entries || state.discovery != before.discovery) { discoveryAttempt = null; return@withLock }
                if (batch.picks.isEmpty()) {
                    pendingDiscoveryNext = null
                    discoveryNotice = if (batch.exhausted) "没有符合条件的歌曲${if (repo.offline) "可离线播放" else "了"}" else null
                    publish(); return@withLock
                }
                val shouldAdvance = (pendingDiscoveryNext != null && pendingDiscoveryNext == state.current?.key) || (player.playbackState == Player.STATE_ENDED && player.playWhenReady && cause == PauseCause.NONE)
                pendingDiscoveryNext = null
                val added = batch.picks.map { QueueEntry(java.util.UUID.randomUUID().toString(), it.id, Int.MAX_VALUE) }
                val relaxed = batch.window < 10
                if (relaxed && !before.discovery!!.relaxedNotified) discoveryNotice = "候选较少，歌手间隔已放宽"
                installing = true
                tracks = tracks + map
                val nextIndex = before.entries.size
                state = state.copy(entries = before.entries + added, discovery = batch.state.copy(relaxedNotified = before.discovery!!.relaxedNotified || relaxed))
                if (before.entries.size > 256) shiftWindow() else player.addMediaItems(items)
                installing = false
                if (shouldAdvance && nextIndex - windowStart in 0 until player.mediaItemCount) jumpTo(nextIndex)
                // Keep 200 prior entries; actual listening statistics live independently.
                val trim = (state.index - 200).coerceAtLeast(0)
                if (trim > 0) {
                    installing = true
                    val kept = state.entries.drop(trim)
                    val keys = kept.map { it.key }.toSet()
                    state = state.copy(entries = kept, index = state.index - trim, history = state.history.filter { it in keys })
                    if (windowStart >= trim) windowStart -= trim
                    else { player.removeMediaItems(0, trim - windowStart); windowStart = 0 }
                    if (segmentOriginal != null) segmentIndex = state.index - windowStart
                    installing = false
                }
                generation++
                persist(); publish(); preload()
                withContext(Dispatchers.IO) { repo.put("discovery", "recent", batch.state.recent) }
            }
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { if (!quiescing && repo.currentSession()) { discoveryNotice = "补充歌曲失败，可关闭再开启无限续播重试"; publish() } }
        }
    }
    private inner class Callback : MediaLibrarySession.Callback {
        override fun onConnect(session: MediaSession, controller: MediaSession.ControllerInfo): MediaSession.ConnectionResult {
            val commands = MediaSession.ConnectionResult.DEFAULT_SESSION_AND_LIBRARY_COMMANDS.buildUpon()
            if (controller.uid == android.os.Process.myUid()) commands.add(SessionCommand(PlaybackHub.COMMAND, Bundle.EMPTY))
            if (controller.uid == android.os.Process.myUid() || session.isMediaNotificationController(controller) || controller.isTrusted) commands.add(SessionCommand(PlaybackHub.FAVORITE, Bundle.EMPTY))
            return MediaSession.ConnectionResult.AcceptedResultBuilder(session).setAvailableSessionCommands(commands.build()).build()
        }
        override fun onCustomCommand(session: MediaSession, controller: MediaSession.ControllerInfo, command: SessionCommand, args: Bundle): ListenableFuture<SessionResult> {
            if (sessionReleased || session !== this@JiayinMediaService.session || quiescing || !repo.currentSession() || (command.customAction == PlaybackHub.COMMAND && args.getString("account", repo.account) != repo.account)) return Futures.immediateFuture(SessionResult(SessionError.ERROR_INVALID_STATE))
            if (args.containsKey("generation") && args.getLong("generation") != repo.session?.generation) return Futures.immediateFuture(SessionResult(SessionError.ERROR_INVALID_STATE))
            val favorite = command.customAction == PlaybackHub.FAVORITE
            val authorized = if (favorite) controller.uid == android.os.Process.myUid() || session.isMediaNotificationController(controller) || controller.isTrusted else command.customAction == PlaybackHub.COMMAND && controller.uid == android.os.Process.myUid()
            if (!authorized) return Futures.immediateFuture(SessionResult(SessionError.ERROR_PERMISSION_DENIED))
            val result = SettableFuture.create<SessionResult>()
            scope.launch {
                try {
                    commands.withLock { if (favorite) toggleFavorite() else execute(args) }
                    result.set(SessionResult(SessionResult.RESULT_SUCCESS))
                } catch (e: CancellationException) { result.cancel(false); throw e }
                catch (e: Exception) {
                    error = e.message ?: "操作失败"; publish()
                    result.set(SessionResult(SessionError.ERROR_UNKNOWN))
                }
            }
            return result
        }
    }
    private suspend fun toggleFavorite() {
        val id = state.current?.trackId ?: return
        tracks = withContext(Dispatchers.IO) { repo.library().tracks.associateBy { it.id } }
        val t = tracks[id] ?: return
        withContext(Dispatchers.IO) { repo.favorite(t); tracks = repo.library().tracks.associateBy { it.id } }
        PlaybackHub.libraryRevision.value++
        publish()
        scope.launch { repo.syncPending() }
    }
    private var removedEntry: Pair<QueueState, QueueState>? = null
    private suspend fun execute(args: Bundle) {
        when (args.getString("action")) {
            "start" -> {
                val staged = PlaybackHub.staged ?: return
                if (staged.id != args.getString("id") || staged.id != PlaybackHub.requested ||
                    staged.account != repo.account || staged.generation != repo.session?.generation) return
                PlaybackHub.staged = null
                install(staged.queue, true, staged.tracks, staged.id)
            }
            "refresh-favorites" -> { tracks = withContext(Dispatchers.IO) { repo.library().tracks.associateBy { it.id } } }
            "toggle" -> if (wantsPlayback()) pause(PauseCause.USER) else play()
            "play" -> play()
            "pause" -> pause(PauseCause.USER)
            "next" -> next()
            "previous" -> previous()
            "seek" -> seekAbsolute(args.getLong("position"))
            "shuffle" -> editQueue(QueueEngine.toggle(state.copy(positionMs = absolutePosition()), tracks))
            "reshuffle" -> {
                val original = state.copy(shuffled = false, positionMs = absolutePosition())
                editQueue(QueueEngine.toggle(original, tracks))
            }
            "repeat" -> { state = state.copy(repeat = (state.repeat + 1) % 3, discovery = state.discovery?.copy(enabled = false)); generation++; applyRepeat(); preloader?.preload(player); persist() }
            "discovery" -> {
                val enabled = args.getBoolean("enabled")
                state = state.copy(discovery = (state.discovery ?: DiscoveryState()).copy(enabled = enabled), repeat = if (enabled) Player.REPEAT_MODE_OFF else state.repeat)
                applyRepeat(); generation++; discoveryAttempt = null; discoveryNotice = null; persist()
                if (enabled && state.entries.lastIndex - state.index <= 5) extendDiscovery()
            }
            "insert" -> {
                if (tracks[args.getString("track")] == null) tracks = withContext(Dispatchers.IO) { repo.library().tracks.associateBy { it.id } }
                editQueue(QueueEngine.insert(state.copy(positionMs = absolutePosition()), listOf(args.getString("track")!!), args.getBoolean("next")))
            }
            "jump" -> { val i = args.getInt("index"); jumpTo(i) }
            "move" -> editQueue(QueueEngine.move(state.copy(positionMs = absolutePosition()), args.getInt("from"), args.getInt("to")))
            "remove" -> {
                val key = args.getString("key")
                val index = if (key != null) state.entries.indexOfFirst { it.key == key } else args.getInt("index", -1)
                if (index !in state.entries.indices) return
                val before = state.copy(positionMs = absolutePosition())
                editQueue(QueueEngine.remove(before, index))
                removedEntry = before to state
            }
            "undo-remove" -> {
                val (before, after) = removedEntry ?: return
                removedEntry = null
                if (state.entries !== after.entries || args.getString("key")?.let { id -> before.entries.none { it.key == id } } != false) {
                    error = "队列已变化，无法撤销"; publish(); return
                }
                val index = before.entries.indexOfFirst { it.key == state.current?.key }
                editQueue(if (index < 0) before.copy(positionMs = 0) else state.copy(entries = before.entries, index = index))
            }
            "reorder" -> {
                val keys = args.getStringArrayList("keys").orEmpty(); val byKey = state.entries.associateBy { it.key }
                if (keys.size == byKey.size && keys.toSet() == byKey.keys) {
                    val entries = keys.map { byKey.getValue(it) }; editQueue(state.copy(entries = entries, index = entries.indexOfFirst { it.key == state.current?.key }))
                }
            }
            "foreground" -> if (repo.settings.getBoolean("auto-resume", false) && cause == PauseCause.FOCUS && args.getLong("enteredAt", 0) > resumeGate.interruptedAt && resumeGate.consumeStandard()) { RecoveryDiagnostics.record("resume=foreground"); play() }
            "sleep" -> {
                sleepJob?.cancel(); val minutes = args.getInt("minutes")
                sleepUntil = if (minutes > 0) System.currentTimeMillis() + minutes * 60_000L else 0
                if (minutes > 0) sleepJob = scope.launch { delay(minutes * 60_000L); sleepUntil = 0; pause(PauseCause.SLEEP) }
            }
        }
        publish()
    }
    override fun onTaskRemoved(rootIntent: Intent?) { if (resourcesOpen) { persist(); if (!player.playWhenReady) stopSelf() } }
    private fun disposePlayback() {
        if (!resourcesOpen) return
        resourcesOpen = false; lifecycleEpoch++
        cancelResume("service-close"); repo.settings.unregisterOnSharedPreferenceChangeListener(resumePreferences)
        preloader?.cancel(); QueuePreloader.cancel(); focus.abandon()
        unregisterReceiver(noisy); getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(network)
        audioEffects.close(); releaseSession(); player.release()
        // Let final ordered IO snapshots complete; cancel UI/retry jobs separately.
        scope.cancel()
        val oldStorage = storage
        oldStorage.launch { oldStorage.cancel() }
        if (active === this) { active = null; PlaybackHub.reset() }
    }
    override fun onDestroy() {
        if (resourcesOpen && !quiescing) { persist(); flushListening() }
        disposePlayback()
        super.onDestroy()
    }
}
