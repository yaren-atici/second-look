@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\second-look-web.exe (
  echo First start, this takes a few minutes.
  py -3 -m venv .venv || python -m venv .venv || goto nopython
  .venv\Scripts\python -m pip install -q --disable-pip-version-check -e . || goto failed
)
.venv\Scripts\second-look-web.exe
goto end
:nopython
echo Python is missing. Get it from python.org, version 3.11 or newer.
goto end
:failed
echo The install did not finish. Check your internet and try again.
:end
pause
