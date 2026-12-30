package com.lyric.subtitle

import android.content.ComponentName
import android.content.Context
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.SystemClock
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

class PlaybackListenerService : NotificationListenerService() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private var activeController: MediaController? = null
    private var controllerCallback: MediaController.Callback? = null

    override fun onListenerConnected() {
        super.onListenerConnected()
        _listenerConnected.value = true
        pollActiveSession()
        scope.launch {
            while (isActive) {
                pollActiveSession()
                delay(POLL_INTERVAL_MS)
            }
        }
    }

    override fun onListenerDisconnected() {
        _listenerConnected.value = false
        detachControllerCallback()
        super.onListenerDisconnected()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        pollActiveSession()
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        pollActiveSession()
    }

    override fun onDestroy() {
        _listenerConnected.value = false
        detachControllerCallback()
        scope.cancel()
        super.onDestroy()
    }

    private fun attachControllerCallback(controller: MediaController) {
        val existing = activeController
        if (existing != null && existing.sessionToken == controller.sessionToken) return
        detachControllerCallback()

        val callback = object : MediaController.Callback() {
            override fun onPlaybackStateChanged(state: PlaybackState?) {
                pollActiveSession()
            }

            override fun onMetadataChanged(metadata: MediaMetadata?) {
                pollActiveSession()
            }

            override fun onSessionDestroyed() {
                detachControllerCallback()
                pollActiveSession()
            }
        }
        runCatching { controller.registerCallback(callback) }
        activeController = controller
        controllerCallback = callback
    }

    private fun detachControllerCallback() {
        val controller = activeController
        val callback = controllerCallback
        if (controller != null && callback != null) {
            runCatching { controller.unregisterCallback(callback) }
        }
        activeController = null
        controllerCallback = null
    }

    private fun pollActiveSession() {
        val manager = getSystemService(Context.MEDIA_SESSION_SERVICE) as? MediaSessionManager ?: return
        val component = ComponentName(this, PlaybackListenerService::class.java)

        val controllers = runCatching {
            manager.getActiveSessions(component)
        }.getOrNull() ?: return

        val chosen = pickBestController(controllers)
        if (chosen == null) {
            detachControllerCallback()
            _snapshot.value = PlaybackSnapshot(updatedAtMs = System.currentTimeMillis())
            return
        }

        attachControllerCallback(chosen)

        val metadata = chosen.metadata
        val state = chosen.playbackState

        val title = metadata?.getString(MediaMetadata.METADATA_KEY_TITLE).orEmpty()
        val artist = metadata?.getString(MediaMetadata.METADATA_KEY_ARTIST)
            ?: metadata?.getString(MediaMetadata.METADATA_KEY_ALBUM_ARTIST)
            ?: metadata?.getString(MediaMetadata.METADATA_KEY_AUTHOR)
            ?: ""
        val album = metadata?.getString(MediaMetadata.METADATA_KEY_ALBUM).orEmpty()
        val durationMs = (metadata?.getLong(MediaMetadata.METADATA_KEY_DURATION) ?: 0L).coerceAtLeast(0L)

        val isPlaying = state?.state == PlaybackState.STATE_PLAYING
        val estimatedPosMs = computePosition(state, durationMs)

        _snapshot.value = PlaybackSnapshot(
            title = title,
            artist = artist,
            album = album,
            durationMs = durationMs,
            positionMs = estimatedPosMs,
            isPlaying = isPlaying,
            sourcePackage = chosen.packageName.orEmpty(),
            updatedAtMs = System.currentTimeMillis(),
        )
    }

    private fun pickBestController(controllers: List<MediaController>): MediaController? {
        val musicControllers = controllers.filter { it.packageName in ALLOWED_MUSIC_PACKAGES }
        if (musicControllers.isEmpty()) return null
        val playing = musicControllers.firstOrNull {
            it.playbackState?.state == PlaybackState.STATE_PLAYING &&
                !it.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE).isNullOrBlank()
        }
        if (playing != null) return playing
        return musicControllers.firstOrNull {
            !it.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE).isNullOrBlank()
        } ?: musicControllers.firstOrNull()
    }

    private fun computePosition(state: PlaybackState?, durationMs: Long): Long {
        if (state == null) return 0L
        val base = state.position.coerceAtLeast(0L).let {
            if (durationMs > 0L) it.coerceAtMost(durationMs) else it
        }
        if (state.state != PlaybackState.STATE_PLAYING) return base

        val lastUpdate = state.lastPositionUpdateTime
        val now = SystemClock.elapsedRealtime()
        // Some apps report 0 or a bogus future timestamp; extrapolating from it would jump ahead.
        if (lastUpdate <= 0L || lastUpdate > now) return base

        val speed = if (state.playbackSpeed > 0f) state.playbackSpeed else 1f
        val delta = (now - lastUpdate).coerceAtLeast(0L)
        val pos = base + (delta * speed).toLong()
        return if (durationMs > 0L) pos.coerceIn(0L, durationMs) else pos.coerceAtLeast(0L)
    }

    companion object {
        private const val POLL_INTERVAL_MS = 200L

        private val ALLOWED_MUSIC_PACKAGES = setOf(
            "com.google.android.apps.youtube.music", // YouTube Music
            "com.spotify.music",                     // Spotify
            "com.iloen.melon",                       // Melon
            "com.ktmusic.geniemusic",                // Genie Music
            "skplanet.musicmate",                    // FLO
            "com.neowiz.android.bugs",               // Bugs
            "com.apple.android.music",               // Apple Music
            "com.sec.android.app.music",             // Samsung Music
            "com.naver.vibe",                        // VIBE
            "com.soundcloud.android",                // SoundCloud
            "com.aspiro.tidal",                      // TIDAL
        )

        private val _snapshot = MutableStateFlow(PlaybackSnapshot())
        val snapshot: StateFlow<PlaybackSnapshot> = _snapshot.asStateFlow()

        private val _listenerConnected = MutableStateFlow(false)
        val listenerConnected: StateFlow<Boolean> = _listenerConnected.asStateFlow()
    }
}
