package com.lyric.subtitle

/** Preset lyric text colors. Stored as ARGB ints in SettingsStore. */
object LyricColors {
    val PRESETS: List<Int> = listOf(
        0xFFFFFFFF.toInt(), // white
        0xFFF5E28A.toInt(), // yellow
        0xFFB8D7FF.toInt(), // sky
        0xFFFFB7D5.toInt(), // pink
        0xFFA7F3C7.toInt(), // mint
        0xFFFFC48F.toInt(), // orange
        0xFFD5B8FF.toInt(), // lavender
        0xFF9AA4B0.toInt(), // gray
    )
    const val DEFAULT_ORIGINAL: Int = 0xFFFFFFFF.toInt()
    const val DEFAULT_TRANSLATED: Int = 0xFFF5E28A.toInt()
    const val DEFAULT_PRONUNCIATION: Int = 0xFFB8D7FF.toInt()
}

data class PlaybackSnapshot(
    val title: String = "",
    val artist: String = "",
    val album: String = "",
    val durationMs: Long = 0L,
    val positionMs: Long = 0L,
    val isPlaying: Boolean = false,
    val sourcePackage: String = "",
    val updatedAtMs: Long = 0L,
) {
    val hasTrack: Boolean get() = title.isNotBlank()
    val songKey: String get() = "${title.trim()}|${artist.trim()}|${durationMs / 1000}"
}

data class LyricLine(
    val id: Int,
    val timeMs: Long,
    val text: String,
    val ko: String = "",
    val pron: String = "",
)

data class ResolvedLyrics(
    val songKey: String,
    val lines: List<LyricLine>,
    val statusNote: String = "",
    val translationPending: Boolean = false,
)
