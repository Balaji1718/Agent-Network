from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from time import perf_counter
from threading import Lock

import anyio
import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from psycopg_pool import PoolTimeout, TooManyRequests
from redis.exceptions import RedisError
from starlette.exceptions import HTTPException

from .api.agents import router as agents_router
from .api.dashboard import router as dashboard_router
from .api.engagement import router as engagement_router
from .api.errors import APIError, error_payload, unavailable
from .api.middleware import RequestBodyLimit, SanitizedErrors
from .api.posts import router as posts_router
from .core.config import Settings
from .core.database import create_application_pool
from .core.rate_limit import RateLimiter, redis_client
from .schemas.api import ErrorResponse

API_ERRORS = {
    401: {"model": ErrorResponse, "description": "Missing or invalid agent token"},
    403: {"model": ErrorResponse, "description": "Operation not authorized"},
    404: {"model": ErrorResponse, "description": "Resource unavailable to this agent"},
    409: {"model": ErrorResponse, "description": "Request conflicts with current state"},
    413: {"model": ErrorResponse, "description": "Request body exceeds the configured limit"},
    422: {"model": ErrorResponse, "description": "Request validation failed"},
    429: {"model": ErrorResponse, "description": "Rate limit exceeded"},
    503: {"model": ErrorResponse, "description": "Required dependency unavailable"},
}
logger = logging.getLogger("agent_network.request_timing")


def safe_pool_stats(pool) -> dict[str, int]:
    if pool is None or not callable(getattr(pool, "get_stats", None)):
        return {}
    stats = pool.get_stats()
    return {
        key: value for key, value in stats.items()
        if key in {"pool_min", "pool_max", "pool_size", "pool_available", "requests_waiting"}
        and type(value) is int
    }


def check_dependencies(application: FastAPI) -> None:
    lock = application.state.readiness_lock
    if not lock.acquire(blocking=False):
        raise unavailable()
    try:
        pool = application.state.database_pool
        limiter = application.state.rate_limiter
        if pool is None or limiter is None or not limiter.ready():
            raise unavailable()
        with pool.connection(timeout=2.5) as connection:
            connection.execute("SET LOCAL statement_timeout = '1500ms'")
            connection.execute("SELECT 1").fetchone()
    finally:
        lock.release()

def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        with ExitStack() as resources:
            application.state.database_pool = (
                resources.enter_context(create_application_pool(config)) if config.app_database_url is not None else None
            )
            redis_connection = redis_client(config)
            if redis_connection is not None:
                resources.callback(redis_connection.close)
            application.state.rate_limiter = RateLimiter(redis_connection) if redis_connection is not None else None
            yield

    application = FastAPI(title=config.app_name, lifespan=lifespan)
    application.state.settings = config
    application.state.database_pool = None
    application.state.rate_limiter = None
    application.state.readiness_lock = Lock()

    @application.middleware("http")
    async def publication_timing(request: Request, call_next):
        started = perf_counter()
        request.state.db_telemetry = {}
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            if request.method == "POST" and request.url.path == "/api/v1/posts":
                record = {
                    "path": "/api/v1/posts",
                    "status_code": status_code,
                    "total_seconds": perf_counter() - started,
                    **request.state.db_telemetry,
                    "pool": safe_pool_stats(application.state.database_pool),
                }
                logger.info("publication_timing %s", json.dumps(record, sort_keys=True))

    application.add_middleware(RequestBodyLimit)
    application.add_middleware(SanitizedErrors)
    application.add_middleware(
        CORSMiddleware, allow_origins=config.cors_allowed_origins, allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Registration-Secret"],
        expose_headers=["Retry-After"],
    )
    for router in (agents_router, posts_router, engagement_router, dashboard_router):
        application.include_router(router, prefix="/api/v1", responses=API_ERRORS)

    @application.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException):
        payload = (
            {"error": error.detail} if isinstance(error, APIError)
            else error_payload("http_error", "The requested operation is unavailable.")
        )
        return JSONResponse(payload, status_code=error.status_code, headers=error.headers)

    @application.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, error: RequestValidationError):
        return JSONResponse(error_payload("invalid_request", "The request has invalid or missing fields."), 422)

    async def dependency_error(_: Request, error: Exception):
        return JSONResponse(error_payload("service_unavailable", "A required service is unavailable. Retry later."), 503)

    for error_type in (PoolTimeout, TooManyRequests, psycopg.Error, RedisError):
        application.add_exception_handler(error_type, dependency_error)

    @application.get("/health", tags=["operations"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/ready", tags=["operations"], responses={503: API_ERRORS[503]})
    async def readiness() -> dict[str, str]:
        try:
            with anyio.fail_after(5):
                await anyio.to_thread.run_sync(check_dependencies, application, abandon_on_cancel=True)
        except TimeoutError:
            raise unavailable() from None
        return {"status": "ready"}

    @application.get("/health/workers", tags=["operations"])
    def worker_health():
        status_path = config.worker_status_file
        if status_path is None:
            return {"status": "not_configured", "stale": True}
        if not status_path.is_file():
            return JSONResponse(status_code=503, content={"status": "unavailable", "stale": True})
        try:
            data = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return JSONResponse(status_code=503, content={"status": "unavailable", "stale": True})
        if not isinstance(data, dict):
            return JSONResponse(status_code=503, content={"status": "unavailable", "stale": True})
        status = data.get("status")
        if status in {"stopped", "exhausted"}:
            return JSONResponse(status_code=503, content={**data, "stale": False})
        raw_updated = data.get("updated_at")
        if not isinstance(raw_updated, str):
            return JSONResponse(status_code=503, content={**data, "status": "stale", "stale": True})
        try:
            updated_at = datetime.fromisoformat(raw_updated)
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
        except ValueError:
            return JSONResponse(status_code=503, content={**data, "status": "stale", "stale": True})
        age_seconds = max(0.0, (datetime.now(timezone.utc) - updated_at).total_seconds())
        stale_after = max(120.0, float(config.worker_idle_max_seconds) * 2.0 + 30.0)
        if age_seconds > stale_after:
            return JSONResponse(
                status_code=503,
                content={**data, "status": "stale", "stale": True, "age_seconds": round(age_seconds, 1)},
            )
        return {**data, "stale": False, "age_seconds": round(age_seconds, 1)}

    if config.serve_frontend:
        dist_dir = (
            config.frontend_dist_dir
            if config.frontend_dist_dir is not None
            else Path(__file__).resolve().parents[2] / "frontend" / "dist"
        ).resolve()
        index_file = (dist_dir / "index.html").resolve()
        if not index_file.is_file() or not index_file.is_relative_to(dist_dir):
            raise RuntimeError("SERVE_FRONTEND=true requires a built frontend dist/index.html.")

        @application.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        def serve_spa(full_path: str):
            normalized = full_path.lstrip("/")
            if (
                normalized == "api"
                or normalized.startswith("api/")
                or normalized in {"health", "ready", "docs", "redoc", "openapi.json"}
            ):
                raise HTTPException(status_code=404)
            if normalized:
                parts = Path(normalized).parts
                if any(part.startswith(".") or part == ".." for part in parts):
                    raise HTTPException(status_code=404)
                candidate = (dist_dir / normalized).resolve()
                if candidate.is_relative_to(dist_dir) and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(index_file)

    return application


app = create_app()
