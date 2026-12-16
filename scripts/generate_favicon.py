"""Render the LoopPilot SVG favicon into PNG/ICO assets with Playwright.

Usage: uv run python scripts/generate_favicon.py
"""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "frontend" / "public"
SVG_PATH = PUBLIC / "favicon.svg"


def build_ico(png_files: list[tuple[int, bytes]]) -> bytes:
    """Build a multi-resolution ICO containing PNG blobs (16/32/48...)."""
    header = struct.pack("<HHH", 0, 1, len(png_files))
    entries = bytearray()
    offset = 6 + 16 * len(png_files)
    data = bytearray()
    for size, png in png_files:
        width = 0 if size >= 256 else size
        height = 0 if size >= 256 else size
        entries += struct.pack(
            "<BBBBHHII",
            width,
            height,
            0,
            0,
            1,
            32,
            len(png),
            offset,
        )
        data += png
        offset += len(png)
    return header + bytes(entries) + bytes(data)


async def render_pngs(svg_markup: str) -> dict[int, bytes]:
    sizes = [16, 32, 48, 180]
    results: dict[int, bytes] = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox"])
        context = await browser.new_context(device_scale_factor=1)
        page = await context.new_page()
        for size in sizes:
            await page.set_viewport_size({"width": size, "height": size})
            html = f"""<!doctype html><html><head><style>
            html, body {{ margin: 0; padding: 0; background: transparent; width: {size}px; height: {size}px; overflow: hidden; }}
            svg {{ display: block; width: {size}px; height: {size}px; }}
            </style></head><body>{svg_markup}</body></html>"""
            await page.set_content(html, wait_until="load")
            results[size] = await page.screenshot(
                omit_background=True, clip={"x": 0, "y": 0, "width": size, "height": size}
            )
        await browser.close()
    return results


async def main() -> None:
    PUBLIC.mkdir(parents=True, exist_ok=True)
    svg_markup = SVG_PATH.read_text()
    pngs = await render_pngs(svg_markup)
    (PUBLIC / "favicon-32x32.png").write_bytes(pngs[32])
    (PUBLIC / "apple-touch-icon.png").write_bytes(pngs[180])
    ico = build_ico([(16, pngs[16]), (32, pngs[32]), (48, pngs[48])])
    (PUBLIC / "favicon.ico").write_bytes(ico)
    print("Generated:", ", ".join(f"{name} ({(PUBLIC / name).stat().st_size} bytes)" for name in [
        "favicon.svg", "favicon.ico", "favicon-32x32.png", "apple-touch-icon.png"
    ]))


if __name__ == "__main__":
    asyncio.run(main())
