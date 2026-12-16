"""Config, health and metrics endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select

from app.database.models import BenchmarkRun
from app.database.session import ping_db, session_scope
from app.execution.metrics import aggregate_metrics

router = APIRouter(tags=["metrics"])


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    db_ok = await ping_db()
    return {
        "status": "ok" if db_ok else "degraded",
        "app": settings.app_name,
        "environment": settings.environment,
        "database": "ok" if db_ok else "unavailable",
        "provider": getattr(getattr(request.app.state, "provider", None), "name", None),
        "model": settings.llm_model,
        "llm_configured": bool(settings.llm_api_key),
        "worker_enabled": bool(settings.worker_enabled),
        "auth_required": bool(settings.api_auth_token.strip()),
    }


@router.get("/config")
async def public_config(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    return {
        "app_name": settings.app_name,
        "environment": settings.environment,
        "llm": {
            "provider": "openai_compatible",
            "base_url": settings.llm_base_url,
            "model": settings.llm_model,
            "structured_mode": settings.llm_structured_mode,
            "configured": bool(settings.llm_api_key),
            "input_cost_per_mtok": settings.llm_input_cost_per_mtok,
            "output_cost_per_mtok": settings.llm_output_cost_per_mtok,
            "escalation_model": settings.escalation_model or None,
            "escalation_enabled": bool(settings.escalation_model),
            "escalation_input_cost_per_mtok": settings.escalation_pricing_rates()[0],
            "escalation_output_cost_per_mtok": settings.escalation_pricing_rates()[1],
        },
        "budgets": {
            "max_iterations": settings.default_max_iterations,
            "max_retries_per_action": settings.default_max_retries_per_action,
            "max_duration_seconds": settings.default_max_duration_seconds,
            "max_tokens": settings.default_max_tokens,
            "max_cost_usd": settings.default_max_cost_usd,
            "max_consecutive_failures": settings.default_max_consecutive_failures,
        },
        "safety": {
            "allowed_domains": settings.allowed_domain_list,
            "sensitive_patterns": settings.sensitive_pattern_list,
            "approval_required_enabled": settings.approval_required_enabled,
        },
        "fixture_base_url": settings.fixture_base_url,
        "worker_enabled": settings.worker_enabled,
        "worker": {
            "concurrency": settings.worker_concurrency,
            "lease_seconds": settings.worker_lease_seconds,
            "poll_interval_seconds": settings.worker_poll_interval_seconds,
        },
        "browser": {
            "headless": settings.browser_headless,
            "screenshots_enabled": settings.browser_screenshots_enabled,
        },
    }


@router.get("/metrics")
async def metrics() -> dict[str, Any]:
    async with session_scope() as session:
        data = await aggregate_metrics(session)
        latest_run = (
            await session.execute(
                select(BenchmarkRun).order_by(BenchmarkRun.created_at.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if latest_run is not None:
            data["latest_benchmark"] = {
                "id": latest_run.id,
                "name": latest_run.name,
                "status": latest_run.status,
                "summary": latest_run.summary or {},
                "created_at": latest_run.created_at.isoformat() if latest_run.created_at else None,
            }
        else:
            data["latest_benchmark"] = None
        return data
