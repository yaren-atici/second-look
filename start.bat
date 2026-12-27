@echo off
cd /d "%~dp0"
if exist .venv\Scripts\python.exe .venv\Scripts\python -c "import sqlglot, yaml, openpyxl" 2>nul && goto run
echo First start, this takes a few minutes.
set PY=py -3
%PY% -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>nul || set PY=python
%PY% -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>nul || goto nopython
%PY% -m venv --clear .venv || goto failed
.venv\Scripts\python -m pip install -q --disable-pip-version-check -e . || goto failed
:run
.venv\Scripts\python -m second_look.web
goto end
:nopython
echo Python is missing or too old. Get version 3.11 or newer from python.org.
goto end
:failed
echo The install did not finish. Check your internet and try again.
:end
pause
