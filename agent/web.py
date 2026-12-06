"""Веб-интерфейс агента для демонстрации: живой статус разбора и вердикты.

FastAPI поднимается в потоке внутри процесса агента (UI_ENABLED/UI_PORT).
Браузер опрашивает /api/events инкрементально по id события.
"""

import logging
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse

from agent.config import Settings
from agent.events import bus

logger = logging.getLogger(__name__)

INDEX = Path(__file__).parent / "web" / "index.html"


def create_app() -> FastAPI:
    app = FastAPI(title="cloud-agent UI", docs_url=None, redoc_url=None)

    @app.get("/")
    def index():
        return FileResponse(INDEX)

    @app.get("/api/events")
    def events(since: int = 0):
        return JSONResponse({"events": bus().since(since)})

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app


def start_web(settings: Settings) -> threading.Thread:
    config = uvicorn.Config(create_app(), host="0.0.0.0", port=settings.ui_port,
                            log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="agent-ui")
    thread.start()
    logger.info("веб-интерфейс: http://localhost:%d", settings.ui_port)
    return thread
