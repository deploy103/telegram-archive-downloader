$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

$PythonArgs = @("-3.12")
try {
    & py @PythonArgs -c "import sys; print(sys.version)"
} catch {
    throw "Python 3.12가 필요합니다. https://www.python.org/downloads/ 에서 설치해 주세요."
}

& py @PythonArgs -m pip install -r requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw "빌드 의존성 설치에 실패했습니다." }

& py @PythonArgs -m PyInstaller --noconfirm --clean --onefile --console `
    --name telegram_archive_downloader telegram_archive_downloader.py
if ($LASTEXITCODE -ne 0) { throw "다운로더 EXE 빌드에 실패했습니다." }

& py @PythonArgs -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name TelegramArchiveDownloader telegram_archive_gui.py
if ($LASTEXITCODE -ne 0) { throw "GUI EXE 빌드에 실패했습니다." }

$PackageDir = Join-Path $ProjectDir "dist\TelegramArchiveDownloader-package"
New-Item -ItemType Directory -Force -Path $PackageDir | Out-Null
Copy-Item "dist\TelegramArchiveDownloader.exe" $PackageDir -Force
Copy-Item "dist\telegram_archive_downloader.exe" $PackageDir -Force

Write-Host ""
Write-Host "빌드 완료: $PackageDir\TelegramArchiveDownloader.exe"
Write-Host "두 EXE는 항상 같은 폴더에 두세요. 사용자는 TelegramArchiveDownloader.exe만 실행하면 됩니다."
