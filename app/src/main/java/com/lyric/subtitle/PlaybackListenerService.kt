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

    override fun onListenerConnected() {
        super.onListenerConnected()
        _listenerConnected.value = true
        pollActiveSession()
        scope.launch {
            while (isActive) {
                pollActiveSession()
                delay(350L)
            }
        }
    }

    override fun onListenerDisconnected() {
        _listenerConnected.value = false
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
        scope.cancel()
        super.onDestroy()
    }

    private fun pollActiveSession() {
        val manager = getSystemService(Context.MEDIA_SESSION_SERVICE) as? MediaSessionManager ?: return
        val component = ComponentName(this, PlaybackListenerService::class.java)

        val controllers = runCatching {
            manager.getActiveSessions(component)
        }.getOrNull() ?: return

        val chosen = pickBestController(controllers)
        if (chosen == null) {
            _snapshot.value = PlaybackSnapshot(updatedAtMs = System.currentTimeMillis())
            return
        }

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
        val estimatedPosMs = computePosition(state)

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
        if (controllers.isEmpty()) return null
        val playing = controllers.firstOrNull {
            it.playbackState?.state == PlaybackState.STATE_PLAYING &&
                !it.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE).isNullOrBlank()
        }
        if (playing != null) return playing
        return controllers.firstOrNull {
            !it.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE).isNullOrBlank()
        } ?: controllers.firstOrNull()
    }

    private fun computePosition(state: PlaybackState?): Long {
        if (state == null) return 0L
        val base = state.position.coerceAtLeast(0L)
        return if (state.state == PlaybackState.STATE_PLAYING) {
            val delta = (SystemClock.elapsedRealtime() - state.lastPositionUpdateTime).coerceAtLeast(0L)
            (base + (delta * state.playbackSpeed).toLong()).coerceAtLeast(0L)
        } else {
            base
        }
    }

    companion object {
        private val _snapshot = MutableStateFlow(PlaybackSnapshot())
        val snapshot: StateFlow<PlaybackSnapshot> = _snapshot.asStateFlow()

        private val _listenerConnected = MutableStateFlow(false)
        val listenerConnected: StateFlow<Boolean> = _listenerConnected.asStateFlow()
    }
}
