from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from coursework.schemas import HealthResponse

WEB_DIR = Path(__file__).resolve().parent / "web"

app = FastAPI(title="Генератор городской застройки")


@app.get("/api/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Проверка доступности самого HTTP-сервиса."""
    return HealthResponse(status="ok")


# Отдаём страницу и её локальные ресурсы с того же origin.
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
