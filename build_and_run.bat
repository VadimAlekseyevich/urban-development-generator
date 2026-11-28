@echo off
setlocal
cd /d "%~dp0" || goto :failed

where docker >nul 2>&1
if errorlevel 1 (
    echo Docker CLI not found. Install Docker Desktop and reopen this script.
    goto :failed
)
docker info >nul 2>&1
if errorlevel 1 (
    echo Docker is not running. Start Docker Desktop first.
    goto :failed
)
docker compose version >nul 2>&1
if errorlevel 1 (
    echo Docker Compose v2 is required.
    goto :failed
)
where git >nul 2>&1
if errorlevel 1 (
    echo Git is required to identify the generation build revision.
    goto :failed
)
if /i "%~1"=="--update" (
    git symbolic-ref --quiet --short HEAD | findstr /x /c:"main" >nul
    if errorlevel 1 (
        echo Update is only supported on the main branch.
        goto :failed
    )
    git pull --ff-only origin main
    if errorlevel 1 goto :failed
)
set "GENERATION_BUILD_REVISION="
for /f "delims=" %%G in ('git rev-parse HEAD 2^>nul') do set "GENERATION_BUILD_REVISION=%%G"
if not defined GENERATION_BUILD_REVISION (
    echo Cannot determine the current Git revision. Run from a Git checkout.
    goto :failed
)
if not exist ".env" (
    copy /y ".env.example" ".env" >nul
    if errorlevel 1 goto :failed
)

echo Build revision: %GENERATION_BUILD_REVISION%
echo To update from GitHub before building: build_and_run.bat --update
echo Building and starting Urban Development Generator...
docker compose up --build -d --wait --wait-timeout 180
if errorlevel 1 goto :failed

echo Application: http://localhost:5173/
echo To stop it: docker compose stop
start "" "http://localhost:5173/"
exit /b 0

:failed
echo Startup failed. See the error above.
echo For diagnostics, run docker compose ps and docker compose logs --tail 100
pause
exit /b 1
