@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo PCS3 DEBUG build (com consola para ver erros)

python -m pip install -r requirements.txt pyinstaller flet-desktop flet-web -q

if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

python -m PyInstaller --noconfirm --clean --name "PCS3" --onedir --console ^
  --icon "assets\branding\app_icon.ico" ^
  --add-data "assets;assets" ^
  --add-data "app;app" ^
  --collect-all flet ^
  --collect-all flet_desktop ^
  --collect-all flet_core ^
  --collect-all flet_web ^
  --collect-all webview ^
  --hidden-import flet ^
  --hidden-import flet_web ^
  --hidden-import PIL ^
  --hidden-import webview ^
  --hidden-import pygame ^
  --hidden-import uvicorn ^
  --hidden-import starlette ^
  main.py

if not exist "dist\PCS3\assets" xcopy /E /I /Y "assets" "dist\PCS3\assets"

python -c "import flet_web, pathlib, shutil; src=pathlib.Path(flet_web.__file__).resolve().parent; dst=pathlib.Path('dist/PCS3/_internal/flet_web'); dst.mkdir(parents=True, exist_ok=True); shutil.copytree(src, dst, dirs_exist_ok=True); print('flet_web web:', (dst/'web').is_dir())"

echo.
echo Corre: dist\PCS3\PCS3.exe  (deixa a janela preta aberta e le o erro)
pause
