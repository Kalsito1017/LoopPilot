"""DOM-first page observation: accessibility-ish snapshot, interactive refs, screenshot."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config.logging import get_logger

logger = get_logger(__name__)

OBSERVER_JS = r"""
(prefix) => {
  prefix = prefix || '';

  const isVisible = (el) => {
    if (!el || !el.isConnected) return false;
    if (el.nodeType === Node.TEXT_NODE) {
      const parent = el.parentElement;
      if (!parent) return false;
      return isVisible(parent);
    }
    if (el.tagName && ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(el.tagName)) return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0;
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
      const rootNode = el.getRootNode ? el.getRootNode() : document;
      name = ids.map(id => {
        const ref = rootNode.getElementById ? rootNode.getElementById(id) : document.getElementById(id);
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
      if (type === 'file') {
        try {
          return Array.from(el.files || []).map(f => f.name).join(', ');
        } catch (e) { return ''; }
      }
      return String(el.value || '').slice(0, 200);
    }
    if (tag === 'select') {
      const selected = el.selectedOptions && el.selectedOptions[0];
      return selected ? clean(selected.textContent).slice(0, 200) : '';
    }
    return '';
  };

  const collectRoots = (root, out = []) => {
    out.push(root);
    let all = [];
    try { all = root.querySelectorAll ? root.querySelectorAll('*') : []; } catch (e) { all = []; }
    for (const el of all) {
      if (el.shadowRoot) collectRoots(el.shadowRoot, out);
    }
    return out;
  };

  const roots = collectRoots(document, []);

  const selector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'select', 'textarea',
    '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]',
    '[role="combobox"]', '[role="textbox"]', '[role="menuitem"]', '[role="tab"]',
    '[contenteditable="true"]', '[onclick]'
  ].join(',');

  const seen = new Set();
  const elements = [];
  let counter = Number(window.__lpRefCounter || 0);
  for (const root of roots) {
    let nodes = [];
    try { nodes = Array.from(root.querySelectorAll(selector)); } catch (e) { nodes = []; }
    for (const el of nodes) {
      if (seen.has(el)) continue;
      seen.add(el);
      if (!isVisible(el)) continue;
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute('type') || '').toLowerCase();
      if (tag === 'input' && type === 'hidden') continue;
      if (elements.length >= 100) break;
      let ref = el.getAttribute('data-lp-ref');
      const local = ref && ref.startsWith(prefix) ? ref.slice(prefix.length) : null;
      if (!ref || !local || !/^e\d+$/.test(local)) {
        counter += 1;
        ref = prefix + 'e' + counter;
        el.setAttribute('data-lp-ref', ref);
        window.__lpRefCounter = counter;
      } else {
        const existingNum = parseInt(local.slice(1), 10) || 0;
        if (existingNum > counter) {
          counter = existingNum;
          window.__lpRefCounter = counter;
        }
      }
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
  }

  const headings = [];
  const seenHeadings = new Set();
  for (const root of roots) {
    let hs = [];
    try { hs = Array.from(root.querySelectorAll('h1, h2, h3')); } catch (e) { hs = []; }
    for (const h of hs) {
      if (!isVisible(h)) continue;
      const text = clean(h.innerText).slice(0, 160);
      if (text && !seenHeadings.has(text)) {
        seenHeadings.add(text);
        headings.push(text);
      }
    }
  }
  headings.splice(20);

  // Prefer main content and strip page chrome (header/nav/footer/aside) to reduce prompt tokens
  // while preserving all page content the task can act on.
  const mainRoot = document.querySelector('main, [role="main"]');
  let rawText = '';
  if (mainRoot) {
    rawText = mainRoot.innerText || '';
  } else if (document.body) {
    const clone = document.body.cloneNode(true);
    clone.querySelectorAll('header, nav, footer, aside, script, style, noscript, template, svg').forEach(n => n.remove());
    rawText = clone.textContent || '';
  }
  const textLines = [];
  const pushLines = (text) => {
    for (const rawLine of (text || '').split('\n')) {
      const line = rawLine.replace(/[ \t]+/g, ' ').trim();
      if (!line) continue;
      if (textLines.length > 0 && textLines[textLines.length - 1] === line) continue;
      textLines.push(line);
    }
  };
  pushLines(rawText);

  // Append visible text from open shadow roots (innerText does not include shadow content).
  for (const root of roots) {
    if (root === document) continue;
    try {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      const parts = [];
      while (walker.nextNode()) {
        const node = walker.currentNode;
        const value = clean(node.nodeValue);
        if (!value) continue;
        const parent = node.parentElement;
        if (!parent) continue;
        if (!isVisible(parent)) continue;
        parts.push(value);
      }
      if (parts.length) pushLines(parts.join('\n'));
    } catch (e) {}
  }

  const text = textLines.join('\n');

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
        if hasattr(controller, "_ref_frames"):
            controller._ref_frames.clear()
        try:
            raw = await page.evaluate(OBSERVER_JS, "")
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

        elements = list(raw.get("elements") or [])
        headings = list(raw.get("headings") or [])
        text_parts = [raw.get("text") or ""]
        frames_info: list[dict[str, Any]] = []

        # Observe child frames, namespacing refs (f1_e2) and mapping them for locator resolution.
        frame_index = 0
        for frame in list(page.frames):
            if frame == page.main_frame:
                continue
            frame_index += 1
            prefix = f"f{frame_index}_"
            try:
                child_raw = await frame.evaluate(OBSERVER_JS, prefix)
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "frame_observation_failed",
                    extra={"task_id": task_id, "frame_index": frame_index, "error": str(exc)[:200]},
                )
                continue
            child_elements = child_raw.get("elements") or []
            for el in child_elements:
                if len(elements) >= 100:
                    break
                elements.append(el)
                if hasattr(controller, "_ref_frames") and el.get("ref"):
                    controller._ref_frames[el["ref"]] = frame
            for heading in child_raw.get("headings") or []:
                if heading not in headings and len(headings) < 20:
                    headings.append(heading)
            child_text = child_raw.get("text") or ""
            if child_text:
                text_parts.append(
                    f"--- frame {prefix.rstrip('_')}: {child_raw.get('url', '')} ---\n{child_text}"
                )
            frames_info.append(
                {
                    "index": frame_index,
                    "prefix": prefix.rstrip("_"),
                    "url": child_raw.get("url", ""),
                    "title": child_raw.get("title", ""),
                }
            )

        full_text = "\n".join(part for part in text_parts if part)
        truncated = len(full_text) > self.max_chars
        text = full_text[: self.max_chars]
        if truncated:
            text = text.rstrip() + "\n...[truncated]"

        tabs: list[dict[str, Any]] = []
        if hasattr(controller, "get_tabs"):
            try:
                tabs = await controller.get_tabs()
            except Exception:  # noqa: BLE001
                tabs = []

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
            "headings": headings,
            "text": text,
            "text_length": len(full_text),
            "text_truncated": truncated,
            "elements": elements,
            "frames": frames_info,
            "tabs": tabs,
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
    tabs = observation.get("tabs") or []
    if len(tabs) > 1:
        tab_parts = []
        for tab in tabs:
            marker = "*" if tab.get("active") else " "
            tab_parts.append(
                f"[{tab.get('index')}]{marker} {tab.get('title') or ''} ({tab.get('url') or ''})"
            )
        lines.append("Tabs: " + " | ".join(tab_parts))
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
