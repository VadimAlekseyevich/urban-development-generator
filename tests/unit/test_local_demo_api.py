from fastapi.testclient import TestClient

from backend.app.api.v1.endpoints import local_demo
from backend.app.main import app

URL = "/api/v1/local-demo/ryazan"
ORIGIN = {"Origin": "http://localhost:5173"}


def test_local_demo_disabled_by_default(monkeypatch) -> None:
    monkeypatch.setattr(local_demo.settings, "local_ryazan_demo_enabled", False)
    assert TestClient(app).get(URL).status_code == 404


def test_local_demo_state_and_origin(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(local_demo.settings, "local_ryazan_demo_enabled", True)
    monkeypatch.setattr(local_demo.settings, "app_env", "development")
    monkeypatch.setattr(local_demo.settings, "artifact_store_backend", "local")
    monkeypatch.setattr(local_demo.settings, "storage_root", tmp_path)
    monkeypatch.setattr(local_demo.settings, "cors_origins", "http://localhost:5173")
    monkeypatch.setattr(local_demo, "_active", False)
    called = []

    def fake_execute(attempt_id: str) -> None:
        called.append(attempt_id)
        local_demo._save({
            "status": "ready", "project_id": "project", "dataset_version_ids": ["roads"],
        })
        local_demo._active = False

    monkeypatch.setattr(local_demo, "_execute", fake_execute)
    client = TestClient(app)
    assert client.get(URL).json()["status"] == "idle"
    assert client.post(URL, json={"confirm": True}).status_code == 403
    response = client.post(URL, headers=ORIGIN, json={"confirm": True})
    assert response.status_code == 202
    assert response.json()["status"] == "preparing"
    assert client.get(URL).json()["status"] == "ready"
    assert client.post(URL, headers=ORIGIN, json={"confirm": True}).json()["status"] == "ready"
    assert len(called) == 1
    local_demo._save({"status": "importing", "attempt_id": "old"})
    assert client.get(URL).json()["status"] == "interrupted"
