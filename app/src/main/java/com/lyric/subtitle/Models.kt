package com.lyric.subtitle

enum class ToneMode(val key: String, val label: String, val promptHint: String) {
    AUTO(
        key = "auto",
        label = "자동",
        promptHint = "Choose natural Korean speech level that best fits the song's mood and voice (casual banmal for intimate/energetic lyrics, polite haeyoche for calm/gentle lyrics) and keep it consistent across the song."
    ),
    CASUAL(
        key = "casual",
        label = "반말",
        promptHint = "Translate into natural, conversational Korean lyrics using casual speech (반말)."
    ),
    POLITE(
        key = "polite",
        label = "해요체",
        promptHint = "Translate into natural, conversational Korean lyrics using gentle polite speech (해요체)."
    );

    companion object {
        fun fromKey(key: String?): ToneMode = entries.firstOrNull { it.key == key } ?: AUTO
    }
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
