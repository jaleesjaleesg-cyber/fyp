"""UOL FYP Phase-I DOCX layout engine with strict alignment, spacing, and anti-split pagination."""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

import docx
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image, ImageOps

FONT_NAME = "Times New Roman"
BLACK = RGBColor(0x00, 0x00, 0x00)
NAVY_HEX = "1D3557"
HDR_BG_HEX = "E8EEF5"
ALT_BG_HEX = "F8FAFC"
BORDER_HEX = "4A5568"
CONTENT_WIDTH_IN = 6.50  # 8.5in Letter - 1.0in left - 1.0in right


def set_run_font(run, size_pt: float = 12.0, bold: bool = False, italic: bool = False,
                 underline: bool = False, color: RGBColor = BLACK, name: str = FONT_NAME):
    run.font.name = name
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    run.underline = underline
    run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        rFonts.set(qn(f"w:{attr}"), name)


def add_page_number_field(paragraph):
    run = paragraph.add_run()
    set_run_font(run, size_pt=11.0)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r = run._r
    r.append(fld_begin)
    r.append(instr)
    r.append(fld_sep)
    r.append(fld_end)


def set_pg_num_type(section, fmt: str | None = None, start: int | None = None):
    sectPr = section._sectPr
    for child in list(sectPr):
        if child.tag == qn("w:pgNumType"):
            sectPr.remove(child)
    el = OxmlElement("w:pgNumType")
    if fmt:
        el.set(qn("w:fmt"), fmt)
    if start is not None:
        el.set(qn("w:start"), str(start))
    sectPr.append(el)


def configure_header_footer(section, project_id: str, session_short: str, show_page_num: bool = True):
    section.page_width = Inches(8.5)
    section.page_height = Inches(11.0)
    section.top_margin = Inches(1.0)
    section.bottom_margin = Inches(1.0)
    section.left_margin = Inches(1.0)
    section.right_margin = Inches(1.0)
    section.header_distance = Inches(0.42)
    section.footer_distance = Inches(0.45)

    # Running Header (identical to official UOL template, cleanly centered & balanced)
    hdr = section.header
    hdr.is_linked_to_previous = False
    for p in list(hdr.paragraphs):
        p._element.getparent().remove(p._element)
    hp1 = hdr.add_paragraph()
    hp1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hp1.paragraph_format.space_before = Pt(0)
    hp1.paragraph_format.space_after = Pt(1)
    hp1.paragraph_format.line_spacing = 1.05
    r1 = hp1.add_run("© ")
    set_run_font(r1, size_pt=10.5, bold=True)
    r2 = hp1.add_run("Department of CS & IT, The University of Lahore, Final Year Project Documentation.")
    set_run_font(r2, size_pt=10.5)

    hp2 = hdr.add_paragraph()
    hp2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hp2.paragraph_format.space_before = Pt(0)
    hp2.paragraph_format.space_after = Pt(4)
    hp2.paragraph_format.line_spacing = 1.05
    r3 = hp2.add_run(f"Project ID: {project_id}   |   Session: {session_short}")
    set_run_font(r3, size_pt=10.0)
    # Clean bottom rule under running header
    pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="4" w:color="4A5568"/></w:pBdr>')
    hp2._p.get_or_add_pPr().append(pBdr)

    # Footer
    ftr = section.footer
    ftr.is_linked_to_previous = False
    for p in list(ftr.paragraphs):
        p._element.getparent().remove(p._element)
    fp = ftr.add_paragraph()
    fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fp.paragraph_format.space_before = Pt(0)
    fp.paragraph_format.space_after = Pt(0)
    if show_page_num:
        add_page_number_field(fp)


def add_double_rule(doc: docx.Document):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(10)
    p.paragraph_format.keep_with_next = True
    pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="double" w:sz="6" w:space="2" w:color="1D3557"/></w:pBdr>')
    p._p.get_or_add_pPr().append(pBdr)
    return p


class DocBuilder:
    def __init__(self, meta: dict, toc_pages: dict[str, str] | None = None,
                 fig_pages: dict[str, str] | None = None, tbl_pages: dict[str, str] | None = None):
        self.meta = meta
        self.doc = docx.Document()
        self.toc_pages = toc_pages or {}
        self.fig_pages = fig_pages or {}
        self.tbl_pages = tbl_pages or {}
        self.toc_entries: list[tuple[int, str]] = []  # (level 0=front/ch, 1=h2, 2=h3, label)
        self.figure_entries: list[str] = []
        self.table_entries: list[str] = []
        self.table_counter = 0
        self._framed_cache: dict[str, Path] = {}
        self._init_styles()

    def _init_styles(self):
        normal = self.doc.styles["Normal"]
        normal.font.name = FONT_NAME
        normal.font.size = Pt(12)
        normal.font.color.rgb = BLACK
        normal.paragraph_format.line_spacing = 1.15
        normal.paragraph_format.space_before = Pt(0)
        normal.paragraph_format.space_after = Pt(6)
        normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        normal.paragraph_format.widow_control = True
        rPr = normal.element.get_or_add_rPr()
        rFonts = OxmlElement("w:rFonts")
        for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
            rFonts.set(qn(f"w:{attr}"), FONT_NAME)
        rPr.insert(0, rFonts)

        for name, sz, align, sb, sa in [
            ("Heading 1", 16, WD_ALIGN_PARAGRAPH.CENTER, 4, 10),
            ("Heading 2", 14, WD_ALIGN_PARAGRAPH.LEFT, 12, 4),
            ("Heading 3", 12, WD_ALIGN_PARAGRAPH.LEFT, 9, 3),
        ]:
            st = self.doc.styles[name]
            st.font.name = FONT_NAME
            st.font.size = Pt(sz)
            st.font.bold = True
            st.font.color.rgb = BLACK
            st.paragraph_format.alignment = align
            st.paragraph_format.space_before = Pt(sb)
            st.paragraph_format.space_after = Pt(sa)
            st.paragraph_format.keep_with_next = True
            st.paragraph_format.line_spacing = 1.15

        # Configure Section 0 (Cover page: no page number)
        s0 = self.doc.sections[0]
        configure_header_footer(s0, self.meta["project_id"], self.meta["session_short"], show_page_num=False)

    def start_front_matter_section(self):
        sec = self.doc.add_section(WD_SECTION.NEW_PAGE)
        configure_header_footer(sec, self.meta["project_id"], self.meta["session_short"], show_page_num=True)
        set_pg_num_type(sec, fmt="lowerRoman", start=1)

    def start_body_section(self):
        sec = self.doc.add_section(WD_SECTION.NEW_PAGE)
        configure_header_footer(sec, self.meta["project_id"], self.meta["session_short"], show_page_num=True)
        set_pg_num_type(sec, fmt="decimal", start=1)

    def front_heading(self, title: str, new_page: bool = True, add_rule: bool = False):
        p = self.doc.add_paragraph(style="Heading 1")
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.page_break_before = new_page
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(8 if not add_rule else 2)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(title)
        set_run_font(r, size_pt=16, bold=True)
        self.toc_entries.append((0, title))
        if add_rule:
            add_double_rule(self.doc)
        return p

    def chapter(self, num: int, title: str, first_chapter: bool = False):
        # Two-line UOL style: "Chapter N" / "Title" centered, 16pt bold, clean page break
        p1 = self.doc.add_paragraph(style="Heading 1")
        p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p1.paragraph_format.page_break_before = not first_chapter
        p1.paragraph_format.space_before = Pt(2)
        p1.paragraph_format.space_after = Pt(2)
        p1.paragraph_format.keep_with_next = True
        r1 = p1.add_run(f"Chapter {num}")
        set_run_font(r1, size_pt=16, bold=True)

        p2 = self.doc.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p2.paragraph_format.space_before = Pt(0)
        p2.paragraph_format.space_after = Pt(12)
        p2.paragraph_format.keep_with_next = True
        r2 = p2.add_run(title)
        set_run_font(r2, size_pt=16, bold=True)

        self.toc_entries.append((0, f"Chapter {num} {title}"))
        return p2

    def h2(self, num_str: str, title: str):
        label = f"{num_str}. {title}"
        p = self.doc.add_paragraph(style="Heading 2")
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = Pt(12)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(label)
        set_run_font(r, size_pt=14, bold=True)
        self.toc_entries.append((1, label))
        return p

    def h3(self, num_str: str, title: str):
        label = f"{num_str}. {title}"
        p = self.doc.add_paragraph(style="Heading 3")
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(label)
        set_run_font(r, size_pt=12, bold=True)
        self.toc_entries.append((2, label))
        return p

    def para(self, text: str, bold_prefix: str | None = None, align=WD_ALIGN_PARAGRAPH.JUSTIFY,
             space_after: float = 6.0, space_before: float = 0.0, size_pt: float = 12.0,
             italic: bool = False, keep_with_next: bool = False):
        p = self.doc.add_paragraph()
        p.alignment = align
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        p.paragraph_format.line_spacing = 1.15
        p.paragraph_format.keep_with_next = keep_with_next
        if bold_prefix:
            rb = p.add_run(bold_prefix)
            set_run_font(rb, size_pt=size_pt, bold=True, italic=italic)
        if text:
            rt = p.add_run(text)
            set_run_font(rt, size_pt=size_pt, bold=False, italic=italic)
        return p

    def bullet(self, text: str, bold_prefix: str | None = None, size_pt: float = 11.5):
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Inches(0.35)
        p.paragraph_format.first_line_indent = Inches(-0.18)
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(3.5)
        p.paragraph_format.line_spacing = 1.13
        rb0 = p.add_run("•  ")
        set_run_font(rb0, size_pt=size_pt, bold=True)
        if bold_prefix:
            rb = p.add_run(bold_prefix)
            set_run_font(rb, size_pt=size_pt, bold=True)
        rt = p.add_run(text)
        set_run_font(rt, size_pt=size_pt)
        return p

    def numbered_item(self, num: int, text: str, bold_prefix: str | None = None, size_pt: float = 11.5):
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Inches(0.42)
        p.paragraph_format.first_line_indent = Inches(-0.30)
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(3.5)
        p.paragraph_format.line_spacing = 1.13
        rn = p.add_run(f"{num}. ")
        set_run_font(rn, size_pt=size_pt, bold=True)
        if bold_prefix:
            rb = p.add_run(bold_prefix)
            set_run_font(rb, size_pt=size_pt, bold=True)
        rt = p.add_run(text)
        set_run_font(rt, size_pt=size_pt)
        return p

    def _frame_ui_image(self, path: Path) -> Path:
        key = str(path)
        if key in self._framed_cache:
            return self._framed_cache[key]
        framed_dir = path.parent / "_framed"
        framed_dir.mkdir(exist_ok=True)
        out = framed_dir / path.name
        im = Image.open(path).convert("RGB")
        framed = ImageOps.expand(im, border=3, fill=(180, 190, 200))
        framed.save(out, optimize=True)
        self._framed_cache[key] = out
        return out

    def add_figure(self, fig_num: str, caption: str, image_path: Path,
                   max_width_in: float = 6.25, max_height_in: float = 4.65,
                   frame_border: bool = False, space_after_cap: float = 10.0):
        full_caption = f"Figure {fig_num}: {caption}"
        self.figure_entries.append(full_caption)
        use_path = self._frame_ui_image(image_path) if frame_border else image_path
        with Image.open(use_path) as im:
            iw, ih = im.size
        aspect = ih / float(iw)
        w = max_width_in
        h = w * aspect
        if h > max_height_in:
            h = max_height_in
            w = h / aspect

        p_img = self.doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.paragraph_format.space_before = Pt(4)
        p_img.paragraph_format.space_after = Pt(2.5)
        p_img.paragraph_format.keep_with_next = True
        run = p_img.add_run()
        run.add_picture(str(use_path), width=Inches(w))

        p_cap = self.doc.add_paragraph()
        p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_cap.paragraph_format.space_before = Pt(0)
        p_cap.paragraph_format.space_after = Pt(space_after_cap)
        p_cap.paragraph_format.line_spacing = 1.08
        rc = p_cap.add_run(full_caption)
        set_run_font(rc, size_pt=10.0, bold=False)

    def add_table(self, title: str, headers: Sequence[str], rows: Sequence[Sequence[str]],
                  col_widths: Sequence[float] | None = None, keep_together: bool = True,
                  font_size: float = 9.5, key_value: bool = False, cell_pad_v: int = 65):
        """Add a styled academic table with zero-split row guards and optional whole-table keep_together."""
        self.table_counter += 1
        full_title = f"Table {self.table_counter}: {title}"
        self.table_entries.append(full_title)

        p_cap = self.doc.add_paragraph()
        p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_cap.paragraph_format.space_before = Pt(8)
        p_cap.paragraph_format.space_after = Pt(4)
        p_cap.paragraph_format.keep_with_next = True
        rc = p_cap.add_run(full_title)
        set_run_font(rc, size_pt=10.5, bold=False)

        ncols = len(headers)
        if col_widths is None:
            col_widths = [CONTENT_WIDTH_IN / ncols] * ncols
        else:
            total = sum(col_widths)
            col_widths = [w * (CONTENT_WIDTH_IN / total) for w in col_widths]

        tbl = self.doc.add_table(rows=1 + len(rows), cols=ncols)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.autofit = False

        # Clean borders & fixed layout
        tblPr = tbl._tbl.tblPr
        tblPr.append(parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{BORDER_HEX}"/>'
            f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{BORDER_HEX}"/>'
            f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{BORDER_HEX}"/>'
            f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{BORDER_HEX}"/>'
            f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="A0AEC0"/>'
            f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="A0AEC0"/>'
            f'</w:tblBorders>'
        ))
        tblPr.append(parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>'))
        tblPr.append(parse_xml(
            f'<w:tblCellMar {nsdecls("w")}>'
            f'<w:top w:w="{cell_pad_v}" w:type="dxa"/><w:bottom w:w="{cell_pad_v}" w:type="dxa"/>'
            f'<w:left w:w="95" w:type="dxa"/><w:right w:w="95" w:type="dxa"/>'
            f'</w:tblCellMar>'
        ))

        def style_cell(cell, text: str, width_in: float, bold: bool = False,
                       bg_hex: str | None = None, kwn: bool = False):
            cell.width = Inches(width_in)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
            tcPr = cell._tc.get_or_add_tcPr()
            tcW = OxmlElement("w:tcW")
            tcW.set(qn("w:w"), str(int(width_in * 1440)))
            tcW.set(qn("w:type"), "dxa")
            tcPr.append(tcW)
            if bg_hex:
                tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{bg_hex}"/>'))
            # Clear default empty paragraph and add cleanly formatted lines
            lines = str(text).split("\n")
            for li, line_txt in enumerate(lines):
                p = cell.paragraphs[0] if li == 0 else cell.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                p.paragraph_format.space_before = Pt(0)
                p.paragraph_format.space_after = Pt(1.5 if li < len(lines) - 1 else 0)
                p.paragraph_format.line_spacing = 1.08
                p.paragraph_format.keep_with_next = kwn or (li < len(lines) - 1)
                r = p.add_run(line_txt)
                set_run_font(r, size_pt=font_size, bold=bold)

        # Header row
        hdr_row = tbl.rows[0]
        hdr_trPr = hdr_row._tr.get_or_add_trPr()
        hdr_trPr.append(OxmlElement("w:tblHeader"))
        hdr_trPr.append(OxmlElement("w:cantSplit"))
        for ci, htext in enumerate(headers):
            style_cell(hdr_row.cells[ci], htext, col_widths[ci], bold=True, bg_hex=HDR_BG_HEX, kwn=True)

        # Data rows
        n_rows = len(rows)
        for ri, row_vals in enumerate(rows):
            row = tbl.rows[ri + 1]
            trPr = row._tr.get_or_add_trPr()
            trPr.append(OxmlElement("w:cantSplit"))
            # Keep every row except the last attached to the next row when keep_together=True
            row_kwn = keep_together and (ri < n_rows - 1)
            for ci, val in enumerate(row_vals):
                is_kv_key = key_value and ci == 0
                bg = HDR_BG_HEX if is_kv_key else (ALT_BG_HEX if (not key_value and ri % 2 == 1) else None)
                style_cell(row.cells[ci], val, col_widths[ci], bold=is_kv_key, bg_hex=bg, kwn=row_kwn)

        # Small breathing space after table
        sp = self.doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(5)
        sp.paragraph_format.line_spacing = 1.0

    def page_break(self):
        self.doc.add_page_break()

    def add_dot_leader_line(self, label: str, page_str: str, indent_in: float = 0.0, bold: bool = False):
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.left_indent = Inches(indent_in)
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(2.0)
        p.paragraph_format.line_spacing = 1.08
        p.paragraph_format.tab_stops.add_tab_stop(Inches(CONTENT_WIDTH_IN), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
        r1 = p.add_run(label)
        set_run_font(r1, size_pt=10.0, bold=bold)
        r2 = p.add_run(f"\t{page_str}")
        set_run_font(r2, size_pt=10.0, bold=bold)
        return p

    def add_index_placeholder_block(self, entries: Sequence[tuple[int, str]], lookup: dict[str, str]):
        for level, label in entries:
            indent = 0.0 if level == 0 else (0.24 if level == 1 else 0.48)
            pg = lookup.get(label, "—")
            self.add_dot_leader_line(label, pg, indent_in=indent, bold=(level == 0))

    def add_borderless_table(self, rows: Sequence[Sequence[str]], col_widths: Sequence[float],
                             aligns: Sequence[int] | None = None, font_size: float = 11.5,
                             bold_first_row: bool = False, space_after_pt: float = 6.0):
        tbl = self.doc.add_table(rows=len(rows), cols=len(col_widths))
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.autofit = False
        tblPr = tbl._tbl.tblPr
        tblPr.append(parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            '<w:top w:val="none"/><w:bottom w:val="none"/>'
            '<w:left w:val="none"/><w:right w:val="none"/>'
            '<w:insideH w:val="none"/><w:insideV w:val="none"/>'
            '</w:tblBorders>'
        ))
        tblPr.append(parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>'))
        for ri, rvals in enumerate(rows):
            trPr = tbl.rows[ri]._tr.get_or_add_trPr()
            trPr.append(OxmlElement("w:cantSplit"))
            for ci, val in enumerate(rvals):
                cell = tbl.rows[ri].cells[ci]
                cell.width = Inches(col_widths[ci])
                tcPr = cell._tc.get_or_add_tcPr()
                tcW = OxmlElement("w:tcW")
                tcW.set(qn("w:w"), str(int(col_widths[ci] * 1440)))
                tcW.set(qn("w:type"), "dxa")
                tcPr.append(tcW)
                p = cell.paragraphs[0]
                p.alignment = aligns[ci] if aligns else WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(2)
                p.paragraph_format.line_spacing = 1.12
                r = p.add_run(str(val))
                set_run_font(r, size_pt=font_size, bold=(bold_first_row and ri == 0))
        sp = self.doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(space_after_pt)
        sp.paragraph_format.line_spacing = 1.0

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.doc.save(str(path))
