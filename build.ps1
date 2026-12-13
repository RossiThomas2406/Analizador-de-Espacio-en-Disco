<#
.SYNOPSIS
    Compila analizador_espacio.py en un ejecutable de Windows (.exe) usando PyInstaller.

.EXAMPLE
    .\build.ps1
    Genera dist\AnalizadorEspacio.exe (modo onefile).

.EXAMPLE
    .\build.ps1 -Mode onedir -Clean
    Genera una carpeta dist\AnalizadorEspacio\ (arranque mas rapido, menos falsos positivos).

.EXAMPLE
    .\build.ps1 -Icon .\icono.ico -UacAdmin
    Compila con icono personalizado y solicitando permisos de administrador al iniciar.
#>

[CmdletBinding()]
param(
    [ValidateSet("onefile", "onedir")]
    [string]$Mode = "onefile",

    [string]$Name = "AnalizadorEspacio",

    [string]$Icon = "",

    [switch]$UacAdmin,

    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ScriptPath = Join-Path $RootDir "analizador_espacio.py"
$VenvDir = Join-Path $RootDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if (-not (Test-Path $ScriptPath)) {
    Write-Error "No se encontro el archivo fuente: $ScriptPath"
    exit 1
}

if ($Icon -ne "" -and -not (Test-Path $Icon)) {
    Write-Error "No se encontro el icono especificado: $Icon"
    exit 1
}

if ($Clean) {
    Write-Host "Limpiando compilaciones anteriores..." -ForegroundColor Cyan
    foreach ($target in @("build", "dist", "$Name.spec")) {
        $fullPath = Join-Path $RootDir $target
        if (Test-Path $fullPath) {
            Remove-Item -Path $fullPath -Recurse -Force
        }
    }
}

if (-not (Test-Path $VenvPython)) {
    Write-Host "Creando entorno virtual limpio en .venv..." -ForegroundColor Cyan
    python -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Fallo la creacion del entorno virtual. Verifica que Python este en el PATH."
        exit $LASTEXITCODE
    }
}

Write-Host "Verificando/instalando PyInstaller en .venv..." -ForegroundColor Cyan
& $VenvPython -m pip install --upgrade pip pyinstaller
if ($LASTEXITCODE -ne 0) {
    Write-Error "Fallo la instalacion de PyInstaller."
    exit $LASTEXITCODE
}

$PyInstallerArgs = @(
    "-m", "PyInstaller",
    "--$Mode",
    "--windowed",
    "--noconfirm",
    "--clean",
    "--name", $Name
)

if ($Icon -ne "") {
    $ResolvedIcon = (Resolve-Path $Icon).Path
    $PyInstallerArgs += @("--icon", $ResolvedIcon)
}

if ($UacAdmin) {
    $PyInstallerArgs += "--uac-admin"
}

$PyInstallerArgs += $ScriptPath

Write-Host "Compilando $Name ($Mode)..." -ForegroundColor Cyan
Push-Location $RootDir
try {
    & $VenvPython @PyInstallerArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Error "PyInstaller termino con codigo de error $LASTEXITCODE."
        exit $LASTEXITCODE
    }
}
finally {
    Pop-Location
}

if ($Mode -eq "onefile") {
    $OutputPath = Join-Path $RootDir "dist\$Name.exe"
}
else {
    $OutputPath = Join-Path $RootDir "dist\$Name\$Name.exe"
}

Write-Host ""
Write-Host "Compilacion completada con exito." -ForegroundColor Green
Write-Host "Ejecutable generado en: $OutputPath" -ForegroundColor Green
