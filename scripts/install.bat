@echo off
echo ============================================
echo   Comcon Custom Node Installer (Windows)
echo ============================================
echo.

:: Find the Python that RUNS ComfyUI (PRE-BETA A5). The deps must land in
:: ComfyUI's own interpreter, not whatever "python" is on PATH:
::   1. COMCON_PYTHON, when set;
::   2. the Windows portable build: ComfyUI_windows_portable\python_embeded
::      (this file is ...\ComfyUI\custom_nodes\comcon-node\scripts\install.bat);
::   3. a venv next to ComfyUI (venv or .venv);
::   4. python / python3 on PATH.
set "PYTHON="
set "PYFLAGS="
if defined COMCON_PYTHON set "PYTHON=%COMCON_PYTHON%"
if not defined PYTHON if exist "%~dp0..\..\..\..\python_embeded\python.exe" (
    set "PYTHON=%~dp0..\..\..\..\python_embeded\python.exe"
    set "PYFLAGS=-s"
)
if not defined PYTHON if exist "%~dp0..\..\..\venv\Scripts\python.exe" set "PYTHON=%~dp0..\..\..\venv\Scripts\python.exe"
if not defined PYTHON if exist "%~dp0..\..\..\.venv\Scripts\python.exe" set "PYTHON=%~dp0..\..\..\.venv\Scripts\python.exe"
:: (no goto labels: the repo stores this file with LF endings, where cmd.exe
:: label lookup is unreliable)
if not defined PYTHON where python >nul 2>&1 && set "PYTHON=python"
if not defined PYTHON where python3 >nul 2>&1 && set "PYTHON=python3"
if not defined PYTHON (
    echo ERROR: Python not found. Install Python 3.10+ ^(or run this from a ComfyUI portable folder^).
    pause
    exit /b 1
)
echo Using: "%PYTHON%" %PYFLAGS%
"%PYTHON%" %PYFLAGS% --version
echo.

echo Installing dependencies...
"%PYTHON%" %PYFLAGS% -m pip install -r "%~dp0..\requirements.txt" --quiet --disable-pip-version-check
if %errorlevel% neq 0 (
    echo ERROR: pip install failed. Check your Python installation.
    pause
    exit /b 1
)

:: Create data directory
if not exist "%APPDATA%\Comcon" mkdir "%APPDATA%\Comcon"

echo.
echo Done! Config location: %APPDATA%\Comcon\
echo Restart ComfyUI to activate Comcon live sync.
pause
