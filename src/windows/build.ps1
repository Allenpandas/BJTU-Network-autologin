# Build only the portable Windows app. Never package data from the working tree.
param([string]$Python)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Push-Location -LiteralPath $root
try {
    if (!$Python) {
        $Python = Join-Path $root '.venv-build\Scripts\python.exe'
        if (!(Test-Path -LiteralPath $Python)) {
            & py -3.12 -m venv .venv-build
            if ($LASTEXITCODE) { throw 'Python 3.12 is required to create the build environment.' }
        }
        $packages = @('pyinstaller==6.22.3','PySide6-Essentials==6.12.1')
        & $Python -m pip install --disable-pip-version-check @packages
        if ($LASTEXITCODE) { throw 'Cannot install PyInstaller.' }
    }
    $entry = 'src\gui\entry.py'
    $dist = 'dist'
    $work = 'build\work'
    & $Python -c "from PySide6 import QtWidgets, QtNetwork"
    if ($LASTEXITCODE) { throw 'Install PySide6-Essentials in the build environment.' }
    & $Python -I -B -m PyInstaller --noconfirm --onefile --windowed --noupx --log-level WARN `
        --paths $root --exclude-module tkinter `
        --specpath $work --workpath $work --distpath $dist --name BJTU-Autologin `
        --add-data "$root\src\assets\bjtu-intermediate.pem;src\assets" $entry
    if ($LASTEXITCODE) { throw 'Build failed.' }
    $target = Join-Path $dist 'BJTU-Autologin.exe'
    $test = Start-Process -FilePath $target -ArgumentList '--self-test' -WindowStyle Hidden -PassThru
    if (!$test.WaitForExit(30000) -or $test.ExitCode -ne 0) { throw 'Offline package check failed.' }
    Get-Item -LiteralPath $target | Select-Object FullName, Length
    Write-Output (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
} finally {
    Pop-Location
}
