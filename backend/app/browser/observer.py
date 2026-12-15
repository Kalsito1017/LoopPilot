"""DOM-first page observation: accessibility-ish snapshot, interactive refs, screenshot."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config.logging import get_logger

logger = get_logger(__name__)

OBSERVER_JS = r"""
() => {
  document.querySelectorAll('[data-lp-ref]').forEach(el => el.removeAttribute('data-lp-ref'));

  const isVisible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();

  const roleFor = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (['button', 'submit', 'reset'].includes(t)) return 'button';
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'search') return 'searchbox';
      return 'textbox';
    }
    return 'generic';
  };

  const nameFor = (el) => {
    let name = el.getAttribute('aria-label') || '';
    if (!name && el.getAttribute('aria-labelledby')) {
      const ids = el.getAttribute('aria-labelledby').split(/\s+/);
      name = ids.map(id => {
        const ref = document.getElementById(id);
        return ref ? ref.innerText : '';
      }).join(' ');
    }
    if (!name && el.labels && el.labels.length) {
      name = Array.from(el.labels).map(l => l.innerText || '').join(' ');
    }
    const tag = el.tagName.toLowerCase();
    if (!name && tag === 'input') {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (['button', 'submit', 'reset'].includes(t)) name = el.value || '';
      else name = el.getAttribute('placeholder') || el.getAttribute('name') || '';
    }
    if (!name && (tag === 'button' || tag === 'a')) name = el.innerText || '';
    if (!name && tag === 'img') name = el.getAttribute('alt') || '';
    if (!name && el.querySelector) {
      const img = el.querySelector('img[alt]');
      if (img) name = img.getAttribute('alt') || '';
    }
    if (!name) name = el.getAttribute('title') || el.getAttribute('placeholder') || '';
    return clean(name).slice(0, 160);
  };

  const valueFor = (el) => {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea') {
      if (type === 'password') return el.value ? '***' : '';
      if (type === 'checkbox' || type === 'radio') return el.checked ? 'checked' : 'unchecked';
      return String(el.value || '').slice(0, 200);
    }
    if (tag === 'select') {
      const selected = el.selectedOptions && el.selectedOptions[0];
      return selected ? clean(selected.textContent).slice(0, 200) : '';
    }
    return '';
  };

  const selector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'select', 'textarea',
    '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]',
    '[role="combobox"]', '[role="textbox"]', '[role="menuitem"]', '[role="tab"]',
    '[contenteditable="true"]', '[onclick]'
  ].join(',');

  const nodes = Array.from(document.querySelectorAll(selector));
  const seen = new Set();
  const elements = [];
  let counter = 0;
  for (const el of nodes) {
    if (seen.has(el)) continue;
    seen.add(el);
    if (!isVisible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'hidden') continue;
    counter += 1;
    if (counter > 100) break;
    const ref = 'e' + counter;
    el.setAttribute('data-lp-ref', ref);
    let href = null;
    if (tag === 'a') {
      href = el.getAttribute('href');
      try { href = el.href; } catch (e) {}
    }
    const item = {
      ref,
      role: roleFor(el),
      name: nameFor(el),
      value: valueFor(el),
      input_type: tag === 'input' ? (type || 'text') : null,
      href: href || null,
    };
    if (type === 'checkbox' || type === 'radio') item.checked = !!el.checked;
    elements.push(item);
  }

  const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
    .filter(isVisible)
    .map(h => clean(h.innerText).slice(0, 160))
    .filter(Boolean)
    .slice(0, 20);

  const rawText = (document.body && document.body.innerText) ? document.body.innerText : '';
  const text = rawText
    .split('\n')
    .map(line => line.replace(/[ \t]+/g, ' ').trim())
    .filter(Boolean)
    .join('\n');

  return {
    url: window.location.href,
    title: document.title || '',
    text,
    headings,
    elements,
  };
}
"""


class Observer:
    """Captures a structured observation of the current browser page."""

    def __init__(self, *, max_chars: int = 6000, screenshots_enabled: bool = True) -> None:
        self.max_chars = max_chars
        self.screenshots_enabled = screenshots_enabled

    async def capture(
        self,
        controller: Any,
        *,
        task_id: str,
        iteration: int,
        artifacts_dir: Path,
        label: str | None = None,
    ) -> dict[str, Any]:
        page = controller.page
        try:
            raw = await page.evaluate(OBSERVER_JS)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "observation_failed",
                extra={"task_id": task_id, "iteration": iteration, "error": str(exc)[:300]},
            )
            raw = {
                "url": controller.page.url if controller.page else "",
                "title": "",
                "text": "",
                "headings": [],
                "elements": [],
            }

        full_text = raw.get("text") or ""
        truncated = len(full_text) > self.max_chars
        text = full_text[: self.max_chars]
        if truncated:
            text = text.rstrip() + "\n...[truncated]"

        screenshot_path: str | None = None
        if self.screenshots_enabled:
            task_dir = artifacts_dir / task_id
            task_dir.mkdir(parents=True, exist_ok=True)
            suffix = f"_{label}" if label else ""
            file_path = task_dir / f"iter_{iteration:03d}{suffix}.png"
            try:
                await controller.screenshot(file_path)
                screenshot_path = f"{task_id}/{file_path.name}"
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "screenshot_failed",
                    extra={"task_id": task_id, "iteration": iteration, "error": str(exc)[:300]},
                )

        return {
            "url": raw.get("url") or "",
            "title": raw.get("title") or "",
            "headings": raw.get("headings") or [],
            "text": text,
            "text_length": len(full_text),
            "text_truncated": truncated,
            "elements": raw.get("elements") or [],
            "screenshot_path": screenshot_path,
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }


def observation_signature(obs: dict[str, Any]) -> str:
    """Compact signature used to detect page state transitions after click/press."""
    elements = obs.get("elements") or []
    element_sig = "|".join(
        f"{e.get('ref')}:{e.get('role')}:{e.get('name')}:{e.get('value')}:{e.get('checked')}"
        for e in elements
    )
    return f"{obs.get('url')}||{obs.get('title')}||{obs.get('text')}||{element_sig}"


def format_observation_for_prompt(observation: dict[str, Any], *, max_chars: int = 6000) -> str:
    """Render a compact textual observation for the LLM."""
    lines = [
        f"URL: {observation.get('url', '')}",
        f"Title: {observation.get('title', '')}",
    ]
    headings = observation.get("headings") or []
    if headings:
        lines.append("Headings: " + " | ".join(headings))
    elements = observation.get("elements") or []
    lines.append("Interactive elements:")
    if not elements:
        lines.append("  (none)")
    for el in elements:
        parts = [f"[{el.get('ref')}] {el.get('role')} \"{el.get('name', '')}\""]
        if el.get("href"):
            parts.append(f"href={el.get('href')}")
        if el.get("value"):
            parts.append(f"value={el.get('value')!r}")
        if el.get("input_type") and el.get("input_type") != "text":
            parts.append(f"type={el.get('input_type')}")
        if el.get("checked") is not None:
            parts.append(f"checked={el.get('checked')}")
        lines.append("  " + " ".join(parts))
    text = observation.get("text") or ""
    remaining = max(0, max_chars - sum(len(line) + 1 for line in lines))
    if text:
        lines.append("Page text:")
        lines.append(text[:remaining])
    return "\n".join(lines)
