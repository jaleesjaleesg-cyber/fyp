"""Generate crisp UML & architecture diagrams (Part 1: Chapters 2, 3, and 8) as SVG + high-DPI PNG."""
from __future__ import annotations

import html
import subprocess
from pathlib import Path

ROOT = Path("/home/goraya/Desktop/fyp/docs/phase1")
SVG_DIR = ROOT / "figures" / "svg"
PNG_DIR = ROOT / "figures" / "diagrams"
CHROME = "/home/goraya/.local/bin/google-chrome"

SVG_DIR.mkdir(parents=True, exist_ok=True)
PNG_DIR.mkdir(parents=True, exist_ok=True)

FONT = "Liberation Sans, DejaVu Sans, Arial, Helvetica, sans-serif"
MONO = "DejaVu Sans Mono, Liberation Mono, monospace"

# Professional academic palette matching UOL clean report aesthetics
NAVY = "#1d3557"
NAVY_BG = "#edf3f9"
SAGE = "#2b5941"
SAGE_BG = "#ebf3ee"
AMBER = "#8a5a18"
AMBER_BG = "#fbf3e4"
SLATE = "#3b4754"
SLATE_BG = "#f2f4f7"
CRIMSON = "#8c3329"
CRIMSON_BG = "#faeae8"
BORDER = "#5a6b7c"
TEXT = "#1a202c"
MUTED = "#4a5568"


def esc(s: str) -> str:
    return html.escape(s, quote=True)


def svg_wrap(w: int, h: int, body: str, title: str = "") -> str:
    defs = f"""
  <defs>
    <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="{SLATE}"/>
    </marker>
    <marker id="arrow-open" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse">
      <path d="M 1 1 L 9 5 L 1 9" fill="none" stroke="{SLATE}" stroke-width="1.5"/>
    </marker>
    <marker id="arrow-white" viewBox="0 0 12 12" refX="11" refY="6" markerWidth="10" markerHeight="10" orient="auto-start-reverse">
      <path d="M 1 1 L 11 6 L 1 11 z" fill="#ffffff" stroke="{NAVY}" stroke-width="1.4"/>
    </marker>
    <marker id="diamond-filled" viewBox="0 0 14 10" refX="1" refY="5" markerWidth="11" markerHeight="8" orient="auto">
      <path d="M 1 5 L 7 1 L 13 5 L 7 9 z" fill="{NAVY}"/>
    </marker>
    <marker id="arrow-sage" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="{SAGE}"/>
    </marker>
    <marker id="arrow-amber" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="{AMBER}"/>
    </marker>
    <marker id="arrow-crimson" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="{CRIMSON}"/>
    </marker>
  </defs>
  <rect x="0" y="0" width="{w}" height="{h}" fill="#ffffff"/>
"""
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">{defs}{body}</svg>'


def multiline_text(x: float, y: float, lines: list[str], size: float = 12, weight: str = "normal",
                   fill: str = TEXT, anchor: str = "middle", lh: float = 1.32, mono: bool = False) -> str:
    ff = MONO if mono else FONT
    total_h = (len(lines) - 1) * size * lh
    start_y = y - total_h / 2.0 + size * 0.35
    parts = [f'<text x="{x:.1f}" y="{start_y:.1f}" font-family="{ff}" font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">']
    for idx, line in enumerate(lines):
        dy = "0" if idx == 0 else f"{size * lh:.1f}"
        parts.append(f'<tspan x="{x:.1f}" dy="{dy}">{esc(line)}</tspan>')
    parts.append("</text>")
    return "".join(parts)


def box(x: float, y: float, w: float, h: float, title: str, subtitle: list[str] | None = None,
        fill: str = NAVY_BG, stroke: str = NAVY, rx: float = 7, title_size: float = 12.5,
        sub_size: float = 10.5, dashed: bool = False) -> str:
    dash = ' stroke-dasharray="6,4"' if dashed else ""
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>']
    if subtitle:
        out.append(multiline_text(x + w / 2, y + 20, [title], size=title_size, weight="bold", fill=stroke))
        out.append(multiline_text(x + w / 2, y + 26 + (h - 28) / 2, subtitle, size=sub_size, fill=TEXT))
    else:
        out.append(multiline_text(x + w / 2, y + h / 2, title.split("\n"), size=title_size, weight="bold", fill=stroke))
    return "\n".join(out)


def actor(cx: float, cy: float, label: list[str]) -> str:
    # Stick figure centered at (cx, cy) — total graphic height ~60px, label below
    head_y = cy - 22
    out = [
        f'<circle cx="{cx}" cy="{head_y}" r="10" fill="#ffffff" stroke="{NAVY}" stroke-width="1.8"/>',
        f'<line x1="{cx}" y1="{head_y + 10}" x2="{cx}" y2="{cy + 14}" stroke="{NAVY}" stroke-width="1.8"/>',
        f'<line x1="{cx - 16}" y1="{cy - 4}" x2="{cx + 16}" y2="{cy - 4}" stroke="{NAVY}" stroke-width="1.8"/>',
        f'<line x1="{cx}" y1="{cy + 14}" x2="{cx - 13}" y2="{cy + 34}" stroke="{NAVY}" stroke-width="1.8"/>',
        f'<line x1="{cx}" y1="{cy + 14}" x2="{cx + 13}" y2="{cy + 34}" stroke="{NAVY}" stroke-width="1.8"/>',
        multiline_text(cx, cy + 48 + (len(label) - 1) * 6, label, size=11, weight="bold", fill=TEXT),
    ]
    return "\n".join(out)


def oval(cx: float, cy: float, rx: float, ry: float, lines: list[str], fill: str = NAVY_BG, stroke: str = NAVY, size: float = 11) -> str:
    return (
        f'<ellipse cx="{cx}" cy="{cy}" rx="{rx}" ry="{ry}" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>\n'
        + multiline_text(cx, cy, lines, size=size, fill=TEXT)
    )


def line(x1: float, y1: float, x2: float, y2: float, stroke: str = SLATE, width: float = 1.4,
         dashed: bool = False, marker_end: str = "", marker_start: str = "") -> str:
    dash = ' stroke-dasharray="5,4"' if dashed else ""
    me = f' marker-end="url(#{marker_end})"' if marker_end else ""
    ms = f' marker-start="url(#{marker_start})"' if marker_start else ""
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="{width}"{dash}{me}{ms}/>'


def label_pill(x: float, y: float, text: str, fill: str = "#ffffff", color: str = MUTED, size: float = 9.5) -> str:
    w = max(36, len(text) * size * 0.56 + 10)
    h = size + 6
    return (
        f'<rect x="{x - w/2:.1f}" y="{y - h/2:.1f}" width="{w:.1f}" height="{h:.1f}" rx="3" fill="{fill}"/>'
        f'<text x="{x:.1f}" y="{y + size*0.33:.1f}" font-family="{FONT}" font-size="{size}" font-style="italic" fill="{color}" text-anchor="middle">{esc(text)}</text>'
    )


def render_svg(name: str, svg_text: str, w: int, h: int) -> Path:
    svg_path = SVG_DIR / f"{name}.svg"
    png_path = PNG_DIR / f"{name}.png"
    svg_path.write_text(svg_text, encoding="utf-8")
    html_path = SVG_DIR / f"{name}.html"
    html_doc = f"""<!doctype html><html><head><meta charset="utf-8"><style>
      html,body{{margin:0;padding:0;background:#fff;width:{w}px;height:{h}px;overflow:hidden;}}
      svg{{display:block;width:{w}px;height:{h}px;}}
    </style></head><body>{svg_text}</body></html>"""
    html_path.write_text(html_doc, encoding="utf-8")
    subprocess.run([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
        "--force-device-scale-factor=2", f"--window-size={w},{h}",
        f"--screenshot={png_path}", f"file://{html_path}",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    html_path.unlink(missing_ok=True)
    return png_path


# ---------------------------------------------------------------------------
# Figure 2.1: Conceptual Model / High-Level Proposed Solution
# ---------------------------------------------------------------------------
def build_fig_2_1() -> tuple[str, int, int]:
    w, h = 980, 520
    parts = [
        # Outer local trust boundary
        f'<rect x="18" y="18" width="668" height="484" rx="10" fill="#f7faf8" stroke="{SAGE}" stroke-width="2" stroke-dasharray="8,5"/>',
        f'<text x="34" y="40" font-family="{FONT}" font-size="12" font-weight="bold" fill="{SAGE}">LOCAL DEVICE TRUST BOUNDARY (Strict-Local Default — Zero External Egress)</text>',
        # Outer optional external boundary
        f'<rect x="706" y="18" width="256" height="484" rx="10" fill="#fdfaf3" stroke="{AMBER}" stroke-width="2" stroke-dasharray="8,5"/>',
        f'<text x="720" y="40" font-family="{FONT}" font-size="12" font-weight="bold" fill="{AMBER}">EXPLICIT OPT-IN BOUNDARY</text>',
        # User + Desktop UI
        box(42, 62, 620, 62, "Unified Desktop Application (Tauri 2 + React 19 / TypeScript)",
            ["11 Integrated Views: Setup · Chat · Models · Memory · Projects · Tools · Activity · Data · Responsibilities · Workers · Help"],
            fill=NAVY_BG, stroke=NAVY),
        # Supervisor & Policy Control Plane
        box(42, 152, 620, 74, "Product Supervisor & Deterministic Policy Control Plane (FastAPI Loopback)",
            ["Direct-User Command Parser (/mode local, /external, /agent, /worker, /stop all)",
             "Scoped Grants (Turn / Session / Project / Responsibility) · Interactive-First Arbitrator · Credential Vault"],
            fill=SAGE_BG, stroke=SAGE),
        # 3 Middle Pillars inside Local Boundary
        box(42, 256, 194, 114, "Native Inference Worker",
            ["Source-built fyp-inference", "llama.cpp / ggml (CPU+CUDA)", "Private inherited pipes", "Plug-and-play GGUF catalog"],
            fill=NAVY_BG, stroke=NAVY),
        box(254, 256, 196, 114, "Memory & .session Engine",
            ["Canonical SQLite v19 (WAL)", "Scope-first FTS5 retrieval", "Hierarchical .session JSON", "Approval, correction & erasure"],
            fill=NAVY_BG, stroke=NAVY),
        box(468, 256, 194, 114, "Confined Tool & Agent Core",
            ["bubblewrap (--unshare-all)", "Undoable file changesets", "Dedicated Firefox BiDi", "DeepSeek ACP + Dot Agents"],
            fill=NAVY_BG, stroke=NAVY),
        # Bottom storage bar
        box(42, 404, 620, 74, "Durable Local Persistence & Portability Layer",
            ["Canonical SQLite (v19, secure_delete) · Folder .session Projections · Content-Addressed Artifacts",
             "OS Keyring / 0600 Vault · Plain & AES-256-GCM (scrypt) Encrypted Export/Restore"],
            fill=SLATE_BG, stroke=SLATE),
        # Optional External Targets on the right
        box(726, 78, 216, 108, "Official OCI Model Registries",
            ["SHA-256 verified downloads", "Variant discovery & monitoring", "Blocked in strict-local mode"],
            fill=AMBER_BG, stroke=AMBER),
        box(726, 214, 216, 118, "External Closed-Source LLMs",
            ["Gemini Interactions v1beta", "Anthropic Messages v1 / OpenAI", "Outbound manifest preview", "Manual scoped grants only"],
            fill=AMBER_BG, stroke=AMBER),
        box(726, 360, 216, 118, "User-Owned Remote Workers",
            ["Linux VPS (M7 verified)", "GCP Compute / Azure VM (M8)", "Pinned SSH / TLS + HMAC", "Laptop-off continuity & fencing"],
            fill=AMBER_BG, stroke=AMBER),
        # Arrows inside local
        line(352, 124, 352, 152, stroke=NAVY, marker_end="arrow", marker_start="arrow"),
        line(139, 226, 139, 256, stroke=SAGE, marker_end="arrow-sage"),
        line(352, 226, 352, 256, stroke=SAGE, marker_end="arrow-sage"),
        line(565, 226, 565, 256, stroke=SAGE, marker_end="arrow-sage"),
        line(139, 370, 139, 404, stroke=SLATE, marker_end="arrow"),
        line(352, 370, 352, 404, stroke=SLATE, marker_end="arrow"),
        line(565, 370, 565, 404, stroke=SLATE, marker_end="arrow"),
        # Dashed gated arrows across boundary
        line(662, 175, 726, 132, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        line(662, 195, 726, 272, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        line(662, 212, 726, 418, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        label_pill(694, 146, "online only", color=AMBER, size=9),
        label_pill(694, 240, "grant + manifest", color=AMBER, size=9),
        label_pill(694, 326, "pinned dispatch", color=AMBER, size=9),
    ]
    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# Figure 3.1: System Level Use Case Diagram
# ---------------------------------------------------------------------------
def build_fig_3_1() -> tuple[str, int, int]:
    w, h = 980, 620
    parts = [
        # System boundary
        f'<rect x="175" y="18" width="600" height="584" rx="8" fill="#fafbfd" stroke="{NAVY}" stroke-width="1.8"/>',
        multiline_text(475, 38, ["Local-First Personal AI Assistant System"], size=13.5, weight="bold", fill=NAVY),
        # Primary Actor (Left)
        actor(78, 300, ["End User", "(Owner)"]),
        # Secondary Actors (Right)
        actor(885, 110, ["Official OCI", "Model Registry"]),
        actor(885, 255, ["Native Worker &", "Linux Sandbox"]),
        actor(885, 400, ["External LLM", "Providers"]),
        actor(885, 535, ["User-Owned", "Remote Worker"]),
    ]
    # Main Use Cases (Left column inside system)
    ucs = [
        (330, 90, ["UC-01: Guided Setup &", "Manage Local Models"]),
        (330, 162, ["UC-02: Local Streamed Chat", "& Scoped Retrieval"]),
        (330, 234, ["UC-03: Register Workspace", "& .session Resolution"]),
        (330, 306, ["UC-04: Manage Memory,", "Export & Erasure"]),
        (330, 378, ["UC-05: Execute Confined Tools", "& Customize Harness"]),
        (330, 450, ["UC-06: Authorize Bounded", "External Model Call"]),
        (330, 514, ["UC-07: Manage Persistent", "Responsibilities"]),
        (330, 572, ["UC-08: Enroll & Dispatch to", "Remote Worker"]),
    ]
    for cx, cy, lbl in ucs:
        parts.append(oval(cx, cy, 128, 25, lbl, fill=NAVY_BG, stroke=NAVY, size=10.5))
        parts.append(line(106, 295, cx - 128, cy, stroke=SLATE, width=1.2))

    # Shared Included Use Cases (Right column inside system)
    incs = [
        (635, 130, ["Verify Hardware &", "Artifact SHA-256"]),
        (635, 230, ["Enforce Policy,", "Grants & Strict-Local"]),
        (635, 330, ["Assemble Budgeted", "Context Manifest"]),
        (635, 435, ["Record Durable Audit", "Trace & Events"]),
        (635, 540, ["Package Snapshot &", "Enforce Fencing Lease"]),
    ]
    for cx, cy, lbl in incs:
        parts.append(oval(cx, cy, 118, 25, lbl, fill=SAGE_BG, stroke=SAGE, size=10))

    # <<include>> links
    inc_edges = [
        (458, 90, 517, 130),
        (458, 162, 517, 230),
        (458, 162, 517, 330),
        (458, 234, 517, 435),
        (458, 378, 517, 230),
        (458, 378, 517, 435),
        (458, 450, 517, 330),
        (458, 514, 517, 230),
        (458, 572, 517, 540),
    ]
    for x1, y1, x2, y2 in inc_edges:
        parts.append(line(x1, y1, x2, y2, stroke=SAGE, width=1.1, dashed=True, marker_end="arrow-open"))
    parts.append(label_pill(488, 108, "«include»", color=SAGE, size=8.5))
    parts.append(label_pill(488, 290, "«include»", color=SAGE, size=8.5))
    parts.append(label_pill(488, 558, "«include»", color=SAGE, size=8.5))

    # Secondary actor connections
    parts.append(line(753, 130, 855, 110, stroke=SLATE, width=1.2))
    parts.append(line(753, 230, 855, 255, stroke=SLATE, width=1.2))
    parts.append(line(753, 330, 855, 400, stroke=AMBER, width=1.2, dashed=True))
    parts.append(line(753, 540, 855, 535, stroke=SLATE, width=1.2))
    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# Functional Use Case Diagram helper (Figures 3.2 – 3.9)
# ---------------------------------------------------------------------------
def build_uc_diagram(title: str, primary: list[str], secondary: list[str] | None,
                     main_uc: list[str], includes: list[list[str]], extends: list[list[str]] | None = None) -> tuple[str, int, int]:
    extends = extends or []
    n_right = len(includes) + len(extends)
    w = 960 if secondary else 820
    h = max(310, 96 + n_right * 68)
    sys_x = 152
    sys_w = 620 if secondary else 630
    parts = [
        f'<rect x="{sys_x}" y="18" width="{sys_w}" height="{h - 36}" rx="8" fill="#fafbfd" stroke="{NAVY}" stroke-width="1.6"/>',
        multiline_text(sys_x + sys_w / 2, 38, [title], size=12.5, weight="bold", fill=NAVY),
        actor(70, h / 2 - 12, primary),
    ]
    if secondary:
        parts.append(actor(w - 78, h / 2 - 12, secondary))

    main_cx = sys_x + 132
    main_cy = h / 2
    parts.append(oval(main_cx, main_cy, 114, 30, main_uc, fill=NAVY_BG, stroke=NAVY, size=11))
    parts.append(line(96, h / 2 - 12, main_cx - 114, main_cy, stroke=SLATE, width=1.3))

    # Right column: includes + extends stacked neatly with generous gap from main_cx
    right_items = [("«include»", SAGE_BG, SAGE, lbl) for lbl in includes] + [("«extend»", AMBER_BG, AMBER, lbl) for lbl in extends]
    n = len(right_items)
    top_y = 84
    bot_y = h - 54
    step = (bot_y - top_y) / max(1, n - 1) if n > 1 else 0
    rx_cx = sys_x + sys_w - 134
    for idx, (stereo, bg, col, lbl) in enumerate(right_items):
        cy = h / 2 if n == 1 else top_y + idx * step
        parts.append(oval(rx_cx, cy, 114, 24, lbl, fill=bg, stroke=col, size=10))
        if stereo == "«include»":
            parts.append(line(main_cx + 114, main_cy, rx_cx - 114, cy, stroke=col, width=1.2, dashed=True, marker_end="arrow-open"))
        else:
            parts.append(line(rx_cx - 114, cy, main_cx + 114, main_cy, stroke=col, width=1.2, dashed=True, marker_end="arrow-open"))
        mx = main_cx + 114 + (rx_cx - 114 - (main_cx + 114)) * 0.56
        my = main_cy + (cy - main_cy) * 0.56
        parts.append(label_pill(mx, my, stereo, color=col, size=8.5))
        if secondary and idx == 0:
            parts.append(line(rx_cx + 114, cy, w - 104, h / 2 - 12, stroke=SLATE, width=1.2))
    if secondary and n > 1:
        last_cy = top_y + (n - 1) * step
        parts.append(line(rx_cx + 114, last_cy, w - 104, h / 2 - 12, stroke=SLATE, width=1.2))

    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# Figure 8.1: Measured System Performance Benchmarks (3-panel bar chart)
# ---------------------------------------------------------------------------
def build_fig_8_1() -> tuple[str, int, int]:
    w, h = 980, 390
    parts = [
        f'<rect x="12" y="12" width="{w-24}" height="{h-24}" rx="8" fill="#ffffff" stroke="#cbd5e0" stroke-width="1.2"/>',
        multiline_text(w / 2, 34, ["Measured Phase-I Performance Benchmarks (Fedora 44 · Ryzen 7 4700U · qwen3:1.7b Q4_K_M)"], size=13, weight="bold", fill=NAVY),
    ]

    # Panel A: Tool Subset Routing (B406) — Latency & Prompt Tokens
    px, py, pw, ph = 32, 62, 295, 295
    parts.append(f'<rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="6" fill="#f9fbfc" stroke="#d5dde5"/>')
    parts.append(multiline_text(px + pw/2, py + 22, ["(a) Tool Routing Optimization (B406)"], size=11.5, weight="bold", fill=NAVY))
    # Two grouped bars: Latency (s) & Prompt Tokens (hundreds)
    bars_a = [
        ("All 16 Tools", 57.09, "57.09 s", 1914, "1,914 tok", CRIMSON, AMBER),
        ("Auto (4 Tools)", 24.11, "24.11 s", 723, "723 tok", SAGE, NAVY),
    ]
    base_y = py + 235
    # Left chart inside panel: Latency (max 65s -> 150px)
    parts.append(line(px + 28, base_y, px + pw - 16, base_y, stroke=SLATE, width=1.2))
    # Bar 1: All Tools latency
    h1 = 57.09 / 65.0 * 145
    h2 = 24.11 / 65.0 * 145
    parts.append(f'<rect x="{px+40}" y="{base_y-h1:.1f}" width="44" height="{h1:.1f}" rx="3" fill="{CRIMSON}"/>')
    parts.append(multiline_text(px+62, base_y-h1-10, ["57.09 s"], size=10, weight="bold", fill=CRIMSON))
    parts.append(f'<rect x="{px+94}" y="{base_y-h2:.1f}" width="44" height="{h2:.1f}" rx="3" fill="{SAGE}"/>')
    parts.append(multiline_text(px+116, base_y-h2-10, ["24.11 s"], size=10, weight="bold", fill=SAGE))
    parts.append(multiline_text(px+89, base_y+18, ["End-to-End Latency", "(2.37× Faster)"], size=9.5, fill=TEXT))

    # Bar 2: Prompt tokens (max 2200 -> 145px)
    ht1 = 1914 / 2200.0 * 145
    ht2 = 723 / 2200.0 * 145
    parts.append(f'<rect x="{px+172}" y="{base_y-ht1:.1f}" width="44" height="{ht1:.1f}" rx="3" fill="{AMBER}"/>')
    parts.append(multiline_text(px+194, base_y-ht1-10, ["1,914"], size=10, weight="bold", fill=AMBER))
    parts.append(f'<rect x="{px+226}" y="{base_y-ht2:.1f}" width="44" height="{ht2:.1f}" rx="3" fill="{NAVY}"/>')
    parts.append(multiline_text(px+248, base_y-ht2-10, ["723"], size=10, weight="bold", fill=NAVY))
    parts.append(multiline_text(px+221, base_y+18, ["Prompt Tokens", "(-1,191 Saved)"], size=9.5, fill=TEXT))
    parts.append(multiline_text(px+pw/2, py+278, ["Dark red/amber: all 16 tools · Green/navy: auto 4 tools"], size=8.8, fill=MUTED))

    # Panel B: CPU Thread Headroom (FLG-077 / B605)
    px2 = 342
    parts.append(f'<rect x="{px2}" y="{py}" width="{pw}" height="{ph}" rx="6" fill="#f9fbfc" stroke="#d5dde5"/>')
    parts.append(multiline_text(px2 + pw/2, py + 22, ["(b) Desktop CPU Headroom (FLG-077)"], size=11.5, weight="bold", fill=NAVY))
    parts.append(line(px2 + 28, base_y, px2 + pw - 16, base_y, stroke=SLATE, width=1.2))
    hb1 = 1.18 / 12.0 * 145
    hb2 = 10.35 / 12.0 * 145
    parts.append(f'<rect x="{px2+58}" y="{base_y-hb1:.1f}" width="62" height="{hb1:.1f}" rx="3" fill="{CRIMSON}"/>')
    parts.append(multiline_text(px2+89, base_y-hb1-12, ["1.18 tok/s"], size=10.5, weight="bold", fill=CRIMSON))
    parts.append(multiline_text(px2+89, base_y+18, ["All 8 Threads", "(Barrier Stall)"], size=9.5, fill=TEXT))
    parts.append(f'<rect x="{px2+174}" y="{base_y-hb2:.1f}" width="62" height="{hb2:.1f}" rx="3" fill="{SAGE}"/>')
    parts.append(multiline_text(px2+205, base_y-hb2-12, ["10.35 tok/s"], size=10.5, weight="bold", fill=SAGE))
    parts.append(multiline_text(px2+205, base_y+18, ["Headroom Policy", "(8.77× Faster)"], size=9.5, fill=TEXT))
    parts.append(multiline_text(px2+pw/2, py+278, ["Measured ggml-cpu decode speed under desktop load"], size=8.8, fill=MUTED))

    # Panel C: Key Responsiveness & Accessibility Metrics
    px3 = 652
    parts.append(f'<rect x="{px3}" y="{py}" width="{pw}" height="{ph}" rx="6" fill="#f9fbfc" stroke="#d5dde5"/>')
    parts.append(multiline_text(px3 + pw/2, py + 22, ["(c) Verified Quality & Timing Targets"], size=11.5, weight="bold", fill=NAVY))
    rows_c = [
        ("Status API under load", "1.4 ms", "< 1,000 ms", SAGE),
        ("Cancel API under load", "1.1 ms", "< 1,000 ms", SAGE),
        ("Native answer probe", "4.18 s", "qwen3:1.7b", NAVY),
        ("Tool format probe", "4.67 s", "qwen3_json", NAVY),
        ("Atomic swap stress", "0 / 40 err", "RENAME_EXCH", SAGE),
        ("WCAG AA min contrast", "5.48 : 1", ">= 4.5 : 1", SAGE),
        ("Automated tests pass", "591 pass", "0 failed", NAVY),
    ]
    ry = py + 54
    for lbl, val, ref, col in rows_c:
        parts.append(f'<rect x="{px3+14}" y="{ry-12}" width="{pw-28}" height="28" rx="4" fill="#ffffff" stroke="#e2e8f0"/>')
        parts.append(multiline_text(px3+22, ry+2, [lbl], size=9.5, fill=TEXT, anchor="start"))
        parts.append(multiline_text(px3+192, ry+2, [val], size=9.8, weight="bold", fill=col, anchor="end"))
        parts.append(multiline_text(px3+pw-20, ry+2, [ref], size=8.8, fill=MUTED, anchor="end"))
        ry += 33

    return svg_wrap(w, h, "\n".join(parts)), w, h


def main() -> None:
    jobs = [
        ("fig_2_1_conceptual_architecture", build_fig_2_1()),
        ("fig_3_1_system_use_case", build_fig_3_1()),
        ("fig_3_2_uc01_setup_models", build_uc_diagram(
            "UC-01: Guided Local Setup & Native Model Management",
            ["End User", "(Owner)"], ["Official OCI", "Model Registry"],
            ["UC-01: Setup &", "Manage Models"],
            [["Inspect Hardware &", "Select Compute Mode"], ["Download / Import", "& Verify SHA-256"], ["Run Native Answer", "& Tool Probe"]],
            [["Enable Strict-Local", "Offline Mode"]],
        )),
        ("fig_3_3_uc02_local_chat", build_uc_diagram(
            "UC-02: Local Streamed Chat & Scoped Memory Retrieval",
            ["End User", "(Owner)"], ["Native Inference", "Worker"],
            ["UC-02: Conduct", "Local Chat"],
            [["Retrieve Scope-Filtered", "FTS5 Context"], ["Reserve Token Budget", "& Save Manifest"], ["Stream Tokens &", "Record Reply Trace"]],
            [["Stop / Cancel", "Active Generation"], ["Refuse Unsupported", "Media Attachment"]],
        )),
        ("fig_3_4_uc03_folder_memory", build_uc_diagram(
            "UC-03: Workspace Registration, .session Hierarchy & Resolution",
            ["End User", "(Owner)"], ["OS Filesystem", "& Watcher"],
            ["UC-03: Manage", "Folder .session"],
            [["Scan Tree & Apply", "Default Exclusions"], ["Atomically Project", "UTF-8 .session JSON"], ["Resolve Stable ID", "to Detailed Record"]],
            [["Reconcile Renamed,", "Copied or Split Folder"]],
        )),
        ("fig_3_5_uc04_personal_memory", build_uc_diagram(
            "UC-04: Personal Memory Lifecycle & Encrypted Portability",
            ["End User", "(Owner)"], ["Native Worker &", "Local Storage"],
            ["UC-04: Manage", "Personal Memory"],
            [["Queue Idle Local", "Fact Extraction"], ["Approve, Correct or", "Forget Fact Chain"], ["Export / Restore", "(Plain or AES-256-GCM)"]],
            [["Scrub Deleted Text", "from DB & .session"]],
        )),
        ("fig_3_6_uc05_tools_harness", build_uc_diagram(
            "UC-05: Confined Local Tools, Approvals & Custom Harness",
            ["End User", "(Owner)"], ["Bubblewrap Sandbox", "& Firefox BiDi"],
            ["UC-05: Run Tools", "& Customize Harness"],
            [["Validate Schema &", "Policy Capability"], ["Execute Confined", "File / Shell / Browser"], ["Pin Versioned Prompt,", "Skills & ACP Worker"]],
            [["Approve / Undo", "File Changeset Diff"], ["Rollback Config", "Revision"]],
        )),
        ("fig_3_7_uc06_external_models", build_uc_diagram(
            "UC-06: Bounded External Model Execution & Outbound Preview",
            ["End User", "(Owner)"], ["External LLM", "Providers"],
            ["UC-06: Run Bounded", "External Model"],
            [["Store Key in Vault", "(Opaque Reference)"], ["Preview & Hash", "Outbound Manifest"], ["Enforce Scoped Grant,", "Quotas & Re-checks"]],
            [["Revoke Grant or", "Switch /mode local"]],
        )),
        ("fig_3_8_uc07_persistent_agents", build_uc_diagram(
            "UC-07: Persistent Dot-Style Responsibilities & Background Service",
            ["End User", "(Owner)"], ["Background", "Supervisor Daemon"],
            ["UC-07: Manage", "Responsibilities"],
            [["Create Draft &", "Explicitly Start"], ["Schedule Durable", "Wakeups & Budgets"], ["Pre-Inference Digest", "Loop Guard (A14)"]],
            [["Steer, Pause, Resume", "or /stop all"], ["Spawn Non-Widening", "Child Run"]],
        )),
        ("fig_3_9_uc08_remote_workers", build_uc_diagram(
            "UC-08: Remote Worker Enrollment & Laptop-Off Continuity",
            ["End User", "(Owner)"], ["Enrolled VPS /", "Cloud Linux VM"],
            ["UC-08: Run Remote", "Continuous Work"],
            [["Pin Host Key &", "Verify Mutual HMAC"], ["Stage Approved Snapshot", "& Fencing Token"], ["Sync Cursor Events,", "Artifacts & Deletions"]],
            [["Review Local-Modified", "Changeset Conflict"], ["Run 6-Check Worker", "Diagnostics"]],
        )),
        ("fig_8_1_benchmarks", build_fig_8_1()),
    ]
    for name, (svg_text, w, h) in jobs:
        out = render_svg(name, svg_text, w, h)
        print(f"Rendered {out.name} ({w}x{h} -> {out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
