# Builds PBI Assistant. Run it from the exe\ folder.
#
#   .\build.ps1                 # one-folder build  -> ..\dist\exe\PBI_Assistant\PBI_Assistant.exe (fast start)
#   .\build.ps1 -OneFile        # single exe        -> ..\dist\exe\onefile\PBI_Assistant.exe (slower start: unpacks itself)
#   .\build.ps1 -Venv C:\path\to\venv -Claude C:\path\to\claude.exe
#
# The agents kit in .\kit (.claude, CLAUDE.md, tools) is bundled INSIDE the build. At start the app
# installs it to %APPDATA%\gen_bi (hidden, read-only) and restores it if someone changed it.
# claude.exe is never inside the exe. By default it is copied NEXT to it (-NoClaude: do not copy it).
# The report panel visual (..\visual) is packaged with npm into ..\dist\visual\PBI_Assistant.pbiviz,
# and a copy is put next to the exe (-SkipVisual: skip).
#
# -Venv   Python virtual environment to use (default: .\.venv, created with the python on PATH if missing)
# -Kit    refresh .\kit\.claude and .\kit\CLAUDE.md from this folder before building
# -Tools  refresh .\kit\tools from this toolkit tools folder (backup_pbip.py, check_pbip.py, ...)
# -Claude claude.exe to copy next to the built exe (default: the installed claude.exe)
param(
    [string]$Venv = "",
    [string]$Kit = "",
    [string]$Tools = "",
    [string]$Claude = "",
    [switch]$OneFile,
    [switch]$SkipVisual,
    [switch]$NoClaude
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$root = Split-Path $PSScriptRoot -Parent
$kitDir = Join-Path $PSScriptRoot "kit"

# Python: the given venv, else .\.venv
if (-not $Venv) { $Venv = Join-Path $PSScriptRoot ".venv" }
$py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "Creating the virtual environment $Venv ..."
    & python -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create the venv: install Python 3.11+ (64-bit) and put it on PATH." }
}

if ($Kit) {
    if (Test-Path "$kitDir\.claude") { Remove-Item "$kitDir\.claude" -Recurse -Force }
    Copy-Item (Join-Path $Kit ".claude") $kitDir -Recurse -Force
    if (Test-Path (Join-Path $Kit "CLAUDE.md")) { Copy-Item (Join-Path $Kit "CLAUDE.md") $kitDir -Force }
}
if ($Tools) {
    if (Test-Path "$kitDir\tools") { Remove-Item "$kitDir\tools" -Recurse -Force }
    New-Item -ItemType Directory -Force "$kitDir\tools" | Out-Null
    Copy-Item (Join-Path $Tools "*") "$kitDir\tools" -Recurse -Force -Exclude "__pycache__"
}
# Embedded Python for the toolkit scripts (so user PCs need no Python install). Downloaded once.
$pyVer = "3.13.0"
if (-not (Test-Path "$kitDir\python\py.exe")) {
    $zip = Join-Path $PSScriptRoot "build\python-$pyVer-embed-amd64.zip"
    New-Item -ItemType Directory -Force (Split-Path $zip) | Out-Null
    if (-not (Test-Path $zip)) {
        Write-Host "Downloading embedded Python $pyVer..."
        Invoke-WebRequest "https://www.python.org/ftp/python/$pyVer/python-$pyVer-embed-amd64.zip" -OutFile $zip
    }
    Expand-Archive $zip "$kitDir\python" -Force
    Copy-Item "$kitDir\python\python.exe" "$kitDir\python\py.exe" -Force
}
if (-not (Test-Path "$kitDir\.claude")) { throw "kit\.claude is missing: run with -Kit <folder holding .claude>" }
if (-not (Get-ChildItem "$kitDir\tools" -Filter *.py -ErrorAction SilentlyContinue)) {
    Write-Warning "kit\tools has no scripts: commands that run 'py tools/...' will fail. Use -Tools <toolkit tools folder>."
}

& $py -m pip install -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

if ($OneFile) {
    $env:ONEFILE = "1"
    $dist = Join-Path $root "dist\exe\onefile"
    $out = $dist
} else {
    $env:ONEFILE = "0"
    $dist = Join-Path $root "dist\exe"
    $out = Join-Path $dist "PBI_Assistant"
}
& $py -m PyInstaller --noconfirm --clean --distpath $dist --workpath (Join-Path $PSScriptRoot "build") PBI_Assistant.spec
$pyiExit = $LASTEXITCODE
Remove-Item Env:ONEFILE
if ($pyiExit -ne 0) { throw "PyInstaller failed" }

# claude.exe next to the app: -Claude, else the installed one (PATH, then ~\.local\bin)
$claudeNote = ""
if (-not $NoClaude) {
    if (-not $Claude) {
        $cmd = Get-Command claude.exe -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { $Claude = $cmd.Source }
        elseif (Test-Path "$env:USERPROFILE\.local\bin\claude.exe") { $Claude = "$env:USERPROFILE\.local\bin\claude.exe" }
    }
    if ($Claude -and (Test-Path $Claude)) {
        Copy-Item $Claude (Join-Path $out "claude.exe") -Force
        Write-Host "Copied claude.exe from $Claude"
        $claudeNote = " + claude.exe"
    } else {
        Write-Warning "claude.exe not found: the app will look for an installed Claude Code (PATH or ~\.local\bin)."
    }
}

# Power BI report panel visual (..\visual) -> ..\dist\visual\PBI_Assistant.pbiviz + a copy next to the exe. Needs Node.js (npm).
$vizNote = ""
if (-not $SkipVisual) {
    $vizDir = Join-Path $root "visual"
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        Push-Location $vizDir
        try {
            if (-not (Test-Path "node_modules")) { & npm ci --no-audit --no-fund; if ($LASTEXITCODE -ne 0) { throw "npm ci failed" } }
            & npx pbiviz package
            if ($LASTEXITCODE -ne 0) { throw "pbiviz package failed" }
        } finally { Pop-Location }
        $viz = Get-ChildItem (Join-Path $vizDir "dist") -Filter *.pbiviz | Sort-Object LastWriteTime | Select-Object -Last 1
        $vizOut = Join-Path $root "dist\visual"
        New-Item -ItemType Directory -Force $vizOut | Out-Null
        Copy-Item $viz.FullName (Join-Path $vizOut "PBI_Assistant.pbiviz") -Force
        Copy-Item $viz.FullName (Join-Path $out "PBI_Assistant.pbiviz") -Force
        $vizNote = " + PBI_Assistant.pbiviz"
    } else {
        Write-Warning "npm not found: the report visual was not built (install Node.js, or use -SkipVisual)."
    }
}

Write-Host ""
Write-Host "Built: $out\PBI_Assistant.exe"
Write-Host "Ship the content of $out (PBI_Assistant.exe$claudeNote$vizNote$(if (-not $OneFile) { ' + _internal' }))."
