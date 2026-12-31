# 반디가사 PC — Windows 데스크톱 자막 오버레이

Android 반디가사의 PC 버전입니다. Windows에서 재생 중인 곡을 감지해
화면 하단에 **항상 위 자막 띠(원문 + 구어체 한국어 번역 + 선택형 한글 발음)**를 띄웁니다.

- 가사: [LRCLIB](https://lrclib.net) 싱크 가사 (`/api/get` → `/api/search` 폴백)
- 번역: Gemini (`gemini-3.5-flash-lite` 기본, 곡 분위기에 맞는 자연스러운 구어체로 고정)
- **표준 라이브러리만 사용**합니다. `pip install` 할 것이 없습니다.
  (tkinter GUI + urllib 네트워크 + ctypes Win32 호출)

## 실행법 (Windows)

1. [python.org](https://www.python.org/downloads/)에서 **Python 3.10 이상** 설치
   - 설치 화면에서 **"Add python.exe to PATH"** 체크 (tkinter는 기본 포함)
2. 이 `pc/` 폴더에서 둘 중 하나:
   - `run.bat` 더블클릭
   - 또는 PowerShell/명령 프롬프트에서:
     ```powershell
     cd pc
     python bandi_pc.py
     ```
     콘솔 창 없이 실행하려면 `pythonw bandi_pc.py`

## API 키 설정 (번역용, 선택)

키가 없으면 **원문 가사만** 표시됩니다. 번역하려면
[Google AI Studio](https://aistudio.google.com/apikey)에서 키를 발급받아:

- **방법 1 (권장)**: 환경변수 `GEMINI_API_KEY` 설정
  ```powershell
  setx GEMINI_API_KEY "발급받은키"
  ```
  (설정 후 앱을 다시 실행하세요. 환경변수가 설정 파일보다 우선합니다.)
- **방법 2**: 앱 제어 창의 "Gemini 번역" 칸에 키 입력 → "API 키/모델 저장하고 다시 번역"
  - 키는 이 PC의 `C:\Users\<사용자>\.bandi-gasa-pc\config.json`에 평문 저장됩니다.
    공용 PC에서는 환경변수 방식을 쓰세요.

모델명은 제어 창에서 바꿀 수 있고, 구버전(`gemini-1.x/2.0/2.5`)을 넣으면
기본 모델로 자동 교체됩니다. 번역이 실패하면 예비 모델로 자동 재시도합니다.

## 현재 곡 감지 방식

Windows Media Session(WinRT) API는 외부 패키지(winsdk)가 필요해,
**Win32 창 제목 감지**를 씁니다 (ctypes, 설치 불필요). 1.5초마다 창 제목을 읽어:

| 소스 | 창 제목 규칙 | 비고 |
|---|---|---|
| Spotify 데스크톱 앱 | 재생 중 `아티스트 - 곡`, 일시정지 시 `Spotify` | 일시정지/재개 감지 가능 |
| YouTube Music | `제목 - YouTube Music` | |
| VLC | `제목 - VLC media player` | 파일 확장자/언더스코어 정리 |
| foobar2000 / MusicBee / AIMP | `아티스트 - 곡` | 프로세스명으로 구분 |

여러 창이 있으면 **지금 보고 있는(포그라운드) 창의 재생 곡**을 우선합니다.
감지가 안 되는 플레이어(예: 멜론/지니 PC 앱, 브라우저의 다른 사이트)는
제어 창에서 **아티스트/곡 제목을 수동 입력**하면 됩니다.

## 조작법

자막 띠는 **곡이 감지될 때만** 표시되고, 감지되지 않으면 숨겨집니다
(수동 입력 곡도 표시). 글씨체는 도트(픽셀) 글씨체(돋움체 우선)를 씁니다.
자막 띠는 마우스로 **드래그**해 옮길 수 있고 위치가 저장됩니다.
단축키는 제어 창에 포커스가 있을 때 동작합니다 (입력 칸 입력 중에는 제외).

| 키 / 버튼 | 동작 |
|---|---|
| `Space` | 시계 일시정지/재개 |
| `R` | 처음부터 (0초로) |
| `[` / `]` | 싱크 보정 ∓0.5초 (`]` = 가사 앞당김) |
| `P` | 한글 발음 표시 토글 |
| `T` | 클릭 통과 토글 (켜면 자막 띠 드래그 불가, 클릭이 아래 창으로 통과) |
| `H` | 자막 띠 표시/숨기기 |
| `-` / `+` | 글자 크기 줄이기/키우기 (10~32, 기본 16) |

제어 창에서 추가로: 위치 이동(`1:23` 형식), 가사 다시 불러오기,
원문/번역/발음 **글자 색 프리셋**(각각 선택), 글자 크기, 배경 투명도,
자동 감지 켜기/끄기를 조절할 수 있습니다. 설정은 자동 저장됩니다.

## 재생 위치 추정과 한계 (중요)

Windows 미디어 세션(GSMTC)으로 **실제 재생 위치**를 2초마다 읽어
자동으로 싱크를 맞춥니다. 곡 중간에 켜도, 탐색(seek)해도, 일시정지해도
위치가 교정됩니다. GSMTC를 못 읽는 환경에서는 창 제목 감지 + 경과 시간
추정으로 폴백하며, 그 경우 곡 중간 시작 시 싱크가 어긋날 수 있습니다.
수동 보정은 큰 버튼(-5/-1/+1/+5초), `[` `]`, `N`(다음 줄 시작에 맞추기)으로
할 수 있습니다.

## 파일 구성

| 파일 | 역할 |
|---|---|
| `bandi_pc.py` | 진입점, 제어 창 + 자막 오버레이 (tkinter) |
| `lyrics_core.py` | LRC 파싱, LRCLIB 조회, Gemini 번역, 캐시, 재생 시계 |
| `detect.py` | Win32 창 제목 감지/파싱 (비Windows에서는 수동 모드 폴백) |
| `run.bat` | Windows 더블클릭 실행 |
| `tests/test_core.py` | 단위 테스트 (네트워크 목 사용, 오프라인 가능) |

설정/캐시는 `~/.bandi-gasa-pc/`(`config.json`, `cache/`)에 저장됩니다.
같은 곡을 다시 재생하면 캐시에서 즉시 표시되고, 부분 번역은 캐시하지 않아
다음 재생 때 재시도합니다.

## 개발/검증

```bash
python -m py_compile bandi_pc.py lyrics_core.py detect.py
python -m unittest discover -s tests -v
python bandi_pc.py --self-check   # 플랫폼/자동 감지 가능 여부 확인
```

Linux/macOS에서도 실행은 되지만 자동 감지와 클릭 통과는 Windows 전용이라
수동 입력 모드로 동작합니다.
