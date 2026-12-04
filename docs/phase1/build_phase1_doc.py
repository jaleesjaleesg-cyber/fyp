#!/usr/bin/env python3
"""Build UOL FYP Phase-I Documentation (.docx & .pdf) with exact multi-pass TOC/LOF/LOT sync."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from doc_helpers import DocBuilder
from chapters_1_to_4 import build_cover_and_front_matter, build_chapters_1_to_4
from chapters_5_to_10 import build_chapters_5_to_10

META_PATH = BASE_DIR / "metadata.json"
OUT_DOCX = BASE_DIR / "FYP_Phase1_Documentation.docx"
OUT_PDF = BASE_DIR / "FYP_Phase1_Documentation.pdf"

ROMAN_RE = re.compile(r"^[ivxlcdm]+$")


def int_to_roman(n: int) -> str:
    vals = [
        (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"),
        (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
        (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
    ]
    out = []
    for v, s in vals:
        while n >= v:
            out.append(s)
            n -= v
    return "".join(out)


def convert_to_pdf(docx_path: Path, out_dir: Path) -> Path:
    cmd = [
        "soffice",
        "--headless",
        "--norestore",
        "--convert-to", "pdf:writer_pdf_Export",
        "--outdir", str(out_dir),
        str(docx_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    pdf_path = out_dir / (docx_path.stem + ".pdf")
    if not pdf_path.exists():
        raise RuntimeError(f"PDF conversion failed: {res.stdout}\n{res.stderr}")
    return pdf_path


def extract_pdf_pages(pdf_path: Path) -> list[str]:
    res = subprocess.run(["pdftotext", str(pdf_path), "-"], capture_output=True, text=True, check=True)
    raw = res.stdout
    pages = raw.split("\x0c")
    if pages and pages[-1].strip() == "":
        pages = pages[:-1]
    return pages


def strip_header_footer(page_txt: str) -> tuple[str, str]:
    """Return (body_text_without_running_header_footer, detected_footer_page_num)."""
    lines = [ln.strip() for ln in page_txt.splitlines()]
    non_empty = [ln for ln in lines if ln]
    footer_num = ""
    if non_empty and (non_empty[-1].isdigit() or ROMAN_RE.match(non_empty[-1])):
        footer_num = non_empty[-1]
        # Remove the last occurrence of footer_num
        for idx in range(len(lines) - 1, -1, -1):
            if lines[idx] == footer_num:
                lines.pop(idx)
                break
    # Remove running header lines
    cleaned = []
    for ln in lines:
        if "Department of CS & IT, The University of Lahore, Final Year Project Documentation." in ln:
            continue
        if ln.startswith("Project ID:") and "|   Session:" in ln or (ln.startswith("Project ID:") and "Session:" in ln):
            continue
        cleaned.append(ln)
    return "\n".join(cleaned).strip(), footer_num


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def norm_alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def extract_exact_page_maps(
    pdf_path: Path,
    all_toc_entries: list[tuple[int, str]],
    all_figure_entries: list[str],
    all_table_entries: list[str],
) -> tuple[dict[str, str], dict[str, str], dict[str, str], int]:
    raw_pages = extract_pdf_pages(pdf_path)
    total_pages = len(raw_pages)
    bodies: list[str] = []
    norm_bodies: list[str] = []
    page_labels: list[str] = []

    for i, raw in enumerate(raw_pages):
        body, fnum = strip_header_footer(raw)
        bodies.append(body)
        norm_bodies.append(norm_ws(body))
        page_labels.append(fnum)

    # Locate exact body start page (actual "Chapter 1" heading page, not TOC line)
    body_start_idx = None
    for idx in range(1, total_pages):
        lines = [ln.strip() for ln in bodies[idx].splitlines() if ln.strip()]
        if len(lines) >= 2 and lines[0] == "Chapter 1" and lines[1] == "Introduction":
            body_start_idx = idx
            break
    if body_start_idx is None:
        raise RuntimeError("Could not locate actual Chapter 1 Introduction page in PDF!")

    # Fallback-fill any missing page labels using verified section structure
    for idx in range(1, total_pages):
        expected = int_to_roman(idx) if idx < body_start_idx else str(idx - body_start_idx + 1)
        if not page_labels[idx]:
            page_labels[idx] = expected

    # Identify exact front-matter index pages (TOC, LOF, LOT)
    toc_start_idx = None
    lof_start_idx = None
    lot_start_idx = None
    for idx in range(1, body_start_idx):
        first_line = next((ln.strip() for ln in bodies[idx].splitlines() if ln.strip()), "")
        if first_line == "Table of Content" and toc_start_idx is None:
            toc_start_idx = idx
        elif first_line == "List of Figures" and lof_start_idx is None:
            lof_start_idx = idx
        elif first_line == "List of Tables" and lot_start_idx is None:
            lot_start_idx = idx

    toc_map: dict[str, str] = {}
    fig_map: dict[str, str] = {}
    tbl_map: dict[str, str] = {}

    # 1. Match TOC entries
    for level, label in all_toc_entries:
        if label == "Table of Content" and toc_start_idx is not None:
            toc_map[label] = page_labels[toc_start_idx]
            continue
        if label == "List of Figures" and lof_start_idx is not None:
            toc_map[label] = page_labels[lof_start_idx]
            continue
        if label == "List of Tables" and lot_start_idx is not None:
            toc_map[label] = page_labels[lot_start_idx]
            continue

        # Front matter items before TOC
        if not label.startswith("Chapter ") and not re.match(r"^\d+\.", label):
            search_end = toc_start_idx if toc_start_idx is not None else body_start_idx
            for idx in range(1, search_end):
                lines = [ln.strip() for ln in bodies[idx].splitlines() if ln.strip()]
                if label in lines:
                    toc_map[label] = page_labels[idx]
                    break
            continue

        # Chapter headings: "Chapter N Title" -> lines "Chapter N" followed by "Title"
        m_ch = re.match(r"^(Chapter \d+)\s+(.+)$", label)
        if m_ch:
            ch_line, ch_title = m_ch.group(1), m_ch.group(2)
            for idx in range(body_start_idx, total_pages):
                lines = [ln.strip() for ln in bodies[idx].splitlines() if ln.strip()]
                for li in range(len(lines) - 1):
                    if lines[li] == ch_line and lines[li + 1] == ch_title:
                        toc_map[label] = page_labels[idx]
                        break
                if label in toc_map:
                    break
            continue

        # H2 / H3 numbered headings inside main body
        n_lbl = norm_ws(label)
        for idx in range(body_start_idx, total_pages):
            lines = [norm_ws(ln) for ln in bodies[idx].splitlines() if ln.strip()]
            if n_lbl in lines:
                toc_map[label] = page_labels[idx]
                break
        if label not in toc_map:
            # Fallback substring search in normalized body (handles wrapped long headings)
            for idx in range(body_start_idx, total_pages):
                if n_lbl in norm_bodies[idx]:
                    toc_map[label] = page_labels[idx]
                    break

    # 2. Match Figure captions inside main body
    alnum_bodies = [norm_alnum(nb) for nb in norm_bodies]
    for cap in all_figure_entries:
        n_cap = norm_ws(cap)
        a_cap = norm_alnum(cap)
        for idx in range(body_start_idx, total_pages):
            if n_cap in norm_bodies[idx] or a_cap in alnum_bodies[idx]:
                fig_map[cap] = page_labels[idx]
                break

    # 3. Match Table captions inside main body
    for cap in all_table_entries:
        n_cap = norm_ws(cap)
        a_cap = norm_alnum(cap)
        for idx in range(body_start_idx, total_pages):
            if n_cap in norm_bodies[idx] or a_cap in alnum_bodies[idx]:
                tbl_map[cap] = page_labels[idx]
                break

    return toc_map, fig_map, tbl_map, total_pages


def build_once(
    meta: dict,
    all_toc: list[tuple[int, str]],
    all_figs: list[str],
    all_tbls: list[str],
    toc_pages: dict[str, str],
    fig_pages: dict[str, str],
    tbl_pages: dict[str, str],
    save_path: Path | None = None,
) -> DocBuilder:
    b = DocBuilder(meta, toc_pages=toc_pages, fig_pages=fig_pages, tbl_pages=tbl_pages)
    build_cover_and_front_matter(b, all_toc, all_figs, all_tbls)
    build_chapters_1_to_4(b)
    build_chapters_5_to_10(b)
    if save_path is not None:
        b.save(save_path)
    return b


def main():
    meta = json.loads(META_PATH.read_text(encoding="utf-8"))

    # Pass 0: Collect complete ordered TOC, Figure, and Table lists in memory
    dry = build_once(meta, [], [], [], {}, {}, {}, save_path=None)
    all_toc = dry.toc_entries
    all_figs = dry.figure_entries
    all_tbls = dry.table_entries
    print(f"[Pass 0] Collected {len(all_toc)} TOC entries, {len(all_figs)} Figures, {len(all_tbls)} Tables.")

    # Seed realistic-width placeholder page strings so Pass 1 layout matches final width
    toc_pages = {lbl: ("iv" if not lbl.startswith("Chapter") and not re.match(r"^\d+\.", lbl) else "99") for _, lbl in all_toc}
    fig_pages = {cap: "99" for cap in all_figs}
    tbl_pages = {cap: "99" for cap in all_tbls}

    for iteration in range(1, 5):
        build_once(meta, all_toc, all_figs, all_tbls, toc_pages, fig_pages, tbl_pages, save_path=OUT_DOCX)
        convert_to_pdf(OUT_DOCX, BASE_DIR)
        new_toc, new_fig, new_tbl, total_pages = extract_exact_page_maps(OUT_PDF, all_toc, all_figs, all_tbls)

        miss_toc = [lbl for _, lbl in all_toc if lbl not in new_toc]
        miss_fig = [cap for cap in all_figs if cap not in new_fig]
        miss_tbl = [cap for cap in all_tbls if cap not in new_tbl]
        print(
            f"[Pass {iteration}] Total PDF pages: {total_pages} | "
            f"Matched TOC {len(new_toc)}/{len(all_toc)}, "
            f"Figs {len(new_fig)}/{len(all_figs)}, "
            f"Tables {len(new_tbl)}/{len(all_tbls)}"
        )
        if miss_toc or miss_fig or miss_tbl:
            print("  MISSING TOC:", miss_toc)
            print("  MISSING FIGS:", miss_fig)
            print("  MISSING TBLS:", miss_tbl)
            sys.exit(1)

        if new_toc == toc_pages and new_fig == fig_pages and new_tbl == tbl_pages:
            print(f"[CONVERGED] 100% exact TOC/LOF/LOT page synchronization achieved on Pass {iteration}!")
            break

        toc_pages, fig_pages, tbl_pages = new_toc, new_fig, new_tbl
    else:
        raise RuntimeError("Page numbers did not converge within 4 passes!")

    print(f"DOCX: {OUT_DOCX} ({OUT_DOCX.stat().st_size:,} bytes)")
    print(f"PDF:  {OUT_PDF} ({OUT_PDF.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
