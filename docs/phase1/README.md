# FYP Phase-I Documentation (Department of CS & IT, The University of Lahore)

This directory contains the submission-ready Phase-I Final Year Project documentation and its reproducible generator pipeline for the **Local-First Personal AI Assistant**.

## Deliverables

- **[FYP_Phase1_Documentation.docx](FYP_Phase1_Documentation.docx)** — Editable Microsoft Word / LibreOffice Writer document formatted to the official UOL Phase-I template (`Times New Roman`, US Letter, 1-inch margins, unnumbered Cover Page, Roman-numeral Front Matter, Arabic-numeral Chapters 1–10, anti-split tables and figures, and exact Table of Content / List of Figures / List of Tables page numbers).
- **[FYP_Phase1_Documentation.pdf](FYP_Phase1_Documentation.pdf)** — Compiled 74-page submission-ready PDF exported via LibreOffice Writer with 100% verified multi-pass TOC/LOF/LOT synchronization (`62/62` TOC entries, `39/39` Figures, `36/36` Tables).

## Filling In Your Personal Cover-Page Details

Before final printing or submission, update the bracketed fields in [`metadata.json`](metadata.json):

- `project_id` — Your assigned UOL FYP Project ID (e.g., `Fall-2023-XX`)
- `session_full` / `session_short` — Your BSCS session (e.g., `BSCS Fall 2023 to 2027` / `Fall 2023 – 2027`)
- `advisor_name` / `advisor_designation` — Your Project Advisor's full name and title
- `members` — Your student name(s) and SAP ID(s) (remove extra entries if solo or 2-member group)
- `submission_date` — Month and year of submission

Then regenerate both `.docx` and `.pdf` with exact synchronized page numbers in one command:

```bash
python3 docs/phase1/build_phase1_doc.py
```

## Directory Layout

- `metadata.json` — Cover-page, header, Declaration, and Statement of Submission fields
- `doc_helpers.py` — UOL DOCX style, running header/footer, and anti-split table/figure engine
- `chapters_1_to_4.py` — Cover Page, Front Matter, and Chapters 1–4
- `chapters_5_to_10.py` — Chapters 5–10 (Implementation, Testing, User Manual, Evaluation, Conclusion, References)
- `build_phase1_doc.py` — Multi-pass builder + LibreOffice PDF export + exact TOC/LOF/LOT verification
- `generate_diagrams_part1.py`, `generate_diagrams_part2.py` — Vector SVG + 2× HiDPI PNG generators for all 28 UML/ERD/DFD/benchmark diagrams
- `figures/uol_logo.png` — Official UOL crest extracted from the departmental template
- `figures/ui/` — 11 real 2× HiDPI screenshots captured from the React 19.3 / Vite 8.3.4 desktop UI
- `figures/diagrams/` & `figures/svg/` — 28 high-resolution custom diagrams
