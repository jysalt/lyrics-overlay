"""반디가사 PC 단위 테스트. 실행: python -m unittest discover -s tests -v

네트워크는 urlopen을 목(mock)으로 대체하므로 오프라인에서도 돌아간다.
"""

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import detect as detect_mod
import lyrics_core as core


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


def fake_urlopen_factory(routes):
    """routes: [(url 부분 문자열, 응답 객체)] 순서대로 매칭."""
    calls = []

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(req)
        for needle, payload in routes:
            if needle in url:
                body = payload if isinstance(payload, str) else json.dumps(payload)
                return FakeResponse(body.encode("utf-8"))
        raise OSError(f"no fake route for {url}")

    fake_urlopen.calls = calls
    return fake_urlopen


class LrcParserTest(unittest.TestCase):
    def test_basic_and_fraction(self):
        lines = core.parse_lrc("[00:01.50]first\n[00:03]second\n[01:02.345]third")
        self.assertEqual([l.time_ms for l in lines], [1500, 3000, 62345])
        self.assertEqual([l.text for l in lines], ["first", "second", "third"])

    def test_offset_subtracted(self):
        lines = core.parse_lrc("[offset:+500]\n[00:10.00]line")
        self.assertEqual(lines[0].time_ms, 9500)

    def test_multi_timestamp_meta_and_dedupe(self):
        raw = "[ti:Song]\n[ar:Artist]\n[00:05.00][00:20.00]chorus\n[00:05.00]chorus\n\nplain"
        lines = core.parse_lrc(raw)
        self.assertEqual([(l.time_ms, l.text) for l in lines],
                         [(5000, "chorus"), (20000, "chorus")])

    def test_find_active_index(self):
        lines = core.parse_lrc("[00:05]a\n[00:10]b")
        self.assertEqual(core.find_active_index(lines, 0), -1)
        self.assertEqual(core.find_active_index(lines, 5000), 0)
        self.assertEqual(core.find_active_index(lines, 99999), 1)
        self.assertEqual(core.find_active_index([], 0), -1)


class TitleCleanTest(unittest.TestCase):
    def test_clean_track_title(self):
        self.assertEqual(core.clean_track_title("Song (Official MV)"), "Song")
        self.assertEqual(core.clean_track_title("Song [4K]"), "Song")

    def test_clean_artist(self):
        self.assertEqual(core.clean_artist_name("Artist - Topic"), "Artist")
        self.assertEqual(core.clean_artist_name("ArtistVEVO"), "Artist")

    def test_migrate_model(self):
        self.assertEqual(core.migrate_model(""), core.DEFAULT_MODEL)
        self.assertEqual(core.migrate_model("gemini-2.5-flash"), core.DEFAULT_MODEL)
        self.assertEqual(core.migrate_model("gemini-3.5-flash-lite"), "gemini-3.5-flash-lite")


class DetectParseTest(unittest.TestCase):
    def test_spotify_playing_and_paused(self):
        d = detect_mod.parse_window_title("IU - 밤편지", "Spotify.exe")
        self.assertTrue(d.playing)
        self.assertEqual((d.track.artist, d.track.title), ("IU", "밤편지"))
        paused = detect_mod.parse_window_title("Spotify Premium", "Spotify.exe")
        self.assertFalse(paused.playing)
        self.assertIsNone(paused.track)

    def test_youtube_variants(self):
        # 일반 YouTube 영상은 감지하지 않는다
        self.assertIsNone(detect_mod.parse_window_title(
            "(3) IU - 밤편지 (Official MV) - YouTube", "chrome.exe"))
        self.assertIsNone(detect_mod.parse_window_title(
            "아이유 '밤편지' MV - YouTube", "chrome.exe"))

        d = detect_mod.parse_window_title("(3) IU - 밤편지 - YouTube Music", "chrome.exe")
        self.assertEqual(d.source, "youtube_music")
        self.assertEqual((d.track.artist, d.track.title), ("IU", "밤편지"))

        d = detect_mod.parse_window_title("Song - Artist - YouTube Music", "msedge.exe")
        self.assertEqual(d.source, "youtube_music")

        # 실제 탭 제목 형식: "곡 | YouTube Music" (+ 창 제목의 브라우저 접미사)
        d = detect_mod.parse_window_title("YELLOW GHOST | YouTube Music", "whale.exe")
        self.assertEqual(d.source, "youtube_music")
        self.assertTrue(d.playing)
        self.assertEqual((d.track.artist, d.track.title), ("", "YELLOW GHOST"))

        d = detect_mod.parse_window_title(
            "YELLOW GHOST | YouTube Music - 웨일", "whale.exe")
        self.assertEqual(d.track.title, "YELLOW GHOST")

        d = detect_mod.parse_window_title(
            "Kenshi Yonezu - YELLOW GHOST | YouTube Music - Google Chrome", "chrome.exe")
        self.assertEqual((d.track.artist, d.track.title),
                         ("Kenshi Yonezu", "YELLOW GHOST"))

        idle = detect_mod.parse_window_title("YouTube Music - 웨일", "whale.exe")
        self.assertFalse(idle.playing)
        self.assertIsNone(idle.track)

        home = detect_mod.parse_window_title("YouTube", "chrome.exe")
        self.assertIsNone(home)  # 접미사가 없으면 음악 창으로 보지 않음

    def test_youtube_opt_in(self):
        # 설정에서 켠 경우에만 일반 YouTube 영상을 감지한다.
        title = "ピースサイン - Peace Sign | YouTube"
        self.assertIsNone(detect_mod.parse_window_title(title, "whale.exe"))
        d = detect_mod.parse_window_title(title, "whale.exe",
                                          include_youtube=True)
        self.assertEqual(d.source, "youtube")
        self.assertTrue(d.playing)
        self.assertIn("Peace Sign", d.track.title + d.track.artist)
        # 브라우저 이름 접미사가 붙어도 감지하고, YouTube Music은
        # 일반 YouTube로 오인하지 않는다.
        d = detect_mod.parse_window_title(
            "IU - 밤편지 - YouTube - 웨일", "whale.exe", include_youtube=True)
        self.assertEqual((d.source, d.track.title), ("youtube", "밤편지"))
        d = detect_mod.parse_window_title(
            "YELLOW GHOST | YouTube Music", "whale.exe", include_youtube=True)
        self.assertEqual(d.source, "youtube_music")
        idle = detect_mod.parse_window_title(
            "YouTube - 웨일", "whale.exe", include_youtube=True)
        self.assertFalse(idle.playing)
        self.assertIsNone(idle.track)

    def test_window_diagnosis_explains_ignored_youtube(self):
        titles = [("ピースサイン - Peace Sign | YouTube", "whale.exe", True),
                  ("문서 - 메모장", "notepad.exe", False)]
        detection, diagnosis = detect_mod.detect_with_diagnosis(
            include_youtube=False, titles=titles)
        self.assertIsNone(detection)
        self.assertIn("일반 YouTube 영상은 감지 대상이 아니에요", diagnosis)
        # 켜면 감지되고 진단도 감지 소스를 보여준다.
        detection, diagnosis = detect_mod.detect_with_diagnosis(
            include_youtube=True, titles=titles)
        self.assertEqual(detection.source, "youtube")
        self.assertIn("창 제목 감지: youtube", diagnosis)
        # YouTube Music 창은 제외 진단에 걸리지 않는다.
        self.assertEqual(detect_mod.ignored_youtube_title(
            [("YELLOW GHOST | YouTube Music", "whale.exe", True)]), "")

    def test_vlc_and_unknown(self):
        d = detect_mod.parse_window_title("Artist_-_Song.mp3 - VLC media player", "vlc.exe")
        self.assertEqual(d.source, "vlc")
        self.assertIsNone(detect_mod.parse_window_title("문서 - 메모장", "notepad.exe"))
        self.assertIsNone(detect_mod.parse_window_title("", "chrome.exe"))

    def test_choose_prefers_foreground_playing(self):
        spotify = detect_mod.parse_window_title("A - One", "Spotify.exe")
        youtube = detect_mod.parse_window_title("B - Two - YouTube Music", "chrome.exe")
        youtube.foreground = True
        chosen = detect_mod.choose_detection([spotify, youtube])
        self.assertEqual(chosen.source, "youtube_music")

    def test_choose_keeps_current_track_over_foreground(self):
        # 재생 중인 현재 곡은 다른 포그라운드 창이 가로채지 않는다.
        spotify = detect_mod.parse_window_title("A - One", "Spotify.exe")
        youtube = detect_mod.parse_window_title("B - Two - YouTube Music", "chrome.exe")
        youtube.foreground = True
        current = core.Track(title="One", artist="A", source="spotify")
        chosen = detect_mod.choose_detection([spotify, youtube], current=current)
        self.assertEqual(chosen.source, "spotify")
        # 현재 곡이 감지 목록에 없으면 기존대로 포그라운드를 고른다.
        other = core.Track(title="Gone", artist="Z", source="spotify")
        chosen = detect_mod.choose_detection([spotify, youtube], current=other)
        self.assertEqual(chosen.source, "youtube_music")

    def test_hidden_window_still_detected_but_ranked_last(self):
        # 트레이로 내린 창(SW_HIDE)은 보이지도, 최소화 상태도 아니다.
        # 그래도 재생 중 곡 제목이면 감지돼야 창을 내려도 안 끊긴다.
        titles = [("A - One", "Spotify.exe", False, True)]
        detection, _ = detect_mod.detect_with_diagnosis(titles=titles)
        self.assertIsNotNone(detection)
        self.assertTrue(detection.playing)
        self.assertTrue(detection.hidden)
        # 보이는 창이 있으면 낡았을 수 있는 숨은 창보다 먼저 고른다.
        titles.append(("B - Two - YouTube Music", "chrome.exe", False, False))
        detection, _ = detect_mod.detect_with_diagnosis(titles=titles)
        self.assertEqual(detection.source, "youtube_music")
        # 숨은 창의 대기 제목은 낡은 상태일 수 있어 감지로 쓰지 않는다.
        detection, _ = detect_mod.detect_with_diagnosis(
            titles=[("Spotify", "Spotify.exe", False, True)])
        self.assertIsNone(detection)

    def test_win32_signatures_declared(self):
        # 64비트에서 HWND/HANDLE이 잘리지 않게 argtypes/restype가 선언돼야 한다.
        import ctypes
        from types import SimpleNamespace

        def fake_fn():
            return SimpleNamespace(argtypes=None, restype=None)

        user32 = SimpleNamespace(**{name: fake_fn() for name in (
            "GetForegroundWindow", "EnumWindows", "IsWindowVisible",
            "IsIconic", "GetWindowTextLengthW", "GetWindowTextW",
            "GetWindowThreadProcessId")})
        kernel32 = SimpleNamespace(**{name: fake_fn() for name in (
            "OpenProcess", "QueryFullProcessImageNameW", "CloseHandle")})
        detect_mod._declare_win32_signatures(user32, kernel32, object)
        self.assertIs(user32.GetForegroundWindow.restype, ctypes.wintypes.HWND)
        self.assertIs(kernel32.OpenProcess.restype, ctypes.wintypes.HANDLE)
        self.assertTrue(user32.EnumWindows.argtypes)
        self.assertTrue(kernel32.CloseHandle.argtypes)

    def test_non_windows_fallback(self):
        if sys.platform != "win32":
            self.assertEqual(detect_mod.list_window_titles(), [])
            self.assertIsNone(detect_mod.detect_current())


class ClockTest(unittest.TestCase):
    def test_pause_resume_offset_seek(self):
        now = [100.0]
        clock = core.TrackClock(now_fn=lambda: now[0])
        clock.start(0)
        now[0] += 10
        self.assertEqual(clock.position_ms(), 10_000)
        clock.pause()
        now[0] += 30
        self.assertEqual(clock.position_ms(), 10_000)
        clock.resume()
        now[0] += 5
        clock.offset_ms = 500
        self.assertEqual(clock.position_ms(), 15_500)
        clock.seek(60_000)
        self.assertEqual(clock.raw_position_ms(), 60_000)

    def test_parse_time_input(self):
        self.assertEqual(core.parse_time_input("1:23"), 83_000)
        self.assertEqual(core.parse_time_input("83"), 83_000)
        self.assertIsNone(core.parse_time_input("abc"))
        self.assertIsNone(core.parse_time_input(""))


class LrclibTest(unittest.TestCase):
    def test_get_hit(self):
        fake = fake_urlopen_factory([
            ("/api/get", {"trackName": "Song", "artistName": "Artist",
                          "syncedLyrics": "[00:01]hello"}),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("Song", "Artist", 200), "[00:01]hello")
        self.assertIn("track_name=Song", fake.calls[0].full_url)
        self.assertIn("duration=200", fake.calls[0].full_url)

    def test_search_fallback_closest_duration(self):
        fake = fake_urlopen_factory([
            ("/api/get", "<html>not json</html>"),
            ("/api/search", [
                {"trackName": "Song", "artistName": "Artist",
                 "syncedLyrics": "[00:01]far", "duration": 300},
                {"trackName": "Song", "artistName": "Artist",
                 "syncedLyrics": "[00:01]near", "duration": 201},
                {"trackName": "Song", "artistName": "Artist",
                 "syncedLyrics": None, "duration": 200},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("Song", "Artist", 200), "[00:01]near")
        # get 1회 + 뒤집힌 아티스트/곡 get 1회 + search 1회
        self.assertEqual(len(fake.calls), 3)

    def test_search_rejects_unrelated_and_picks_exact_title(self):
        # 실제 사례: 'YELLOW GHOST' 검색 첫 결과는 'Ghost' - Yellow Ostrich라
        # 길이/순서만으로 고르면 전혀 다른 가사가 나왔다.
        fake = fake_urlopen_factory([
            ("/api/search", [
                {"trackName": "Ghost", "artistName": "Yellow Ostrich",
                 "syncedLyrics": "[00:01]wrong", "duration": 173},
                {"trackName": "Yellow Square",
                 "artistName": "Chris Forsyth & The Solar Motel Band",
                 "syncedLyrics": "[00:01]also wrong", "duration": 173},
                {"trackName": "YELLOW GHOST", "artistName": "米津玄師",
                 "syncedLyrics": "[00:01]right", "duration": 173},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("YELLOW GHOST", "", 173),
                             "[00:01]right")

    def test_search_no_matching_candidate_returns_none(self):
        fake = fake_urlopen_factory([
            ("/api/search", [
                {"trackName": "Ghost", "artistName": "Yellow Ostrich",
                 "syncedLyrics": "[00:01]wrong", "duration": 220},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertIsNone(core.fetch_synced_lrc("YELLOW GHOST", "", 0))

    def test_title_only_same_name_songs_pick_duplicated_artist(self):
        # 실제 사례: 아티스트 없이 'Lemon'만 감지되면 검색 첫 결과인
        # 'LemON - Scarlett'(폴란드어)가 요네즈 켄시 곡처럼 표시됐다.
        # 제목 전체가 정확히 같은 후보를 우선하고, 동명 곡이 여럿이면
        # 같은 아티스트로 중복 등록된 쪽을 고른다.
        fake = fake_urlopen_factory([
            ("/api/search", [
                {"trackName": "LemON - Scarlett", "artistName": "LemON",
                 "syncedLyrics": "[00:01]polish", "duration": 275},
                {"trackName": "Lemon", "artistName": "Sati Akura",
                 "syncedLyrics": "[00:01]russian", "duration": 260},
                {"trackName": "Lemon",
                 "artistName": "米津玄師 (よねづ けんし)",
                 "syncedLyrics": "[00:01]japanese", "duration": 274},
                {"trackName": "Lemon", "artistName": "U2",
                 "syncedLyrics": "[00:01]english", "duration": 417},
                {"trackName": "Lemon", "artistName": "米津玄師",
                 "syncedLyrics": "[00:01]japanese2", "duration": 256},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("Lemon", "", 0),
                             "[00:01]japanese")

    def test_title_only_ambiguous_same_name_returns_none(self):
        # 동명 곡이 여럿인데 어느 쪽인지 갈리지 않으면, 다른 곡 가사를
        # 보여주느니 찾지 못한 것으로 둔다.
        fake = fake_urlopen_factory([
            ("/api/search", [
                {"trackName": "Lemon", "artistName": "Sati Akura",
                 "syncedLyrics": "[00:01]russian", "duration": 260},
                {"trackName": "Lemon", "artistName": "U2",
                 "syncedLyrics": "[00:01]english", "duration": 417},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertIsNone(core.fetch_synced_lrc("Lemon", "", 0))

    def test_title_only_same_lyrics_artist_spellings(self):
        # 아티스트 표기만 다르고 가사가 같으면 같은 곡으로 본다.
        fake = fake_urlopen_factory([
            ("/api/search", [
                {"trackName": "YELLOW GHOST", "artistName": "米津玄師",
                 "syncedLyrics": "[00:01]right", "duration": 173},
                {"trackName": "YELLOW GHOST", "artistName": "Yonezu, Kenshi",
                 "syncedLyrics": "[00:02]right", "duration": 173},
                {"trackName": "Yellow Ghost", "artistName": "Kenshi Yonezu",
                 "syncedLyrics": "[00:03]right", "duration": 173},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("YELLOW GHOST", "", 0),
                             "[00:01]right")

    def test_flipped_artist_title_still_matches(self):
        # 'ピースサイン - Peace Sign' 제목이 아티스트/곡으로 뒤집혀 파싱된 경우
        fake = fake_urlopen_factory([
            ("/api/get", "<html>not found</html>"),
            ("/api/search", [
                {"trackName": "ピースサイン - Peace Sign",
                 "artistName": "Kenshi Yonezu",
                 "syncedLyrics": "[00:01]right", "duration": 240},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(
                core.fetch_synced_lrc("Peace Sign", "ピースサイン", 240),
                "[00:01]right")

    def test_get_romaji_replaced_by_native_script_from_search(self):
        # 실제 사례: /api/get이 일본곡 로마자 표기본을 돌려줘 원문이
        # 'Mamoritai da nante ieru hodo'처럼 영어로 표시됐다.
        fake = fake_urlopen_factory([
            ("/api/get", {"trackName": "Song", "artistName": "Artist",
                          "syncedLyrics": "[00:01]Mamoritai da nante ieru hodo"}),
            ("/api/search", [
                {"trackName": "Song", "artistName": "Artist",
                 "syncedLyrics": "[00:01]守りたいだなんて言えるほど",
                 "duration": 200},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("Song", "Artist", 200),
                             "[00:01]守りたいだなんて言えるほど")

    def test_get_latin_kept_when_search_native_is_other_artist(self):
        # 원래 로마자인 곡을 아티스트가 다른 동명 곡의 원문 가사로
        # 갈아치우면 안 된다.
        fake = fake_urlopen_factory([
            ("/api/get", {"trackName": "Song", "artistName": "Artist",
                          "syncedLyrics": "[00:01]hello world"}),
            ("/api/search", [
                {"trackName": "Song", "artistName": "Someone Else",
                 "syncedLyrics": "[00:01]守りたいだなんて言えるほど",
                 "duration": 200},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("Song", "Artist", 200),
                             "[00:01]hello world")

    def test_search_prefers_native_script_same_artist(self):
        fake = fake_urlopen_factory([
            ("/api/get", "<html>not found</html>"),
            ("/api/search", [
                {"trackName": "Song", "artistName": "Artist",
                 "syncedLyrics": "[00:01]Mamoritai da nante ieru hodo",
                 "duration": 200},
                {"trackName": "Song", "artistName": "Artist",
                 "syncedLyrics": "[00:01]守りたいだなんて言えるほど",
                 "duration": 200},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("Song", "Artist", 200),
                             "[00:01]守りたいだなんて言えるほど")

    def test_get_mismatch_falls_through_to_search(self):
        fake = fake_urlopen_factory([
            ("/api/get", {"trackName": "Other Song", "artistName": "Someone",
                          "syncedLyrics": "[00:01]wrong"}),
            ("/api/search", [
                {"trackName": "Song", "artistName": "Artist",
                 "syncedLyrics": "[00:01]right", "duration": 200},
            ]),
        ])
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertEqual(core.fetch_synced_lrc("Song", "Artist", 200),
                             "[00:01]right")


class GeminiTest(unittest.TestCase):
    def test_payload_schema_and_tone(self):
        lines = [core.LyricLine(id=0, time_ms=0, text="hello")]
        payload = core.build_gemini_payload(lines, "Song", "Artist")
        config = payload["generationConfig"]
        self.assertEqual(config["responseMimeType"], "application/json")
        self.assertEqual(config["thinkingConfig"], {"thinkingLevel": "MINIMAL"})
        props = config["responseSchema"]["items"]["properties"]
        self.assertEqual(set(props), {"id", "ko", "pron"})
        prompt = payload["contents"][0]["parts"][0]["text"]
        self.assertIn("Song / Artist: Artist", prompt)

    def test_translate_request_and_parse(self):
        response = {"candidates": [{"content": {"parts": [
            {"text": json.dumps([{"id": 0, "ko": "안녕", "pron": "헬로"}])}
        ]}}]}
        fake = fake_urlopen_factory([(":generateContent", response)])
        lines = [core.LyricLine(id=0, time_ms=0, text="hello")]
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            result = core.translate_lines(lines, "Song", "Artist", "KEY123", "")
        self.assertEqual(result[0].ko, "안녕")
        self.assertEqual(result[0].pron, "헬로")
        req = fake.calls[0]
        self.assertIn("gemini-3.5-flash-lite:generateContent", req.full_url)
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers.get("x-goog-api-key"), "KEY123")

    def test_parse_bad_response(self):
        self.assertEqual(core.parse_gemini_response(None), {})
        self.assertEqual(core.parse_gemini_response({"candidates": []}), {})

    def test_payload_without_pron_when_not_shown(self):
        lines = [core.LyricLine(id=0, time_ms=0, text="hello")]
        payload = core.build_gemini_payload(lines, "Song", "Artist",
                                            need_pron=False)
        props = payload["generationConfig"]["responseSchema"]["items"]["properties"]
        self.assertEqual(set(props), {"id", "ko"})
        prompt = payload["contents"][0]["parts"][0]["text"]
        self.assertNotIn("pronunciation", prompt)

    def test_translate_dedupes_repeated_lines_and_reports_progress(self):
        # 고유 줄 50개(청크 2개) + 후렴 반복 10줄: 반복은 다시 보내지 않고,
        # 청크가 끝날 때마다 중간 결과가 보고돼야 한다.
        lines = [core.LyricLine(id=i, time_ms=i * 1000, text=f"line {i}")
                 for i in range(50)]
        lines += [core.LyricLine(id=50 + i, time_ms=60_000 + i,
                                 text="line 0") for i in range(10)]
        sent = []
        progress = []

        def fake_call(chunk, title, artist, api_key, model, need_pron=True):
            sent.extend(line.text for line in chunk)
            return {line.id: (f"번역:{line.text}", "") for line in chunk}

        with mock.patch.object(core, "_call_gemini_once", fake_call):
            result = core.translate_lines(
                lines, "Song", "Artist", "KEY", "", need_pron=False,
                on_progress=lambda partial: progress.append(partial))
        self.assertEqual(len(sent), 50)  # 반복 줄은 한 번만 전송
        self.assertEqual(len(set(sent)), 50)
        self.assertTrue(all(line.ko for line in result))
        self.assertEqual(result[55].ko, "번역:line 0")
        self.assertGreaterEqual(len(progress), 1)
        self.assertTrue(any(line.ko for line in progress[0]))

    def test_cache_pron_separation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = core.LyricsCache(Path(tmp))
            lines = [core.LyricLine(id=0, time_ms=0, text="hello", ko="안녕")]
            cache.write("Song", "Artist", 200, True, "model", lines,
                        need_pron=False)
            # 발음 없이 번역한 캐시는 발음 표시 설정에서 재사용하면 안 된다.
            self.assertIsNone(cache.read("Song", "Artist", 200, True, "model",
                                         need_pron=True))
            self.assertIsNotNone(cache.read("Song", "Artist", 200, True,
                                            "model", need_pron=False))
            # 발음 포함 캐시는 발음 없이도 쓸 수 있다.
            cache.write("Song2", "Artist", 200, True, "model", lines,
                        need_pron=True)
            self.assertIsNotNone(cache.read("Song2", "Artist", 200, True,
                                            "model", need_pron=False))


class LoadLyricsTest(unittest.TestCase):
    def test_no_key_original_only_and_cache(self):
        fake = fake_urlopen_factory([
            ("/api/get", {"trackName": "Song", "artistName": "Artist",
                          "syncedLyrics": "[00:01]hello\n[00:03]world"}),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            cache = core.LyricsCache(Path(tmp))
            track = core.Track(title="Song", artist="Artist")
            with mock.patch.object(core.urllib.request, "urlopen", fake):
                resolved = core.load_lyrics(track, "", "", cache)
            self.assertEqual(len(resolved.lines), 2)
            self.assertIn("API 키 미설정", resolved.status_note)
            # 두 번째 로딩은 캐시에서 (네트워크 없이)
            with mock.patch.object(core.urllib.request, "urlopen",
                                   side_effect=AssertionError("network called")):
                again = core.load_lyrics(track, "", "", cache)
            self.assertEqual(again.status_note, "캐시")

    def test_raw_ready_before_translation(self):
        events = []
        gemini = {"candidates": [{"content": {"parts": [
            {"text": json.dumps([{"id": 0, "ko": "안녕", "pron": ""}])}
        ]}}]}
        fake = fake_urlopen_factory([
            ("/api/get", {"trackName": "Song", "artistName": "Artist",
                          "syncedLyrics": "[00:01]hello"}),
            (":generateContent", gemini),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            cache = core.LyricsCache(Path(tmp))
            with mock.patch.object(core.urllib.request, "urlopen", fake):
                resolved = core.load_lyrics(
                    core.Track(title="Song", artist="Artist"), "KEY", "", cache,
                    on_raw_ready=lambda r: events.append(r.status_note))
            self.assertEqual(events, ["원문 표시 중 (번역 중…)"])
            self.assertEqual(resolved.lines[0].ko, "안녕")
            self.assertEqual(resolved.status_note, "번역 완료")


if __name__ == "__main__":
    unittest.main()


class OverlayWindowStyleTest(unittest.TestCase):
    def test_toolwindow_and_no_appwindow(self):
        import bandi_pc
        style = bandi_pc.overlay_exstyle(bandi_pc.WS_EX_APPWINDOW, click_through=False)
        self.assertTrue(style & bandi_pc.WS_EX_TOOLWINDOW)
        self.assertFalse(style & bandi_pc.WS_EX_APPWINDOW)
        self.assertFalse(style & bandi_pc.WS_EX_TRANSPARENT)

    def test_click_through_toggle_keeps_toolwindow(self):
        import bandi_pc
        on = bandi_pc.overlay_exstyle(0, click_through=True)
        self.assertTrue(on & bandi_pc.WS_EX_TOOLWINDOW)
        self.assertTrue(on & bandi_pc.WS_EX_TRANSPARENT)
        self.assertTrue(on & bandi_pc.WS_EX_LAYERED)
        off = bandi_pc.overlay_exstyle(on, click_through=False)
        self.assertTrue(off & bandi_pc.WS_EX_TOOLWINDOW)
        self.assertFalse(off & bandi_pc.WS_EX_TRANSPARENT)

    def test_overlay_visible_config_saved_value(self):
        import bandi_pc
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            self.assertTrue(bandi_pc.load_config(path)["overlay_visible"])
            path.write_text(json.dumps({"overlay_visible": False}), encoding="utf-8")
            self.assertFalse(bandi_pc.load_config(path)["overlay_visible"])

    def test_noactivate_kept(self):
        # 자막을 건드려도 제어 창 포커스(단축키)를 뺏지 않는다.
        import bandi_pc
        style = bandi_pc.overlay_exstyle(0, click_through=False)
        self.assertTrue(style & bandi_pc.WS_EX_NOACTIVATE)
        # GSMTC 세션 일시 누락(폴링 1~2회)으로 숨기지 않게 유예가 넉넉해야 한다.
        self.assertGreaterEqual(bandi_pc.GSMTC_ABSENT_GRACE_SEC, 10.0)

    def test_layered_kept_without_click_through(self):
        # 배경 -alpha / 글자 색상 키 투명은 클릭 통과가 꺼져 있어도
        # 레이어드 창이어야 하므로 WS_EX_LAYERED가 유지돼야 한다.
        import bandi_pc
        style = bandi_pc.overlay_exstyle(0, click_through=False)
        self.assertTrue(style & bandi_pc.WS_EX_LAYERED)
        self.assertFalse(style & bandi_pc.WS_EX_TRANSPARENT)

    def test_clamp_alpha(self):
        import bandi_pc
        self.assertEqual(bandi_pc.clamp_alpha(0.5), 0.5)
        self.assertEqual(bandi_pc.clamp_alpha(0), 0.0)
        self.assertEqual(bandi_pc.clamp_alpha(-1), 0.0)
        self.assertEqual(bandi_pc.clamp_alpha(2), 1.0)
        self.assertEqual(bandi_pc.clamp_alpha("bad"),
                         bandi_pc.DEFAULT_CONFIG["alpha"])
        self.assertEqual(bandi_pc.clamp_alpha(None),
                         bandi_pc.DEFAULT_CONFIG["alpha"])

    def test_alpha_config_clamped_on_load(self):
        import bandi_pc
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"alpha": 5}), encoding="utf-8")
            self.assertEqual(bandi_pc.load_config(path)["alpha"], 1.0)
            path.write_text(json.dumps({"alpha": 0.2}), encoding="utf-8")
            self.assertEqual(bandi_pc.load_config(path)["alpha"], 0.2)

    def test_effective_bg_alpha_keeps_drag_hit_area(self):
        # 배경 알파 0이면 Windows에서 클릭이 통과해 드래그가 안 잡힌다.
        import bandi_pc
        self.assertEqual(bandi_pc.effective_bg_alpha(0), bandi_pc.MIN_BG_HIT_ALPHA)
        self.assertGreater(bandi_pc.effective_bg_alpha(0), 0)
        self.assertEqual(bandi_pc.effective_bg_alpha(0.5), 0.5)
        self.assertEqual(bandi_pc.effective_bg_alpha(2), 1.0)

    def test_key_color_differs_from_text_presets(self):
        # 색상 키와 같은 색의 글자는 투명해져 사라지므로 프리셋과 겹치면 안 된다.
        import bandi_pc
        presets = {c.lower() for c in bandi_pc.COLOR_PRESETS.values()}
        self.assertNotIn(bandi_pc.OVERLAY_KEY_COLOR.lower(), presets)


class MediaSessionTest(unittest.TestCase):
    def test_parse_playing(self):
        from media_session import parse_session_json
        s = parse_session_json('{"title":"YELLOW GHOST","artist":"Kenshi Yonezu","status":"Playing","position_ms":104000,"end_ms":173000}')
        self.assertIsNotNone(s)
        self.assertTrue(s.playing)
        self.assertEqual(s.position_ms, 104000)

    def test_parse_empty(self):
        from media_session import parse_session_json
        self.assertIsNone(parse_session_json("{}"))
        self.assertIsNone(parse_session_json("not json"))
        self.assertIsNone(parse_session_json('{"title":"","status":"Playing"}'))

    def test_parse_paused(self):
        from media_session import parse_session_json
        s = parse_session_json('{"title":"A","artist":"","status":"Paused","position_ms":5000}')
        self.assertFalse(s.playing)

    def test_effective_position_compensates_transit_delay(self):
        from media_session import parse_session_json
        s = parse_session_json(
            '{"title":"A","artist":"","status":"Playing","position_ms":10000,'
            '"now_ms":1000000}')
        self.assertEqual(s.captured_epoch_ms, 1000000)
        # 읽어오는 데 800ms 걸렸으면 그만큼 더한 위치가 현재 위치다
        self.assertEqual(s.effective_position_ms(1000800), 10800)
        # 일시정지 중에는 경과 시간을 더하지 않는다
        paused = parse_session_json(
            '{"title":"A","artist":"","status":"Paused","position_ms":10000,'
            '"now_ms":1000000}')
        self.assertEqual(paused.effective_position_ms(1000800), 10000)
        # 타임스탬프가 없거나 비정상적이면 원래 값 그대로
        no_ts = parse_session_json(
            '{"title":"A","artist":"","status":"Playing","position_ms":10000}')
        self.assertEqual(no_ts.effective_position_ms(1000800), 10000)
        self.assertEqual(s.effective_position_ms(999000), 10000)
        self.assertEqual(s.effective_position_ms(2000000), 10000)


class InitialSyncTest(unittest.TestCase):
    def test_first_gsmtc_syncs_even_small_diff(self):
        # 창 제목 감지 지연(최대 1.2초)으로 생긴 초기 오차는
        # 예전 1.5초 기준으로는 교정되지 않아 곡 내내 남았다.
        import bandi_pc
        self.assertTrue(bandi_pc.should_seek_to_session(0, 900, awaiting_sync=True))
        self.assertTrue(bandi_pc.should_seek_to_session(5000, 5100, awaiting_sync=True))

    def test_drift_threshold_after_initial_sync(self):
        import bandi_pc
        self.assertFalse(bandi_pc.should_seek_to_session(5000, 5300, awaiting_sync=False))
        self.assertTrue(bandi_pc.should_seek_to_session(5000, 6000, awaiting_sync=False))

    def test_user_seek_forward_and_backward_followed(self):
        # 구간 이동(seek)은 앞/뒤 어느 쪽이든 기준 이상 벌어지면 따라간다.
        import bandi_pc
        self.assertTrue(bandi_pc.should_seek_to_session(30_000, 90_000, awaiting_sync=False))
        self.assertTrue(bandi_pc.should_seek_to_session(90_000, 10_000, awaiting_sync=False))
        # seek 반영 지연을 줄이려고 폴링 간격은 1초 이하로 유지한다.
        self.assertLessEqual(bandi_pc.MEDIA_POLL_SEC, 1.0)

    def test_same_track_swapped_artist_title(self):
        # 창 제목 '곡 - 아티스트'는 아티스트/곡이 뒤집혀 파싱될 수 있다.
        # GSMTC의 정확한 곡/아티스트와 같은 곡으로 인정하지 않으면 두
        # 감지 경로가 번갈아 재시작해 번역이 안 끝나고 싱크가 리셋된다.
        import bandi_pc
        gsmtc = core.Track(title="Peace Sign", artist="Kenshi Yonezu",
                           source="media_session")
        window = core.Track(title="Kenshi Yonezu", artist="Peace Sign",
                            source="youtube_music")
        self.assertTrue(bandi_pc.same_track(gsmtc, window))
        self.assertTrue(bandi_pc.same_track(window, gsmtc))
        # 구두점/공백 차이도 같은 곡
        punct = core.Track(title="Peace Sign!", artist="Kenshi  Yonezu",
                           source="youtube_music")
        self.assertTrue(bandi_pc.same_track(gsmtc, punct))
        # 다른 곡은 여전히 다르다
        other = core.Track(title="Lemon", artist="Kenshi Yonezu",
                           source="youtube_music")
        self.assertFalse(bandi_pc.same_track(gsmtc, other))

    def test_window_title_does_not_restart_gsmtc_track(self):
        import bandi_pc
        # GSMTC가 재생을 최근 확인한 곡은 창 제목 판정으로 재시작 금지
        self.assertFalse(bandi_pc.window_detection_should_start(
            "media_session", gsmtc_playing_fresh=True, is_same=False))
        # GSMTC 신호가 식으면 창 제목이 다시 주도한다
        self.assertTrue(bandi_pc.window_detection_should_start(
            "media_session", gsmtc_playing_fresh=False, is_same=False))
        # 창 제목으로 시작한 곡은 다른 곡 감지 시 정상 교체
        self.assertTrue(bandi_pc.window_detection_should_start(
            "youtube_music", gsmtc_playing_fresh=True, is_same=False))
        self.assertFalse(bandi_pc.window_detection_should_start(
            "youtube_music", gsmtc_playing_fresh=False, is_same=True))


class MediaSessionReaderTest(unittest.TestCase):
    def test_reader_safe_off_windows_and_close_idempotent(self):
        import sys
        from media_session import MediaSessionReader
        reader = MediaSessionReader()
        if sys.platform != "win32":
            self.assertIsNone(reader.read())
        reader.close()
        reader.close()  # 두 번 닫아도 오류 없음


class WinRTMediaSessionTest(unittest.TestCase):
    """winrt 네이티브 백엔드: 변환, 폴백 선택, 타임아웃."""

    def _fake_types(self, sessions):
        import asyncio
        from datetime import datetime, timedelta, timezone
        from enum import Enum

        class Status(Enum):
            PLAYING = 4
            PAUSED = 5

        class Props:
            def __init__(self, title, artist):
                self.title = title
                self.artist = artist

        class Timeline:
            def __init__(self, position_sec, end_sec, age_sec=0):
                self.position = timedelta(seconds=position_sec)
                self.end_time = timedelta(seconds=end_sec)
                self.last_updated_time = (
                    datetime.now(timezone.utc) - timedelta(seconds=age_sec))

        class Playback:
            def __init__(self, status):
                self.playback_status = status

        class Session:
            def __init__(self, title, artist, status, position, end,
                         age=0, app_id="browser", broken=False):
                self._props = Props(title, artist)
                self._timeline = Timeline(position, end, age)
                self._playback = Playback(status)
                self.source_app_user_model_id = app_id
                self._broken = broken

            async def try_get_media_properties_async(self):
                if self._broken:
                    raise RuntimeError("boom")
                return self._props

            def get_timeline_properties(self):
                return self._timeline

            def get_playback_info(self):
                return self._playback

        class Manager:
            def get_sessions(self):
                return sessions

        manager = Manager()

        class ManagerType:
            @staticmethod
            async def request_async():
                return manager

        return ManagerType, Status, Session, manager, asyncio

    def test_native_sessions_converted_with_age_compensation(self):
        import media_session
        manager_type, status, session_cls, manager, asyncio = \
            self._fake_types([])
        sessions = [
            session_cls("Lemon", "Kenshi Yonezu", status.PLAYING,
                        100, 257, age=2, app_id="whale"),
            session_cls("Paused", "A", status.PAUSED, 10, 200, age=30),
            session_cls("", "B", status.PLAYING, 0, 100),
            session_cls("Broken", "C", status.PLAYING, 0, 100,
                        broken=True),
        ]
        manager.get_sessions = lambda: sessions
        returned_manager, result = asyncio.run(
            media_session._read_winrt_sessions(
                manager_type, status))
        self.assertIs(returned_manager, manager)
        self.assertEqual([s.title for s in result], ["Lemon", "Paused"])
        # 재생 중: last_updated 이후 2초만큼 위치 보정
        self.assertGreaterEqual(result[0].position_ms, 101_500)
        self.assertLessEqual(result[0].position_ms, 102_500)
        self.assertEqual(result[0].end_ms, 257_000)
        self.assertEqual(result[0].source_app, "whale")
        self.assertTrue(result[0].playing)
        # 일시정지: 나이 보정 없음
        self.assertEqual(result[1].position_ms, 10_000)
        self.assertFalse(result[1].playing)

    def test_factory_prefers_winrt_and_falls_back_to_powershell(self):
        import media_session
        manager_type, status, _session, _manager, _asyncio = \
            self._fake_types([])
        with mock.patch.object(
                media_session, "_load_winrt_control",
                return_value=(manager_type, status)):
            reader = media_session.create_media_session_reader()
            self.assertIsInstance(
                reader, media_session.WinRTMediaSessionReader)
            self.assertEqual(reader.backend, "winrt")
            reader.close()
        with mock.patch.object(
                media_session, "_load_winrt_control", return_value=None):
            reader = media_session.create_media_session_reader()
            self.assertIsInstance(reader, media_session.MediaSessionReader)
            self.assertEqual(reader.backend, "powershell")
            reader.close()

    def test_native_timeout_backs_off(self):
        import asyncio
        import media_session

        class Status:
            PLAYING = 4

        class ManagerType:
            @staticmethod
            async def request_async():
                await asyncio.sleep(1)

        reader = media_session.WinRTMediaSessionReader(
            ManagerType, Status)
        self.assertIsNone(reader.read_all(timeout_sec=0.01))
        self.assertIn("winrt_timeout", reader.last_error)
        # 백오프 중에는 바로 실패로 돌려준다
        self.assertIsNone(reader.read_all(timeout_sec=0.01))
        reader.close()
        reader.close()

    def test_workflow_bundles_winrt(self):
        workflow = (Path(__file__).resolve().parents[2]
                    / ".github" / "workflows" / "build-pc-exe.yml")
        text = workflow.read_text(encoding="utf-8")
        self.assertIn("winrt-Windows.Media.Control", text)
        self.assertIn("winrt-Windows.Foundation", text)
        self.assertIn("winrt-Windows.Foundation.Collections", text)
        self.assertIn("winrt-Windows.Media", text)
        self.assertIn("winrt-Windows.Storage.Streams", text)
        self.assertIn("--collect-all winrt", text)


class MediaSessionHardeningTest(unittest.TestCase):
    """제미나이 검토 반영: UTF-8 고정, 초기화 1회, 타임아웃, 백오프."""

    def test_powershell_script_utf8_and_init_once(self):
        import media_session
        script = media_session._PS_LOOP_SCRIPT
        self.assertIn("[Console]::OutputEncoding", script)
        self.assertIn("[Console]::InputEncoding", script)
        self.assertIn("UTF8Encoding", script)
        # Add-Type/매니저 초기화는 함수 안에 한 번만 있고 폴링마다 반복 안 함
        self.assertEqual(script.count("Add-Type"), 1)
        self.assertEqual(script.count("RequestAsync"), 1)
        # 루프 진입 전 중복 초기화 금지: 실패 시 5초 대기가 두 번 겹쳐
        # 첫 조회 타임아웃을 다 태운다. 초기화는 첫 요청 때 1회만.
        self.assertNotIn("Initialize-Gsmtc | Out-Null", script)
        # 단계별 stderr 진단: 타임아웃 시 멈춘 단계가 진단에 남는다
        for stage in ("script_start", "init_addtype", "init_type",
                      "init_request", "init_done"):
            self.assertIn(stage, script)
        self.assertIn("gsmtc_stage", script)
        # STA 교착 방지: PowerShell 폴백 상주 호출은 -MTA
        source = Path(media_session.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count('"-MTA"'), 1)
        # 무기한 대기가 없어야 한다 (세션별 타임아웃)
        self.assertNotIn("Wait(-1)", script)
        self.assertIn("Wait($timeoutMs)", script)

    def test_backoff_delay_grows_and_caps(self):
        import media_session
        self.assertEqual(media_session.backoff_delay_sec(0), 0.0)
        self.assertEqual(media_session.backoff_delay_sec(1), 1.0)
        self.assertEqual(media_session.backoff_delay_sec(2), 2.0)
        self.assertEqual(media_session.backoff_delay_sec(3), 4.0)
        self.assertEqual(media_session.backoff_delay_sec(99),
                         media_session.BACKOFF_MAX_SEC)
        self.assertGreater(media_session.FIRST_READ_TIMEOUT_SEC,
                           media_session.DEFAULT_READ_TIMEOUT_SEC)

    def _fake_proc(self, line, delay=0.0):
        import time as time_mod

        class FakeStdin:
            def write(self, _s):
                pass

            def flush(self):
                pass

        class FakeStdout:
            def readline(self):
                if delay:
                    time_mod.sleep(delay)
                return line

        class FakeProc:
            def __init__(self):
                self.stdin = FakeStdin()
                self.stdout = FakeStdout()
                self.terminated = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

        return FakeProc()

    def test_reader_backs_off_after_failure(self):
        from media_session import MediaSessionReader
        reader = MediaSessionReader()
        reader._proc = self._fake_proc("\n")  # 빈 응답 = 조회 실패
        self.assertIsNone(reader.read_all(timeout_sec=1.0))
        self.assertEqual(reader._consecutive_failures, 1)
        # 백오프 중에는 멀쩡한 프로세스가 있어도 새로 조회하지 않는다
        reader._proc = self._fake_proc("[]\n")
        self.assertIsNone(reader.read_all(timeout_sec=1.0))
        # 백오프가 끝나면 다시 조회하고 성공 시 실패 횟수가 초기화된다
        reader._next_attempt_at = 0.0
        self.assertEqual(reader.read_all(timeout_sec=1.0), [])
        self.assertEqual(reader._consecutive_failures, 0)

    def test_reader_first_read_gets_generous_timeout(self):
        # 새로 띄운 프로세스의 첫 조회는 짧은 timeout을 넘겨도 죽이지 않는다
        from media_session import MediaSessionReader
        reader = MediaSessionReader()
        reader._proc = self._fake_proc("[]\n", delay=0.3)
        reader._proc_fresh = True
        self.assertEqual(reader.read_all(timeout_sec=0.05), [])
        self.assertFalse(reader._proc.terminated)
        self.assertEqual(reader.last_error, "")

    def test_script_resets_manager_and_reports_stderr(self):
        import media_session
        script = media_session._PS_LOOP_SCRIPT
        # 초기화 실패와 조회 예외 모두 사유를 stderr로 남기고,
        # 조회 예외에서는 세션 매니저를 버려 다음 조회에서 새로 만든다.
        self.assertIn("[Console]::Error.WriteLine", script)
        self.assertIn("gsmtc_init_failed", script)
        self.assertIn("gsmtc_query_failed", script)
        self.assertGreaterEqual(script.count("$script:SessionManager = $null"), 2)
        # 인라인 -Command에는 실행 정책 우회가 필요 없다.
        source = Path(media_session.__file__).read_text(encoding="utf-8")
        self.assertNotIn("ExecutionPolicy", source)
        self.assertNotIn("stderr=subprocess.DEVNULL", source)

    def test_parse_sessions_json_strips_bom(self):
        from media_session import parse_sessions_json
        self.assertEqual(parse_sessions_json("\ufeff[]"), [])
        sessions = parse_sessions_json(
            '\ufeff[{"title": "Lemon", "artist": "Kenshi Yonezu", '
            '"status": "Playing", "position_ms": 1000}]')
        self.assertEqual([s.title for s in sessions], ["Lemon"])

    def test_empty_line_consecutive_restarts_process(self):
        from media_session import MediaSessionReader
        reader = MediaSessionReader()
        fake = self._fake_proc("\n")  # 빈 줄 = 조회 실패
        reader._proc = fake
        reader._stderr_tail = "gsmtc_query_failed: boom"
        self.assertIsNone(reader.read_all(timeout_sec=1.0))
        self.assertIn("empty_line", reader.last_error)
        self.assertIn("boom", reader.last_error)
        self.assertFalse(fake.terminated)  # 1회는 프로세스 유지
        reader._next_attempt_at = 0.0  # 백오프 건너뜀
        self.assertIsNone(reader.read_all(timeout_sec=1.0))
        # 연속 빈 줄이면 wedged로 보고 버린다 (다음 조회에서 새로 띄움)
        self.assertTrue(fake.terminated)
        self.assertIsNone(reader._proc)

    def test_timeout_and_exit_code_in_last_error(self):
        from media_session import MediaSessionReader
        reader = MediaSessionReader()
        reader._proc = self._fake_proc("[]\n", delay=0.5)
        self.assertIsNone(reader.read_all(timeout_sec=0.05))
        self.assertIn("timeout", reader.last_error)

        class DeadProc:
            def __init__(self):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO("")  # EOF
                self.stderr = io.StringIO()
                self._polls = 0

            def poll(self):
                self._polls += 1
                return None if self._polls == 1 else 3

            def terminate(self):
                pass

        reader = MediaSessionReader()
        reader._proc = DeadProc()
        self.assertIsNone(reader.read_all(timeout_sec=1.0))
        self.assertIn("exit_code", reader.last_error)
        self.assertIn("3", reader.last_error)

    def test_timeout_drains_stderr_before_close(self):
        # 타임아웃 직후 close 전에 stderr 단계 표시를 회수해 진단에 싣는다
        import threading
        import time as time_mod
        from media_session import MediaSessionReader
        reader = MediaSessionReader()
        reader._proc = self._fake_proc("[]\n", delay=0.5)

        def late_stderr():
            time_mod.sleep(0.1)
            reader._stderr_tail = "gsmtc_stage: init_request"

        threading.Thread(target=late_stderr, daemon=True).start()
        self.assertIsNone(reader.read_all(timeout_sec=0.05))
        self.assertIn("timeout", reader.last_error)
        self.assertIn("init_request", reader.last_error)

    def test_close_waits_and_closes_pipes(self):
        from media_session import MediaSessionReader

        class FakeProc:
            def __init__(self):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO()
                self.stderr = io.StringIO()
                self.terminated = False
                self.waited = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                self.waited = True
                return 0

        reader = MediaSessionReader()
        fake = FakeProc()
        reader._proc = fake
        reader.close()
        reader.close()  # 두 번 닫아도 오류 없음
        self.assertTrue(fake.terminated)
        self.assertTrue(fake.waited)
        self.assertTrue(fake.stdin.closed)
        self.assertTrue(fake.stdout.closed)
        self.assertTrue(fake.stderr.closed)


class AutoDetectRegressionTest(unittest.TestCase):
    def test_paused_other_session_does_not_hijack(self):
        import bandi_pc
        # 일시정지된 다른 곡 세션은 무시, 재생 중인 다른 곡은 시작,
        # 같은 곡은 재생/일시정지 모두 반영
        self.assertEqual(bandi_pc.session_action(False, False), "ignore")
        self.assertEqual(bandi_pc.session_action(True, False), "start")
        self.assertEqual(bandi_pc.session_action(False, True), "update")
        self.assertEqual(bandi_pc.session_action(True, True), "update")

    def test_detect_current_skips_bad_title(self):
        titles = [("bad", "", False), ("YELLOW GHOST | YouTube Music", "whale.exe", True)]
        real_parse = detect_mod.parse_window_title

        def flaky(title, proc="", **kwargs):
            if title == "bad":
                raise ValueError("boom")
            return real_parse(title, proc, **kwargs)

        with mock.patch.object(detect_mod, "list_window_titles", return_value=titles), \
                mock.patch.object(detect_mod, "parse_window_title", side_effect=flaky):
            detection = detect_mod.detect_current()
        self.assertIsNotNone(detection)
        self.assertEqual(detection.track.title, "YELLOW GHOST")

    def test_reader_read_times_out_on_hung_process(self):
        import time as time_mod
        from media_session import MediaSessionReader

        class FakeStdin:
            def write(self, _s):
                pass

            def flush(self):
                pass

        class FakeStdout:
            def readline(self):
                time_mod.sleep(2)
                return "{}\n"

        class FakeProc:
            def __init__(self):
                self.stdin = FakeStdin()
                self.stdout = FakeStdout()
                self.terminated = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

        reader = MediaSessionReader()
        fake = FakeProc()
        reader._proc = fake
        started = time_mod.monotonic()
        self.assertIsNone(reader.read(timeout_sec=0.2))
        self.assertLess(time_mod.monotonic() - started, 1.5)
        self.assertTrue(fake.terminated)  # 멈춘 프로세스는 버리고 다음에 새로 띄운다


class AllSessionsTest(unittest.TestCase):
    """포커스 없이 감지 + 정지 시 숨김 관련 회귀 테스트."""

    def _sessions(self, payload):
        from media_session import parse_sessions_json
        return parse_sessions_json(json.dumps(payload))

    def test_parse_sessions_array_and_empty_and_failure(self):
        from media_session import parse_sessions_json
        sessions = self._sessions([
            {"title": "Paused Song", "artist": "A", "status": "Paused",
             "position_ms": 1000, "app_id": "browser"},
            {"title": "Playing Song", "artist": "B", "status": "Playing",
             "position_ms": 2000, "app_id": "browser"},
            {"title": "", "status": "Playing"},
        ])
        self.assertEqual([s.title for s in sessions],
                         ["Paused Song", "Playing Song"])
        self.assertEqual(sessions[1].source_app, "browser")
        # 재생 없음([])과 조회 실패(None)는 구분된다
        self.assertEqual(parse_sessions_json("[]"), [])
        self.assertEqual(parse_sessions_json("{}"), [])
        self.assertIsNone(parse_sessions_json(""))
        self.assertIsNone(parse_sessions_json("not json"))

    def test_background_playing_session_chosen_over_paused_current(self):
        # 포커스된 창의 일시정지 세션이 있어도, 배경에서 재생 중인
        # 세션을 골라야 포커스 없이 감지된다.
        import bandi_pc
        sessions = self._sessions([
            {"title": "Foreground Video", "artist": "", "status": "Paused",
             "position_ms": 0},
            {"title": "YELLOW GHOST", "artist": "Kenshi Yonezu",
             "status": "Playing", "position_ms": 104000},
        ])
        chosen = bandi_pc.choose_media_session(sessions, None)
        self.assertEqual(chosen.title, "YELLOW GHOST")
        self.assertTrue(chosen.playing)

    def test_current_playing_kept_and_paused_same_chosen(self):
        import bandi_pc
        current = core.Track(title="Mine", artist="Me", source="media_session")
        sessions = self._sessions([
            {"title": "Other", "artist": "X", "status": "Playing",
             "position_ms": 0},
            {"title": "Mine", "artist": "Me", "status": "Playing",
             "position_ms": 5000},
        ])
        self.assertEqual(
            bandi_pc.choose_media_session(sessions, current).title, "Mine")
        # 재생 중인 게 없으면 현재 곡의 일시정지 세션을 골라 정지를 반영한다
        paused = self._sessions([
            {"title": "Other", "artist": "X", "status": "Paused",
             "position_ms": 0},
            {"title": "Mine", "artist": "Me", "status": "Paused",
             "position_ms": 5000},
        ])
        chosen = bandi_pc.choose_media_session(paused, current)
        self.assertEqual(chosen.title, "Mine")
        self.assertFalse(chosen.playing)
        # 현재 곡 세션이 아예 없으면 None (사라짐 = 멈춤 판단 재료)
        gone = self._sessions([
            {"title": "Other", "artist": "X", "status": "Paused",
             "position_ms": 0},
        ])
        self.assertIsNone(bandi_pc.choose_media_session(gone, current))
        self.assertIsNone(bandi_pc.choose_media_session([], current))

    def test_youtube_music_title_does_not_resume_after_stop(self):
        # YouTube Music 제목은 멈춰도 그대로라 재개 증거가 못 된다.
        # 이걸로 재개하면 노래를 멈춰도 가사가 계속 나온다.
        import bandi_pc
        self.assertFalse(bandi_pc.title_resume_allowed("youtube_music"))
        self.assertFalse(bandi_pc.title_resume_allowed("youtube"))
        self.assertTrue(bandi_pc.title_resume_allowed("spotify"))
        self.assertTrue(bandi_pc.title_resume_allowed("vlc"))

    def test_window_absence_does_not_hide_browser_track(self):
        # 다른 탭/창을 보면 재생 중이어도 창 제목에서 곡이 사라진다.
        # 부재만으로 숨기면 안 되고, 곡이 끝난 뒤에야 숨긴다.
        import bandi_pc
        end = 180_000
        # 부재 60초여도 곡 중간이면 유지
        self.assertFalse(bandi_pc.absence_should_hide(
            "youtube_music", 60_000, end, absence_sec=60.0))
        self.assertFalse(bandi_pc.absence_should_hide(
            "youtube", 60_000, end, absence_sec=60.0))
        self.assertFalse(bandi_pc.absence_should_hide(
            "media_session", 60_000, end, absence_sec=60.0))
        # 곡 종료 + 여유를 지나면 숨김
        self.assertTrue(bandi_pc.absence_should_hide(
            "youtube_music", end + bandi_pc.ABSENCE_END_GRACE_MS, end,
            absence_sec=120.0))
        # 길이를 모르면 긴 부재 뒤에만 숨김
        self.assertFalse(bandi_pc.absence_should_hide(
            "youtube_music", 60_000, 0, absence_sec=60.0))
        self.assertTrue(bandi_pc.absence_should_hide(
            "youtube_music", 60_000, 0,
            absence_sec=bandi_pc.ABSENCE_UNKNOWN_END_CAP_SEC + 1))
        # 전용 플레이어는 창을 닫으면 재생도 멈추므로 유예 뒤 숨김
        self.assertFalse(bandi_pc.absence_should_hide(
            "spotify", 60_000, end, absence_sec=1.0))
        self.assertTrue(bandi_pc.absence_should_hide(
            "spotify", 60_000, end,
            absence_sec=bandi_pc.ABSENCE_PAUSE_SEC + 1))

    def test_browser_idle_title_does_not_hide(self):
        # 브라우저 홈/대기 제목은 다른 탭 재생과 무관할 수 있다.
        import bandi_pc
        self.assertFalse(bandi_pc.idle_detection_should_hide("youtube_music"))
        self.assertFalse(bandi_pc.idle_detection_should_hide("youtube"))
        self.assertTrue(bandi_pc.idle_detection_should_hide("spotify"))
        # 한쪽 신호가 최근 재생을 확인했으면 다른 쪽 부재로 숨기지 않는다
        self.assertTrue(bandi_pc.playing_signal_fresh(100.0, 103.0))
        self.assertFalse(bandi_pc.playing_signal_fresh(
            100.0, 100.0 + bandi_pc.PLAYING_SIGNAL_FRESH_SEC + 1))
        self.assertFalse(bandi_pc.playing_signal_fresh(0.0, 100.0))

    def test_gsmtc_absent_freezes_clock_before_hide_grace(self):
        # 노래를 멈춰 세션이 사라지면 숨김 유예(10초)를 기다리지 말고
        # 시계부터 멈춰야 자막이 계속 진행되지 않는다.
        import bandi_pc
        # 처음 사라진 순간부터 freeze, 유예가 지나면 hide
        self.assertEqual(
            bandi_pc.gsmtc_absent_action(True, None, False), "freeze")
        self.assertEqual(
            bandi_pc.gsmtc_absent_action(True, 1.0, False), "freeze")
        self.assertEqual(
            bandi_pc.gsmtc_absent_action(
                True, bandi_pc.GSMTC_ABSENT_GRACE_SEC, False), "hide")
        # GSMTC로 본 적 없는 곡(창 제목 폴백)은 판단하지 않는다
        self.assertEqual(
            bandi_pc.gsmtc_absent_action(False, 999.0, False), "ignore")
        # 제목이 재생 증거가 되는 소스가 최근 재생을 확인했으면 건드리지 않는다
        self.assertEqual(
            bandi_pc.gsmtc_absent_action(True, 999.0, True), "ignore")
        # 브라우저 제목은 멈춰도 그대로라 재생 증거가 아니다.
        # (증거로 갱신하면 탭 제목이 남아 있는 한 숨김이 영원히 막힌다)
        self.assertFalse(bandi_pc.title_resume_allowed("youtube_music"))
        self.assertFalse(bandi_pc.title_resume_allowed("youtube"))

    def test_media_diagnosis(self):
        import bandi_pc
        # 조회 실패(None)와 재생 없음([])을 구분해서 보여준다.
        self.assertIn("조회 실패", bandi_pc.media_diagnosis(None))
        # 실패 사유가 있으면 진단에 함께 드러난다.
        self.assertIn("timeout", bandi_pc.media_diagnosis(None, "timeout: 5.0s"))
        self.assertIn("exit_code", bandi_pc.media_diagnosis(None, "exit_code: 3"))
        self.assertIn("세션 없음", bandi_pc.media_diagnosis([]))
        paused = self._sessions([
            {"title": "Mine", "artist": "Me", "status": "Paused",
             "position_ms": 0},
        ])
        self.assertIn("재생 중인 게 없어요", bandi_pc.media_diagnosis(paused))
        playing = self._sessions([
            {"title": "Mine", "artist": "Me", "status": "Playing",
             "position_ms": 0},
        ])
        self.assertIn("재생 중 1개", bandi_pc.media_diagnosis(playing))
        # 일반 YouTube 감지는 기본 꺼짐 (opt-in).
        self.assertFalse(bandi_pc.DEFAULT_CONFIG["detect_youtube"])


class AutostartTrayIconTest(unittest.TestCase):
    def test_defaults_off_and_config_roundtrip(self):
        import bandi_pc
        self.assertFalse(bandi_pc.DEFAULT_CONFIG["autostart"])
        self.assertFalse(bandi_pc.DEFAULT_CONFIG["close_to_tray"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            self.assertFalse(bandi_pc.load_config(path)["autostart"])
            path.write_text(json.dumps(
                {"autostart": True, "close_to_tray": True}), encoding="utf-8")
            config = bandi_pc.load_config(path)
            self.assertTrue(config["autostart"])
            self.assertTrue(config["close_to_tray"])

    def test_autostart_command_quoting(self):
        import bandi_pc
        # exe 빌드: 실행 파일만. 소스 실행: 인터프리터 + 스크립트.
        self.assertEqual(
            bandi_pc.autostart_command(
                r"C:\Users\a b\bandi-gasa-pc.exe", "ignored", True),
            r'"C:\Users\a b\bandi-gasa-pc.exe"')
        self.assertEqual(
            bandi_pc.autostart_command(
                r"C:\Python\pythonw.exe", r"C:\a b\bandi_pc.py", False),
            r'"C:\Python\pythonw.exe" "C:\a b\bandi_pc.py"')

    def test_close_action(self):
        import bandi_pc
        self.assertEqual(bandi_pc.close_action(True, True), "tray")
        # 트레이를 못 만들면 숨긴 뒤 다시 열 방법이 없어 종료로 폴백.
        self.assertEqual(bandi_pc.close_action(True, False), "quit")
        self.assertEqual(bandi_pc.close_action(False, True), "quit")

    def test_icon_generated_at_build_and_workflow(self):
        import bandi_pc
        self.assertEqual(bandi_pc.bundled_icon_path().name, "bandi.ico")
        # .ico 바이너리는 저장소에 넣지 않고 빌드 시 PNG에서 생성한다.
        try:
            import make_icon
        except ImportError:
            make_icon = None
        if make_icon is not None:
            with tempfile.TemporaryDirectory() as tmp:
                icon = make_icon.make_icon(output=Path(tmp) / "bandi.ico")
                # ICO 헤더: reserved(0) + type(1=icon)
                self.assertEqual(icon.read_bytes()[:4], b"\x00\x00\x01\x00")
        workflow = (Path(__file__).resolve().parents[2]
                    / ".github" / "workflows" / "build-pc-exe.yml")
        text = workflow.read_text(encoding="utf-8")
        self.assertIn('"Pillow>=10,<12"', text)
        self.assertIn("python pc/make_icon.py", text)
        self.assertIn("--icon pc/bandi.ico", text)
        self.assertIn('--add-data "pc/bandi.ico;."', text)

    def test_tray_message_command(self):
        import bandi_pc
        self.assertEqual(bandi_pc.tray_message_command(0x0203), "open")
        self.assertEqual(bandi_pc.tray_message_command(0x0205), "menu")
        self.assertIsNone(bandi_pc.tray_message_command(0x0201))

    def test_clamp_overlay_position_virtual_screen(self):
        import bandi_pc
        # 주 모니터(1920x1080) 오른쪽에 보조 모니터가 있는 듀얼 구성:
        # 가상 화면 너비 3840이면 옆 모니터 위치가 그대로 유지돼야 한다.
        self.assertEqual(
            bandi_pc.clamp_overlay_position(
                2500, 1000, 1000, 80, 3840, 1080, 0, 0),
            (2500, 1000))
        # 보조 모니터가 왼쪽이면 origin이 음수다.
        self.assertEqual(
            bandi_pc.clamp_overlay_position(
                -1500, 1000, 1000, 80, 3840, 1080, -1920, 0),
            (-1500, 1000))
        # 가상 화면 밖으로 나가면 경계에서 멈춘다.
        self.assertEqual(
            bandi_pc.clamp_overlay_position(
                9999, 9999, 1000, 80, 3840, 1080, -1920, 0),
            (920, 1080))
        self.assertEqual(
            bandi_pc.clamp_overlay_position(
                -9999, -9999, 1000, 80, 3840, 1080, -1920, 0),
            (-1920, 80))
        # origin 기본값(단일 모니터)은 기존 동작과 같다.
        self.assertEqual(
            bandi_pc.clamp_overlay_position(-10, 9999, 1000, 80, 1920, 1080),
            (0, 1080))

    def test_ai_studio_api_key_url(self):
        import bandi_pc
        self.assertEqual(bandi_pc.AI_STUDIO_API_KEY_URL,
                         "https://aistudio.google.com/apikey")
