package com.lyric.subtitle

import android.Manifest
import android.content.ComponentName
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

class MainActivity : ComponentActivity() {

    private lateinit var settingsStore: SettingsStore
    private lateinit var repository: LyricsRepository

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settingsStore = SettingsStore(this)
        repository = LyricsRepository(this)

        setContent {
            MaterialTheme(
                colorScheme = darkColorScheme(
                    background = Color(0xFF0E1014),
                    surface = Color(0xFF171A21),
                    primary = Color(0xFF6EA8FE),
                )
            ) {
                Surface(modifier = Modifier.fillMaxSize()) {
                    LyricsControlScreen(
                        settingsStore = settingsStore,
                        repository = repository,
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LyricsControlScreen(
    settingsStore: SettingsStore,
    repository: LyricsRepository,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    val settings by settingsStore.settingsFlow.collectAsStateWithLifecycle(initialValue = OverlaySettings())
    val track by PlaybackListenerService.snapshot.collectAsStateWithLifecycle()
    val serviceRunning by OverlayLyricsService.isRunning.collectAsStateWithLifecycle()

    var apiKeyDraft by remember(settings.geminiApiKey) { mutableStateOf(settings.geminiApiKey) }
    var modelDraft by remember(settings.geminiModel) { mutableStateOf(settings.geminiModel) }
    var apiKeyVisible by remember { mutableStateOf(false) }

    val snackbarHostState = remember { SnackbarHostState() }
    val snackbarJob = remember { mutableStateOf<Job?>(null) }

    // Every action gives immediate feedback in two places so it can never be missed:
    // a short Android Toast plus an auto-dismissing snackbar pinned to the bottom of the screen.
    fun showFeedback(message: String) {
        Toast.makeText(context, message, Toast.LENGTH_SHORT).show()
        snackbarHostState.currentSnackbarData?.dismiss()
        snackbarJob.value?.cancel()
        snackbarJob.value = scope.launch {
            snackbarHostState.showSnackbar(
                message = message,
                duration = SnackbarDuration.Short,
            )
        }
    }

    var hasOverlayPermission by remember { mutableStateOf(Settings.canDrawOverlays(context)) }
    var hasNotificationListener by remember { mutableStateOf(isNotificationListenerEnabled(context)) }
    var hasPostNotifications by remember {
        mutableStateOf(
            Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
                ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        )
    }

    val notificationPermissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        hasPostNotifications = granted
        if (granted) {
            showFeedback("알림 권한을 허용했어요.")
        } else {
            showFeedback("알림 권한이 거부됐어요. 잠금·종료 버튼이 보이지 않을 수 있어요.")
        }
    }

    LaunchedEffect(Unit) {
        settingsStore.migrateLegacyModelIfNeeded()
    }

    val lifecycleOwner = LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                hasOverlayPermission = Settings.canDrawOverlays(context)
                hasNotificationListener = isNotificationListenerEnabled(context)
                hasPostNotifications = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
                    ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    Scaffold(
        snackbarHost = {
            SnackbarHost(
                hostState = snackbarHostState,
                modifier = Modifier.navigationBarsPadding(),
            )
        },
        containerColor = MaterialTheme.colorScheme.background,
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = "반디가사",
                style = MaterialTheme.typography.headlineSmall,
                fontWeight = FontWeight.Bold,
            )
            Text(
                text = if (track.hasTrack) {
                    "재생 감지: ${track.title} — ${track.artist}"
                } else {
                    "재생 중인 음악 대기 중"
                },
                style = MaterialTheme.typography.bodyMedium,
                color = Color(0xFFB5BDC9),
            )

            // 1. Permissions card
            SectionCard(title = "필수 권한") {
                PermissionRow(
                    label = "알림 접근 (재생 곡 감지)",
                    granted = hasNotificationListener,
                    onClick = {
                        context.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                        hasNotificationListener = isNotificationListenerEnabled(context)
                    },
                )
                PermissionRow(
                    label = "다른 앱 위에 표시 (자막 띠)",
                    granted = hasOverlayPermission,
                    onClick = {
                        val intent = Intent(
                            Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                            Uri.parse("package:${context.packageName}"),
                        )
                        context.startActivity(intent)
                        hasOverlayPermission = Settings.canDrawOverlays(context)
                    },
                )
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    PermissionRow(
                        label = "알림 게시 (잠금·종료 버튼)",
                        granted = hasPostNotifications,
                        onClick = {
                            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                        },
                    )
                }
                OutlinedButton(
                    onClick = {
                        val overlayOk = Settings.canDrawOverlays(context)
                        val listenerOk = isNotificationListenerEnabled(context)
                        val notifOk = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
                            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
                        hasOverlayPermission = overlayOk
                        hasNotificationListener = listenerOk
                        hasPostNotifications = notifOk
                        when {
                            !overlayOk -> showFeedback("'다른 앱 위에 표시' 권한이 아직 필요해요.")
                            !listenerOk -> showFeedback("'알림 접근' 권한이 아직 필요해요.")
                            !notifOk -> showFeedback("'알림 게시' 권한이 아직 필요해요.")
                            else -> showFeedback("필요한 권한이 모두 허용됐어요.")
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("권한 상태 새로고침")
                }
            }

            // 2. Service & Touch Lock
            SectionCard(title = "자막 바 실행") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            if (!Settings.canDrawOverlays(context)) {
                                showFeedback("먼저 '다른 앱 위에 표시' 권한을 켜 주세요.")
                                return@Button
                            }
                            val intent = Intent(context, OverlayLyricsService::class.java)
                            ContextCompat.startForegroundService(context, intent)
                            showFeedback("자막 서비스를 시작했어요.")
                        },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text(if (serviceRunning) "실행 중" else "자막 켜기")
                    }
                    OutlinedButton(
                        onClick = {
                            context.startService(
                                Intent(context, OverlayLyricsService::class.java)
                                    .setAction(OverlayLyricsService.ACTION_STOP)
                            )
                            showFeedback("자막 서비스를 껐어요.")
                        },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("자막 끄기")
                    }
                }

                ToggleRow(
                    title = "터치 통과 (잠금)",
                    subtitle = "켜면 아래 앱이 그대로 눌려요 (Android 정책상 투명도 최대 0.8 자동 적용)",
                    checked = settings.touchLocked,
                    onCheckedChange = { locked ->
                        scope.launch { settingsStore.setTouchLocked(locked) }
                    },
                )
                ToggleRow(
                    title = "한글 발음 줄 표시",
                    subtitle = "일본어·영어 곡 발음 1줄 추가",
                    checked = settings.showPronunciation,
                    onCheckedChange = { enabled ->
                        scope.launch { settingsStore.setShowPronunciation(enabled) }
                    },
                )
                ToggleRow(
                    title = "일시정지 시 자동 숨김",
                    subtitle = "음악을 멈추면 자막 띠도 숨겨져요",
                    checked = settings.autoHideWhenPaused,
                    onCheckedChange = { enabled ->
                        scope.launch { settingsStore.setAutoHideWhenPaused(enabled) }
                    },
                )
            }

            // 3. Text colors, sync & appearance
            SectionCard(title = "글자 색 · 싱크 · 모양") {
                ColorPickerRow(
                    label = "원문 색",
                    selected = settings.originalColor,
                    onSelect = { scope.launch { settingsStore.setOriginalColor(it) } },
                )
                ColorPickerRow(
                    label = "번역 색",
                    selected = settings.translatedColor,
                    onSelect = { scope.launch { settingsStore.setTranslatedColor(it) } },
                )
                ColorPickerRow(
                    label = "발음 색",
                    selected = settings.pronunciationColor,
                    onSelect = { scope.launch { settingsStore.setPronunciationColor(it) } },
                )

                Text(
                    "싱크 보정: ${String.format("%.1f", settings.syncOffsetMs / 1000f)}초",
                    style = MaterialTheme.typography.labelLarge,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { scope.launch { settingsStore.adjustSyncOffsetMs(-500L) } },
                        modifier = Modifier.weight(1f),
                    ) { Text("-0.5s") }
                    OutlinedButton(
                        onClick = { scope.launch { settingsStore.resetSyncOffsetMs() } },
                        modifier = Modifier.weight(1f),
                    ) { Text("0초") }
                    OutlinedButton(
                        onClick = { scope.launch { settingsStore.adjustSyncOffsetMs(500L) } },
                        modifier = Modifier.weight(1f),
                    ) { Text("+0.5s") }
                }

                var fontSizeDraft by remember(settings.fontSizeSp) { mutableStateOf(settings.fontSizeSp) }
                Text("글자 크기: ${fontSizeDraft.roundToInt()}sp", style = MaterialTheme.typography.labelLarge)
                Slider(
                    value = fontSizeDraft,
                    onValueChange = { fontSizeDraft = it },
                    onValueChangeFinished = { scope.launch { settingsStore.setFontSizeSp(fontSizeDraft) } },
                    valueRange = 11f..28f,
                )

                var bgOpacityDraft by remember(settings.bgOpacity) { mutableStateOf(settings.bgOpacity) }
                Text("배경 불투명도: ${(bgOpacityDraft * 100).roundToInt()}%", style = MaterialTheme.typography.labelLarge)
                Slider(
                    value = bgOpacityDraft,
                    onValueChange = { bgOpacityDraft = it },
                    onValueChangeFinished = { scope.launch { settingsStore.setBgOpacity(bgOpacityDraft) } },
                    valueRange = 0.35f..1.0f,
                )

                var textOpacityDraft by remember(settings.textOpacity) { mutableStateOf(settings.textOpacity) }
                Text("글자 불투명도: ${(textOpacityDraft * 100).roundToInt()}%", style = MaterialTheme.typography.labelLarge)
                Slider(
                    value = textOpacityDraft,
                    onValueChange = { textOpacityDraft = it },
                    onValueChangeFinished = { scope.launch { settingsStore.setTextOpacity(textOpacityDraft) } },
                    valueRange = 0.4f..1.0f,
                )
            }

            // 4. Gemini API settings
            SectionCard(title = "Gemini 구어체 번역 설정") {
                OutlinedTextField(
                    value = apiKeyDraft,
                    onValueChange = { apiKeyDraft = it },
                    label = { Text("Gemini API 키 (기기 내부에만 저장)") },
                    visualTransformation = if (apiKeyVisible) VisualTransformation.None else PasswordVisualTransformation(),
                    trailingIcon = {
                        IconButton(onClick = { apiKeyVisible = !apiKeyVisible }) {
                            Icon(
                                imageVector = if (apiKeyVisible) Icons.Filled.VisibilityOff else Icons.Filled.Visibility,
                                contentDescription = if (apiKeyVisible) "API 키 숨기기" else "API 키 보기",
                            )
                        }
                    },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = modelDraft,
                    onValueChange = { modelDraft = it },
                    label = { Text("모델명 (기본: ${SettingsStore.DEFAULT_MODEL})") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedButton(
                    onClick = {
                        runCatching {
                            context.startActivity(
                                Intent(Intent.ACTION_VIEW, Uri.parse("https://aistudio.google.com/apikey"))
                            )
                        }.onFailure {
                            showFeedback("브라우저를 열지 못했어요.")
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("API 키 발급 / 확인하러 가기")
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            scope.launch {
                                settingsStore.setGeminiApiKey(apiKeyDraft)
                                settingsStore.setGeminiModel(modelDraft)
                                modelDraft = SettingsStore.migrateModel(modelDraft)
                                showFeedback("API 설정을 저장했어요.")
                            }
                        },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("설정 저장")
                    }
                    OutlinedButton(
                        onClick = {
                            scope.launch {
                                val deleted = repository.clearCache()
                                showFeedback("가사 캐시 ${deleted}개를 비웠어요.")
                            }
                        },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("캐시 비우기")
                    }
                }
            }

            Spacer(modifier = Modifier.height(24.dp))
        }
    }
}

@Composable
private fun ColorPickerRow(label: String, selected: Int, onSelect: (Int) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(label, style = MaterialTheme.typography.labelLarge)
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            LyricColors.PRESETS.forEach { preset ->
                val isSelected = preset == selected
                Box(
                    modifier = Modifier
                        .size(32.dp)
                        .background(Color(preset), CircleShape)
                        .border(
                            width = if (isSelected) 3.dp else 1.dp,
                            color = if (isSelected) Color.White else Color(0xFF3A4150),
                            shape = CircleShape,
                        )
                        .clickable { onSelect(preset) },
                )
            }
        }
    }
}

@Composable
private fun SectionCard(title: String, content: @Composable () -> Unit) {
    Card(
        colors = CardDefaults.cardColors(containerColor = Color(0xFF171A21)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            content()
        }
    }
}

@Composable
private fun PermissionRow(label: String, granted: Boolean, onClick: () -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(label, style = MaterialTheme.typography.bodyMedium)
            Text(
                if (granted) "허용됨" else "설정 필요",
                style = MaterialTheme.typography.bodySmall,
                color = if (granted) Color(0xFF6DD47E) else Color(0xFFFFB86C),
            )
        }
        OutlinedButton(onClick = onClick) {
            Text(if (granted) "확인" else "열기")
        }
    }
}

@Composable
private fun ToggleRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Column(modifier = Modifier.weight(1f).padding(end = 12.dp)) {
            Text(title, style = MaterialTheme.typography.bodyMedium)
            Text(subtitle, style = MaterialTheme.typography.bodySmall, color = Color(0xFF9AA4B0))
        }
        Switch(checked = checked, onCheckedChange = onCheckedChange)
    }
}

private fun isNotificationListenerEnabled(context: android.content.Context): Boolean {
    val flat = Settings.Secure.getString(context.contentResolver, "enabled_notification_listeners") ?: return false
    val target = ComponentName(context, PlaybackListenerService::class.java).flattenToString()
    return flat.split(':').any { it.equals(target, ignoreCase = true) }
}
