@echo off
setlocal
cd /d "%~dp0"
py -3.11 -m pip install --upgrade pip
py -3.11 -m pip install -r requirements.txt
py -3.11 -m playwright install chromium
py -3.11 -m PyInstaller --noconfirm --clean --windowed --onedir --name JarvisWarranty --collect-all playwright --collect-all cv2 --hidden-import=pywinauto.controls.uiawrapper jarvis_warranty.py
if errorlevel 1 (
  echo Build failed.
  exit /b 1
)
echo.
echo Build complete: dist\JarvisWarranty\JarvisWarranty.exe
pause
