@echo off
:: Runs ..\uninstall.py with the Python that RUNS ComfyUI (same search as
:: install.bat): COMCON_PYTHON, the portable python_embeded (this file is
:: ...\ComfyUI\custom_nodes\comcon-node\scripts\uninstall.bat), a venv next to
:: ComfyUI, then python / python3 on PATH. Arguments pass through
:: (e.g. --remove-data).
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
"%PYTHON%" %PYFLAGS% "%~dp0..\uninstall.py" %*
pause
