# Optional: let THIS PC fetch PSX data and publish it to your GitHub portal every hour.
# Use it if the GitHub run shows "PSX is not reachable" (PSX blocking GitHub's servers).
$ErrorActionPreference = "Stop"
Write-Host "`n=== KSE-100 portal: PC sync setup ===`n" -ForegroundColor Cyan
$base = Join-Path $env:USERPROFILE "Documents\KSE100 Tracker"
New-Item -ItemType Directory -Force -Path $base | Out-Null

function Need($cmd, $wingetId) {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        Write-Host "Installing $wingetId ..." -ForegroundColor Yellow
        winget install -e --id $wingetId --scope user --accept-package-agreements --accept-source-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path","User") + ";" + [Environment]::GetEnvironmentVariable("Path","Machine")
    }
}
Need git "Git.Git"
Need gh "GitHub.cli"
try { & py -3 --version | Out-Null } catch { Need py "Python.Python.3.12" }
if (-not (Test-Path "C:\Program Files\Tesseract-OCR\tesseract.exe")) {
    Write-Host "Installing Tesseract OCR (for scanned PDFs)..." -ForegroundColor Yellow
    winget install -e --id UB-Mannheim.TesseractOCR --accept-package-agreements --accept-source-agreements
}

Write-Host "`nSign in to GitHub in the browser window that opens..." -ForegroundColor Cyan
gh auth status 2>$null; if ($LASTEXITCODE -ne 0) { gh auth login --web --git-protocol https }
gh auth setup-git

$repo = Read-Host "Your portal repository (for example yourname/kse100-portal)"
$dir = Join-Path $base "portal-repo"
if (-not (Test-Path $dir)) { gh repo clone $repo $dir }
& py -3 -m pip install --user -q -r (Join-Path $dir "requirements.txt")

$sync = Join-Path $dir "pc-sync\sync.ps1"
$action   = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$sync`" -Repo `"$dir`""
$trigger  = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddHours(9) -RepetitionInterval (New-TimeSpan -Hours 1)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 4)
Register-ScheduledTask -TaskName "KSE100 Portal Sync" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Hourly sync scheduled. Running the first sync now (20-40 minutes)..." -ForegroundColor Green
& powershell -NoProfile -ExecutionPolicy Bypass -File $sync -Repo $dir
Read-Host "Done. Press Enter to close"
