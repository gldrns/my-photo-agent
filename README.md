# 📷 포토고 (PhotoGo)

사진 폴더에 있는 사진과 영상을 AI가 보고 **날짜별로 분류하고, 코멘트를 달고, 베스트컷을 골라주는** 개인용 도구입니다.

| 넣는 것 | 나오는 것 |
|---|---|
| 사진·영상이 있는 폴더 (휴대폰 사진, 클라우드 동기화 폴더 등) | 날짜 폴더 |
| | 찍은 사진의 분류 폴더 (그날 사진에 맞게: 음식, 풍경, 인물 …) |
| | `메모.txt` — 오늘의 한줄 코멘트, 폴더별로 어떤 사진이 들어가는지, 사진마다 한줄 코멘트 |
| | `베스트컷/` — 그날 가장 잘 나온 사진 |

```
사진폴더_포토고/
└── 2026-12-11/
    ├── 바다·해변/
    ├── 음식/
    ├── 베스트컷/
    └── 메모.txt
```

원본 사진은 건드리지 않고 **복사**만 합니다.

두 가지 방법으로 쓸 수 있습니다.

| | A. Claude Code (추천) | B. 로컬 AI (Ollama) |
|---|---|---|
| 필요한 것 | Claude Pro 이상 + Claude 데스크톱 앱 | Ollama + 3.4GB 모델 |
| 비용 | 요금제 안에서 (API 키 불필요) | 무료 |
| 품질 | 좋음, 폴더도 그날에 맞게 정함 | 보통, 정해진 7개 폴더 |
| 사용 | `/photogo` 라고 말하기 | 터미널 명령어 |

---

## A. Claude Code로 쓰기 (추천)

### 1. 준비 (처음 한 번)

1. **Python 설치**: https://www.python.org/downloads/
   설치 첫 화면에서 **"Add Python to PATH"를 꼭 체크**하세요.

2. **포토고 내려받기**: 이 페이지 위쪽의 초록색 **Code → Download ZIP**을 누르고 압축을 원하는 곳에 풉니다.
   (Git이 있다면 `git clone https://github.com/gldrns/my-photo-agent.git`)

3. **설치**: 압축을 푼 `my-photo-agent` 폴더에서 PowerShell을 열고 실행합니다.
   (폴더 빈 곳에서 Shift + 마우스 오른쪽 → "여기에 PowerShell 창 열기")

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\install-skill.ps1
   ```

   Python 패키지를 설치하고 Claude Code에 `/photogo` 스킬을 등록합니다.
   설치한 뒤에 `my-photo-agent` 폴더를 옮겼다면 이 명령을 다시 실행하세요.

### 2. 사용

Claude 데스크톱 앱의 **Code** 탭에서:

```
/photogo
```

- **처음**: 정리할 사진 폴더, 결과 폴더, 베스트컷 개수를 대화로 정하면 바로 정리를 시작합니다.
- **그다음부터**: `/photogo`만 입력하면 **아직 정리하지 않은 날짜**의 사진만 정리합니다.
- "어제 사진 다시 정리해줘", "12월 11일 사진 정리해줘"처럼 날짜를 말해도 됩니다.
- **폴더 바꾸기**: "포토고 사진 폴더 바꿔줘".

### 어떻게 동작하나요?

1. `photogo_claude.py prepare` — 새 사진을 찾아 작은 썸네일로 만들고, **9장씩 한 장의 모음 이미지**로 합칩니다 (Pro 사용량 절약).
2. Claude가 모음 이미지를 보고 분류 폴더·코멘트·베스트컷·오늘의 한줄을 정해 `data\.run\plan.json`에 씁니다.
3. `photogo_claude.py apply` — 계획대로 날짜 폴더, 분류 폴더, 베스트컷, 메모.txt를 만듭니다.

사진이 많으면(하루 수백 장) Pro 사용 한도에 걸릴 수 있습니다. 150개가 넘으면 Claude가 날짜를 나눠서 할지 먼저 물어봅니다.

### 영상

영상 미리보기를 만들려면 ffmpeg가 필요합니다. 없으면 영상은 파일명과 시각으로만 분류됩니다.

```powershell
winget install --id Gyan.FFmpeg -e
```

---

## B. 로컬 AI(Ollama)로 쓰기

Claude 없이 내 PC의 무료 AI 모델로 돌립니다. 사진이 외부로 나가지 않습니다.

```powershell
pip install -r requirements.txt
```

```powershell
winget install --id Ollama.Ollama -e
```

```powershell
ollama pull gemma3:4b
```

```powershell
# 오늘 찍은 사진만 정리 (Ollama 앱이 켜져 있어야 함)
python photogo.py "<사진 폴더>" --date today

# 폴더 안의 모든 날짜, 베스트컷 5장, 결과 폴더 지정
python photogo.py "<사진 폴더>" --best 5 -o "<결과 폴더>"
```

| 옵션 | 설명 |
|---|---|
| `-d, --date` | `YYYY-MM-DD` 또는 `today`. 생략하면 폴더 안의 모든 날짜 |
| `-o, --output` | 결과 폴더 (기본 `./output`) |
| `--best` | 베스트컷 최대 개수 (기본 3) |
| `-m, --model` | Ollama 모델 이름 (기본 `gemma3:4b`) |
| `--dry-run` | AI 없이 폴더/메모 생성만 테스트 |

GTX 1050 Ti 기준 사진 한 장에 약 15초가 걸립니다. 분류 폴더는 `photogo.py`의 `CATEGORIES`에서 바꿀 수 있습니다.

---

## 메모.txt 예시

```
📷 포토고 — 2026년 12월 11일
========================================
오늘의 한줄: 동굴에서 바다, 별밤까지 자연을 한 바퀴 돈 하루
사진 9장 · 영상 1개

■ 폴더 안내
  [바다·해변] (4개) — 해변, 바위섬, 바닷속처럼 바다가 주인공인 사진
  [동굴·산] (3개) — 동굴, 산비탈, 밤하늘 캠핑처럼 육지 자연 풍경
  [스크린샷·기타] (3개) — 화면 캡처, 단색·테스트 화면 등 기록용 파일
  [베스트컷] (3개) — 오늘 가장 잘 나온 사진

■ 베스트컷
  ★ img1.jpg — 달리는 사람과 바위섬이 물에 그대로 비친, 구도와 빛이 가장 좋은 컷
  ★ img13.jpg — 은하수와 텐트 불빛의 대비가 인상적인 밤 풍경

■ 바다·해변
  🖼 12:34 img100.jpg — 동굴 액자 너머로 펼쳐진 황금빛 해변
  ...
```

## 구조

- `photogo.py` — 사진 수집·썸네일·출력 공통 코드 + 로컬 AI(Ollama) 실행
- `photogo_claude.py` — Claude Code용 도우미 (`config` / `show` / `prepare` / `apply`)
- `skill/SKILL.md` — `/photogo` 스킬 (설치할 때 프로젝트 경로가 자동으로 들어감)
- `scripts/install-skill.ps1` — 패키지 설치 + 스킬 등록
- `data/` — 내 설정과 작업 파일 (`.gitignore`에 들어 있어 커밋되지 않음)
