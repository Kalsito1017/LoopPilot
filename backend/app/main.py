"""LoopPilot FastAPI application entry point."""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import approvals as approvals_api
from app.api import benchmarks as benchmarks_api
from app.api import human_requests as human_requests_api
from app.api import metrics as metrics_api
from app.api import tasks as tasks_api
from app.browser.controller import BrowserManager
from app.config.logging import configure_logging, get_logger
from app.config.redaction import register_secret
from app.config.settings import Settings, get_settings
from app.database.session import create_all, dispose_db, init_db
from app.evaluation.runner import BenchmarkRunner
from app.execution.events import EventBus
from app.execution.worker import TaskWorker
from app.models.openai_compatible import provider_from_settings

logger = get_logger(__name__)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings_obj = resolved_settings
        configure_logging(settings_obj.log_level)
        register_secret(settings_obj.llm_api_key)
        settings_obj.artifacts_path.mkdir(parents=True, exist_ok=True)
        settings_obj.uploads_path.mkdir(parents=True, exist_ok=True)
        sample_upload = settings_obj.uploads_path / "sample-resume.txt"
        if not sample_upload.exists():
            sample_upload.write_text(
                "LoopPilot sample applicant resume\nRole: Backend Engineer\nSkills: Python, FastAPI\n"
            )
        init_db(settings_obj.database_url)
        await create_all()

        event_bus = EventBus()
        browser_manager = BrowserManager(
            headless=settings_obj.browser_headless,
            timeout_ms=settings_obj.browser_timeout_ms,
            slow_mo_ms=settings_obj.browser_slow_mo_ms,
            viewport_width=settings_obj.browser_viewport_width,
            viewport_height=settings_obj.browser_viewport_height,
            artifacts_dir=settings_obj.artifacts_path,
            uploads_dir=settings_obj.uploads_path,
            max_download_bytes=settings_obj.max_download_bytes,
            max_observation_chars=settings_obj.max_observation_chars,
            screenshots_enabled=settings_obj.browser_screenshots_enabled,
            allowed_domains=settings_obj.allowed_domain_list,
        )
        provider = provider_from_settings(settings_obj)
        worker: TaskWorker | None = None
        if settings_obj.worker_enabled:
            worker = TaskWorker(
                settings=settings_obj,
                browser_manager=browser_manager,
                event_bus=event_bus,
                provider=provider,
            )
        benchmark_runner = BenchmarkRunner(
            settings=settings_obj,
            event_bus=event_bus,
            provider=provider,
            worker=worker,
            browser_manager=browser_manager,
        )
        app.state.settings = settings_obj
        app.state.event_bus = event_bus
        app.state.browser_manager = browser_manager
        app.state.provider = provider
        app.state.worker = worker
        app.state.benchmark_runner = benchmark_runner

        if worker is not None:
            await worker.start()
        logger.info(
            "looppilot_started",
            extra={
                "environment": settings_obj.environment,
                "model": settings_obj.llm_model,
                "worker_enabled": settings_obj.worker_enabled,
                "llm_configured": bool(settings_obj.llm_api_key),
            },
        )
        try:
            yield
        finally:
            await benchmark_runner.shutdown()
            if worker is not None:
                await worker.stop()
            else:
                await provider.aclose()
            await browser_manager.shutdown()
            await dispose_db()

    app = FastAPI(
        title=resolved_settings.app_name,
        description="Autonomous browser agent with verification, recovery, observability and evaluation.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        token = (resolved_settings.api_auth_token or "").strip()
        path = request.url.path
        if token and request.method != "OPTIONS" and path.startswith("/api/") and path != "/api/health":
            supplied = None
            auth_header = request.headers.get("authorization")
            if auth_header and auth_header.lower().startswith("bearer "):
                supplied = auth_header[7:].strip()
            if not supplied:
                supplied = request.headers.get("x-api-key")
            if not supplied:
                # EventSource cannot set headers; SSE clients may pass api_key as a query param.
                supplied = request.query_params.get("api_key")
            if not supplied or not hmac.compare_digest(supplied, token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Invalid or missing API token"},
                    headers={"WWW-Authenticate": "Bearer"},
                )
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; font-src 'self' data:; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )
        return response

    app.include_router(metrics_api.router, prefix="/api")
    app.include_router(tasks_api.router, prefix="/api")
    app.include_router(approvals_api.router, prefix="/api")
    app.include_router(human_requests_api.router, prefix="/api")
    app.include_router(benchmarks_api.router, prefix="/api")

    if FRONTEND_DIST.is_dir() and (FRONTEND_DIST / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
    else:
        @app.get("/")
        async def root() -> JSONResponse:
            return JSONResponse(
                {
                    "app": resolved_settings.app_name,
                    "message": "LoopPilot API is running. Build the frontend or use the Vite dev server.",
                    "health": "/api/health",
                    "docs": "/docs",
                }
            )

    return app


app = create_app()
