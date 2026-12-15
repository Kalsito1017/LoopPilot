"""Playwright browser controller and session manager."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from app.browser.observer import Observer
from app.config.logging import get_logger
from app.domain import FailureCategory

logger = get_logger(__name__)

_REF_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class ActionExecutionError(Exception):
    def __init__(self, message: str, *, category: FailureCategory = FailureCategory.BROWSER_ERROR) -> None:
        super().__init__(message)
        self.message = message
        self.category = category


def classify_playwright_error(exc: Exception, *, default: FailureCategory = FailureCategory.BROWSER_ERROR) -> FailureCategory:
    message = str(exc).lower()
    if isinstance(exc, PlaywrightTimeoutError) or "timeout" in message:
        return FailureCategory.TIMEOUT
    if any(token in message for token in ("net::err", "err_connection", "err_name_not_resolved", "err_internet_disconnected")):
        return FailureCategory.NETWORK_ERROR
    return default


class BrowserController:
    """Controlled interface between the agent and a single task's browser page."""

    def __init__(self, *, manager: "BrowserManager", task_id: str, context: BrowserContext, page: Page, observer: Observer) -> None:
        self.manager = manager
        self.task_id = task_id
        self.context = context
        self.page = page
        self.observer = observer
        self.timeout_ms = manager.timeout_ms

    # --- observation --------------------------------------------------------
    async def _ensure_allowed_landing(self) -> None:
        """Defense-in-depth: never observe or act on a page that left the allowlist (e.g. via redirect)."""
        url = self.page.url
        parsed = urlparse(url)
        if parsed.scheme in {"http", "https"} and not self.manager.is_host_allowed(parsed.hostname):
            # Clear the page so untrusted external content is not kept open.
            try:
                await self.page.goto("about:blank", timeout=self.timeout_ms)
            except PlaywrightError:
                pass
            raise ActionExecutionError(
                f"Navigation landed on disallowed host {parsed.hostname!r} ({url}); blocked by allowlist.",
                category=FailureCategory.SAFETY_VIOLATION,
            )

    async def observe(self, iteration: int, label: str | None = None) -> dict[str, Any]:
        await self._ensure_allowed_landing()
        return await self.observer.capture(
            self,
            task_id=self.task_id,
            iteration=iteration,
            artifacts_dir=self.manager.artifacts_dir,
            label=label,
        )

    async def screenshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        await self.page.screenshot(path=str(path), full_page=False)

    # --- basic page getters used by verification ----------------------------
    async def current_url(self) -> str:
        return self.page.url

    async def current_title(self) -> str:
        return await self.page.title()

    async def page_text(self) -> str:
        try:
            text = await self.page.evaluate(
                "() => (document.body && document.body.innerText) ? document.body.innerText : ''"
            )
        except PlaywrightError:
            text = ""
        return "\n".join(
            " ".join(line.split()).strip()
            for line in str(text).splitlines()
            if line.strip()
        )

    async def count_role(self, role: str, name: str | None = None) -> int:
        try:
            if name:
                locator = self.page.get_by_role(role, name=name)
            else:
                locator = self.page.get_by_role(role)
            return await locator.count()
        except PlaywrightError:
            return 0

    async def count_selector(self, selector: str) -> int:
        try:
            return await self.page.locator(selector).count()
        except PlaywrightError:
            return 0

    # --- helpers ------------------------------------------------------------
    def _locator(self, ref: str) -> Any:
        if not ref or not _REF_RE.match(str(ref)):
            raise ActionExecutionError(
                f"Invalid element reference: {ref!r}", category=FailureCategory.INVALID_ACTION
            )
        return self.page.locator(f'[data-lp-ref="{ref}"]')

    async def _settle(self) -> None:
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=self.timeout_ms)
        except PlaywrightError:
            pass
        try:
            await self.page.wait_for_timeout(120)
        except PlaywrightError:
            pass

    async def _require_locator(self, ref: str) -> Any:
        locator = self._locator(ref)
        try:
            count = await locator.count()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Could not resolve element {ref}: {exc}", category=classify_playwright_error(exc)
            ) from exc
        if count == 0:
            raise ActionExecutionError(
                f"Element reference {ref!r} was not found on the current page. Re-observe before acting.",
                category=FailureCategory.INVALID_ACTION,
            )
        return locator.first

    # --- browser actions ----------------------------------------------------
    async def goto(self, url: str) -> dict[str, Any]:
        try:
            response = await self.page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            await self._settle()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Navigation to {url} failed: {exc}",
                category=classify_playwright_error(exc, default=FailureCategory.NETWORK_ERROR),
            ) from exc
        await self._ensure_allowed_landing()
        return {"status": response.status if response else None, "url": self.page.url}

    async def click(self, ref: str) -> dict[str, Any]:
        locator = await self._require_locator(ref)
        try:
            await locator.click(timeout=self.timeout_ms)
            await self._settle()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Click on {ref!r} failed: {exc}", category=classify_playwright_error(exc)
            ) from exc
        await self._ensure_allowed_landing()
        return {"url": self.page.url}

    async def fill(self, ref: str, value: str) -> dict[str, Any]:
        locator = await self._require_locator(ref)
        try:
            input_type = (await locator.get_attribute("type") or "text").lower()
            await locator.fill(str(value), timeout=self.timeout_ms)
            actual = await locator.input_value(timeout=self.timeout_ms)
            if input_type == "password":
                return {"input_type": input_type, "value_masked": True, "has_value": bool(actual)}
            return {"input_type": input_type, "value": actual, "value_masked": False}
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Fill on {ref!r} failed: {exc}", category=classify_playwright_error(exc)
            ) from exc

    async def select(self, ref: str, value: str) -> dict[str, Any]:
        locator = await self._require_locator(ref)
        try:
            try:
                await locator.select_option(value=str(value), timeout=self.timeout_ms)
            except PlaywrightError:
                await locator.select_option(label=str(value), timeout=self.timeout_ms)
            values = await locator.evaluate(
                "el => Array.from(el.selectedOptions || []).map(o => o.value)"
            )
            labels = await locator.evaluate(
                "el => Array.from(el.selectedOptions || []).map(o => (o.textContent || '').trim())"
            )
            await self._settle()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Select on {ref!r} failed: {exc}", category=classify_playwright_error(exc)
            ) from exc
        await self._ensure_allowed_landing()
        return {"selected_values": values, "selected_labels": labels}

    async def press(self, ref: str, key: str) -> dict[str, Any]:
        locator = await self._require_locator(ref)
        try:
            await locator.press(key, timeout=self.timeout_ms)
            await self._settle()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Press on {ref!r} failed: {exc}", category=classify_playwright_error(exc)
            ) from exc
        await self._ensure_allowed_landing()
        return {"url": self.page.url}

    async def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        delta = abs(int(amount or 600))
        if direction == "up":
            delta = -delta
        try:
            await self.page.mouse.wheel(0, delta)
            await self._settle()
            return {"direction": direction, "amount": abs(delta)}
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Scroll failed: {exc}", category=classify_playwright_error(exc)
            ) from exc

    async def wait(self, milliseconds: int) -> dict[str, Any]:
        ms = max(0, min(int(milliseconds or 0), 10_000))
        try:
            await self.page.wait_for_timeout(ms)
            return {"waited_ms": ms}
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Wait failed: {exc}", category=classify_playwright_error(exc)
            ) from exc

    async def back(self) -> dict[str, Any]:
        try:
            await self.page.go_back(wait_until="domcontentloaded", timeout=self.timeout_ms)
            await self._settle()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Back navigation failed: {exc}", category=classify_playwright_error(exc)
            ) from exc
        await self._ensure_allowed_landing()
        return {"url": self.page.url}

    async def close(self) -> None:
        try:
            await self.context.close()
        except PlaywrightError:
            pass


class BrowserManager:
    """Owns the Playwright browser and per-task browser contexts."""

    def __init__(
        self,
        *,
        headless: bool = True,
        timeout_ms: int = 15_000,
        slow_mo_ms: int = 0,
        viewport_width: int = 1280,
        viewport_height: int = 800,
        artifacts_dir: Path = Path("./data/artifacts"),
        max_observation_chars: int = 6000,
        screenshots_enabled: bool = True,
        allowed_domains: list[str] | None = None,
    ) -> None:
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.slow_mo_ms = slow_mo_ms
        self.viewport = {"width": viewport_width, "height": viewport_height}
        self.artifacts_dir = Path(artifacts_dir)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.observer = Observer(
            max_chars=max_observation_chars,
            screenshots_enabled=screenshots_enabled,
        )
        domains = allowed_domains if allowed_domains is not None else ["localhost", "127.0.0.1"]
        self.allowed_domains = [d.lower().strip(".") for d in domains if d and d.strip()]
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._controllers: dict[str, BrowserController] = {}

    def is_host_allowed(self, hostname: str | None) -> bool:
        if not hostname:
            return False
        host = hostname.lower().strip(".")
        return any(host == allowed or host.endswith(f".{allowed}") for allowed in self.allowed_domains)

    async def _guard_navigation(self, route: Any) -> None:
        """Enforce the domain allowlist on main-frame navigation requests (including redirects)."""
        try:
            request = route.request
            if request.is_navigation_request():
                parsed = urlparse(request.url)
                if parsed.scheme in {"http", "https"} and not self.is_host_allowed(parsed.hostname):
                    logger.warning(
                        "blocked_navigation_outside_allowlist",
                        extra={"url": request.url, "host": parsed.hostname},
                    )
                    await route.abort("blockedbyclient")
                    return
            await route.continue_()
        except PlaywrightError:
            try:
                await route.continue_()
            except PlaywrightError:
                pass

    async def _configure_context(self, context: BrowserContext) -> None:
        await context.route("**/*", self._guard_navigation)

    async def start(self) -> None:
        if self._browser is not None:
            return
        self._playwright = await async_playwright().start()
        launch_args: dict[str, Any] = {
            "headless": self.headless,
            "args": ["--no-sandbox", "--disable-dev-shm-usage"],
        }
        if self.slow_mo_ms:
            launch_args["slow_mo"] = self.slow_mo_ms
        self._browser = await self._playwright.chromium.launch(**launch_args)

    async def get_or_create(self, task_id: str) -> BrowserController:
        existing = self._controllers.get(task_id)
        if existing is not None:
            try:
                if not existing.page.is_closed():
                    return existing
            except Exception:  # noqa: BLE001
                pass
            self._controllers.pop(task_id, None)
        await self.start()
        assert self._browser is not None
        context = await self._browser.new_context(
            viewport=self.viewport,
            ignore_https_errors=True,
        )
        await self._configure_context(context)
        page = await context.new_page()
        page.set_default_timeout(self.timeout_ms)
        page.set_default_navigation_timeout(self.timeout_ms)
        controller = BrowserController(
            manager=self,
            task_id=task_id,
            context=context,
            page=page,
            observer=self.observer,
        )
        self._controllers[task_id] = controller
        return controller

    async def has_controller(self, task_id: str) -> bool:
        return task_id in self._controllers

    async def close_task(self, task_id: str) -> None:
        controller = self._controllers.pop(task_id, None)
        if controller is not None:
            await controller.close()

    async def shutdown(self) -> None:
        for task_id in list(self._controllers.keys()):
            await self.close_task(task_id)
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:  # noqa: BLE001
                pass
            self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:  # noqa: BLE001
                pass
            self._playwright = None

    async def new_page(self) -> tuple[BrowserContext, Page]:
        """Create an ad-hoc browser context/page (used by tests)."""
        await self.start()
        assert self._browser is not None
        context = await self._browser.new_context(viewport=self.viewport, ignore_https_errors=True)
        await self._configure_context(context)
        page = await context.new_page()
        page.set_default_timeout(self.timeout_ms)
        return context, page
