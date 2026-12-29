@echo off
cd /d "%~dp0"
echo Preparando (la primera vez tarda varios minutos)...

rem Las librerias de voz necesitan Python 3.13 o 3.12 (todavia no sirven con 3.15)
set "BASE="
py -3.13 -c "pass" >nul 2>nul && set "BASE=py -3.13"
if not defined BASE py -3.12 -c "pass" >nul 2>nul && set "BASE=py -3.12"
if not defined BASE goto sinpython

rem Borra el entorno anterior si se creo con otra version
if not exist .venv goto crear
.venv\Scripts\python.exe -c "import sys; sys.exit(0 if (3,12) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>nul
if not errorlevel 1 goto instalar
rmdir /s /q .venv
if exist .venv goto error

:crear
%BASE% -m venv .venv
if not exist .venv\Scripts\python.exe goto error

:instalar
set PY=.venv\Scripts\python.exe
%PY% -m pip install --upgrade pip
%PY% -m pip install --only-binary=av,ctranslate2,onnxruntime pyinstaller PySide6 pynput faster-whisper sounddevice numpy piper-tts
if errorlevel 1 goto error
%PY% -m PyInstaller --noconfirm --clean --windowed --name SegundoCerebro ^
  --collect-all piper --collect-all piper_tts --collect-all faster_whisper --collect-all ctranslate2 ^
  --collect-all onnxruntime --collect-all sounddevice --collect-all _sounddevice_data ^
  --collect-submodules pynput cerebro_gui.py
if errorlevel 1 goto error
start /wait "" dist\SegundoCerebro\SegundoCerebro.exe --probar
if errorlevel 1 goto error
powershell -NoProfile -Command "Compress-Archive -Force -Path dist\SegundoCerebro -DestinationPath SegundoCerebro.zip"
echo.
echo LISTO. Copia SegundoCerebro.zip al otro computador, descomprime y abre SegundoCerebro.exe
pause
exit /b 0

:sinpython
echo.
echo Falta Python 3.13. Instalalo con este comando y vuelve a ejecutar este archivo:
echo     winget install Python.Python.3.13
pause
exit /b 1

:error
echo.
echo Algo fallo. Copia el texto de esta ventana (y %USERPROFILE%\.segundo_cerebro\registro.log si existe).
pause
exit /b 1
