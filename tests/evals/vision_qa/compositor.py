"""Pure-image compositor and pixel-diff engine running on an isolated scratch page.

The compositor uses a separate Playwright BrowserContext (``about:blank``) so it
never reads or mutates the target page DOM and requires zero external imaging
dependencies beyond Playwright's bundled Chromium.
"""

from __future__ import annotations

import base64
import html
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page

_SCRATCH_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {
    margin: 0;
    padding: 0;
    background: #111;
    overflow: hidden;
    font-family: "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei",
                 system-ui, -apple-system, sans-serif;
  }
  #stage {
    position: relative;
    display: inline-block;
    line-height: 0;
  }
  #base {
    display: block;
  }
  #overlay {
    position: absolute;
    inset: 0;
    pointer-events: none;
  }
  #caption {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    min-height: 44px;
    padding: 8px 16px;
    box-sizing: border-box;
    background: rgba(15, 23, 42, 0.88);
    color: #f8fafc;
    font-size: 14px;
    line-height: 20px;
    border-top: 2px solid #ef4444;
    display: none;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
</style>
</head>
<body>
  <div id="stage">
    <img id="base" alt="" />
    <svg id="overlay"></svg>
  </div>
  <div id="caption"></div>
  <canvas id="c1" width="360" height="225" style="display:none"></canvas>
  <canvas id="c2" width="360" height="225" style="display:none"></canvas>
  <script>
    function loadImage(b64) {
      return new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = (e) => reject(e);
        img.src = "data:image/png;base64," + b64;
      });
    }

    window.__visionDiff = async (b64A, b64B, channelThreshold) => {
      const [imgA, imgB] = await Promise.all([loadImage(b64A), loadImage(b64B)]);
      const c1 = document.getElementById("c1");
      const c2 = document.getElementById("c2");
      const ctx1 = c1.getContext("2d", { willReadFrequently: true });
      const ctx2 = c2.getContext("2d", { willReadFrequently: true });
      ctx1.clearRect(0, 0, c1.width, c1.height);
      ctx2.clearRect(0, 0, c2.width, c2.height);
      ctx1.drawImage(imgA, 0, 0, c1.width, c1.height);
      ctx2.drawImage(imgB, 0, 0, c2.width, c2.height);
      const d1 = ctx1.getImageData(0, 0, c1.width, c1.height).data;
      const d2 = ctx2.getImageData(0, 0, c2.width, c2.height).data;
      const total = c1.width * c1.height;
      let changed = 0;
      for (let i = 0; i < d1.length; i += 4) {
        const dr = Math.abs(d1[i] - d2[i]);
        const dg = Math.abs(d1[i + 1] - d2[i + 1]);
        const db = Math.abs(d1[i + 2] - d2[i + 2]);
        if (dr > channelThreshold || dg > channelThreshold || db > channelThreshold) {
          changed += 1;
        }
      }
      return total > 0 ? changed / total : 0;
    };

    window.__visionCompose = async (b64, width, height, svgInner, captionHtml) => {
      const base = document.getElementById("base");
      const overlay = document.getElementById("overlay");
      const caption = document.getElementById("caption");
      const img = await loadImage(b64);
      base.src = img.src;
      base.width = width;
      base.height = height;
      overlay.setAttribute("width", String(width));
      overlay.setAttribute("height", String(height));
      overlay.setAttribute("viewBox", `0 0 ${width} ${height}`);
      overlay.innerHTML = svgInner || "";
      if (captionHtml) {
        caption.innerHTML = captionHtml;
        caption.style.display = "block";
      } else {
        caption.innerHTML = "";
        caption.style.display = "none";
      }
      return true;
    };
  </script>
</body>
</html>
"""


class VisualCompositor:
    """Isolated Chromium-backed image diff & overlay renderer."""

    def __init__(self, browser: Browser, *, width: int, height: int) -> None:
        self._width = width
        self._height = height
        self._context: BrowserContext = browser.new_context(
            viewport={"width": width, "height": height},
            device_scale_factor=1,
        )
        self._page: Page = self._context.new_page()
        self._page.set_content(_SCRATCH_HTML, wait_until="load")

    def close(self) -> None:
        self._context.close()

    def diff_ratio(
        self,
        prev_png: bytes,
        curr_png: bytes,
        *,
        channel_threshold: int = 18,
    ) -> float:
        """Compute fraction of pixels that changed between two PNG buffers."""
        if prev_png == curr_png:
            return 0.0
        b64_a = base64.b64encode(prev_png).decode("ascii")
        b64_b = base64.b64encode(curr_png).decode("ascii")
        ratio = self._page.evaluate(
            "([a, b, t]) => window.__visionDiff(a, b, t)",
            [b64_a, b64_b, channel_threshold],
        )
        return float(max(0.0, min(1.0, ratio)))

    def render_actor_grid(self, raw_png: bytes, *, step_px: int = 100) -> bytes:
        """Render subtle coordinate rulers & gridlines for accurate Vision Actor aiming."""
        w, h = self._width, self._height
        parts: list[str] = []
        # Subtle dashed gridlines
        for x in range(step_px, w, step_px):
            parts.append(
                f'<line x1="{x}" y1="0" x2="{x}" y2="{h}" '
                'stroke="rgba(220,38,38,0.18)" stroke-width="1" stroke-dasharray="4 4"/>'
            )
            parts.append(
                f'<rect x="{x - 18}" y="2" width="36" height="16" rx="3" '
                'fill="rgba(15,23,42,0.72)"/>'
            )
            parts.append(
                f'<text x="{x}" y="14" text-anchor="middle" fill="#f8fafc" '
                f'font-size="11" font-family="monospace">{x}</text>'
            )
        for y in range(step_px, h, step_px):
            parts.append(
                f'<line x1="0" y1="{y}" x2="{w}" y2="{y}" '
                'stroke="rgba(220,38,38,0.18)" stroke-width="1" stroke-dasharray="4 4"/>'
            )
            parts.append(
                f'<rect x="2" y="{y - 9}" width="34" height="16" rx="3" '
                'fill="rgba(15,23,42,0.72)"/>'
            )
            parts.append(
                f'<text x="19" y="{y + 3}" text-anchor="middle" fill="#f8fafc" '
                f'font-size="11" font-family="monospace">{y}</text>'
            )
        # Viewport corner badge
        parts.append(
            f'<rect x="{w - 94}" y="2" width="90" height="18" rx="3" '
            'fill="rgba(15,23,42,0.75)"/>'
        )
        parts.append(
            f'<text x="{w - 49}" y="15" text-anchor="middle" fill="#cbd5e1" '
            f'font-size="11" font-family="monospace">{w}x{h}</text>'
        )
        return self._compose(raw_png, "".join(parts), caption_html="")

    def render_action_annotation(
        self,
        raw_png: bytes,
        *,
        step: int,
        action_label: str,
        note: str = "",
        x: float | None = None,
        y: float | None = None,
    ) -> bytes:
        """Render a presentation-ready frame with click target ring and bottom caption."""
        svg_parts: list[str] = []
        if x is not None and y is not None:
            ix, iy = int(round(x)), int(round(y))
            svg_parts.extend(
                [
                    f'<circle cx="{ix}" cy="{iy}" r="22" fill="rgba(239,68,68,0.18)" '
                    'stroke="#ef4444" stroke-width="3"/>',
                    f'<circle cx="{ix}" cy="{iy}" r="6" fill="#ef4444" '
                    'stroke="#ffffff" stroke-width="2"/>',
                    f'<line x1="{ix - 30}" y1="{iy}" x2="{ix - 10}" y2="{iy}" '
                    'stroke="#ef4444" stroke-width="2"/>',
                    f'<line x1="{ix + 10}" y1="{iy}" x2="{ix + 30}" y2="{iy}" '
                    'stroke="#ef4444" stroke-width="2"/>',
                    f'<line x1="{ix}" y1="{iy - 30}" x2="{ix}" y2="{iy - 10}" '
                    'stroke="#ef4444" stroke-width="2"/>',
                    f'<line x1="{ix}" y1="{iy + 10}" x2="{ix}" y2="{iy + 30}" '
                    'stroke="#ef4444" stroke-width="2"/>',
                    f'<rect x="{min(ix + 16, self._width - 130)}" '
                    f'y="{max(iy - 30, 8)}" width="114" height="22" rx="4" '
                    'fill="rgba(220,38,38,0.92)"/>',
                    f'<text x="{min(ix + 73, self._width - 73)}" '
                    f'y="{max(iy - 15, 23)}" text-anchor="middle" fill="#ffffff" '
                    f'font-size="12" font-weight="700" font-family="monospace">'
                    f"({ix}, {iy})</text>",
                ]
            )
        safe_label = html.escape(action_label)
        safe_note = html.escape(note.strip())
        caption_html = (
            f'<span style="color:#f87171;font-weight:700;">Step {step:03d}</span>'
            f' &nbsp;|&nbsp; <code style="color:#93c5fd;">{safe_label}</code>'
        )
        if safe_note:
            caption_html += f" &nbsp;|&nbsp; {safe_note}"
        return self._compose(raw_png, "".join(svg_parts), caption_html=caption_html)

    def _compose(self, raw_png: bytes, svg_inner: str, *, caption_html: str) -> bytes:
        b64 = base64.b64encode(raw_png).decode("ascii")
        self._page.evaluate(
            "([b, w, h, s, c]) => window.__visionCompose(b, w, h, s, c)",
            [b64, self._width, self._height, svg_inner, caption_html],
        )
        return self._page.screenshot(type="png")
