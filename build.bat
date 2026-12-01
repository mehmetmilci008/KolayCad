@echo off
chcp 65001 >nul
REM KolayCAD - portable EXE derleme (bir kez Python 3.10+ kurulu olmali)
cd /d "%~dp0"
python -m venv .venv || goto :err
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || goto :err
pyinstaller --noconfirm --clean --onefile --windowed --name KolayCAD ^
  --icon kolaycad.ico --add-data "kolaycad.ico;." ^
  --collect-data ezdxf --collect-submodules ezdxf.addons.drawing ^
  --exclude-module matplotlib --exclude-module tkinter ^
  kolaycad.py || goto :err
echo.
echo ==== TAMAM: dist\KolayCAD.exe olusturuldu ====
pause
exit /b 0
:err
echo HATA olustu.
pause
exit /b 1
