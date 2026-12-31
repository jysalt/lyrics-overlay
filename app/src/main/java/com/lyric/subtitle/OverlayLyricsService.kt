package com.lyric.subtitle

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.IBinder
import android.provider.Settings
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class OverlayLyricsService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private lateinit var settingsStore: SettingsStore
    private lateinit var repository: LyricsRepository
    private lateinit var windowManager: WindowManager

    private var overlayView: LinearLayout? = null
    private var primaryText: TextView? = null
    private var pronText: TextView? = null
    private var translatedText: TextView? = null
    private var layoutParams: WindowManager.LayoutParams? = null

    private var currentSettings = OverlaySettings()
    private var currentSongKey = ""
    private var currentLines: List<LyricLine> = emptyList()
    private var currentNote = ""
    private var currentTranslationPending = false
    private var fetchJob: Job? = null
    private var fetchGeneration = 0
    private var lastLoadedSignature = ""

    override fun onCreate() {
        super.onCreate()
        settingsStore = SettingsStore(this)
        repository = LyricsRepository(this)
        windowManager = getSystemService(Context.WINDOW_SERVICE) as WindowManager

        createNotificationChannel()
        startAsForeground(currentSettings)
        _isRunning.value = true

        scope.launch {
            settingsStore.migrateLegacyModelIfNeeded()
            currentSettings = settingsStore.settingsFlow.first()
            attachOverlayIfPermitted()
            observeState()
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_TOGGLE_LOCK -> scope.launch {
                settingsStore.setTouchLocked(!currentSettings.touchLocked)
            }
            ACTION_TOGGLE_PRON -> scope.launch {
                settingsStore.setShowPronunciation(!currentSettings.showPronunciation)
            }
            ACTION_STOP -> {
                stopSelf()
                return START_NOT_STICKY
            }
        }
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        _isRunning.value = false
        fetchJob?.cancel()
        repository.cancelActiveCalls()
        detachOverlay()
        scope.cancel()
        super.onDestroy()
    }

    private fun observeState() {
        scope.launch {
            combine(
                settingsStore.settingsFlow,
                PlaybackListenerService.snapshot,
            ) { settings, track ->
                settings to track
            }.collect { (settings, track) ->
                val settingsChanged = settings != currentSettings
                currentSettings = settings

                if (settingsChanged) {
                    applyOverlayStyle()
                    updateNotification(settings)
                }

                if (!track.hasTrack) {
                    updateOverlayVisibility(show = false)
                    return@collect
                }

                val signature = "${track.songKey}|${settings.showPronunciation}|${settings.geminiModel}|${settings.geminiApiKey.hashCode()}"
                if (signature != lastLoadedSignature) {
                    lastLoadedSignature = signature
                    currentSongKey = track.songKey
                    currentLines = emptyList()
                    currentNote = "가사 찾는 중…"
                    currentTranslationPending = false
                    fetchJob?.cancel()
                    repository.cancelActiveCalls()
                    val generation = ++fetchGeneration
                    fetchJob = scope.launch {
                        val resolved = repository.loadLyricsProgressive(track, settings) { raw ->
                            // Step 1: synced original lyrics arrived from LRCLIB — paint them right away.
                            withContext(Dispatchers.Main.immediate) {
                                if (generation == fetchGeneration && raw.songKey == currentSongKey) {
                                    currentLines = raw.lines
                                    currentNote = raw.statusNote
                                    currentTranslationPending = raw.translationPending
                                    renderCurrentLine(PlaybackListenerService.snapshot.value)
                                }
                            }
                        }
                        // Step 2: Gemini translation finished (or failed) — use the LIVE playback snapshot,
                        // never the stale `track` captured before the network call.
                        withContext(Dispatchers.Main.immediate) {
                            if (generation == fetchGeneration && resolved.songKey == currentSongKey) {
                                currentLines = resolved.lines
                                currentNote = resolved.statusNote
                                currentTranslationPending = resolved.translationPending
                                renderCurrentLine(PlaybackListenerService.snapshot.value)
                            }
                        }
                    }
                }

                val shouldShow = if (settings.autoHideWhenPaused) track.isPlaying else true
                updateOverlayVisibility(shouldShow)
                if (shouldShow) {
                    renderCurrentLine(track)
                }
            }
        }
    }

    private fun attachOverlayIfPermitted() {
        if (overlayView != null) return
        if (!Settings.canDrawOverlays(this)) return

        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(dp(20), dp(12), dp(20), dp(12))
            minimumWidth = dp(240)
        }

        val line1 = TextView(this).apply {
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, currentSettings.fontSizeSp)
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
            maxLines = 2
            ellipsize = TextUtils.TruncateAt.END
        }

        val linePron = TextView(this).apply {
            setTextColor(Color.parseColor("#B8D7FF"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, (currentSettings.fontSizeSp * 0.72f).coerceAtLeast(10f))
            gravity = Gravity.CENTER
            maxLines = 1
            ellipsize = TextUtils.TruncateAt.END
            visibility = View.GONE
        }

        val line2 = TextView(this).apply {
            setTextColor(Color.parseColor("#F5E28A"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, (currentSettings.fontSizeSp * 0.92f).coerceAtLeast(11f))
            gravity = Gravity.CENTER
            maxLines = 2
            ellipsize = TextUtils.TruncateAt.END
        }

        container.addView(line1)
        container.addView(linePron)
        container.addView(line2)

        val maxWidthPx = (resources.displayMetrics.widthPixels * 0.92f).toInt()
        val params = WindowManager.LayoutParams(
            maxWidthPx,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            buildWindowFlags(currentSettings.touchLocked),
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            x = clampOverlayX(currentSettings.overlayX)
            y = clampOverlayY(currentSettings.overlayY)
            // Android 12+ blocks FLAG_NOT_TOUCHABLE pass-through on alpha > 0.8f windows.
            alpha = computeWindowAlpha(currentSettings.touchLocked)
        }

        attachDragListener(container, params)

        overlayView = container
        primaryText = line1
        pronText = linePron
        translatedText = line2
        layoutParams = params

        applyOverlayStyle()
        val attached = runCatching {
            windowManager.addView(container, params)
        }.isSuccess
        if (!attached) {
            overlayView = null
            primaryText = null
            pronText = null
            translatedText = null
            layoutParams = null
        }
    }

    private fun clampOverlayX(x: Int): Int {
        val limit = resources.displayMetrics.widthPixels / 2
        return x.coerceIn(-limit, limit)
    }

    private fun clampOverlayY(y: Int): Int {
        // Keep at least a grabbable strip on screen; a saved off-screen y would
        // otherwise make the band unrecoverable across restarts.
        val limit = (resources.displayMetrics.heightPixels - dp(64)).coerceAtLeast(0)
        return y.coerceIn(0, limit)
    }

    private fun attachDragListener(view: View, params: WindowManager.LayoutParams) {
        var startX = 0
        var startY = 0
        var touchX = 0f
        var touchY = 0f
        view.setOnTouchListener { _, event ->
            if (currentSettings.touchLocked) return@setOnTouchListener false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    startX = params.x
                    startY = params.y
                    touchX = event.rawX
                    touchY = event.rawY
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    params.x = clampOverlayX(startX + (event.rawX - touchX).toInt())
                    params.y = clampOverlayY(startY + (event.rawY - touchY).toInt())
                    runCatching { windowManager.updateViewLayout(view, params) }
                    true
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    val savedX = params.x
                    val savedY = params.y
                    scope.launch {
                        settingsStore.setOverlayPosition(savedX, savedY)
                    }
                    true
                }
                else -> false
            }
        }
    }

    private fun withAlpha(color: Int, alpha: Float): Int =
        Color.argb((alpha.coerceIn(0f, 1f) * 255).toInt(), Color.red(color), Color.green(color), Color.blue(color))

    private fun applyOverlayStyle() {
        val view = overlayView ?: return
        val params = layoutParams ?: return

        // Background and text opacity are independent. When locked, the window alpha
        // is capped at 0.8 (Android 12+ touch-through rule) and would dim both, so
        // compensate each layer back toward its own setting.
        val windowAlpha = computeWindowAlpha(currentSettings.touchLocked)
        val bgAlpha = ((currentSettings.bgOpacity / windowAlpha).coerceAtMost(1f) * 255).toInt().coerceIn(60, 255)
        view.background = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(16).toFloat()
            setColor(Color.argb(bgAlpha, 0, 0, 0))
            if (!currentSettings.touchLocked) {
                setStroke(dp(1), Color.argb(95, 255, 255, 255))
            }
        }

        val textAlpha = (currentSettings.textOpacity / windowAlpha).coerceAtMost(1f)
        primaryText?.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, currentSettings.fontSizeSp)
            setTextColor(withAlpha(currentSettings.originalColor, textAlpha))
        }
        pronText?.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, (currentSettings.fontSizeSp * 0.72f).coerceAtLeast(10f))
            setTextColor(withAlpha(currentSettings.pronunciationColor, textAlpha * 0.75f))
        }
        translatedText?.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, (currentSettings.fontSizeSp * 0.92f).coerceAtLeast(11f))
            setTextColor(withAlpha(currentSettings.translatedColor, textAlpha * 0.92f))
        }

        params.flags = buildWindowFlags(currentSettings.touchLocked)
        params.alpha = computeWindowAlpha(currentSettings.touchLocked)
        runCatching { windowManager.updateViewLayout(view, params) }
    }

    private fun renderCurrentLine(track: PlaybackSnapshot) {
        val line1 = primaryText ?: return
        val linePron = pronText ?: return
        val line2 = translatedText ?: return

        if (currentLines.isEmpty()) {
            line1.text = track.title
            linePron.visibility = View.GONE
            line2.alpha = 1f
            line2.text = currentNote.ifBlank { "싱크 가사 대기 중…" }
            line2.visibility = View.VISIBLE
            return
        }

        val adjustedPos = (track.positionMs + currentSettings.syncOffsetMs).coerceAtLeast(0L)
        val idx = LrcParser.findActiveIndex(currentLines, adjustedPos)
        if (idx < 0) {
            line1.text = "♪ ${track.title}"
            linePron.visibility = View.GONE
            line2.alpha = 1f
            line2.text = track.artist
            line2.visibility = if (track.artist.isNotBlank()) View.VISIBLE else View.GONE
            return
        }

        val active = currentLines[idx]
        line1.text = active.text

        if (currentSettings.showPronunciation && active.pron.isNotBlank()) {
            linePron.text = active.pron
            linePron.visibility = View.VISIBLE
        } else {
            linePron.visibility = View.GONE
        }

        if (active.ko.isNotBlank()) {
            line2.text = active.ko
            line2.alpha = 1f
            line2.visibility = View.VISIBLE
        } else if (currentTranslationPending) {
            // Keep the synced original on the primary line; show only a small hint below.
            line2.text = "번역 중…"
            line2.alpha = 0.55f
            line2.visibility = View.VISIBLE
        } else {
            line2.alpha = 1f
            line2.visibility = View.GONE
        }
    }

    private fun updateOverlayVisibility(show: Boolean) {
        if (show && overlayView == null) {
            attachOverlayIfPermitted()
        }
        overlayView?.visibility = if (show) View.VISIBLE else View.GONE
    }

    private fun detachOverlay() {
        val view = overlayView ?: return
        runCatching { windowManager.removeView(view) }
        overlayView = null
        primaryText = null
        pronText = null
        translatedText = null
        layoutParams = null
    }

    private fun buildWindowFlags(locked: Boolean): Int {
        var flags = WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
        if (locked) {
            flags = flags or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
        }
        return flags
    }

    private fun computeWindowAlpha(locked: Boolean): Float = if (locked) 0.8f else 1.0f

    private fun startAsForeground(settings: OverlaySettings) {
        val notification = buildNotification(settings)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun updateNotification(settings: OverlaySettings) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIFICATION_ID, buildNotification(settings))
    }

    private fun buildNotification(settings: OverlaySettings): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val lockIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, OverlayLyricsService::class.java).setAction(ACTION_TOGGLE_LOCK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val pronIntent = PendingIntent.getService(
            this,
            2,
            Intent(this, OverlayLyricsService::class.java).setAction(ACTION_TOGGLE_PRON),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val stopIntent = PendingIntent.getService(
            this,
            3,
            Intent(this, OverlayLyricsService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val lockLabel = if (settings.touchLocked) "잠금 해제" else "터치 잠금"
        val pronLabel = if (settings.showPronunciation) "발음 끄기" else "발음 켜기"
        val statusText = if (settings.touchLocked) "터치 통과 중 (잠금)" else "드래그로 이동 가능"

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentTitle("반디가사 실행 중")
            .setContentText(statusText)
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(0, lockLabel, lockIntent)
            .addAction(0, pronLabel, pronIntent)
            .addAction(0, "종료", stopIntent)
            .build()
    }

    private fun createNotificationChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(
            CHANNEL_ID,
            "반디가사 컨트롤",
            NotificationManager.IMPORTANCE_LOW,
        )
        nm.createNotificationChannel(channel)
    }

    private fun dp(value: Int): Int = TypedValue.applyDimension(
        TypedValue.COMPLEX_UNIT_DIP,
        value.toFloat(),
        resources.displayMetrics,
    ).toInt()

    companion object {
        private const val CHANNEL_ID = "lyrics_overlay_channel"
        private const val NOTIFICATION_ID = 1001
        const val ACTION_TOGGLE_LOCK = "com.lyric.subtitle.ACTION_TOGGLE_LOCK"
        const val ACTION_TOGGLE_PRON = "com.lyric.subtitle.ACTION_TOGGLE_PRON"
        const val ACTION_STOP = "com.lyric.subtitle.ACTION_STOP"

        private val _isRunning = MutableStateFlow(false)
        val isRunning: StateFlow<Boolean> = _isRunning.asStateFlow()
    }
}
