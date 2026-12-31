package com.lyric.subtitle

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map

private val Context.dataStore: DataStore<Preferences> by preferencesDataStore(name = "lyrics_settings")

data class OverlaySettings(
    val geminiApiKey: String = "",
    val geminiModel: String = SettingsStore.DEFAULT_MODEL,
    val originalColor: Int = LyricColors.DEFAULT_ORIGINAL,
    val translatedColor: Int = LyricColors.DEFAULT_TRANSLATED,
    val pronunciationColor: Int = LyricColors.DEFAULT_PRONUNCIATION,
    val showPronunciation: Boolean = false,
    val touchLocked: Boolean = false,
    val autoHideWhenPaused: Boolean = true,
    val fontSizeSp: Float = 16f,
    val bgOpacity: Float = 0.88f,
    val textOpacity: Float = 1.0f,
    val syncOffsetMs: Long = 0L,
    val overlayX: Int = 0,
    val overlayY: Int = 1200,
)

class SettingsStore(private val context: Context) {

    val settingsFlow: Flow<OverlaySettings> = context.dataStore.data.map { prefs ->
        val rawModel = prefs[KEY_GEMINI_MODEL].orEmpty()
        val migratedModel = migrateModel(rawModel)
        OverlaySettings(
            geminiApiKey = prefs[KEY_GEMINI_API_KEY].orEmpty(),
            geminiModel = migratedModel,
            originalColor = prefs[KEY_ORIGINAL_COLOR] ?: LyricColors.DEFAULT_ORIGINAL,
            translatedColor = prefs[KEY_TRANSLATED_COLOR] ?: LyricColors.DEFAULT_TRANSLATED,
            pronunciationColor = prefs[KEY_PRON_COLOR] ?: LyricColors.DEFAULT_PRONUNCIATION,
            showPronunciation = prefs[KEY_SHOW_PRON] ?: false,
            touchLocked = prefs[KEY_TOUCH_LOCKED] ?: false,
            autoHideWhenPaused = prefs[KEY_AUTO_HIDE] ?: true,
            fontSizeSp = (prefs[KEY_FONT_SIZE_SP] ?: 16f).coerceIn(11f, 28f),
            bgOpacity = (prefs[KEY_BG_OPACITY] ?: 0.88f).coerceIn(0.35f, 1.0f),
            textOpacity = (prefs[KEY_TEXT_OPACITY] ?: 1.0f).coerceIn(0.4f, 1.0f),
            syncOffsetMs = (prefs[KEY_SYNC_OFFSET_MS] ?: 0L).coerceIn(-10_000L, 10_000L),
            overlayX = prefs[KEY_OVERLAY_X] ?: 0,
            overlayY = prefs[KEY_OVERLAY_Y] ?: 1200,
        )
    }

    suspend fun migrateLegacyModelIfNeeded() {
        context.dataStore.edit { prefs ->
            val current = prefs[KEY_GEMINI_MODEL].orEmpty()
            val migrated = migrateModel(current)
            if (current != migrated) {
                prefs[KEY_GEMINI_MODEL] = migrated
            }
        }
    }

    suspend fun setGeminiApiKey(value: String) {
        context.dataStore.edit { it[KEY_GEMINI_API_KEY] = value.trim() }
    }

    suspend fun setGeminiModel(value: String) {
        val cleaned = migrateModel(value.trim())
        context.dataStore.edit { it[KEY_GEMINI_MODEL] = cleaned }
    }

    suspend fun setOriginalColor(color: Int) {
        context.dataStore.edit { it[KEY_ORIGINAL_COLOR] = color }
    }

    suspend fun setTranslatedColor(color: Int) {
        context.dataStore.edit { it[KEY_TRANSLATED_COLOR] = color }
    }

    suspend fun setPronunciationColor(color: Int) {
        context.dataStore.edit { it[KEY_PRON_COLOR] = color }
    }

    suspend fun setShowPronunciation(enabled: Boolean) {
        context.dataStore.edit { it[KEY_SHOW_PRON] = enabled }
    }

    suspend fun setTouchLocked(locked: Boolean) {
        context.dataStore.edit { it[KEY_TOUCH_LOCKED] = locked }
    }

    suspend fun setAutoHideWhenPaused(enabled: Boolean) {
        context.dataStore.edit { it[KEY_AUTO_HIDE] = enabled }
    }

    suspend fun setFontSizeSp(sizeSp: Float) {
        context.dataStore.edit { it[KEY_FONT_SIZE_SP] = sizeSp.coerceIn(11f, 28f) }
    }

    suspend fun setBgOpacity(opacity: Float) {
        context.dataStore.edit { it[KEY_BG_OPACITY] = opacity.coerceIn(0.35f, 1.0f) }
    }

    suspend fun setTextOpacity(opacity: Float) {
        context.dataStore.edit { it[KEY_TEXT_OPACITY] = opacity.coerceIn(0.4f, 1.0f) }
    }

    suspend fun adjustSyncOffsetMs(deltaMs: Long) {
        context.dataStore.edit { prefs ->
            val next = ((prefs[KEY_SYNC_OFFSET_MS] ?: 0L) + deltaMs).coerceIn(-10_000L, 10_000L)
            prefs[KEY_SYNC_OFFSET_MS] = next
        }
    }

    suspend fun resetSyncOffsetMs() {
        context.dataStore.edit { it[KEY_SYNC_OFFSET_MS] = 0L }
    }

    suspend fun setOverlayPosition(x: Int, y: Int) {
        context.dataStore.edit {
            it[KEY_OVERLAY_X] = x
            it[KEY_OVERLAY_Y] = y
        }
    }

    companion object {
        const val DEFAULT_MODEL = "gemini-3.5-flash-lite"
        private val LEGACY_MODEL_REGEX = Regex("""^gemini-(?:1\.|2\.0|2\.5)""", RegexOption.IGNORE_CASE)

        fun migrateModel(model: String): String {
            val trimmed = model.trim()
            return if (trimmed.isEmpty() || LEGACY_MODEL_REGEX.containsMatchIn(trimmed)) {
                DEFAULT_MODEL
            } else {
                trimmed
            }
        }

        private val KEY_GEMINI_API_KEY = stringPreferencesKey("gemini_api_key")
        private val KEY_GEMINI_MODEL = stringPreferencesKey("gemini_model")
        private val KEY_ORIGINAL_COLOR = intPreferencesKey("original_color")
        private val KEY_TRANSLATED_COLOR = intPreferencesKey("translated_color")
        private val KEY_PRON_COLOR = intPreferencesKey("pronunciation_color")
        private val KEY_SHOW_PRON = booleanPreferencesKey("show_pronunciation")
        private val KEY_TOUCH_LOCKED = booleanPreferencesKey("touch_locked")
        private val KEY_AUTO_HIDE = booleanPreferencesKey("auto_hide_when_paused")
        private val KEY_FONT_SIZE_SP = floatPreferencesKey("font_size_sp")
        private val KEY_BG_OPACITY = floatPreferencesKey("bg_opacity")
        private val KEY_TEXT_OPACITY = floatPreferencesKey("text_opacity")
        private val KEY_SYNC_OFFSET_MS = longPreferencesKey("sync_offset_ms")
        private val KEY_OVERLAY_X = intPreferencesKey("overlay_x")
        private val KEY_OVERLAY_Y = intPreferencesKey("overlay_y")
    }
}
