from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.routers.catalog import router as catalog_router
from classicfy_backend.routers.cold_start import router as cold_start_router
from classicfy_backend.routers.likes import router as likes_router
from classicfy_backend.routers.recommendations import router as recommendations_router
from classicfy_backend.routers.users import router as users_router
from classicfy_backend.services.embedding_service import build_scheduler


@asynccontextmanager
async def lifespan(application: FastAPI):
    # In-process AI embedding scheduler; None (disabled) when no AI server is configured.
    scheduler = build_scheduler(Settings())
    application.state.embedding_scheduler = scheduler
    if scheduler is not None:
        await scheduler.start()
    try:
        yield
    finally:
        application.state.embedding_scheduler = None
        if scheduler is not None:
            await scheduler.stop()


app = FastAPI(title="ClassicFy API", version="0.2.0", lifespan=lifespan)
app.include_router(catalog_router)
app.include_router(users_router)
app.include_router(likes_router)
app.include_router(cold_start_router)
app.include_router(recommendations_router)


class HealthResponse(BaseModel):
    status: Literal["ok"]


@app.get("/health", tags=["health"], response_model=HealthResponse)
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.exception_handler(DatabaseUnavailable)
async def database_unavailable(_request: Request, _exc: DatabaseUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Catalog database unavailable"})


@app.exception_handler(DatabaseQueryError)
async def database_query_error(_request: Request, _exc: DatabaseQueryError) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # Do not echo submitted values (including forbidden token/metadata fields).
    errors = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.middleware("http")
async def hide_unexpected_errors(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception:
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})
