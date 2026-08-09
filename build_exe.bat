@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================
echo  PCS3 — compilar .exe
echo ========================================
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo [ERRO] Python nao encontrado no PATH
  pause
  exit /b 1
)

if not exist "assets\branding\app_icon.ico" (
  echo [ERRO] Falta assets\branding\app_icon.ico
  pause
  exit /b 1
)

echo [1/3] A instalar dependencias...
python -m pip install -r requirements.txt pyinstaller -q
if errorlevel 1 (
  echo [ERRO] pip falhou
  pause
  exit /b 1
)

echo [2/3] A limpar builds antigos...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist PCS3.spec del /q PCS3.spec

echo [3/3] A compilar (modo pasta = mais estavel que onefile)...
echo.

REM --onedir (pasta): evita bugs do onefile com Flet
REM --noconsole + --windowed = SEM janela preta de CMD
REM collect-all flet para incluir runtime

python -m PyInstaller --noconfirm --clean ^
  --name "PCS3" ^
  --onedir ^
  --noconsole ^
  --windowed ^
  --icon "assets\branding\app_icon.ico" ^
  --add-data "assets;assets" ^
  --add-data "app;app" ^
  --collect-all flet ^
  --collect-all flet_core ^
  --collect-all flet_desktop ^
  --hidden-import flet ^
  --hidden-import flet_core ^
  --hidden-import PIL ^
  --hidden-import pygame ^
  --hidden-import webview ^
  main.py

if errorlevel 1 (
  echo.
  echo [ERRO] PyInstaller falhou
  pause
  exit /b 1
)

REM Copiar pastas de dados do utilizador para dist\PCS3\
echo.
echo A preparar pastas ao lado do exe...
if not exist "dist\PCS3\games" mkdir "dist\PCS3\games"
if not exist "dist\PCS3\photos" mkdir "dist\PCS3\photos"
if not exist "dist\PCS3\music" mkdir "dist\PCS3\music"
if not exist "dist\PCS3\videos" mkdir "dist\PCS3\videos"
if not exist "dist\PCS3\backups" mkdir "dist\PCS3\backups"
if exist "assets" xcopy /E /I /Y "assets" "dist\PCS3\assets" >nul

echo.
echo ========================================
echo  PRONTO
echo  Executavel: dist\PCS3\PCS3.exe
echo  Abre ESSA pasta inteira (nao so o .exe isolado)
echo ========================================
echo.
echo Se ainda falhar, corre em modo debug:
echo   python -m PyInstaller --noconfirm --onedir --console --icon assets\branding\app_icon.ico --add-data assets;assets --collect-all flet main.py
echo   e ve as mensagens no cmd.
echo.
pause
