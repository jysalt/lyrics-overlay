package com.lyric.subtitle

object LrcParser {
    private val TIMESTAMP_REGEX = Regex("""\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?]""")
    private val META_TAG_REGEX = Regex("""^\[(ti|ar|al|by|offset|length|re|ve):.*]$""", RegexOption.IGNORE_CASE)
    private val OFFSET_REGEX = Regex("""^\[offset:\s*([+-]?\d+)\s*]$""", RegexOption.IGNORE_CASE)

    fun parse(rawLrc: String): List<LyricLine> {
        // [offset:+ms] means lyrics should appear that much earlier, so subtract it below.
        var offsetMs = 0L
        val pairs = mutableListOf<Pair<Long, String>>()
        for (rawLine in rawLrc.lineSequence()) {
            val trimmed = rawLine.trim()
            OFFSET_REGEX.matchEntire(trimmed)?.let {
                offsetMs = it.groupValues[1].toLongOrNull() ?: 0L
                return@let
            }
            if (trimmed.isEmpty() || META_TAG_REGEX.matches(trimmed)) continue

            val matches = TIMESTAMP_REGEX.findAll(trimmed).toList()
            if (matches.isEmpty()) continue

            val text = TIMESTAMP_REGEX.replace(trimmed, "").trim()
            if (text.isEmpty()) continue

            for (m in matches) {
                val min = m.groupValues[1].toLongOrNull() ?: continue
                val sec = m.groupValues[2].toLongOrNull() ?: continue
                val fracRaw = m.groupValues[3]
                val fracMs = when (fracRaw.length) {
                    0 -> 0L
                    1 -> (fracRaw.toLongOrNull() ?: 0L) * 100L
                    2 -> (fracRaw.toLongOrNull() ?: 0L) * 10L
                    else -> fracRaw.take(3).toLongOrNull() ?: 0L
                }
                val timeMs = ((min * 60_000L) + (sec * 1_000L) + fracMs - offsetMs).coerceAtLeast(0L)
                pairs += timeMs to text
            }
        }

        return pairs
            .sortedBy { it.first }
            .distinctBy { "${it.first}:${it.second}" }
            .mapIndexed { idx, (timeMs, text) ->
                LyricLine(id = idx, timeMs = timeMs, text = text)
            }
    }

    fun findActiveIndex(lines: List<LyricLine>, positionMs: Long): Int {
        if (lines.isEmpty()) return -1
        var low = 0
        var high = lines.lastIndex
        var result = -1
        while (low <= high) {
            val mid = (low + high) ushr 1
            if (lines[mid].timeMs <= positionMs) {
                result = mid
                low = mid + 1
            } else {
                high = mid - 1
            }
        }
        return result
    }
}
