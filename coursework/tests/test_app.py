import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from fastapi.testclient import TestClient

from coursework.app import app

ROOT = Path(__file__).resolve().parents[2]
BASE_URL = "http://127.0.0.1:8000"


def test_health_and_static() -> None:
    with TestClient(app) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        page = client.get("/")
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "Генератор городской застройки" in page.text
        assert 'href="/style.css"' in page.text
        assert 'src="/app.js"' in page.text
        css = client.get("/style.css")
        assert css.status_code == 200
        assert "text/css" in css.headers["content-type"]
        js = client.get("/app.js")
        assert js.status_code == 200
        assert "javascript" in js.headers["content-type"]
        assert '/api/health' in js.text
        assert client.get("/api/imports/not-implemented").status_code == 404


def test_no_legacy_imports() -> None:
    code = (
        "import sys; import coursework.app; "
        "assert not any(name.split('.')[0] in {'backend', 'core', 'worker', "
        "'psycopg', 'redis'} for name in sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, timeout=15)


def test_real_startup() -> None:
    # Фиксированный порт соответствует документированной команде запуска.
    # Если порт занят, Uvicorn должен завершиться с ошибкой, а тест упасть.
    with subprocess.Popen(
        [sys.executable, "-m", "coursework"],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as process:
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert process.poll() is None, "Uvicorn exited during startup"
                try:
                    with urlopen(BASE_URL + "/api/health", timeout=1) as response:
                        assert response.status == 200
                        assert json.load(response) == {"status": "ok"}
                except (URLError, TimeoutError):
                    time.sleep(0.1)
                else:
                    break
            else:
                raise AssertionError("Uvicorn health timeout")
            for path in ("/", "/style.css", "/app.js"):
                with urlopen(BASE_URL + path, timeout=2) as response:
                    assert response.status == 200
                    assert response.read()
            # Исключаем ложный успех при ответе другого процесса на занятом порту.
            time.sleep(0.2)
            assert process.poll() is None
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
