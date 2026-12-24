@echo off
rem Genera Transcriptor.exe (un solo archivo) con PyInstaller.
rem Se compila en una ruta corta y luego se copia aqui, para no chocar con el limite de longitud de rutas de Windows.
setlocal
set "VENV=%USERPROFILE%\.venvs\transcriptor"
set "SALIDA=%USERPROFILE%\.venvs\transcriptor-build"

if not exist "%VENV%\Scripts\python.exe" (
    echo Falta el entorno de Python. Ejecuta primero iniciar.bat para crearlo.
    exit /b 1
)

"%VENV%\Scripts\python.exe" -m pip install --quiet pyinstaller || goto :error
"%VENV%\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed --name Transcriptor ^
    --distpath "%SALIDA%\dist" --workpath "%SALIDA%\work" --specpath "%SALIDA%" ^
    --paths "%~dp0." --hidden-import interfaz --add-data "%~dp0interfaz.html;." ^
    --collect-data faster_whisper --collect-all ctranslate2 --collect-all onnxruntime --collect-all pyaudiowpatch ^
    --log-level WARN "%~dp0transcriptor.py" || goto :error

copy /y "%SALIDA%\dist\Transcriptor.exe" "%~dp0Transcriptor.exe" >nul || goto :error
echo Listo: %~dp0Transcriptor.exe
exit /b 0

:error
echo.
echo No se pudo compilar. Si Transcriptor.exe esta abierto, cierralo y vuelve a intentarlo.
exit /b 1
