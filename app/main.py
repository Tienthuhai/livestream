from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.services.order_manager import OrderManager

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"


def create_app(order_manager: OrderManager | None = None) -> FastAPI:
    application = FastAPI(
        title="Vietnamese Livestream Comment-to-Order AI Prototype",
        description="NLP Extraction Pipeline + Seller-in-the-Loop Draft Order Workstation",
        version="0.1.0",
    )
    application.state.order_manager = order_manager if order_manager is not None else OrderManager()
    application.include_router(api_router)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return application


app = create_app()
