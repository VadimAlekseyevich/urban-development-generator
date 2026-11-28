"""One local, bounded demo import; normal ingest workers own ready datasets."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel

from backend.app.core.config import settings
from backend.app.services.ryazan_bounds import DEFAULT_BBOX, validate_bbox

router = APIRouter(prefix="/local-demo/ryazan", tags=["local-demo"])
logger = logging.getLogger(__name__)
_lock = Lock()
_active = False
_ACTIVE_STATES = {"preparing", "importing"}


class StartDemo(BaseModel):
    confirm: Literal[True]
    bbox: tuple[float, float, float, float] = DEFAULT_BBOX


def _root() -> Path:
    return settings.storage_root.resolve() / "demo" / "browser"


def _enabled() -> bool:
    return (
        settings.local_ryazan_demo_enabled
        and settings.app_env.casefold() == "development"
        and settings.artifact_store_backend == "local"
    )


def _require_enabled() -> None:
    if not _enabled():
        raise HTTPException(404, "Local demo is disabled")


def _save(state: dict[str, Any]) -> None:
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / "state.json.tmp"
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temporary.replace(root / "state.json")


def _read() -> dict[str, Any]:
    path = _root() / "state.json"
    if not path.is_file():
        return {"status": "idle"}
    return json.loads(path.read_text(encoding="utf-8"))


def _run(module: str, args: list[str], log: Path, timeout: int) -> None:
    # Fixed modules, fixed output locations, no user paths or shell expansion.
    with log.open("ab") as output:
        subprocess.run(
            [sys.executable, "-m", module, *args],
            stdout=output, stderr=subprocess.STDOUT,
            check=True, timeout=timeout,
        )


def _execute(attempt_id: str, bounds: tuple[float, float, float, float]) -> None:
    global _active
    root = _root()
    attempt = root / "attempts" / attempt_id
    directory = attempt / "bundle"
    state: dict[str, Any] = {
        "status": "preparing", "attempt_id": attempt_id, "bbox": list(bounds),
    }
    try:
        attempt.mkdir(parents=True)
        log = attempt / "process.log"
        _run("scripts.prepare_ryazan_bundle", [
            "--cache", str(root / "cache"),
            "--output", str(directory),
            "--bbox", *(str(value) for value in bounds),
        ], log, 2400)
        provenance = json.loads((directory / "sources.json").read_text(encoding="utf-8"))
        if provenance.get("bbox") != list(bounds):
            raise RuntimeError("Prepared bundle boundary does not match the requested area")
        state["status"] = "importing"
        with _lock:
            _save(state)
        result = attempt / "import-result.json"
        _run("scripts.import_demo_bundle", [
            str(directory), "--result", str(result),
            "--api", f"http://127.0.0.1:{settings.app_port}{settings.api_v1_prefix}/",
            "--name", "Рязань — реальные данные",
        ], log, 2400)
        record = json.loads(result.read_text(encoding="utf-8"))
        if record["status"] != "ready" or not record["dataset_version_ids"]:
            raise RuntimeError("Import did not produce ready dataset versions")
        state.update(
            status="ready", project_id=record["project_id"],
            dataset_version_ids=record["dataset_version_ids"],
            warnings=record["warnings"],
        )
    except Exception:
        logger.exception("Local Ryazan demo attempt failed: %s", attempt_id)
        state.update(
            status="failed",
            error="Подготовка или импорт не завершились. Проверьте журнал попытки.",
        )
    finally:
        with _lock:
            try:
                _save(state)
            finally:
                _active = False


def _with_progress(state: dict[str, Any]) -> dict[str, Any]:
    attempt_id = state.get("attempt_id")
    if not isinstance(attempt_id, str):
        return state
    try:
        if UUID(attempt_id).hex != attempt_id:
            return state
    except ValueError:
        return state
    attempt = _root() / "attempts" / attempt_id
    result = attempt / "import-result.json"
    if result.is_file():
        try:
            record = json.loads(result.read_text(encoding="utf-8"))
            layers = record.get("layers", [])
            state["layers_total"] = len(layers)
            state["layers_ready"] = sum(item.get("status") == "ready" for item in layers)
        except (OSError, ValueError):
            pass
    log = attempt / "process.log"
    if log.is_file():
        try:
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 4096))
                state["log_tail"] = stream.read(4096).decode("utf-8", errors="replace")
        except OSError:
            pass
    return state


@router.get("")
def status() -> dict[str, Any]:
    _require_enabled()
    with _lock:
        state = _read()
        if state["status"] in _ACTIVE_STATES and not _active:
            state.update(status="interrupted", error="Сервер был перезапущен.")
            _save(state)
        return _with_progress(state)


@router.post("", status_code=202)
def start(
    request: Request, payload: StartDemo, tasks: BackgroundTasks,
) -> dict[str, Any]:
    global _active
    _require_enabled()
    # Explicit local browser origin; no anonymous cross-site form submission.
    origin = request.headers.get("origin")
    if origin not in {"http://localhost:5173", "http://127.0.0.1:5173"}:
        raise HTTPException(403, "Local browser origin required")
    if origin not in settings.cors_origin_list:
        raise HTTPException(403, "Origin is not configured")
    try:
        validate_bbox(payload.bbox)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    bounds = list(payload.bbox)
    with _lock:
        current = _read()
        same_area = current.get("bbox", list(DEFAULT_BBOX)) == bounds
        if _active:
            if not same_area:
                raise HTTPException(409, "Another area is being prepared")
            return current
        if current["status"] == "ready" and same_area:
            return current
        attempt_id = uuid4().hex
        state = {"status": "preparing", "attempt_id": attempt_id, "bbox": bounds}
        _save(state)
        _active = True
        tasks.add_task(_execute, attempt_id, payload.bbox)
        return state
