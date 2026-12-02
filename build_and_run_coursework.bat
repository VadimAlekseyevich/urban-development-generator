@echo off
setlocal
set "COURSEWORK_BRANCH="
for /f "delims=" %%G in ('git -C "%~dp0." branch --show-current 2^>nul') do set "COURSEWORK_BRANCH=%%G"
if not "%COURSEWORK_BRANCH%"=="simplify/coursework" (
    echo Open this launcher from a checkout of simplify/coursework.
    pause
    exit /b 1
)

call "%~dp0build_and_run.bat" %*
exit /b %errorlevel%
