@echo off
cd /d "%~dp0"
where python >nul 2>nul || (echo Python is not installed. Get it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^) & pause & exit /b)
echo Installing the build tools (first time only, takes a minute)...
python -m pip install --quiet --disable-pip-version-check numpy pyinstaller
echo Building "EHM Stats Pack Maker.exe"...
python -m PyInstaller --noconfirm --onefile --windowed --name "EHM Stats Pack Maker" ^
  --distpath "%~dp0." --workpath "%TEMP%\ehm_packmaker_build" --specpath "%TEMP%\ehm_packmaker_build" ^
  make_stats_pack.py
echo.
if exist "EHM Stats Pack Maker.exe" (
  echo Done. "EHM Stats Pack Maker.exe" is in this folder - double-click it to run.
  echo It is built from make_stats_pack.py and ehm_save_reader.py in this folder - those two files are the whole program.
) else (
  echo The build failed - copy the messages above and send them to Claude.
)
pause
