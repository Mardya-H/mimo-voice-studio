param(
    [switch]$KeepWork,
    [string]$PythonExe = ""
)

$ErrorActionPreference = "Stop"

if ($PythonExe) {
    $PyExe = $PythonExe
} elseif ($env:PYTHON_EXE) {
    $PyExe = $env:PYTHON_EXE
} else {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pyCmd) {
        Write-Error "Python executable not found. Activate your environment or pass -PythonExe <path>."
        exit 1
    }
    $PyExe = $pyCmd.Source
}
$EnvDir = Split-Path -Parent $PyExe
$LibBin = Join-Path $EnvDir "Library\bin"
$env:PATH = "$LibBin;$EnvDir;$env:PATH"

$StudioDir = Split-Path -Parent $PSScriptRoot
$SpecPath = Join-Path $PSScriptRoot "MiMoVoiceStudio.spec"
$IconScript = Join-Path $PSScriptRoot "make_icon.py"
$DistDir = Join-Path $StudioDir "dist"
$WorkDir = Join-Path $PSScriptRoot "work"

Write-Host "[1/2] Generating app icon..."
& $PyExe $IconScript
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[2/2] Building standalone MiMoVoiceStudio.exe via PyInstaller..."
& $PyExe -m PyInstaller --clean --noconfirm --distpath $DistDir --workpath $WorkDir $SpecPath
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$ExePath = Join-Path $DistDir "MiMoVoiceStudio.exe"
if (-not (Test-Path $ExePath)) {
    Write-Error "Build failed: $ExePath not found."
    exit 1
}

if (-not $KeepWork -and (Test-Path $WorkDir)) {
    Remove-Item -Recurse -Force $WorkDir -ErrorAction SilentlyContinue
}

$SizeMB = [math]::Round((Get-Item $ExePath).Length / 1MB, 2)
Write-Host "Build succeeded: $ExePath ($SizeMB MB)"
