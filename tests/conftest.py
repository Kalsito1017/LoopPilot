"""Shared pytest fixtures: fixture-site server, isolated DB, browser manager."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import uvicorn
from app.browser.controller import BrowserManager
from app.config.settings import Settings
from app.database.session import create_all, dispose_db, init_db
from app.execution.events import EventBus


@pytest.fixture(scope="session")
def fixture_base_url() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = uvicorn.Config(
        "fixture_site.app:app", host="127.0.0.1", port=port, log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            response = httpx.get(f"{base}/health", timeout=0.5)
            if response.status_code == 200:
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.05)
    else:
        raise RuntimeError("Fixture site did not start in time")
    yield base
    server.should_exit = True
    thread.join(timeout=5)


def make_settings(tmp_path: Path, fixture_base_url: str) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        artifacts_dir=tmp_path / "artifacts",
        uploads_dir=tmp_path / "uploads",
        fixture_base_url=fixture_base_url,
        worker_enabled=False,
        retry_base_delay_seconds=0.0,
        browser_headless=True,
        browser_timeout_ms=5000,
        browser_screenshots_enabled=True,
        llm_api_key="test-key",
        llm_model="scripted-test",
        llm_base_url="https://llm.invalid",
        allowed_domains="localhost,127.0.0.1",
        approval_required_enabled=True,
        benchmark_trials=1,
        log_level="WARNING",
        max_observation_chars=6000,
    )


@pytest_asyncio.fixture
async def settings(tmp_path: Path, fixture_base_url: str) -> Settings:
    cfg = make_settings(tmp_path, fixture_base_url)
    cfg.artifacts_path.mkdir(parents=True, exist_ok=True)
    cfg.uploads_path.mkdir(parents=True, exist_ok=True)
    (cfg.uploads_path / "sample-resume.txt").write_text("LoopPilot sample applicant resume\n")
    init_db(cfg.database_url)
    await create_all()
    yield cfg
    await dispose_db()


@pytest_asyncio.fixture
async def browser_manager(settings: Settings):
    manager = BrowserManager(
        headless=True,
        timeout_ms=settings.browser_timeout_ms,
        artifacts_dir=settings.artifacts_path,
        uploads_dir=settings.uploads_path,
        max_download_bytes=settings.max_download_bytes,
        max_observation_chars=settings.max_observation_chars,
        screenshots_enabled=True,
    )
    yield manager
    await manager.shutdown()


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()
