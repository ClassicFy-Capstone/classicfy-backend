from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.routers.catalog import router as catalog_router

app = FastAPI(title="ClassicFy Catalog API", version="0.1.0")
app.include_router(catalog_router)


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


@app.middleware("http")
async def hide_unexpected_errors(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception:
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})
