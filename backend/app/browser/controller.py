"""Playwright browser controller and session manager."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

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
    if "not found" in message or "invalid" in message:
        return default
    return default


class BrowserController:
    """Controlled interface between the agent and a single task's browser session."""

    def __init__(self, *, manager: "BrowserManager", task_id: str, context: BrowserContext, page: Page, observer: Observer) -> None:
        self.manager = manager
        self.task_id = task_id
        self.context = context
        self.page = page
        self.observer = observer
        self.timeout_ms = manager.timeout_ms
        self._ref_frames: dict[str, Any] = {}
        self._dialog_choice: str | None = None
        self._dialog_prompt_text: str | None = None
        self._action_dialogs: list[dict[str, Any]] = []
        self._action_downloads: list[dict[str, Any]] = []
        self._dialog_tasks: set[asyncio.Task[Any]] = set()
        self._download_tasks: set[asyncio.Task[Any]] = set()
        self._attach_page(page)
        try:
            self.context.on("page", self._on_new_page)
        except Exception:  # noqa: BLE001
            pass

    # --- event wiring -------------------------------------------------------
    def _attach_page(self, page: Page) -> None:
        page.set_default_timeout(self.timeout_ms)
        page.set_default_navigation_timeout(self.timeout_ms)
        page.on("dialog", self._on_dialog)
        page.on("download", self._on_download)

    def _on_new_page(self, page: Page) -> None:
        try:
            self._attach_page(page)
        except Exception as exc:  # noqa: BLE001
            logger.debug("attach_new_page_failed", extra={"task_id": self.task_id, "error": str(exc)[:200]})

    def _on_dialog(self, dialog: Any) -> None:
        task = asyncio.create_task(self._handle_dialog(dialog))
        self._dialog_tasks.add(task)
        task.add_done_callback(self._dialog_tasks.discard)

    async def _handle_dialog(self, dialog: Any) -> None:
        dialog_type = getattr(dialog, "type", "alert") or "alert"
        choice = self._dialog_choice or ("accept" if dialog_type == "alert" else "dismiss")
        if dialog_type == "alert":
            choice = "accept"
        record = {
            "type": dialog_type,
            "message": getattr(dialog, "message", "") or "",
            "default_value": getattr(dialog, "default_value", None),
            "action": choice,
        }
        self._action_dialogs.append(record)
        try:
            if choice == "accept":
                if dialog_type == "prompt":
                    await dialog.accept(self._dialog_prompt_text or "")
                else:
                    await dialog.accept()
            else:
                await dialog.dismiss()
        except PlaywrightError:
            pass

    def _on_download(self, download: Any) -> None:
        task = asyncio.create_task(self._handle_download(download))
        self._download_tasks.add(task)
        task.add_done_callback(self._download_tasks.discard)

    async def _handle_download(self, download: Any) -> None:
        suggested = getattr(download, "suggested_filename", None) or "download.bin"
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(suggested).name).strip("._") or "download.bin"
        downloads_dir = self.manager.artifacts_dir / self.task_id / "downloads"
        try:
            downloads_dir.mkdir(parents=True, exist_ok=True)
            target = downloads_dir / safe_name
            counter = 1
            while target.exists():
                stem, suffix = Path(safe_name).stem, Path(safe_name).suffix
                target = downloads_dir / f"{stem}_{counter}{suffix}"
                counter += 1
            await download.save_as(str(target))
            size = target.stat().st_size
            if size > self.manager.max_download_bytes:
                target.unlink(missing_ok=True)
                self._action_downloads.append(
                    {
                        "filename": target.name,
                        "suggested_filename": suggested,
                        "completed": False,
                        "error": f"Download exceeds max size ({size} > {self.manager.max_download_bytes})",
                        "url": getattr(download, "url", ""),
                    }
                )
                return
            relative = f"{self.task_id}/downloads/{target.name}"
            self._action_downloads.append(
                {
                    "filename": target.name,
                    "suggested_filename": suggested,
                    "path": relative,
                    "size_bytes": size,
                    "url": getattr(download, "url", ""),
                    "completed": True,
                }
            )
        except Exception as exc:  # noqa: BLE001
            self._action_downloads.append(
                {
                    "filename": safe_name,
                    "suggested_filename": suggested,
                    "completed": False,
                    "error": str(exc)[:300],
                }
            )

    def _reset_action_aux(self, dialog_action: str | None = None, dialog_prompt_text: str | None = None) -> None:
        self._dialog_choice = dialog_action
        self._dialog_prompt_text = dialog_prompt_text
        self._action_dialogs = []
        self._action_downloads = []

    async def _drain_action_aux(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        # Allow event callbacks to create their tasks, then await completion.
        await asyncio.sleep(0.05)
        tasks = list(self._dialog_tasks) + list(self._download_tasks)
        if tasks:
            timeout = min(10.0, max(1.0, self.timeout_ms / 1000))
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)
            except asyncio.TimeoutError:
                pass
        dialogs = list(self._action_dialogs)
        downloads = list(self._action_downloads)
        self._dialog_choice = None
        self._dialog_prompt_text = None
        self._action_dialogs = []
        self._action_downloads = []
        return dialogs, downloads

    # --- observation --------------------------------------------------------
    async def _ensure_allowed_landing(self) -> None:
        """Defense-in-depth: never observe or act on a page that left the allowlist (e.g. via redirect)."""
        url = self.page.url
        parsed = urlparse(url)
        if parsed.scheme in {"http", "https"} and not self.manager.is_host_allowed(parsed.hostname):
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
        parts: list[str] = []
        try:
            main_text = await self.page.evaluate(
                """() => {
                    const parts = [];
                    if (document.body) parts.push(document.body.innerText || '');
                    const walk = (root) => {
                      let all = [];
                      try { all = root.querySelectorAll ? root.querySelectorAll('*') : []; } catch (e) { all = []; }
                      for (const el of all) {
                        if (el.shadowRoot) {
                          parts.push(el.shadowRoot.textContent || '');
                          walk(el.shadowRoot);
                        }
                      }
                    };
                    walk(document);
                    return parts.join('\\n');
                }"""
            )
            parts.append(str(main_text or ""))
        except PlaywrightError:
            pass
        for frame in list(self.page.frames):
            if frame == self.page.main_frame:
                continue
            try:
                frame_text = await frame.evaluate(
                    "() => (document.body && document.body.innerText) ? document.body.innerText : ''"
                )
                parts.append(str(frame_text or ""))
            except PlaywrightError:
                continue
        combined = "\n".join(parts)
        lines: list[str] = []
        for line in combined.splitlines():
            cleaned = " ".join(line.split()).strip()
            if cleaned and (not lines or lines[-1] != cleaned):
                lines.append(cleaned)
        return "\n".join(lines)

    async def get_tabs(self) -> list[dict[str, Any]]:
        pages = [p for p in self.context.pages if not p.is_closed()]
        active_index = 0
        for index, page in enumerate(pages):
            try:
                if page == self.page:
                    active_index = index
                    break
            except Exception:  # noqa: BLE001
                continue
        tabs: list[dict[str, Any]] = []
        for index, page in enumerate(pages):
            try:
                title = await page.title()
            except PlaywrightError:
                title = ""
            tabs.append(
                {
                    "index": index,
                    "url": page.url,
                    "title": title,
                    "active": index == active_index,
                }
            )
        return tabs

    async def count_role(self, role: str, name: str | None = None) -> int:
        total = 0
        frames: list[Any] = [self.page] + [
            f for f in list(self.page.frames) if f != self.page.main_frame
        ]
        for frame in frames:
            try:
                if name:
                    locator = frame.get_by_role(role, name=name)  # type: ignore[arg-type]
                else:
                    locator = frame.get_by_role(role)  # type: ignore[arg-type]
                total += await locator.count()
            except PlaywrightError:
                continue
        return total

    async def count_selector(self, selector: str) -> int:
        total = 0
        frames: list[Any] = [self.page] + [
            f for f in list(self.page.frames) if f != self.page.main_frame
        ]
        for frame in frames:
            try:
                total += await frame.locator(selector).count()
            except PlaywrightError:
                continue
        return total

    # --- helpers ------------------------------------------------------------
    def _locator(self, ref: str) -> Any:
        if not ref or not _REF_RE.match(str(ref)):
            raise ActionExecutionError(
                f"Invalid element reference: {ref!r}", category=FailureCategory.INVALID_ACTION
            )
        frame = self._ref_frames.get(str(ref))
        if frame is not None:
            return frame.locator(f'[data-lp-ref="{ref}"]')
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

    async def click(
        self,
        ref: str,
        *,
        dialog_action: str | None = None,
        dialog_prompt_text: str | None = None,
    ) -> dict[str, Any]:
        locator = await self._require_locator(ref)
        self._reset_action_aux(dialog_action, dialog_prompt_text)
        pages_before = len([p for p in self.context.pages if not p.is_closed()])
        try:
            await locator.click(timeout=self.timeout_ms)
            await self._settle()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Click on {ref!r} failed: {exc}", category=classify_playwright_error(exc)
            ) from exc
        await self._ensure_allowed_landing()
        dialogs, downloads = await self._drain_action_aux()
        pages_after = len([p for p in self.context.pages if not p.is_closed()])
        result: dict[str, Any] = {"url": self.page.url}
        if dialogs:
            result["dialogs"] = dialogs
        if downloads:
            result["downloads"] = downloads
        if pages_after > pages_before:
            result["new_tab"] = True
            result["tab_count"] = pages_after
        return result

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

    async def upload(self, ref: str, filename: str) -> dict[str, Any]:
        locator = await self._require_locator(ref)
        raw_name = Path(str(filename or "")).name
        if not raw_name or raw_name in {".", ".."}:
            raise ActionExecutionError(
                "Upload requires a safe filename from the uploads directory",
                category=FailureCategory.INVALID_ACTION,
            )
        uploads_dir = self.manager.uploads_dir.resolve()
        candidate = (uploads_dir / raw_name).resolve()
        if not candidate.is_relative_to(uploads_dir) or not candidate.is_file():
            raise ActionExecutionError(
                f"Upload file {raw_name!r} was not found in the uploads directory",
                category=FailureCategory.INVALID_ACTION,
            )
        try:
            await locator.set_input_files(str(candidate), timeout=self.timeout_ms)
            files = await locator.evaluate(
                "el => Array.from(el.files || []).map(f => ({name: f.name, size: f.size}))"
            )
            return {"filename": raw_name, "files": files}
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Upload on {ref!r} failed: {exc}", category=classify_playwright_error(exc)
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

    async def press(
        self,
        ref: str,
        key: str,
        *,
        dialog_action: str | None = None,
        dialog_prompt_text: str | None = None,
    ) -> dict[str, Any]:
        locator = await self._require_locator(ref)
        self._reset_action_aux(dialog_action, dialog_prompt_text)
        pages_before = len([p for p in self.context.pages if not p.is_closed()])
        try:
            await locator.press(key, timeout=self.timeout_ms)
            await self._settle()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Press on {ref!r} failed: {exc}", category=classify_playwright_error(exc)
            ) from exc
        await self._ensure_allowed_landing()
        dialogs, downloads = await self._drain_action_aux()
        pages_after = len([p for p in self.context.pages if not p.is_closed()])
        result: dict[str, Any] = {"url": self.page.url}
        if dialogs:
            result["dialogs"] = dialogs
        if downloads:
            result["downloads"] = downloads
        if pages_after > pages_before:
            result["new_tab"] = True
            result["tab_count"] = pages_after
        return result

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

    async def switch_tab(self, index: int) -> dict[str, Any]:
        pages = [p for p in self.context.pages if not p.is_closed()]
        if not isinstance(index, int) or index < 0 or index >= len(pages):
            raise ActionExecutionError(
                f"Tab index {index!r} is out of range (open tabs: {len(pages)})",
                category=FailureCategory.INVALID_ACTION,
            )
        target = pages[index]
        self.page = target
        self._ref_frames.clear()
        try:
            await target.wait_for_load_state("domcontentloaded", timeout=min(self.timeout_ms, 5000))
        except PlaywrightError:
            pass
        await self._settle()
        await self._ensure_allowed_landing()
        try:
            title = await target.title()
        except PlaywrightError:
            title = ""
        return {"index": index, "url": target.url, "title": title}

    async def close_tab(self) -> dict[str, Any]:
        pages = [p for p in self.context.pages if not p.is_closed()]
        if len(pages) <= 1:
            raise ActionExecutionError(
                "Cannot close the last remaining tab", category=FailureCategory.INVALID_ACTION
            )
        closing = self.page
        try:
            index = pages.index(closing)
        except ValueError:
            index = len(pages) - 1
        try:
            await closing.close()
        except PlaywrightError as exc:
            raise ActionExecutionError(
                f"Closing tab failed: {exc}", category=classify_playwright_error(exc)
            ) from exc
        remaining = [p for p in self.context.pages if not p.is_closed()]
        self.page = remaining[min(index, len(remaining) - 1)]
        self._ref_frames.clear()
        await self._ensure_allowed_landing()
        return {"closed": True, "url": self.page.url, "tabs_remaining": len(remaining)}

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
        uploads_dir: Path = Path("./data/uploads"),
        max_download_bytes: int = 25_000_000,
        max_observation_chars: int = 6000,
        screenshots_enabled: bool = True,
        allowed_domains: list[str] | None = None,
    ) -> None:
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.slow_mo_ms = slow_mo_ms
        self.viewport: Any = {"width": viewport_width, "height": viewport_height}
        self.artifacts_dir = Path(artifacts_dir)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir = Path(uploads_dir)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.max_download_bytes = max_download_bytes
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
            accept_downloads=True,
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
        context = await self._browser.new_context(
            viewport=self.viewport, ignore_https_errors=True, accept_downloads=True
        )
        await self._configure_context(context)
        page = await context.new_page()
        page.set_default_timeout(self.timeout_ms)
        return context, page
