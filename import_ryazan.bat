@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist "storage\demo\ryazan\boundary.geojson" (
    echo Place the demo bundle in storage\demo\ryazan first.
    echo See docs\REAL_DATA_DEMO.md
    pause
    exit /b 1
)
docker compose exec -T api uv run --no-dev python -m scripts.import_demo_bundle /app/storage/demo/ryazan --api http://127.0.0.1:8000/api/v1/
if errorlevel 1 (
    echo Import did not finish. See storage\demo\ryazan\import-result.json and the output.
    pause
    exit /b 1
)
pause
