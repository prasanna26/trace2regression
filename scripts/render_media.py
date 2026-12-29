#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pillow>=11.0",
#   "imageio>=2.35",
#   "imageio-ffmpeg>=0.5",
#   "numpy>=2.0",
# ]
# ///
"""Render high-DPI architecture diagram and startup-style product presentation video.

Run via:
    uv run --no-project --with pillow --with imageio --with imageio-ffmpeg scripts/render_media.py
"""

from __future__ import annotations

import argparse
import contextlib
import math
import subprocess
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = REPO_ROOT / "docs" / "assets"

# Color palette — Linear / Stripe dark-mode engineering aesthetic
BG_DARK = (7, 11, 20)
BG_CARD = (15, 23, 42)
BG_CARD_ALT = (19, 29, 51)
BG_TERMINAL = (10, 15, 28)
BORDER_SUBTLE = (41, 56, 86)
TEXT_PRIMARY = (248, 250, 252)
TEXT_SECONDARY = (163, 179, 204)
TEXT_MUTED = (107, 124, 153)

CYAN = (56, 189, 248)
INDIGO = (129, 140, 248)
VIOLET = (167, 139, 250)
EMERALD = (52, 211, 153)
CORAL = (248, 113, 113)
AMBER = (251, 191, 36)

SANS_CANDIDATES = [
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
MONO_CANDIDATES = [
    "/System/Library/Fonts/SFNSMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Monaco.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]

_FONT_CACHE: dict[tuple[str, int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def _find_font(candidates: list[str]) -> str | None:
    for path in candidates:
        if Path(path).exists():
            return path
    return None


SANS_PATH = _find_font(SANS_CANDIDATES)
MONO_PATH = _find_font(MONO_CANDIDATES)


def font_sans(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = ("sans", size, bold)
    if key not in _FONT_CACHE:
        if SANS_PATH:
            f = ImageFont.truetype(SANS_PATH, size=size)
            if bold:
                try:
                    f.set_variation_by_name("Bold")
                except Exception:
                    with contextlib.suppress(Exception):
                        f.set_variation_by_axes([700])
            _FONT_CACHE[key] = f
        else:
            _FONT_CACHE[key] = ImageFont.load_default()
    return _FONT_CACHE[key]


def font_mono(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = ("mono", size, bold)
    if key not in _FONT_CACHE:
        if MONO_PATH:
            f = ImageFont.truetype(MONO_PATH, size=size)
            if bold:
                with contextlib.suppress(Exception):
                    f.set_variation_by_name("Bold")
            _FONT_CACHE[key] = f
        else:
            _FONT_CACHE[key] = ImageFont.load_default()
    return _FONT_CACHE[key]


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def ease_out_cubic(t: float) -> float:
    t = clamp01(t)
    return 1.0 - (1.0 - t) ** 3


def ease_in_out_cubic(t: float) -> float:
    t = clamp01(t)
    return 4 * t * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * clamp01(t)


def blend_rgb(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = clamp01(t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def make_backdrop(
    w: int,
    h: int,
    orbs: list[tuple[float, float, float, tuple[int, int, int], float]],
    grid_step: int = 44,
) -> Image.Image:
    """Create a rich dark obsidian canvas with soft radial glow orbs and subtle dot grid."""
    base = Image.new("RGBA", (w, h), (*BG_DARK, 255))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for cx_frac, cy_frac, rad_frac, color, alpha in orbs:
        cx, cy = int(w * cx_frac), int(h * cy_frac)
        r = int(min(w, h) * rad_frac)
        gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*color, int(255 * alpha)))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=int(min(w, h) * 0.14)))
    base = Image.alpha_composite(base, glow)

    # Subtle dot matrix
    grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(grid)
    dot_r = max(1, w // 1280)
    for y in range(grid_step // 2, h, grid_step):
        for x in range(grid_step // 2, w, grid_step):
            d.ellipse((x - dot_r, y - dot_r, x + dot_r, y + dot_r), fill=(148, 163, 184, 24))
    return Image.alpha_composite(base, grid)


def draw_card(
    img: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int = 18,
    fill: tuple[int, int, int] = BG_CARD,
    fill_alpha: int = 232,
    border: tuple[int, int, int] = BORDER_SUBTLE,
    border_alpha: int = 180,
    border_width: int = 2,
    accent_top: tuple[int, int, int] | None = None,
    glow_color: tuple[int, int, int] | None = None,
    glow_strength: float = 0.0,
) -> None:
    """Draw a glassmorphic rounded card with optional glow and top accent bar."""
    x0, y0, x1, y1 = box
    if glow_color and glow_strength > 0.01:
        pad = 28
        gw, gh = (x1 - x0) + pad * 2, (y1 - y0) + pad * 2
        g_layer = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
        gd = ImageDraw.Draw(g_layer)
        gd.rounded_rectangle(
            (pad, pad, gw - pad, gh - pad),
            radius=radius + 4,
            fill=(*glow_color, int(110 * clamp01(glow_strength))),
        )
        g_layer = g_layer.filter(ImageFilter.GaussianBlur(radius=16))
        img.alpha_composite(g_layer, (x0 - pad, y0 - pad))

    overlay = Image.new("RGBA", (x1 - x0 + 4, y1 - y0 + 4), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rounded_rectangle(
        (2, 2, x1 - x0 + 2, y1 - y0 + 2),
        radius=radius,
        fill=(*fill, fill_alpha),
        outline=(*border, border_alpha),
        width=border_width,
    )
    if accent_top:
        bar_h = max(4, radius // 4)
        od.rounded_rectangle(
            (18, 2, x1 - x0 - 14, 2 + bar_h),
            radius=bar_h // 2,
            fill=(*accent_top, 235),
        )
    img.alpha_composite(overlay, (x0 - 2, y0 - 2))


def draw_pill(
    img: Image.Image,
    x: int,
    y: int,
    text: str,
    *,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    color: tuple[int, int, int],
    bg_alpha: int = 40,
    border_alpha: int = 165,
    pad_x: int = 14,
    pad_y: int = 6,
    text_color: tuple[int, int, int] | None = None,
) -> tuple[int, int]:
    """Draw a sleek rounded badge/pill and return (width, height)."""
    dummy = ImageDraw.Draw(img)
    bbox = dummy.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pw, ph = tw + pad_x * 2, th + pad_y * 2 + 2
    overlay = Image.new("RGBA", (pw + 4, ph + 4), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rounded_rectangle(
        (2, 2, pw + 2, ph + 2),
        radius=ph // 2,
        fill=(*color, bg_alpha),
        outline=(*color, border_alpha),
        width=2,
    )
    tc = text_color if text_color else blend_rgb(color, TEXT_PRIMARY, 0.45)
    od.text((2 + pad_x - bbox[0], 2 + pad_y - bbox[1]), text, font=font, fill=(*tc, 255))
    img.alpha_composite(overlay, (x - 2, y - 2))
    return pw, ph


def draw_text_centered(
    draw: ImageDraw.ImageDraw,
    cx: int,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: tuple[int, int, int, int],
) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((cx - tw // 2 - bbox[0], y - bbox[1]), text, font=font, fill=fill)
    return th


def draw_arrow(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    *,
    color: tuple[int, int, int, int],
    width: int = 4,
    head: int = 12,
) -> None:
    draw.line((x0, y0, x1 - head + 2, y1), fill=color, width=width)
    draw.polygon(
        [(x1, y1), (x1 - head, y1 - head // 2 - 2), (x1 - head, y1 + head // 2 + 2)],
        fill=color,
    )


def draw_radial_gauge(
    img: Image.Image,
    cx: int,
    cy: int,
    radius: int,
    pct: float,
    color: tuple[int, int, int],
    label: str,
    sublabel: str,
    *,
    scale: int = 1,
) -> None:
    """Draw a smooth radial ring gauge with value and label."""
    d = ImageDraw.Draw(img)
    thick = max(8, radius // 6)
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    # Track
    d.arc(box, start=0, end=360, fill=(38, 52, 82, 220), width=thick)
    # Active arc
    sweep = max(1, int(360 * clamp01(pct)))
    d.arc(box, start=-90, end=-90 + sweep, fill=(*color, 255), width=thick)
    # Center text
    val_str = f"{pct * 100:.1f}%"
    f_val = font_sans(int(24 * scale), bold=True)
    f_lbl = font_mono(int(14 * scale), bold=True)
    f_sub = font_sans(int(12 * scale))
    bbox = d.textbbox((0, 0), val_str, font=f_val)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(
        (cx - tw // 2 - bbox[0], cy - th // 2 - bbox[1] - 2),
        val_str,
        font=f_val,
        fill=(*TEXT_PRIMARY, 255),
    )
    draw_text_centered(d, cx, cy + radius + int(12 * scale), label, f_lbl, (*color, 255))
    draw_text_centered(d, cx, cy + radius + int(32 * scale), sublabel, f_sub, (*TEXT_MUTED, 255))


# ---------------------------------------------------------------------------
# Deliverable 1: High-DPI Architecture Diagram (1600x900, 2x supersampled)
# ---------------------------------------------------------------------------
def render_architecture_png(output_path: Path) -> None:
    W, H = 3200, 1800  # 2x supersampled for razor-sharp edges and typography
    img = make_backdrop(
        W,
        H,
        orbs=[
            (0.14, 0.20, 0.42, CYAN, 0.16),
            (0.52, 0.52, 0.45, INDIGO, 0.14),
            (0.86, 0.28, 0.38, EMERALD, 0.13),
            (0.84, 0.78, 0.32, CORAL, 0.09),
        ],
        grid_step=80,
    )
    d = ImageDraw.Draw(img)

    # Header
    draw_pill(
        img,
        120,
        96,
        "OPEN-SOURCE AGENT EVAL CLI  ·  v0.2",
        font=font_mono(24, bold=True),
        color=CYAN,
        pad_x=24,
        pad_y=10,
    )
    draw_pill(
        img,
        2280,
        96,
        "Inspired by Trace2Eval (arXiv:2611.06506)",
        font=font_sans(24),
        color=VIOLET,
        pad_x=24,
        pad_y=10,
    )

    d.text((120, 178), "trace2regression", font=font_sans(86, bold=True), fill=(*TEXT_PRIMARY, 255))
    draw_pill(
        img,
        850,
        198,
        "CLI alias: t2r",
        font=font_mono(28, bold=True),
        color=INDIGO,
        pad_x=24,
        pad_y=12,
    )
    d.text(
        (120, 290),
        (
            "Turn production enterprise agent JSONL traces into "
            "content-hashed datasets and CI release gates."
        ),
        font=font_sans(36),
        fill=(*TEXT_SECONDARY, 255),
    )

    # 4-Stage Pipeline Geometry
    card_y0, card_y1 = 420, 1460
    card_w = 660
    gap = 106
    x_starts = [120 + i * (card_w + gap) for i in range(4)]

    # Connectors between cards
    arrow_y = (card_y0 + card_y1) // 2
    arrow_colors = [CYAN, INDIGO, VIOLET]
    for i in range(3):
        ax0 = x_starts[i] + card_w + 16
        ax1 = x_starts[i + 1] - 16
        draw_arrow(d, ax0, arrow_y, ax1, arrow_y, color=(*arrow_colors[i], 235), width=8, head=24)

    # --- Stage 1: Ingest ---
    x0 = x_starts[0]
    draw_card(
        img,
        (x0, card_y0, x0 + card_w, card_y1),
        radius=34,
        border=CYAN,
        border_alpha=155,
        border_width=3,
        accent_top=CYAN,
        glow_color=CYAN,
        glow_strength=0.22,
    )
    draw_pill(
        img,
        x0 + 36,
        card_y0 + 44,
        "STAGE 1",
        font=font_mono(22, bold=True),
        color=CYAN,
        pad_x=18,
        pad_y=8,
    )
    d.text(
        (x0 + 36, card_y0 + 114),
        "Ingest Traces",
        font=font_sans(48, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (x0 + 36, card_y0 + 180),
        "Generic enterprise JSONL",
        font=font_sans(28),
        fill=(*TEXT_SECONDARY, 255),
    )

    # Mini JSONL preview card inside Stage 1
    draw_card(
        img,
        (x0 + 36, card_y0 + 250, x0 + card_w - 36, card_y0 + 610),
        radius=20,
        fill=BG_TERMINAL,
        border=BORDER_SUBTLE,
        border_width=2,
    )
    json_lines = [
        ("traces.jsonl", CYAN),
        ('{ "id": "triage-008",', TEXT_PRIMARY),
        ('  "input": "Unknown API...",', TEXT_SECONDARY),
        ('  "output": "GENERAL_HOWTO",', CORAL),
        ('  "expected": "SECURITY...",', EMERALD),
        ('  "tool_calls": [...],', TEXT_SECONDARY),
        ('  "label": "regression",', AMBER),
        ('  "metadata": {...} }', TEXT_MUTED),
    ]
    jy = card_y0 + 276
    for idx, (line, col) in enumerate(json_lines):
        d.text(
            (x0 + 60, jy + idx * 39),
            line,
            font=font_mono(23, bold=(idx == 0)),
            fill=(*col, 255),
        )

    s1_bullets = [
        "• Strict Pydantic v2 validation",
        "• 1-based line error reporting",
        "• Never silently drops bad rows",
        "• Works with any agent framework",
    ]
    for i, b in enumerate(s1_bullets):
        d.text(
            (x0 + 36, card_y0 + 668 + i * 64), b, font=font_sans(27), fill=(*TEXT_SECONDARY, 255)
        )

    # --- Stage 2: Curate ---
    x0 = x_starts[1]
    draw_card(
        img,
        (x0, card_y0, x0 + card_w, card_y1),
        radius=34,
        border=INDIGO,
        border_alpha=155,
        border_width=3,
        accent_top=INDIGO,
        glow_color=INDIGO,
        glow_strength=0.22,
    )
    draw_pill(
        img,
        x0 + 36,
        card_y0 + 44,
        "STAGE 2  ·  t2r build",
        font=font_mono(22, bold=True),
        color=INDIGO,
        pad_x=18,
        pad_y=8,
    )
    d.text(
        (x0 + 36, card_y0 + 114),
        "Curate Dataset",
        font=font_sans(48, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (x0 + 36, card_y0 + 180),
        "Deterministic & versioned",
        font=font_sans(28),
        fill=(*TEXT_SECONDARY, 255),
    )

    s2_steps = [
        ("Normalized Dedupe", "NFKC + whitespace + casefold", CYAN),
        ("Seeded 80/20 Split", "SHA-256(seed:id) → train / dev", INDIGO),
        ("Content-Addressed Hash", "manifest_hash excludes created_at", VIOLET),
        ("Atomic Artifact Output", "cases.jsonl + manifest.json", EMERALD),
    ]
    sy = card_y0 + 252
    for title, desc, col in s2_steps:
        draw_card(
            img,
            (x0 + 36, sy, x0 + card_w - 36, sy + 148),
            radius=20,
            fill=BG_CARD_ALT,
            border=col,
            border_alpha=110,
            border_width=2,
        )
        d.text((x0 + 62, sy + 24), title, font=font_sans(30, bold=True), fill=(*TEXT_PRIMARY, 255))
        d.text((x0 + 62, sy + 76), desc, font=font_mono(22), fill=(*col, 255))
        sy += 176

    # --- Stage 3: Score ---
    x0 = x_starts[2]
    draw_card(
        img,
        (x0, card_y0, x0 + card_w, card_y1),
        radius=34,
        border=VIOLET,
        border_alpha=165,
        border_width=3,
        accent_top=VIOLET,
        glow_color=VIOLET,
        glow_strength=0.26,
    )
    draw_pill(
        img,
        x0 + 36,
        card_y0 + 44,
        "STAGE 3  ·  t2r run",
        font=font_mono(22, bold=True),
        color=VIOLET,
        pad_x=18,
        pad_y=8,
    )
    d.text(
        (x0 + 36, card_y0 + 114),
        "Score Cases",
        font=font_sans(48, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (x0 + 36, card_y0 + 180),
        "Pluggable Scorer Protocol",
        font=font_sans(28),
        fill=(*TEXT_SECONDARY, 255),
    )

    # Track A: Deterministic
    draw_card(
        img,
        (x0 + 36, card_y0 + 252, x0 + card_w - 36, card_y0 + 572),
        radius=22,
        fill=BG_CARD_ALT,
        border=CYAN,
        border_alpha=145,
        border_width=2,
    )
    draw_pill(
        img,
        x0 + 60,
        card_y0 + 278,
        "DETERMINISTIC · OFFLINE",
        font=font_mono(20, bold=True),
        color=CYAN,
        pad_x=16,
        pad_y=6,
    )
    d.text(
        (x0 + 60, card_y0 + 340),
        "exact · contains · regex",
        font=font_mono(28, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 398),
        "• Zero network, zero API keys",
        font=font_sans(25),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 446),
        "• Missing expected → unscored",
        font=font_sans(25),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 494),
        "• Safe regex error isolation",
        font=font_sans(25),
        fill=(*TEXT_SECONDARY, 255),
    )

    # Track B: LLM-as-a-Judge
    draw_card(
        img,
        (x0 + 36, card_y0 + 608, x0 + card_w - 36, card_y0 + 984),
        radius=22,
        fill=BG_CARD_ALT,
        border=VIOLET,
        border_alpha=165,
        border_width=2,
    )
    draw_pill(
        img,
        x0 + 60,
        card_y0 + 634,
        "LLM-AS-A-JUDGE · RUBRIC",
        font=font_mono(20, bold=True),
        color=VIOLET,
        pad_x=16,
        pad_y=6,
    )
    d.text(
        (x0 + 60, card_y0 + 696),
        "llm_judge (stdlib HTTP)",
        font=font_mono(28, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 754),
        "• OpenAI · Anthropic · Ollama",
        font=font_sans(25),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 802),
        "• Custom --judge-rubric files",
        font=font_sans(25),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 850),
        "• Score >= threshold gating",
        font=font_sans(25),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 898),
        "• Env-var keys, zero leak",
        font=font_sans(25),
        fill=(*EMERALD, 255),
    )

    # --- Stage 4: Release Gate ---
    x0 = x_starts[3]
    draw_card(
        img,
        (x0, card_y0, x0 + card_w, card_y1),
        radius=34,
        border=EMERALD,
        border_alpha=155,
        border_width=3,
        accent_top=EMERALD,
        glow_color=EMERALD,
        glow_strength=0.22,
    )
    draw_pill(
        img,
        x0 + 36,
        card_y0 + 44,
        "STAGE 4  ·  t2r report",
        font=font_mono(22, bold=True),
        color=EMERALD,
        pad_x=18,
        pad_y=8,
    )
    d.text(
        (x0 + 36, card_y0 + 114),
        "Release Gate",
        font=font_sans(48, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (x0 + 36, card_y0 + 180),
        "PR-ready CI enforcement",
        font=font_sans(28),
        fill=(*TEXT_SECONDARY, 255),
    )

    # Artifacts card
    draw_card(
        img,
        (x0 + 36, card_y0 + 252, x0 + card_w - 36, card_y0 + 506),
        radius=22,
        fill=BG_CARD_ALT,
        border=BORDER_SUBTLE,
        border_width=2,
    )
    d.text(
        (x0 + 60, card_y0 + 278),
        "Outputs",
        font=font_sans(30, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 336), "report.json", font=font_mono(25, bold=True), fill=(*CYAN, 255)
    )
    d.text(
        (x0 + 254, card_y0 + 338),
        "Full scores & metadata",
        font=font_sans(24),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text(
        (x0 + 60, card_y0 + 394), "report.md", font=font_mono(25, bold=True), fill=(*EMERALD, 255)
    )
    d.text(
        (x0 + 254, card_y0 + 396),
        "Per-case PR summary",
        font=font_sans(24),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text((x0 + 60, card_y0 + 448), "--min-pass-rate 0.90", font=font_mono(23), fill=(*AMBER, 255))

    # Exit code badges
    exits = [
        ("PASS  ·  Exit 0", "All scorers >= threshold", EMERALD),
        ("FAIL  ·  Exit 1", "Regression blocks merge", CORAL),
        ("ERROR ·  Exit 2", "Invalid schema / config", AMBER),
    ]
    ey = card_y0 + 550
    for badge, desc, col in exits:
        draw_card(
            img,
            (x0 + 36, ey, x0 + card_w - 36, ey + 124),
            radius=20,
            fill=BG_CARD_ALT,
            border=col,
            border_alpha=155,
            border_width=2,
        )
        draw_pill(
            img,
            x0 + 58,
            ey + 20,
            badge,
            font=font_mono(23, bold=True),
            color=col,
            pad_x=18,
            pad_y=8,
        )
        d.text((x0 + 60, ey + 78), desc, font=font_sans(24), fill=(*TEXT_SECONDARY, 255))
        ey += 148

    # Footer strip
    footer_y = 1556
    draw_card(
        img,
        (120, footer_y, W - 120, 1700),
        radius=26,
        fill=BG_CARD,
        border=BORDER_SUBTLE,
        border_width=2,
    )
    pillars = [
        ("Zero Eval SaaS", "Local files + GitHub Actions", CYAN),
        ("Zero Extra Runtime Deps", "Only typer + pydantic", INDIGO),
        ("Byte-Identical Curations", "SHA-256 content hashes", VIOLET),
        ("Secret-Safe LLM Judge", "Env-var keys + localhost Ollama", EMERALD),
    ]
    pw_slot = (W - 240) // 4
    for i, (t, s, col) in enumerate(pillars):
        px = 160 + i * pw_slot
        d.ellipse((px, footer_y + 44, px + 22, footer_y + 66), fill=(*col, 255))
        d.text(
            (px + 38, footer_y + 34), t, font=font_sans(30, bold=True), fill=(*TEXT_PRIMARY, 255)
        )
        d.text((px + 38, footer_y + 82), s, font=font_sans(24), fill=(*TEXT_MUTED, 255))

    # Downsample 2x -> 1600x900 with LANCZOS and optimize PNG
    final = img.convert("RGB").resize((1600, 900), Image.Resampling.LANCZOS)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    final.save(output_path, format="PNG", optimize=True)


# ---------------------------------------------------------------------------
# Deliverable 2: Startup-Style Graphical Product Presentation Video (1280x720)
# ---------------------------------------------------------------------------
VW, VH = 1280, 720
FPS = 30

# Precompute shared dark backdrop for crisp, fast frame rendering
VIDEO_BG = make_backdrop(
    VW,
    VH,
    orbs=[
        (0.15, 0.22, 0.42, CYAN, 0.17),
        (0.55, 0.65, 0.44, INDIGO, 0.14),
        (0.86, 0.26, 0.38, VIOLET, 0.14),
    ],
    grid_step=44,
)


def scene_1_problem(local_t: float) -> Image.Image:
    """Scene 1 (0 - 4.5s): Kinetic startup hook — the agent regression problem."""
    img = VIDEO_BG.copy()
    d = ImageDraw.Draw(img)

    p_badge = ease_out_cubic(local_t / 0.5)
    p_h1 = ease_out_cubic((local_t - 0.25) / 0.65)
    p_h2 = ease_out_cubic((local_t - 0.65) / 0.65)

    # Top badge
    if p_badge > 0.02:
        y_off = int((1.0 - p_badge) * 18)
        pw, _ = draw_pill(
            img,
            VW // 2 - 148,
            88 + y_off,
            "ENTERPRISE AI RELIABILITY",
            font=font_mono(14, bold=True),
            color=CYAN,
            pad_x=18,
            pad_y=7,
        )
        _ = pw

    # Kinetic headline
    if p_h1 > 0.02:
        y_off = int((1.0 - p_h1) * 28)
        draw_text_centered(
            d,
            VW // 2,
            154 + y_off,
            "Your AI agents run in production.",
            font_sans(52, bold=True),
            (*TEXT_PRIMARY, int(255 * p_h1)),
        )
    if p_h2 > 0.02:
        y_off = int((1.0 - p_h2) * 28)
        draw_text_centered(
            d,
            VW // 2,
            224 + y_off,
            "Are your releases gated by reality?",
            font_sans(52, bold=True),
            (*CYAN, int(255 * p_h2)),
        )

    # 3 staggered incident cards
    cards = [
        (
            "MISROUTED SECURITY TICKET",
            "SECURITY_AUDIT  →  GENERAL_HOWTO",
            "Prompt tweak silently broke high-priority",
            "escalation in production.",
            CORAL,
            1.35,
        ),
        (
            "SILENT TOOL REGRESSION",
            "INCIDENT_OUTAGE  →  WEBHOOK",
            "Unit tests stayed green while real customer",
            "tickets went to the wrong queue.",
            AMBER,
            1.75,
        ),
        (
            "TRACES ROTTING IN LOGS",
            "20,000+ JSONL traces collected",
            "Teams collect execution traces every day —",
            "almost nobody turns them into tests.",
            INDIGO,
            2.15,
        ),
    ]
    cw, ch = 368, 250
    gap = 28
    start_x = (VW - (cw * 3 + gap * 2)) // 2

    for i, (tag, headline, line1, line2, col, delay) in enumerate(cards):
        p = ease_out_cubic((local_t - delay) / 0.65)
        if p <= 0.02:
            continue
        cx0 = start_x + i * (cw + gap)
        cy0 = 358 + int((1.0 - p) * 44)
        draw_card(
            img,
            (cx0, cy0, cx0 + cw, cy0 + ch),
            radius=20,
            border=col,
            border_alpha=int(180 * p),
            accent_top=col,
            glow_color=col,
            glow_strength=0.28 * p,
        )
        draw_pill(
            img,
            cx0 + 22,
            cy0 + 26,
            tag,
            font=font_mono(11, bold=True),
            color=col,
            pad_x=12,
            pad_y=5,
        )
        d.text(
            (cx0 + 22, cy0 + 74),
            headline,
            font=font_mono(15, bold=True),
            fill=(*TEXT_PRIMARY, int(255 * p)),
        )
        d.text(
            (cx0 + 22, cy0 + 122), line1, font=font_sans(16), fill=(*TEXT_SECONDARY, int(255 * p))
        )
        d.text(
            (cx0 + 22, cy0 + 148), line2, font=font_sans(16), fill=(*TEXT_SECONDARY, int(255 * p))
        )
        # Subtle status dot at bottom
        d.ellipse((cx0 + 22, cy0 + 204, cx0 + 32, cy0 + 214), fill=(*col, int(255 * p)))
        d.text(
            (cx0 + 42, cy0 + 199),
            "Uncaught before merge",
            font=font_mono(12),
            fill=(*col, int(230 * p)),
        )

    return img


def scene_2_pipeline(local_t: float) -> Image.Image:
    """Scene 2 (4.5 - 9.8s): Meet trace2regression — animated 4-stage pipeline."""
    img = VIDEO_BG.copy()
    d = ImageDraw.Draw(img)

    p_hdr = ease_out_cubic(local_t / 0.55)
    y_hdr = int((1.0 - p_hdr) * 20)
    draw_pill(
        img,
        76,
        54 + y_hdr,
        "INTRODUCING",
        font=font_mono(13, bold=True),
        color=CYAN,
        pad_x=14,
        pad_y=5,
    )
    d.text(
        (76, 94 + y_hdr),
        "trace2regression",
        font=font_sans(48, bold=True),
        fill=(*TEXT_PRIMARY, int(255 * p_hdr)),
    )
    draw_pill(
        img, 496, 108 + y_hdr, "t2r", font=font_mono(18, bold=True), color=INDIGO, pad_x=16, pad_y=6
    )
    d.text(
        (76, 156 + y_hdr),
        "Turn real agent traces into deterministic & LLM-judged CI release gates.",
        font=font_sans(22),
        fill=(*TEXT_SECONDARY, int(255 * p_hdr)),
    )

    stages = [
        (
            "01",
            "Ingest",
            "traces.jsonl",
            ["Pydantic v2 strict", "1-based line errors", "Tool calls + labels"],
            CYAN,
            0.45,
        ),
        (
            "02",
            "Curate",
            "t2r build",
            ["NFKC exact dedupe", "Seeded 80/20 split", "SHA-256 manifest"],
            INDIGO,
            1.05,
        ),
        (
            "03",
            "Score",
            "t2r run",
            ["exact · contains · regex", "llm_judge + rubric", "unscored != failed"],
            VIOLET,
            1.65,
        ),
        (
            "04",
            "Gate",
            "t2r report",
            ["PR-ready report.md", "--min-pass-rate", "Exit 0 / 1 / 2"],
            EMERALD,
            2.25,
        ),
    ]

    cw, ch = 262, 332
    gap = 34
    x0_base = (VW - (cw * 4 + gap * 3)) // 2
    cy0 = 236
    rail_y = cy0 + ch // 2

    # Connectors + traveling luminous packets
    for i in range(3):
        ax0 = x0_base + i * (cw + gap) + cw + 4
        ax1 = x0_base + (i + 1) * (cw + gap) - 4
        conn_p = ease_out_cubic((local_t - (0.85 + i * 0.6)) / 0.5)
        if conn_p > 0.02:
            draw_arrow(
                d,
                ax0,
                rail_y,
                ax1,
                rail_y,
                color=(*stages[i][4], int(210 * conn_p)),
                width=4,
                head=11,
            )
            # Animated glowing packet looping across connector
            pkt_phase = (local_t * 1.4 - i * 0.35) % 1.0
            px = int(lerp(ax0 + 4, ax1 - 10, pkt_phase))
            pkt = Image.new("RGBA", (36, 36), (0, 0, 0, 0))
            pd = ImageDraw.Draw(pkt)
            pd.ellipse((6, 6, 30, 30), fill=(*stages[i][4], 180))
            pkt = pkt.filter(ImageFilter.GaussianBlur(radius=4))
            img.alpha_composite(pkt, (px - 18, rail_y - 18))
            d.ellipse((px - 5, rail_y - 5, px + 5, rail_y + 5), fill=(255, 255, 255, 245))

    # Stage cards
    for i, (num, title, cmd, bullets, col, delay) in enumerate(stages):
        p = ease_out_cubic((local_t - delay) / 0.55)
        if p <= 0.02:
            continue
        pulse = 0.25 + 0.15 * math.sin(max(0.0, local_t - delay) * 3.0)
        x0 = x0_base + i * (cw + gap)
        y0 = cy0 + int((1.0 - p) * 28)
        draw_card(
            img,
            (x0, y0, x0 + cw, y0 + ch),
            radius=20,
            border=col,
            border_alpha=int(200 * p),
            accent_top=col,
            glow_color=col,
            glow_strength=pulse * p,
        )
        draw_pill(
            img,
            x0 + 20,
            y0 + 24,
            f"STAGE {num}",
            font=font_mono(12, bold=True),
            color=col,
            pad_x=11,
            pad_y=4,
        )
        d.text(
            (x0 + 20, y0 + 64),
            title,
            font=font_sans(30, bold=True),
            fill=(*TEXT_PRIMARY, int(255 * p)),
        )
        d.text((x0 + 20, y0 + 106), cmd, font=font_mono(15, bold=True), fill=(*col, int(245 * p)))

        # Divider line
        d.line(
            (x0 + 20, y0 + 142, x0 + cw - 20, y0 + 142),
            fill=(*BORDER_SUBTLE, int(180 * p)),
            width=1,
        )
        for bi, b in enumerate(bullets):
            d.ellipse(
                (x0 + 22, y0 + 168 + bi * 44, x0 + 30, y0 + 176 + bi * 44),
                fill=(*col, int(235 * p)),
            )
            d.text(
                (x0 + 40, y0 + 161 + bi * 44),
                b,
                font=font_sans(16),
                fill=(*TEXT_SECONDARY, int(255 * p)),
            )

    # Bottom highlight strip
    p_bot = ease_out_cubic((local_t - 2.9) / 0.6)
    if p_bot > 0.02:
        by = 610 + int((1.0 - p_bot) * 16)
        draw_card(
            img, (x0_base, by, VW - x0_base, by + 58), radius=14, fill=BG_CARD, border=BORDER_SUBTLE
        )
        draw_text_centered(
            d,
            VW // 2,
            by + 17,
            "Zero eval SaaS  ·  Zero extra runtime deps  ·  Works with any enterprise agent",
            font_sans(18, bold=True),
            (*TEXT_PRIMARY, int(240 * p_bot)),
        )

    return img


def scene_3_catch_regressions(local_t: float) -> Image.Image:
    """Scene 3 (9.8 - 16.0s): Split-screen CLI + animated scorer gauges & red CI block."""
    img = VIDEO_BG.copy()
    d = ImageDraw.Draw(img)

    # Top title bar
    draw_pill(
        img,
        54,
        34,
        "LIVE REGRESSION DETECTION",
        font=font_mono(13, bold=True),
        color=CORAL,
        pad_x=14,
        pad_y=5,
    )
    d.text(
        (314, 32),
        "Catch regressions before they reach production",
        font=font_sans(24, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )

    # --- Left Panel: Sleek macOS Terminal Window ---
    tx0, ty0, tx1, ty1 = 54, 92, 608, 668
    draw_card(
        img, (tx0, ty0, tx1, ty1), radius=18, fill=BG_TERMINAL, border=BORDER_SUBTLE, border_width=2
    )
    # macOS window dots
    for idx, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse((tx0 + 20 + idx * 20, ty0 + 18, tx0 + 32 + idx * 20, ty0 + 30), fill=(*c, 240))
    d.text(
        (tx0 + 96, ty0 + 15),
        "zsh  —  trace2regression",
        font=font_mono(13),
        fill=(*TEXT_MUTED, 255),
    )
    d.line((tx0, ty0 + 44, tx1, ty0 + 44), fill=(*BORDER_SUBTLE, 140), width=1)

    term_lines = [
        (0.15, "$ uv run t2r build \\", CYAN, True),
        (0.30, "    examples/support_triage_traces.jsonl -o dataset/", CYAN, False),
        (0.95, "Built dataset: dataset", TEXT_PRIMARY, False),
        (1.10, "  Records read:       20", TEXT_SECONDARY, False),
        (1.22, "  Duplicates removed: 2", AMBER, False),
        (1.34, "  Cases written:      18 (train: 15, dev: 3)", EMERALD, False),
        (1.46, "  Manifest hash:      b559a7c12e7e...", INDIGO, False),
        (2.05, "", TEXT_MUTED, False),
        (2.15, "$ uv run t2r run dataset/ \\", CYAN, True),
        (2.35, "    --scorers exact,contains,regex \\", CYAN, False),
        (2.55, "    --min-pass-rate 0.9", CYAN, False),
        (3.15, "Evaluated dataset: dataset (cases: 18)", TEXT_PRIMARY, False),
        (3.30, "  exact:    68.8% (11/16 passed, 2 unscored)", CORAL, False),
        (3.45, "  contains: 81.2% (13/16 passed, 2 unscored)", AMBER, False),
        (3.60, "  regex:    81.2% (13/16 passed, 2 unscored)", AMBER, False),
        (3.90, "Gate: FAIL — min_pass_rate=90.0% not met", CORAL, True),
        (4.15, "Reports: dataset/report.json, report.md", TEXT_SECONDARY, False),
        (4.30, "Exit code: 1", CORAL, True),
    ]
    ly = ty0 + 58
    for appear_t, line, col, is_bold in term_lines:
        if not line:
            ly += 14
            continue
        if local_t >= appear_t:
            # Smooth typing reveal for command lines
            if line.startswith("$") or line.startswith("    "):
                frac = clamp01((local_t - appear_t) / 0.35)
                shown = line[: max(1, int(len(line) * frac))]
            else:
                shown = line
            d.text((tx0 + 20, ly), shown, font=font_mono(14, bold=is_bold), fill=(*col, 255))
        ly += 30

    # --- Right Top Panel: Graphical Scorer Radial Gauges ---
    rx0, ry0, rx1, ry1 = 636, 92, 1226, 336
    draw_card(
        img, (rx0, ry0, rx1, ry1), radius=18, fill=BG_CARD, border=BORDER_SUBTLE, accent_top=CYAN
    )
    d.text(
        (rx0 + 24, ry0 + 20),
        "Scorer Pass Rates",
        font=font_sans(20, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    draw_pill(
        img,
        rx1 - 168,
        ry0 + 18,
        "2 unscored (≠ fail)",
        font=font_mono(12),
        color=INDIGO,
        pad_x=11,
        pad_y=4,
    )

    gauge_p = ease_out_cubic((local_t - 3.0) / 1.1)
    gauges = [
        (rx0 + 106, 0.688 * gauge_p, CORAL, "exact", "11 / 16"),
        (rx0 + 295, 0.812 * gauge_p, AMBER, "contains", "13 / 16"),
        (rx0 + 484, 0.812 * gauge_p, AMBER, "regex", "13 / 16"),
    ]
    for gx, pct, col, lbl, sub in gauges:
        draw_radial_gauge(img, gx, ry0 + 132, 54, pct, col, lbl, sub, scale=1)

    # --- Right Bottom Panel: PR Release Gate Blocked Card ---
    gx0, gy0, gx1, gy1 = 636, 360, 1226, 668
    gate_p = ease_out_cubic((local_t - 3.85) / 0.6)
    draw_card(
        img,
        (gx0, gy0, gx1, gy1),
        radius=18,
        fill=BG_CARD,
        border=CORAL if gate_p > 0.3 else BORDER_SUBTLE,
        border_alpha=215,
        accent_top=CORAL if gate_p > 0.3 else BORDER_SUBTLE,
        glow_color=CORAL,
        glow_strength=0.32 * gate_p,
    )
    if gate_p > 0.05:
        draw_pill(
            img,
            gx0 + 24,
            gy0 + 22,
            "×  RELEASE BLOCKED  ·  EXIT 1",
            font=font_mono(14, bold=True),
            color=CORAL,
            bg_alpha=55,
            pad_x=14,
            pad_y=6,
        )
        d.text(
            (gx0 + 24, gy0 + 68),
            "Failing Cases Grouped Per Case (5 of 5)",
            font=font_sans(17, bold=True),
            fill=(*TEXT_PRIMARY, int(255 * gate_p)),
        )
        rows = [
            ("triage-008", "all 3 scorers", "SECURITY_AUDIT → GENERAL_HOWTO", CORAL),
            ("triage-014", "all 3 scorers", "INCIDENT_OUTAGE → WEBHOOK", CORAL),
            ("triage-016", "all 3 scorers", "ACCOUNT_DELETION → BILLING", CORAL),
            ("triage-004", "exact only", "Verbose BILLING_REFUND wrapper", AMBER),
        ]
        ry = gy0 + 106
        for idx, (cid, sc, detail, col) in enumerate(rows):
            rp = ease_out_cubic((local_t - (4.15 + idx * 0.2)) / 0.4)
            if rp <= 0.02:
                continue
            draw_card(
                img,
                (gx0 + 22, ry, gx1 - 22, ry + 42),
                radius=10,
                fill=BG_CARD_ALT,
                border=col,
                border_alpha=int(120 * rp),
                border_width=1,
            )
            d.text(
                (gx0 + 36, ry + 11), cid, font=font_mono(13, bold=True), fill=(*col, int(255 * rp))
            )
            d.text(
                (gx0 + 136, ry + 11),
                detail,
                font=font_sans(13),
                fill=(*TEXT_PRIMARY, int(245 * rp)),
            )
            d.text(
                (gx1 - 134, ry + 12), sc, font=font_mono(11, bold=True), fill=(*col, int(235 * rp))
            )
            ry += 48
    else:
        draw_text_centered(
            d,
            (gx0 + gx1) // 2,
            (gy0 + gy1) // 2 - 12,
            "Waiting for scorer evaluation...",
            font_mono(15),
            (*TEXT_MUTED, 220),
        )

    return img


def scene_4_llm_judge_and_ship(local_t: float) -> Image.Image:
    """Scene 4 (16.0 - 20.8s): Rubric-guided LLM-as-a-Judge + PR Gate flipping green."""
    img = VIDEO_BG.copy()
    d = ImageDraw.Draw(img)

    draw_pill(
        img,
        54,
        34,
        "NEW IN v0.2  ·  LLM-AS-A-JUDGE",
        font=font_mono(13, bold=True),
        color=VIOLET,
        pad_x=14,
        pad_y=5,
    )
    d.text(
        (352, 32),
        "Semantic rubric scoring — then ship with confidence",
        font=font_sans(24, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )

    # --- Left Panel: LLM-as-a-Judge Rubric Card ---
    lx0, ly0, lx1, ly1 = 54, 96, 634, 660
    p_left = ease_out_cubic(local_t / 0.65)
    draw_card(
        img,
        (lx0, ly0, lx1, ly1),
        radius=20,
        fill=BG_CARD,
        border=VIOLET,
        border_alpha=185,
        accent_top=VIOLET,
        glow_color=VIOLET,
        glow_strength=0.28 * p_left,
    )
    d.text(
        (lx0 + 28, ly0 + 26),
        "Rubric-Guided LLM Judge",
        font=font_sans(26, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (lx0 + 28, ly0 + 64),
        "examples/support_triage_rubric.md  ·  stdlib HTTP",
        font=font_mono(13),
        fill=(*VIOLET, 255),
    )

    # Provider pills
    px = lx0 + 28
    for label, col in [("OpenAI", CYAN), ("Anthropic", INDIGO), ("Local Ollama (No Key)", EMERALD)]:
        pw, _ = draw_pill(
            img, px, ly0 + 102, label, font=font_mono(13, bold=True), color=col, pad_x=14, pad_y=6
        )
        px += pw + 12

    # CLI snippet inside card
    draw_card(
        img,
        (lx0 + 28, ly0 + 154, lx1 - 28, ly0 + 244),
        radius=12,
        fill=BG_TERMINAL,
        border=BORDER_SUBTLE,
        border_width=1,
    )
    d.text(
        (lx0 + 44, ly0 + 170),
        "$ t2r run dataset/ --scorers exact,llm_judge \\",
        font=font_mono(13, bold=True),
        fill=(*CYAN, 255),
    )
    d.text(
        (lx0 + 44, ly0 + 194),
        "    --judge-model gpt-4o-mini \\",
        font=font_mono(13),
        fill=(*TEXT_SECONDARY, 255),
    )
    d.text(
        (lx0 + 44, ly0 + 216),
        "    --judge-rubric examples/support_triage_rubric.md",
        font=font_mono(13),
        fill=(*VIOLET, 255),
    )

    # Animated rubric criterion bars
    d.text(
        (lx0 + 28, ly0 + 268),
        "Rubric Criteria Breakdown (triage-004)",
        font=font_sans(17, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    criteria = [
        ("Queue & Routing Accuracy", 0.96, CYAN, 0.5),
        ("Tool Call Grounding", 1.00, EMERALD, 0.8),
        ("Policy & Escalation Safety", 0.98, INDIGO, 1.1),
        ("Overall Rubric Score (threshold >= 0.70)", 0.98, VIOLET, 1.4),
    ]
    by = ly0 + 312
    bar_w = lx1 - lx0 - 56
    for name, target, col, delay in criteria:
        bp = ease_out_cubic((local_t - delay) / 0.85)
        val = target * bp
        d.text((lx0 + 28, by), name, font=font_sans(15), fill=(*TEXT_SECONDARY, 255))
        d.text((lx1 - 84, by), f"{val:.2f}", font=font_mono(15, bold=True), fill=(*col, 255))
        # Bar track
        d.rounded_rectangle(
            (lx0 + 28, by + 26, lx0 + 28 + bar_w, by + 40), radius=7, fill=(32, 44, 72, 220)
        )
        fill_w = max(14, int(bar_w * val))
        if bp > 0.02:
            d.rounded_rectangle(
                (lx0 + 28, by + 26, lx0 + 28 + fill_w, by + 40), radius=7, fill=(*col, 240)
            )
        by += 60

    # --- Right Panel: PR Gate Flipping Green ---
    rx0, ry0, rx1, ry1 = 666, 96, 1226, 660
    flip_p = ease_in_out_cubic((local_t - 1.65) / 0.85)
    gate_col = blend_rgb(CORAL, EMERALD, flip_p)

    draw_card(
        img,
        (rx0, ry0, rx1, ry1),
        radius=20,
        fill=BG_CARD,
        border=gate_col,
        border_alpha=210,
        accent_top=gate_col,
        glow_color=gate_col,
        glow_strength=0.35,
    )
    d.text(
        (rx0 + 28, ry0 + 26),
        "GitHub Pull Request Gate",
        font=font_sans(26, bold=True),
        fill=(*TEXT_PRIMARY, 255),
    )
    d.text(
        (rx0 + 28, ry0 + 64),
        "PR #42 · Fix support-triage escalation prompt",
        font=font_mono(13),
        fill=(*TEXT_MUTED, 255),
    )

    # Big status badge that flips from red to green
    if flip_p < 0.5:
        badge_txt = "×  BEFORE FIX  ·  EXIT 1 (BLOCKED)"
    else:
        badge_txt = "✓  ALL GATES PASSED  ·  EXIT 0"
    draw_pill(
        img,
        rx0 + 28,
        ry0 + 106,
        badge_txt,
        font=font_mono(15, bold=True),
        color=gate_col,
        bg_alpha=58,
        pad_x=16,
        pad_y=8,
    )

    # Big animated pass-rate ring
    ring_pct = lerp(0.75, 0.962, flip_p)
    draw_radial_gauge(
        img,
        (rx0 + rx1) // 2,
        ry0 + 258,
        74,
        ring_pct,
        gate_col,
        "RELEASE GATE",
        "min_pass_rate = 90.0%",
        scale=1,
    )

    # Scorer checklist rows
    checks = [
        ("exact", lerp(68.8, 93.8, flip_p)),
        ("contains", lerp(81.2, 100.0, flip_p)),
        ("regex", lerp(81.2, 100.0, flip_p)),
        ("llm_judge", lerp(81.2, 97.5, flip_p)),
    ]
    cy = ry0 + 388
    for sname, spct in checks:
        passed = spct >= 90.0
        scol = EMERALD if passed else CORAL
        sym = "✓" if passed else "×"
        draw_card(
            img,
            (rx0 + 28, cy, rx1 - 28, cy + 36),
            radius=10,
            fill=BG_CARD_ALT,
            border=scol,
            border_alpha=120,
            border_width=1,
        )
        d.text(
            (rx0 + 44, cy + 8), f"{sym}  {sname}", font=font_mono(14, bold=True), fill=(*scol, 255)
        )
        d.text(
            (rx1 - 114, cy + 8),
            f"{spct:5.1f}%",
            font=font_mono(14, bold=True),
            fill=(*TEXT_PRIMARY, 255),
        )
        cy += 42

    return img


def scene_5_outro(local_t: float) -> Image.Image:
    """Scene 5 (20.8 - 24.5s): Crisp startup launch outro + CTA."""
    img = VIDEO_BG.copy()
    d = ImageDraw.Draw(img)

    p = ease_out_cubic(local_t / 0.7)
    y_off = int((1.0 - p) * 26)

    # Central hero card
    draw_card(
        img,
        (136, 98 + y_off, VW - 136, 622 + y_off),
        radius=28,
        fill=BG_CARD,
        border=CYAN,
        border_alpha=175,
        accent_top=CYAN,
        glow_color=CYAN,
        glow_strength=0.30 * p,
    )

    draw_pill(
        img,
        VW // 2 - 122,
        142 + y_off,
        "OPEN SOURCE  ·  PYTHON 3.11+",
        font=font_mono(13, bold=True),
        color=CYAN,
        pad_x=16,
        pad_y=6,
    )

    draw_text_centered(
        d,
        VW // 2,
        202 + y_off,
        "trace2regression",
        font_sans(72, bold=True),
        (*TEXT_PRIMARY, int(255 * p)),
    )
    draw_text_centered(
        d,
        VW // 2,
        294 + y_off,
        "Every bad production trace becomes tomorrow's release gate.",
        font_sans(25),
        (*TEXT_SECONDARY, int(255 * p)),
    )

    # 3 centered pills
    pills = [
        ("Zero Eval SaaS", CYAN),
        ("Deterministic + LLM Judge", VIOLET),
        ("CLI: trace2regression / t2r", EMERALD),
    ]
    # Measure total width to center neatly
    total_w = 0
    pill_widths: list[int] = []
    f_pill = font_mono(15, bold=True)
    for txt, _ in pills:
        bb = d.textbbox((0, 0), txt, font=f_pill)
        pw = (bb[2] - bb[0]) + 32
        pill_widths.append(pw)
        total_w += pw
    total_w += 18 * (len(pills) - 1)
    px = (VW - total_w) // 2
    for (txt, col), pw in zip(pills, pill_widths, strict=True):
        draw_pill(img, px, 358 + y_off, txt, font=f_pill, color=col, pad_x=16, pad_y=8)
        px += pw + 18

    # Command CTA bar
    cmd_x0, cmd_y0, cmd_x1, cmd_y1 = 186, 438 + y_off, VW - 186, 504 + y_off
    draw_card(
        img,
        (cmd_x0, cmd_y0, cmd_x1, cmd_y1),
        radius=14,
        fill=BG_TERMINAL,
        border=INDIGO,
        border_alpha=185,
    )
    draw_text_centered(
        d,
        VW // 2,
        cmd_y0 + 21,
        "$ uv sync && uv run t2r build examples/support_triage_traces.jsonl -o dataset/",
        font_mono(15, bold=True),
        (*CYAN, int(255 * p)),
    )

    draw_text_centered(
        d,
        VW // 2,
        544 + y_off,
        "github.com/prasanna26/trace2regression",
        font_mono(20, bold=True),
        (*EMERALD, int(255 * p)),
    )
    return img


# Scene timeline: (start_sec, end_sec, render_fn)
SCENES = [
    (0.0, 4.5, scene_1_problem),
    (4.5, 9.8, scene_2_pipeline),
    (9.8, 16.0, scene_3_catch_regressions),
    (16.0, 20.8, scene_4_llm_judge_and_ship),
    (20.8, 24.5, scene_5_outro),
]
TOTAL_DURATION = SCENES[-1][1]
FADE_DUR = 0.42


def render_frame_at(t: float) -> Image.Image:
    """Render frame at timestamp t with smooth crossfades between adjacent scenes."""
    for idx, (s0, s1, fn) in enumerate(SCENES):
        if s0 <= t < s1 or (idx == len(SCENES) - 1 and t >= s0):
            frame = fn(t - s0)
            # Crossfade into next scene near the end of this scene
            if idx + 1 < len(SCENES) and t > s1 - FADE_DUR:
                next_s0, _, next_fn = SCENES[idx + 1]
                alpha = ease_in_out_cubic((t - (s1 - FADE_DUR)) / FADE_DUR)
                next_frame = next_fn(max(0.0, t - next_s0))
                frame = Image.blend(frame, next_frame, alpha)
            return frame
    return SCENES[-1][2](0.0)


def render_video_and_gif(
    mp4_path: Path,
    gif_path: Path,
    *,
    preview_dir: Path | None = None,
) -> None:
    mp4_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    total_frames = int(TOTAL_DURATION * FPS)
    # Pipe raw RGB24 frames directly to ffmpeg for crisp H.264 MP4
    cmd = [
        ffmpeg_exe,
        "-y",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-s",
        f"{VW}x{VH}",
        "-pix_fmt",
        "rgb24",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(mp4_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    # Optional preview keyframes for visual QA
    keyframe_times = {
        "scene1_problem.png": 3.2,
        "scene2_pipeline.png": 8.2,
        "scene3_gate_fail.png": 14.8,
        "scene4_llm_judge_pass.png": 19.6,
        "scene5_outro.png": 22.8,
    }
    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)

    saved_keys: set[str] = set()
    for f_idx in range(total_frames):
        t = f_idx / FPS
        rgb_img = render_frame_at(t).convert("RGB")
        proc.stdin.write(np.asarray(rgb_img, dtype=np.uint8).tobytes())
        if preview_dir is not None:
            for name, kt in keyframe_times.items():
                if name not in saved_keys and t >= kt:
                    rgb_img.save(preview_dir / name)
                    saved_keys.add(name)

    proc.stdin.close()
    err = proc.stderr.read() if proc.stderr is not None else b""
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg MP4 encoding failed: {err.decode('utf-8', errors='replace')}")

    # Generate high-quality, lightweight animated GIF via ffmpeg palettegen + paletteuse
    palette_path = mp4_path.parent / ".tmp_palette.png"
    try:
        vf_scale = "fps=8,scale=760:-1:flags=lanczos"
        subprocess.run(
            [
                ffmpeg_exe,
                "-y",
                "-i",
                str(mp4_path),
                "-vf",
                f"{vf_scale},palettegen=max_colors=96:stats_mode=diff",
                str(palette_path),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                ffmpeg_exe,
                "-y",
                "-i",
                str(mp4_path),
                "-i",
                str(palette_path),
                "-lavfi",
                f"{vf_scale} [x]; [x][1:v] paletteuse=dither=none",
                str(gif_path),
            ],
            check=True,
            capture_output=True,
        )
    finally:
        if palette_path.exists():
            palette_path.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render trace2regression architecture diagram and product video."
    )
    parser.add_argument(
        "--arch-only", action="store_true", help="Render only docs/assets/architecture.png."
    )
    parser.add_argument(
        "--preview-dir", type=Path, default=None, help="Optional dir to save scene keyframes."
    )
    args = parser.parse_args()

    arch_path = ASSETS_DIR / "architecture.png"
    render_architecture_png(arch_path)
    print(f"Rendered {arch_path} ({arch_path.stat().st_size / 1024:.1f} KiB)")

    if not args.arch_only:
        mp4_path = ASSETS_DIR / "trace2regression-demo.mp4"
        gif_path = ASSETS_DIR / "demo.gif"
        render_video_and_gif(mp4_path, gif_path, preview_dir=args.preview_dir)
        print(f"Rendered {mp4_path} ({mp4_path.stat().st_size / 1024:.1f} KiB)")
        print(f"Rendered {gif_path} ({gif_path.stat().st_size / 1024:.1f} KiB)")


if __name__ == "__main__":
    main()
