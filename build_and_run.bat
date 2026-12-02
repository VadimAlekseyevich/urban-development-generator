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
set "CURRENT_BRANCH="
for /f "delims=" %%G in ('git branch --show-current 2^>nul') do set "CURRENT_BRANCH=%%G"
if not defined CURRENT_BRANCH set "CURRENT_BRANCH=(detached HEAD or unknown)"
echo Git branch: %CURRENT_BRANCH%
if /i not "%~1"=="--no-update" (
    if not "%CURRENT_BRANCH%"=="simplify/coursework" (
        echo Automatic update requires the simplify/coursework branch. Run git branch --show-current to verify.
        echo For local development use build_and_run.bat --no-update.
        goto :failed
    )
    echo [1/4] Updating project from GitHub...
    git pull --ff-only origin simplify/coursework
    if errorlevel 1 (
        echo Update failed. Local changes were not reset. Resolve the Git error before building.
        pause
        exit /b 1
    )
    rem Restart the updated batch file, rather than continue at an obsolete file offset.
    call "%~f0" --no-update
    exit /b
)
set "GENERATION_BUILD_REVISION="
for /f "delims=" %%G in ('git rev-parse HEAD 2^>nul') do set "GENERATION_BUILD_REVISION=%%G"
if not defined GENERATION_BUILD_REVISION (
    echo Cannot determine the current Git revision. Run from a Git checkout.
    goto :failed
)
echo [2/4] Preparing environment...
if not exist ".env" (
    copy /y ".env.example" ".env" >nul
    if errorlevel 1 goto :failed
)

echo Build revision: %GENERATION_BUILD_REVISION%
echo [3/4] Building images and starting services...
rem Stop the previous dispatcher before inspecting the shared queue.
docker compose stop dispatcher
if errorlevel 1 goto :compose_failed
rem Inspect the existing Redis queue before retiring the legacy worker.
docker compose up -d --wait redis
if errorlevel 1 goto :compose_failed
set "LEGACY_PENDING="
for /f "delims=" %%Q in ('docker compose exec -T redis redis-cli ZCARD arq:queue') do set "LEGACY_PENDING=%%Q"
set "LEGACY_PROFILE=--profile legacy-recovery"
if "%LEGACY_PENDING%"=="0" (
    docker compose --profile legacy-recovery rm -s -f worker-legacy
    if errorlevel 1 goto :compose_failed
    set "LEGACY_PROFILE="
) else (
    echo Legacy queue is nonempty or could not be verified; retaining recovery worker.
)
docker compose %LEGACY_PROFILE% up --build -d --wait --wait-timeout 300 --remove-orphans
if errorlevel 1 goto :compose_failed

echo [4/4] Application is ready.
docker compose ps
echo Application: http://localhost:5173/
echo To stop it: docker compose stop
start "" "http://localhost:5173/"
echo.
echo Automatic generation reports will appear below. Copy the block between BEGIN and END.
echo Ctrl+C stops the console monitor only; the application remains running.
docker compose exec api /app/.venv/bin/python -u -m scripts.generation_console
echo Console monitor stopped. Application services remain running.
exit /b 0

:compose_failed
echo ==== Service status ====
docker compose ps -a
echo ==== Worker health checks ====
for /f "delims=" %%C in ('docker compose ps -aq worker-ingest worker-generation worker-export') do docker inspect --format "{{json .State.Health}}" %%C
echo ==== Recent service logs ====
docker compose logs --tail 40 worker-ingest worker-generation worker-export dispatcher api migrate

:failed
echo Startup failed. See the error above.
echo For diagnostics, run docker compose ps and docker compose logs --tail 100
pause
exit /b 1
