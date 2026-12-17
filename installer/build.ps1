param(
    [string]$Python = "",
    [string]$InnoCompiler = ""
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $root '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Create the Python environment first and install requirements-build.txt.'
}
if (-not $InnoCompiler) {
    $compiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $candidates = @(
        $compiler.Source
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    $InnoCompiler = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } |
        Select-Object -First 1
}
if (-not $InnoCompiler) { throw 'Inno Setup 6.7 is required. Pass its ISCC.exe path with -InnoCompiler.' }

Push-Location $root
try {
    $appVersion = & $Python -c 'from version import VERSION; print(VERSION)'
    if ($LASTEXITCODE -ne 0 -or $appVersion -notmatch '^\d+\.\d+\.\d+$') { throw 'Cannot read the app version.' }
    & $Python -c 'import struct, sys; sys.exit(struct.calcsize("P") != 8)'
    if ($LASTEXITCODE -ne 0) { throw 'A 64-bit Python interpreter is required.' }

    $dist = Join-Path $root 'dist'
    $build = Join-Path $root 'build'
    & $Python -m PyInstaller --noconfirm --clean --onedir --windowed --name 'HP8970Frontend' `
        --distpath $dist --specpath $build --workpath $build main.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

    $notices = Join-Path $build 'notices'
    $null = New-Item -ItemType Directory -Force -Path $notices
    $pythonLicense = & $Python -c 'from pathlib import Path; import sys; print(Path(sys.base_prefix) / "LICENSE.txt")'
    Copy-Item -LiteralPath $pythonLicense -Destination (Join-Path $notices 'CPython-LICENSE.txt')
    $plotLicense = & $Python -c 'from importlib.metadata import distribution; print(distribution("pyqtgraph").locate_file(next(p for p in distribution("pyqtgraph").files if p.name == "LICENSE.txt")))'
    Copy-Item -LiteralPath $plotLicense -Destination (Join-Path $notices 'pyqtgraph-LICENSE.txt')
    foreach ($license in @('lgpl-3.0', 'gpl-3.0')) {
        Invoke-WebRequest -Uri "https://www.gnu.org/licenses/$license.txt" -OutFile (Join-Path $notices "$license.txt")
    }

    & $InnoCompiler "/DAppVersion=$appVersion" (Join-Path $PSScriptRoot 'setup.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup compilation failed.' }
    Get-Item -LiteralPath (Join-Path $dist 'installer\HP8970Frontend-Setup.exe')
} finally {
    Pop-Location
}
