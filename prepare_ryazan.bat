@echo off
setlocal
cd /d "%~dp0" || exit /b 1
docker compose exec -T api uv run --no-dev python -m scripts.prepare_ryazan_bundle --cache /app/storage/demo/cache --output /app/storage/demo/ryazan
if errorlevel 1 (
    echo Preparation failed. See output above.
    pause
    exit /b 1
)
echo Done. Now run import_ryazan.bat.
pause
