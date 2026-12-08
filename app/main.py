"""FastAPI application entrypoint for TripSplit — Collaborative Group Trip Planner & Settlement."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.database import Base, engine, session_scope
from app.routers import expenses, route, trips
from app.security import apply_security_headers
from app.seed import seed_demo_trip
from app.services.trip_service import reserve_trip_version as _reserve_trip_version  # noqa: F401
from app.settlement import (
    CURRENCY_META,
    VALID_CATEGORIES,
    VALID_SPLIT_TYPES,
    VALID_TRAVEL_MODES,
)

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize database schema and ensure the synthetic Rajasthan demo trip exists."""
    Base.metadata.create_all(bind=engine)
    with session_scope() as db:
        seed_demo_trip(db, force_reset=False)
    yield


app = FastAPI(title="TripSplit API", version="1.0.0", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def security_and_cache_middleware(request: Request, call_next):
    response = await call_next(request)
    apply_security_headers(request, response)
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception):
    logger.exception("Unhandled server error: %s", exc)
    return JSONResponse(status_code=500, content={"detail": "An unexpected error occurred. Please try again."})


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/api/health")
def health_check():
    return {"status": "ok", "service": "TripSplit"}


@app.get("/api/meta")
def get_meta():
    return {
        "currencies": CURRENCY_META,
        "categories": VALID_CATEGORIES,
        "travel_modes": VALID_TRAVEL_MODES,
        "split_types": VALID_SPLIT_TYPES,
    }


app.include_router(trips.router)
app.include_router(route.router)
app.include_router(expenses.router)


@app.get("/")
def serve_root():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return {"message": "TripSplit API running. Frontend not built yet."}
    return FileResponse(index_path)


@app.get("/join/{join_code}")
def serve_join_route(join_code: str):
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return {"join_code": join_code}
    return FileResponse(index_path)
