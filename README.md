# Telegram Archive Downloader

Telegram 채널의 사진, 동영상, 문서 등 미디어 파일을 Windows GUI 또는 명령줄로 내려받는 도구입니다. 중단된 파일은 이어받고, 완료 내역은 SQLite 매니페스트에 기록하므로 같은 저장 폴더에서 다시 실행하면 이미 받은 파일을 건너뜁니다.

> [!IMPORTANT]
> Telegram `API hash`와 `*.session` 파일은 비밀번호처럼 취급하세요. 저장소, 메신저, 공개 클라우드에 올리지 마세요.

## Windows에서 가장 쉽게 사용하기

Python을 설치할 필요가 없습니다.

1. GitHub의 [Releases](../../releases/latest) 페이지를 엽니다.
2. Assets에서 아래 **두 EXE를 모두** 같은 폴더에 다운로드합니다.
   - `TelegramArchiveDownloader.exe` — 화면에 표시되는 GUI
   - `telegram_archive_downloader.exe` — 실제 다운로드를 처리하는 필수 프로그램
3. 아래 안내대로 Telegram API ID와 API hash를 발급합니다.
4. 두 EXE가 있는 폴더에 `.env` 파일을 만들고 발급 정보를 입력합니다.
5. `TelegramArchiveDownloader.exe`를 실행합니다.

Windows가 처음 실행할 때 SmartScreen 경고를 표시할 수 있습니다. 소스에서 직접 빌드하거나, 출처를 확인한 뒤 **추가 정보 → 실행**을 선택하세요. 이 프로그램은 코드 서명 인증서로 서명되어 있지 않습니다.

## Telegram API ID와 API hash 발급하기

1. 브라우저에서 [my.telegram.org](https://my.telegram.org/)에 접속합니다.
2. Telegram 계정의 전화번호를 국가번호와 함께 입력합니다. 예: `+821012345678`
3. Telegram 앱으로 도착한 인증 코드를 입력합니다.
4. **API development tools**를 선택합니다.
5. 앱 정보를 입력합니다.
   - App title: 원하는 이름 (예: `Telegram Archive Downloader`)
   - Short name: 영문/숫자 이름 (예: `archive_downloader`)
   - Platform: `Desktop`
6. 생성된 `App api_id`와 `App api_hash`를 복사합니다.

이 값은 Telegram 봇 토큰과 다릅니다. 봇을 만드는 BotFather가 아니라 `my.telegram.org`에서 발급해야 합니다.

## `.env` 파일 만들기

메모장을 열고 아래 내용을 붙여 넣은 뒤 실제 값으로 바꿉니다.

```dotenv
TELEGRAM_API_ID=12345678
TELEGRAM_API_HASH=0123456789abcdef0123456789abcdef
TELEGRAM_CHANNEL=@channel_name
```

파일을 EXE 두 개와 같은 폴더에 정확히 `.env`라는 이름으로 저장합니다. 메모장의 **파일 형식**을 `모든 파일`로 선택해야 `.env.txt`가 되지 않습니다.

채널 값에는 다음 중 하나를 사용할 수 있습니다.

- 공개 채널 사용자명: `@channel_name`
- 초대 링크: `https://t.me/+...`
- 현재 로그인 세션이 이미 접근한 채널의 숫자 ID

## 최초 로그인과 다운로드

1. `TelegramArchiveDownloader.exe`를 실행합니다.
2. 채널과 저장 폴더를 확인합니다.
3. 로그인 세션은 기본값인 `.telegram_sessions/default`를 그대로 사용할 수 있습니다.
4. **전체 다운로드 시작**을 누릅니다.
5. 첫 실행 시 백그라운드 창의 안내에 따라 전화번호, Telegram 인증 코드, 필요하면 2단계 인증 비밀번호를 입력합니다.

현재 GUI는 백그라운드 프로세스의 입력 창을 숨기므로, 새 계정의 최초 인증이 필요하면 아래의 명령줄 로그인을 먼저 실행하는 편이 확실합니다.

```powershell
.\telegram_archive_downloader.exe login
```

로그인이 끝나면 창을 닫고 GUI를 다시 실행하세요. 생성된 `*.session` 파일은 계정 로그인 권한을 담고 있으므로 외부에 공유하지 마세요.

기본 설정은 모든 파일을 선택한 폴더 한 곳에 저장하고, 오래된 게시물부터 3개씩 동시에 받습니다. 같은 제목의 파일은 메시지 ID를 덧붙여 덮어쓰지 않습니다. Telegram이 flood-wait를 알리면 동시 다운로드 수를 1로 낮추세요.

중단하거나 PC를 재시작한 뒤에도 같은 저장 폴더로 다시 시작하면 `*.part` 파일을 이어받고 완료된 파일은 건너뜁니다. 로그는 저장 폴더의 `telegram_downloader.log`에서 확인할 수 있습니다.

## 소스 코드로 실행하기

Python 3.12 이상을 권장합니다.

```bash
python -m venv .venv
# Windows: .venv\Scripts\python -m pip install -r requirements.txt
# macOS/Linux: .venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

GUI 실행:

```bash
python telegram_archive_gui.py
```

로그인 및 다운로드:

```bash
python telegram_archive_downloader.py login
python telegram_archive_downloader.py pull --output downloads --flat --oldest-first
```

10개만 시험하려면 `pull` 명령에 `--limit 10`을 추가합니다. 내려받기 전 목록만 수집하려면 `scan`, 현황을 확인하려면 `status --output downloads`를 사용합니다.

## Windows EXE 직접 빌드하기

Python 3.12가 설치된 Windows PowerShell에서 실행합니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\build_windows.ps1
```

결과는 `dist\TelegramArchiveDownloader-package\`에 생성됩니다. 폴더 안의 두 EXE를 항상 함께 보관하세요. `.env`와 `*.session`은 보안을 위해 빌드 결과에 포함되지 않습니다.

## 테스트

```bash
python -m unittest discover -v
```

## 보안 및 데이터 파일

다음 파일은 `.gitignore`로 제외됩니다.

- `.env`, `*.session`: API 비밀값 및 Telegram 로그인 세션
- `downloads/`, `*.part`, `*.sqlite3`, `*.log`: 다운로드 및 실행 데이터
- `.venv/`, `build/`, `dist/`, `*.spec`: 로컬 환경과 빌드 산출물

## 라이선스

[MIT License](LICENSE)
