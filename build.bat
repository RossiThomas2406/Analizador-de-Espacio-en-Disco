@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

set "APP_NAME=AnalizadorEspacio"
set "SCRIPT=analizador_espacio.py"
set "VENV_DIR=.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if not exist "%SCRIPT%" (
    echo [ERROR] No se encontro %SCRIPT% en esta carpeta.
    pause
    exit /b 1
)

if not exist "%VENV_PY%" (
    echo Creando entorno virtual en %VENV_DIR%...
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [ERROR] No se pudo crear el entorno virtual. Verifica que Python este en el PATH.
        pause
        exit /b 1
    )
)

echo Verificando/instalando PyInstaller...
"%VENV_PY%" -m pip install --upgrade pip pyinstaller
if errorlevel 1 (
    echo [ERROR] Fallo la instalacion de PyInstaller.
    pause
    exit /b 1
)

echo Compilando %APP_NAME%...
"%VENV_PY%" -m PyInstaller --onefile --windowed --noconfirm --clean --name "%APP_NAME%" %* "%SCRIPT%"
if errorlevel 1 (
    echo [ERROR] Fallo la compilacion con PyInstaller.
    pause
    exit /b 1
)

echo.
echo ====================================================
echo Compilacion completada con exito.
echo Ejecutable en: %~dp0dist\%APP_NAME%.exe
echo ====================================================
echo.
pause
endlocal
