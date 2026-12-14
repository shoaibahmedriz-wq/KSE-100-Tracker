param([string]$Repo)
$env:Path = [Environment]::GetEnvironmentVariable("Path","User") + ";" + [Environment]::GetEnvironmentVariable("Path","Machine") + ";C:\Program Files\Tesseract-OCR"
Set-Location $Repo
git pull --rebase -X theirs -q
& py -3 scraper/kse100_tracker.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }      # PSX unreachable: publish nothing
git add data/state.json docs/data
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -q -m ("PC data update " + (Get-Date -Format "yyyy-MM-dd HH:mm"))
    git pull --rebase -X theirs -q
    git push -q
}
