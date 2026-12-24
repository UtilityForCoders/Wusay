@echo off
rem Abre el transcriptor. Si falta el entorno de Python, lo crea e instala las dependencias.
rem El entorno vive en una ruta corta para no chocar con el limite de longitud de rutas de Windows.
setlocal
set "VENV=%USERPROFILE%\.venvs\transcriptor"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"

if not exist "%VENV%\Scripts\python.exe" (
    echo Preparando el entorno por primera vez...
    "%PY%" -m venv "%VENV%" || goto :error
    "%VENV%\Scripts\python.exe" -m pip install --upgrade pip || goto :error
    "%VENV%\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt" || goto :error
)

start "" "%VENV%\Scripts\pythonw.exe" "%~dp0transcriptor.py" %*
exit /b 0

:error
echo.
echo No se pudo preparar el entorno. Revisa que Python 3.12 este instalado.
pause
exit /b 1
