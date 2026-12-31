package com.lyric.subtitle

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class LyricsRepository(private val context: Context) {

    private val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(40, TimeUnit.SECONDS)
        .build()

    // Blocking OkHttp execute() ignores coroutine cancellation, so keep the in-flight
    // call to cancel it directly when the track/settings change mid-fetch.
    @Volatile private var activeCall: Call? = null
    private val callGeneration = AtomicInteger(0)

    fun cancelActiveCalls() {
        callGeneration.incrementAndGet()
        activeCall?.cancel()
        activeCall = null
    }

    private val cacheDir: File by lazy {
        File(context.filesDir, "lyrics_cache").apply { mkdirs() }
    }

    suspend fun loadLyrics(
        track: PlaybackSnapshot,
        settings: OverlaySettings,
    ): ResolvedLyrics = loadLyricsProgressive(track, settings) { }

    /**
     * Two-step loader:
     *  1. If the full (translated) cache exists -> return immediately.
     *  2. Otherwise fetch LRCLIB synced LRC, parse it, and invoke [onRawReady] right away
     *     so the overlay can show synced original lyrics without waiting for Gemini.
     *  3. Translate with Gemini once (blocking the returned value only), then cache and return.
     */
    suspend fun loadLyricsProgressive(
        track: PlaybackSnapshot,
        settings: OverlaySettings,
        onRawReady: suspend (ResolvedLyrics) -> Unit,
    ): ResolvedLyrics = withContext(Dispatchers.IO) {
        val generation = callGeneration.get()
        val cleanTitle = cleanTrackTitle(track.title)
        val cleanArtist = cleanArtistName(track.artist)
        val model = SettingsStore.migrateModel(settings.geminiModel)
        val canTranslate = settings.geminiApiKey.isNotBlank()
        val cacheKey = buildCacheKey(
            title = cleanTitle,
            artist = cleanArtist,
            durationSec = track.durationMs / 1000,
            showPron = settings.showPronunciation,
            hasKey = canTranslate,
            model = model,
        )

        readCache(cacheKey)?.let { cached ->
            return@withContext ResolvedLyrics(track.songKey, cached, "캐시")
        }

        val syncedLrc = fetchSyncedLrc(cleanTitle, cleanArtist, track.durationMs, generation)
            ?: return@withContext ResolvedLyrics(
                songKey = track.songKey,
                lines = emptyList(),
                statusNote = "싱크 가사를 찾지 못했어요",
            )

        val baseLines = LrcParser.parse(syncedLrc)
        if (baseLines.isEmpty()) {
            return@withContext ResolvedLyrics(
                songKey = track.songKey,
                lines = emptyList(),
                statusNote = "가사가 없는 연주곡이거나 빈 LRC예요",
            )
        }

        if (canTranslate) {
            // Show synced originals immediately; translation is still running in the background.
            onRawReady(
                ResolvedLyrics(
                    songKey = track.songKey,
                    lines = baseLines,
                    statusNote = "원문 표시 중 (번역 중…)",
                    translationPending = true,
                )
            )
        }

        val finalLines = if (canTranslate) {
            translateWithGeminiFallback(
                lines = baseLines,
                title = cleanTitle,
                artist = cleanArtist,
                apiKey = settings.geminiApiKey,
                preferredModel = model,
                includePron = settings.showPronunciation,
                generation = generation,
            ) ?: baseLines
        } else {
            baseLines
        }

        val fullyTranslated = finalLines.all { it.ko.isNotBlank() }
        val partlyTranslated = finalLines.any { it.ko.isNotBlank() }
        // Cache only a complete translation (or the no-API-key raw result). A partial or
        // failed translation must be retried on the next load, not frozen in the cache.
        if (fullyTranslated || !canTranslate) {
            writeCache(cacheKey, finalLines)
        }
        val note = when {
            !canTranslate -> "원문 (Gemini API 키 미설정)"
            fullyTranslated -> "번역 완료"
            partlyTranslated -> "부분 번역 (다음 재생 때 재시도)"
            else -> "번역 실패 (원문 표시)"
        }
        ResolvedLyrics(track.songKey, finalLines, note, translationPending = false)
    }

    suspend fun clearCache(): Int = withContext(Dispatchers.IO) {
        val files = cacheDir.listFiles().orEmpty()
        var deleted = 0
        for (file in files) {
            if (file.delete()) deleted++
        }
        deleted
    }

    private fun fetchSyncedLrc(title: String, artist: String, durationMs: Long, generation: Int): String? {
        val encodedTitle = URLEncoder.encode(title, "UTF-8")
        val encodedArtist = URLEncoder.encode(artist, "UTF-8")
        val durationSec = (durationMs / 1000).coerceAtLeast(0L)

        // 1) Try /api/get first
        val getUrl = buildString {
            append("https://lrclib.net/api/get?track_name=$encodedTitle&artist_name=$encodedArtist")
            if (durationSec > 0L) append("&duration=$durationSec")
        }
        // /api/get can return a romanized copy of a Japanese song, showing
        // the original line in Latin letters. Keep a Latin-only result as a
        // fallback and look for the native-script copy in search first.
        var fallback: String? = null
        executeGet(getUrl)?.let { body ->
            // LRCLIB can return a non-JSON 200 body (e.g. an HTML error page); never let
            // a parse failure escape and kill the process.
            val synced = runCatching {
                JSONObject(body).optString("syncedLyrics", "").trim()
            }.getOrDefault("")
            if (synced.isNotEmpty() && synced != "null") {
                if (cjkLyricRatio(synced) >= 0.2) return synced
                fallback = synced
            }
        }
        if (generation != callGeneration.get()) return null

        // 2) Fallback to /api/search + closest duration match
        val searchQuery = URLEncoder.encode("$title $artist".trim(), "UTF-8")
        val searchUrl = "https://lrclib.net/api/search?q=$searchQuery"
        val searchBody = executeGet(searchUrl) ?: return fallback
        val arr = runCatching { JSONArray(searchBody) }.getOrNull() ?: return fallback
        var bestLrc: String? = null
        var bestScore = Long.MAX_VALUE

        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val synced = item.optString("syncedLyrics", "").trim()
            if (synced.isEmpty() || synced == "null") continue
            val nativeScript = cjkLyricRatio(synced) >= 0.2
            if (fallback != null) {
                // Only replace the fallback with the same song's
                // native-script copy, never another artist's same-title song.
                val sameArtist = item.optString("artistName", "")
                    .equals(artist, ignoreCase = true)
                val nativeMeta = CJK_REGEX.containsMatchIn(
                    item.optString("trackName", "") + item.optString("artistName", "")
                )
                if (!nativeScript || (!sameArtist && !nativeMeta)) continue
            }

            val itemDuration = item.optDouble("duration", -1.0)
            val diff = if (durationSec > 0L && itemDuration > 0.0) {
                kotlin.math.abs(itemDuration.toLong() - durationSec)
            } else {
                0L
            }
            // Native-script copy beats a romanized copy of the same song
            // unless its duration is far off.
            val score = diff - if (nativeScript) 30L else 0L
            if (score < bestScore) {
                bestScore = score
                bestLrc = synced
            }
        }
        return bestLrc ?: fallback
    }

    private fun cjkLyricRatio(synced: String): Double {
        val letters = synced.replace(TIMESTAMP_REGEX, "").filter { it.isLetter() }
        if (letters.isEmpty()) return 0.0
        return letters.count { CJK_REGEX.matches(it.toString()) }.toDouble() / letters.length
    }

    private fun translateWithGeminiFallback(
        lines: List<LyricLine>,
        title: String,
        artist: String,
        apiKey: String,
        preferredModel: String,
        includePron: Boolean,
        generation: Int,
    ): List<LyricLine>? {
        val candidates = buildList {
            add(preferredModel)
            FALLBACK_MODELS.forEach { if (!contains(it)) add(it) }
        }
        for (model in candidates) {
            // A cancelled call throws and would otherwise fall through to the next model.
            if (generation != callGeneration.get()) return null
            val result = runCatching {
                callGeminiOnce(lines, title, artist, apiKey, model, includePron)
            }.getOrNull()
            if (result != null) return result
        }
        return null
    }

    private fun callGeminiOnce(
        lines: List<LyricLine>,
        title: String,
        artist: String,
        apiKey: String,
        model: String,
        includePron: Boolean,
    ): List<LyricLine>? {
        val inputArray = JSONArray()
        for (line in lines) {
            inputArray.put(
                JSONObject()
                    .put("id", line.id)
                    .put("text", line.text)
            )
        }

        val pronInstruction = if (includePron) {
            "Also provide natural Hangul pronunciation transcription in 'pron' for non-Korean lyrics (empty string if already Korean)."
        } else {
            "Set 'pron' to an empty string \"\"."
        }

        val prompt = buildString {
            appendLine("You are translating synchronized song lyrics into natural Korean subtitle lines.")
            appendLine("Song: $title / Artist: $artist")
            appendLine("Choose natural Korean speech level that best fits the song's mood and voice (casual banmal for intimate/energetic lyrics, polite haeyoche for calm/gentle lyrics) and keep it consistent across the song.")
            appendLine("Keep each line concise so it fits cleanly on one mobile subtitle line.")
            appendLine(pronInstruction)
            appendLine("Preserve every item id exactly.")
            appendLine("Input JSON:")
            appendLine(inputArray.toString())
        }

        val itemProps = JSONObject()
            .put("id", JSONObject().put("type", "INTEGER"))
            .put("ko", JSONObject().put("type", "STRING"))
            .put("pron", JSONObject().put("type", "STRING"))

        val schema = JSONObject()
            .put("type", "ARRAY")
            .put(
                "items",
                JSONObject()
                    .put("type", "OBJECT")
                    .put("properties", itemProps)
                    .put("required", JSONArray().put("id").put("ko").put("pron"))
            )

        val payload = JSONObject()
            .put(
                "contents",
                JSONArray().put(
                    JSONObject().put(
                        "parts",
                        JSONArray().put(JSONObject().put("text", prompt))
                    )
                )
            )
            .put(
                "generationConfig",
                JSONObject()
                    .put("responseMimeType", "application/json")
                    .put("responseSchema", schema)
                    .put("temperature", 0.35)
                    .put("thinkingConfig", JSONObject().put("thinkingLevel", "MINIMAL"))
            )

        val url = "https://generativelanguage.googleapis.com/v1beta/models/$model:generateContent"
        val req = Request.Builder()
            .url(url)
            .addHeader("x-goog-api-key", apiKey)
            .addHeader("Content-Type", "application/json")
            .post(payload.toString().toRequestBody(JSON_MEDIA_TYPE))
            .build()

        val call = client.newCall(req)
        activeCall = call
        call.execute().use { resp ->
            if (!resp.isSuccessful) return null
            val body = resp.body?.string().orEmpty()
            val root = JSONObject(body)
            val text = root
                .optJSONArray("candidates")
                ?.optJSONObject(0)
                ?.optJSONObject("content")
                ?.optJSONArray("parts")
                ?.optJSONObject(0)
                ?.optString("text", "")
                .orEmpty()
                .trim()

            if (text.isEmpty()) return null
            val parsed = JSONArray(text)
            val byId = mutableMapOf<Int, Pair<String, String>>()
            for (i in 0 until parsed.length()) {
                val obj = parsed.optJSONObject(i) ?: continue
                val id = obj.optInt("id", -1)
                if (id >= 0) {
                    byId[id] = obj.optString("ko", "").trim() to obj.optString("pron", "").trim()
                }
            }

            if (byId.isEmpty()) return null
            return lines.map { line ->
                val (ko, pron) = byId[line.id] ?: ("" to "")
                line.copy(ko = ko, pron = if (includePron) pron else "")
            }
        }
    }

    private fun executeGet(url: String): String? {
        val req = Request.Builder()
            .url(url)
            .addHeader("User-Agent", USER_AGENT)
            .get()
            .build()
        return runCatching {
            val call = client.newCall(req)
            activeCall = call
            call.execute().use { resp ->
                if (!resp.isSuccessful) return null
                resp.body?.string()
            }
        }.getOrNull()
    }

    private fun readCache(key: String): List<LyricLine>? {
        val file = File(cacheDir, "$key.json")
        if (!file.exists()) return null
        return runCatching {
            val arr = JSONArray(file.readText(Charsets.UTF_8))
            buildList {
                for (i in 0 until arr.length()) {
                    val obj = arr.optJSONObject(i) ?: continue
                    add(
                        LyricLine(
                            id = obj.optInt("id", i),
                            timeMs = obj.optLong("t", 0L),
                            text = obj.optString("text", ""),
                            ko = obj.optString("ko", ""),
                            pron = obj.optString("pron", ""),
                        )
                    )
                }
            }.takeIf { it.isNotEmpty() }
        }.getOrNull()
    }

    private fun writeCache(key: String, lines: List<LyricLine>) {
        runCatching {
            val arr = JSONArray()
            for (line in lines) {
                arr.put(
                    JSONObject()
                        .put("id", line.id)
                        .put("t", line.timeMs)
                        .put("text", line.text)
                        .put("ko", line.ko)
                        .put("pron", line.pron)
                )
            }
            File(cacheDir, "$key.json").writeText(arr.toString(), Charsets.UTF_8)
        }
    }

    private fun buildCacheKey(
        title: String,
        artist: String,
        durationSec: Long,
        showPron: Boolean,
        hasKey: Boolean,
        model: String,
    ): String {
        // v2: invalidate caches saved from a romanized copy of the lyrics.
        val raw = "v2|$title|$artist|$durationSec|$showPron|$hasKey|$model"
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }.take(32)
    }

    companion object {
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
        private const val USER_AGENT = "LyricsOverlayAndroid/1.0 (https://github.com/jysalt)"
        private val FALLBACK_MODELS = listOf(
            "gemini-3.5-flash-lite",
            "gemini-3.6-flash",
            "gemini-3.8-flash",
        )

        private val CJK_REGEX = Regex("[\\u3040-\\u30FF\\u31F0-\\u31FF\\u4E00-\\u9FFF\\uAC00-\\uD7A3\\u1100-\\u11FF\\u3130-\\u318F]")
        private val TIMESTAMP_REGEX = Regex("\\[\\d{1,3}:\\d{2}(?:[.:]\\d{1,3})?\\]")

        private val TITLE_NOISE_REGEX = Regex(
            """\s*[\(\[](official\s*(mv|music\s*video|audio|video|lyric\s*video)?|lyric\s*video|mv|m/v|audio|hd|4k|lyrics?|full\s*ver\.?|live)[\)\]]\s*""",
            RegexOption.IGNORE_CASE
        )

        fun cleanTrackTitle(raw: String): String = raw
            .replace(TITLE_NOISE_REGEX, " ")
            .replace(Regex("""\s{2,}"""), " ")
            .trim()

        fun cleanArtistName(raw: String): String = raw
            .replace(Regex("""\s*-\s*Topic$""", RegexOption.IGNORE_CASE), "")
            .replace(Regex("""\s*VEVO$""", RegexOption.IGNORE_CASE), "")
            .trim()
    }
}
