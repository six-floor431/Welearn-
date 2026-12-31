param(
    [string]$Python = "",
    [switch]$InstallDeps
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$OutputEncoding = [System.Text.UTF8Encoding]::new()
$root = Split-Path -Parent $PSScriptRoot
$previousPythonUtf8 = $env:PYTHONUTF8

Push-Location $root
try {
    # Decode Python output consistently, including DLL paths under non-ASCII directories.
    $env:PYTHONUTF8 = "1"
    if (-not $Python) {
        $venvPy = Join-Path $root ".venv\Scripts\python.exe"
        if (Test-Path $venvPy) {
            $Python = $venvPy
        } else {
            $Python = "python"
        }
    }

    if ($InstallDeps) {
        Write-Host "[0/3] Installing requirements..."
        & $Python -m pip install --disable-pip-version-check -r requirements.txt -r requirements-dev.txt
        if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
    }

    Write-Host "[1/3] Preparing desktop application icon..."
    $prebuiltIco = Join-Path $root "assets\app_icon.ico"
    if (Test-Path $prebuiltIco) {
        $iconPath = $prebuiltIco
        Write-Host "Using prebuilt icon: $iconPath"
    } else {
        & $Python (Join-Path $root "scripts\make_icon.py")
        if ($LASTEXITCODE -ne 0) { throw "Icon generation failed. Ensure PySide6-Essentials is installed." }
        $iconPath = Join-Path $root "build\app_icon.ico"
    }

    Write-Host "[2/3] Locating tls_client native binary..."
    $tlsDll = & $Python -c "import pathlib, tls_client; dlls = list(pathlib.Path(tls_client.__file__).parent.rglob('*.dll')); print(dlls[0] if dlls else '')"
    if ($LASTEXITCODE -ne 0 -or -not $tlsDll) {
        throw "Failed to locate tls_client native DLL. Ensure tls-client is installed."
    }
    Write-Host "Found DLL: $tlsDll"

    # Read APP_NAME from version.py via UTF-8 to avoid Windows PowerShell 5.1 ANSI/BOM encoding issues
    $appName = (& $Python -c "import sys; sys.stdout.reconfigure(encoding='utf-8'); from version import APP_NAME; print(APP_NAME)").Trim()
    if (-not $appName) { throw "Failed to resolve APP_NAME from version.py" }

    $extraArgs = @()
    $assetsDir = Join-Path $root "assets"
    if (Test-Path $assetsDir) {
        $extraArgs += @("--add-data", "$assetsDir;assets")
    }

    Write-Host "[3/3] Packaging windowed EXE ($appName.exe)..."
    & $Python -m PyInstaller `
        --noconfirm --clean `
        --onefile --windowed `
        --name $appName `
        --icon $iconPath `
        --add-binary "$tlsDll;tls_client/dependencies" `
        @extraArgs `
        --exclude-module tkinter `
        --exclude-module unittest `
        --exclude-module pytest `
        --distpath dist `
        --workpath build `
        main.py

    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

    $exePath = Join-Path $root "dist\$appName.exe"
    $sizeMb = [math]::Round((Get-Item $exePath).Length / 1MB, 2)
    Write-Host "Build complete: $exePath ($sizeMb MB)"
} finally {
    $env:PYTHONUTF8 = $previousPythonUtf8
    Pop-Location
}
