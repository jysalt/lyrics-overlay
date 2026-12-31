# 반디가사 — 실시간 가사·구어체 번역 자막 띠 앱 (`com.lyric.subtitle`)

유튜브 뮤직 등 안드로이드에서 현재 재생 중인 곡을 감지해, 모든 앱 위에 **불투명 검은 자막 띠(원문 1줄 + 구어체 한국어 번역 1줄 + 선택형 한글 발음 1줄)**를 띄우는 Kotlin Android 앱입니다.

## 변경 이력
- **v1.4.0**: 원문/번역/발음 글자 색 프리셋 선택 추가, 번역 말투 변경 기능 제거(곡 분위기에 맞는 구어체 하나로 고정), PC 버전(`pc/`, Windows 창 제목 감지 + 수동 입력, LRCLIB + Gemini, 하단 자막 오버레이) 추가
- **v1.3.0**: LRCLIB 비JSON 응답 크래시 방지, 곡/설정 변경 시 네트워크 호출 취소 + 옛 결과 가드, 폴링 중복·불필요한 재렌더 제거, 부분 번역 캐시 금지, 오버레이 화면 밖 이탈 방지, 권한 상태 자동 새로고침, 슬라이더 저장 시점 개선, LRC `[offset:]` 반영, API 키 교체 시 재번역, 배경/글자 불투명도 분리 + 3줄 위계(원문 크게·번역·발음 순) + 둥근 모서리 확대

## 포함된 교차 검수 수정 사항
- **Gemini 기본 모델 교체**: `gemini-3.5-flash-lite` 기본값 + 구버전(`1.x`, `2.0`, `2.5`) 자동 마이그레이션 + `thinkingConfig.thinkingLevel: "MINIMAL"` + `responseSchema` `{id, ko, pron}` + `x-goog-api-key` 헤더 전송
- **Android 12+ 터치 통과**: 잠금 시 `FLAG_NOT_TOUCHABLE` + `LayoutParams.alpha = 0.8f`, 잠금 해제(드래그 중) 시 `1.0f`
- **Android 14/15 Foreground Service**: `specialUse` 타입 + `FOREGROUND_SERVICE_SPECIAL_USE` + `PROPERTY_SPECIAL_USE_FGS_SUBTYPE`
- **Gradle / GitHub Actions**: `gradle.properties` (`android.useAndroidX=true`), AGP `8.13.0`, Gradle `8.13`, Kotlin `2.1.21` + `org.jetbrains.kotlin.plugin.compose`, `gradle/actions/setup-gradle@v4`
- **Compose 생명주기 수정**: `activity?.lifecycleScope?.launch` 대신 `rememberCoroutineScope().launch`
- **백업 제외**: `backup_rules.xml`, `data_extraction_rules.xml`에서 `datastore/` 및 `lyrics_cache/` 제외

## GitHub Actions APK 빌드 방법
1. 이 `project/` 폴더의 내용을 GitHub 저장소(루트)에 push합니다.
2. 저장소 **Actions** 탭에서 `Build Android APK`가 자동 실행됩니다.
3. 완료 후 `lyrics-overlay-debug-apk` 아티팩트를 내려받아 설치합니다.

## 갤럭시 S25 Ultra 설치 참고
- 직접 설치 APK의 경우 `설정 → 애플리케이션 → 반디가사 → ⋮ → 제한된 설정 허용`을 켜야 알림 접근 권한이 열릴 수 있습니다.
- `보안 위험 자동 차단`이 켜져 있으면 임시 해제 후 설치해야 할 수 있습니다.
