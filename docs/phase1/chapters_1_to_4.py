"""Cover page, Front Matter, and Chapters 1–4 for UOL FYP Phase-I Documentation."""
from __future__ import annotations

from pathlib import Path
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Inches, Pt

from doc_helpers import DocBuilder, set_run_font

BASE_DIR = Path("/home/goraya/Desktop/fyp/docs/phase1")
FIG_DIR = BASE_DIR / "figures"
DIAG_DIR = FIG_DIR / "diagrams"


def build_cover_and_front_matter(
    b: DocBuilder,
    all_toc_entries: list[tuple[int, str]],
    all_figure_entries: list[str],
    all_table_entries: list[str],
):
    m = b.meta

    # ==================== COVER PAGE (Section 0, unnumbered) ====================
    p_title = b.doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_before = Pt(18)
    p_title.paragraph_format.space_after = Pt(18)
    p_title.paragraph_format.line_spacing = 1.20
    rt = p_title.add_run(m["project_title"])
    set_run_font(rt, size_pt=18.0, bold=True, underline=True)

    p_sub = b.doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.paragraph_format.space_before = Pt(0)
    p_sub.paragraph_format.space_after = Pt(18)
    rs = p_sub.add_run("Final Year Project — Phase-I Documentation")
    set_run_font(rs, size_pt=13.0, bold=True)

    # Official UOL Crest Logo
    logo_path = FIG_DIR / "uol_logo.png"
    p_logo = b.doc.add_paragraph()
    p_logo.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_logo.paragraph_format.space_before = Pt(6)
    p_logo.paragraph_format.space_after = Pt(20)
    p_logo.add_run().add_picture(str(logo_path), width=Inches(1.65))

    # Project ID & Session
    for label, val in [
        ("Project ID: ", m["project_id"]),
        ("Session: ", m["session_full"]),
    ]:
        p = b.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(4)
        r1 = p.add_run(label)
        set_run_font(r1, size_pt=12.5, bold=True)
        r2 = p.add_run(val)
        set_run_font(r2, size_pt=12.5, bold=False)

    # Project Advisor
    p_adv_lbl = b.doc.add_paragraph()
    p_adv_lbl.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_adv_lbl.paragraph_format.space_before = Pt(14)
    p_adv_lbl.paragraph_format.space_after = Pt(2)
    set_run_font(p_adv_lbl.add_run("Project Advisor"), size_pt=12.5, bold=True)

    p_adv = b.doc.add_paragraph()
    p_adv.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_adv.paragraph_format.space_before = Pt(0)
    p_adv.paragraph_format.space_after = Pt(2)
    set_run_font(p_adv.add_run(m["advisor_name"]), size_pt=12.0, bold=False)

    p_adv_des = b.doc.add_paragraph()
    p_adv_des.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_adv_des.paragraph_format.space_before = Pt(0)
    p_adv_des.paragraph_format.space_after = Pt(16)
    set_run_font(p_adv_des.add_run(m["advisor_designation"]), size_pt=10.5, italic=True)

    # Submitted By Table (clean, borderless, centered)
    p_sb = b.doc.add_paragraph()
    p_sb.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sb.paragraph_format.space_before = Pt(6)
    p_sb.paragraph_format.space_after = Pt(6)
    set_run_font(p_sb.add_run("Submitted By"), size_pt=12.5, bold=True)

    member_rows = [["Student Name", "SAP ID"]]
    for mem in m["members"]:
        member_rows.append([mem["name"], mem["sap_id"]])
    b.add_borderless_table(
        member_rows,
        col_widths=[3.60, 2.20],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER],
        font_size=11.5,
        bold_first_row=True,
        space_after_pt=14.0,
    )

    # Cover bottom separator rule
    p_rule = b.doc.add_paragraph()
    p_rule.paragraph_format.space_before = Pt(10)
    p_rule.paragraph_format.space_after = Pt(10)
    p_rule._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="8" w:space="2" w:color="1D3557"/></w:pBdr>')
    )

    # Department / University block
    for txt, sz, is_bold in [
        (m["department"], 13.0, True),
        (m["university"], 14.0, True),
        (m["city"], 11.5, False),
        (m["submission_date"], 11.5, False),
    ]:
        p = b.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(2)
        set_run_font(p.add_run(txt), size_pt=sz, bold=is_bold)

    # ==================== FRONT MATTER (Section 1, lower Roman i, ii, ...) ====================
    b.start_front_matter_section()

    # 1. Declaration
    b.front_heading("Declaration", new_page=False, add_rule=True)
    b.para(
        f'We hereby declare that the Final Year Project Phase-I report titled "{m["project_title"]}" '
        f'and the accompanying software implementation submitted to the {m["department"]}, {m["university"]}, '
        f'in partial fulfillment of the requirements for the degree of {m["degree"]}, represent our own '
        f'original work completed under the supervision of {m["advisor_name"]}.'
    )
    b.para(
        "No part of this documentation or product implementation has been submitted previously for any other "
        "degree or diploma at this university or any other institution. Selected open-source libraries and "
        "upstream components adapted into our native runtime—including llama.cpp/ggml, DeepSeek Harness ACP, "
        "Tauri, FastAPI, SQLite, and Bubblewrap—are strictly cited, legally attributed in our project's "
        "THIRD_PARTY_NOTICES.md and SOURCE_REUSE_POLICY.md records, and integrated into our own architecture "
        "rather than redistributed as stock third-party assistant applications."
    )
    b.para("", space_after=14)
    sig_rows = [["Student Name", "SAP ID", "Signature"]]
    for mem in m["members"]:
        sig_rows.append([mem["name"], mem["sap_id"], "_______________________"])
    b.add_borderless_table(
        sig_rows,
        col_widths=[2.65, 1.65, 2.20],
        aligns=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER],
        font_size=11.0,
        bold_first_row=True,
        space_after_pt=18.0,
    )
    b.para(f"Date: {m['submission_date']}", align=WD_ALIGN_PARAGRAPH.LEFT)

    # 2. Statement of Submission
    b.front_heading("Statement of Submission", new_page=True, add_rule=True)
    b.para(
        f'This is to certify that the Final Year Project Phase-I report titled "{m["project_title"]}" has been '
        f'completed and submitted by the undersigned student group of {m["session_full"]} in partial fulfillment '
        f'of the requirements for the award of the degree of {m["degree"]} at the {m["department"]}, '
        f'{m["university"]}, {m["city"]}.'
    )
    b.para(
        "The documentation covers Chapters 1 through 5 in full depth along with verified implementation, "
        "automated testing, user guidance, and quantitative system evaluation exceeding the Phase-I "
        "30–40% software progress milestone, while clearly enumerating the remaining Phase-II verification "
        "and release-readiness milestones."
    )
    b.para("", space_after=22)
    b.add_borderless_table(
        [
            ["____________________________", "____________________________"],
            [m["advisor_name"], "Convener, FYP Committee"],
            ["Project Advisor", m["department"]],
            [m["department"], m["university"]],
            ["", ""],
            ["____________________________", ""],
            ["Head of Department", ""],
            [m["department"], ""],
            [m["university"], ""],
        ],
        col_widths=[3.25, 3.25],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER],
        font_size=10.5,
        bold_first_row=False,
        space_after_pt=10.0,
    )

    # 3. Dedication
    b.front_heading("Dedication", new_page=True, add_rule=True)
    b.para(
        "This project is respectfully dedicated to our parents and families, whose unwavering encouragement, "
        "patience, and sacrifices have supported our academic journey every step of the way. We also dedicate "
        "this work to our teachers and mentors at the Department of Computer Science & IT, The University of "
        "Lahore, who instilled in us the engineering discipline to build dependable, privacy-respecting software "
        "rather than settle for opaque shortcuts.",
        space_before=18,
    )
    b.para(
        "Finally, we dedicate this work to everyday computer users who deserve the productivity of modern "
        "artificial intelligence without surrendering custody of their personal documents, workspaces, or "
        "private memory to external cloud services.",
        space_before=6,
    )

    # 4. Acknowledgement
    b.front_heading("Acknowledgement", new_page=True, add_rule=True)
    b.para(
        "First and foremost, we express our deepest gratitude to Almighty Allah for granting us the health, "
        "focus, and perseverance required to design, engineer, test, and document this system."
    )
    b.para(
        f'We extend our sincere appreciation to our Project Advisor, {m["advisor_name"]}, for continuous '
        f'technical guidance, critical reviews, and encouragement throughout Phase-I of our Final Year Project. '
        f'We are equally grateful to the Final Year Project Convener, faculty evaluators, and administration of '
        f'the {m["department"]}, {m["university"]}, for providing clear documentation standards and structured '
        f'evaluation feedback that strengthened both our architecture and this report.'
    )
    b.para(
        "We also acknowledge the open-source communities behind llama.cpp/ggml, DeepSeek Harness, FastAPI, "
        "Tauri, React, SQLite, Bubblewrap, and Mozilla Firefox WebDriver BiDi, whose permissively licensed "
        "foundational technologies made it possible to construct an inspectable, local-first personal AI "
        "architecture from source."
    )

    # 5. Abstract (UOL 5-part structured flow: Context -> Problem -> Method -> Results -> Conclusion)
    b.front_heading("Abstract", new_page=True, add_rule=True)
    b.para(
        "Modern artificial intelligence assistants have become central to everyday writing, software "
        "engineering, file organization, and research. However, mainstream consumer assistants are built "
        "around cloud-hosted architectures that continuously transmit private prompts, files, and memory to "
        "external servers, introduce recurring subscription lock-in, and fail completely when offline. "
        "Conversely, existing local inference tools such as standalone CLI runners or developer-focused "
        "servers require fragmented manual setup, lack unified permission boundaries, and do not provide "
        "portable folder-scoped memory, editable personal memory, or safe autonomous background execution."
    )
    b.para(
        "To resolve this gap, this project designs and implements a Local-First Personal AI Assistant "
        "delivered as a single rootless desktop application for everyday users. The architecture couples a "
        "Tauri/React desktop interface with a local Python/FastAPI supervisor, a source-adapted native C++ "
        "inference engine (fyp-inference statically linked with llama.cpp/ggml for CPU and optional CUDA "
        "execution), a 61-table SQLite v19 WAL/FTS5 store synchronized with portable folder-scoped .session "
        "files, Linux Bubblewrap (--unshare-all) sandboxed tool and DeepSeek ACP coding-harness execution, "
        "explicit opt-in external model escalation (e.g., Gemini Free Tier with sensitivity filtering), "
        "persistent wake-up responsibilities, and optional zero-open-port remote workers over pinned OpenSSH "
        "and TLS 1.2+ with mutual HMAC-SHA256 authentication."
    )
    b.para(
        "During Phase-I, 44 of 49 core backlog tasks (~90%) have been engineered and empirically verified, "
        "far surpassing the 30–40% Phase-I implementation benchmark. Verification encompasses 591 passing "
        "automated tests, a bit-for-bit reproducible 33.8 MB Linux x86_64 rootless installer validated "
        "completely offline under network-unshared Bubblewrap isolation, a 2.37× prompt latency speedup from "
        "automatic tool-subset routing, an 8.77× decode throughput gain from adaptive CPU thread headroom, "
        "WCAG 2.1 AA minimum 5.48:1 visual contrast across all 11 desktop workspaces, live Gemini Free Tier "
        "leak-exclusion testing, and live Ubuntu 24.04.5 LTS VPS worker execution with zero public ports. "
        "These results demonstrate that private, inspectable, and extensible AI assistance is practical on "
        "mainstream laptop hardware; Phase-II will finalize live cloud VM validation (GCE/Azure), interactive "
        "browser sign-in connectors, and final release candidate packaging."
    )

    # 6. Area of the Project & Technologies Used (combined page per UOL template)
    b.front_heading("Area of the Project", new_page=True, add_rule=True)
    b.para(
        "This project falls at the intersection of Applied Artificial Intelligence Systems, Local-First "
        "Desktop Software Engineering, Operating-System Security & Privacy Engineering, and Human-Computer "
        "Interaction (HCI). Specifically, it targets on-device Large Language Model (LLM) orchestration, "
        "hybrid local/remote task execution, capability-gated agentic workflows, and inspectable personal "
        "knowledge persistence."
    )

    p_tech_h = b.doc.add_paragraph(style="Heading 2")
    p_tech_h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_tech_h.paragraph_format.space_before = Pt(18)
    p_tech_h.paragraph_format.space_after = Pt(6)
    set_run_font(p_tech_h.add_run("Technologies Used"), size_pt=15.0, bold=True)
    b.toc_entries.append((0, "Technologies Used"))

    for pref, body in [
        ("Desktop Carrier & Frontend UI: ",
         "Tauri 2.12.1 (Rust 1.98.1, WebKitGTK 4.1), React 19.3.0, TypeScript 7.0.2, Vite 8.3.4."),
        ("Local Supervisor & Orchestration: ",
         "Python 3.11.15, FastAPI 0.162.2, Uvicorn 0.54.0 (websockets-sansio), Pydantic 2.14.3, PyInstaller 6.17.0."),
        ("Native Inference Engine: ",
         "C++20 / CMake, source-adapted fyp-inference statically linked with llama.cpp/ggml (b8763, MIT) "
         "supporting CPU (AVX2) and optional NVIDIA CUDA (sm_120), GGUF quantization, and Qwen3/Qwen3-Coder Jinja templates."),
        ("Persistence & Cryptography: ",
         "SQLite 3 (Schema v19, 61 tables, WAL, FTS5, foreign_keys=ON, secure_delete=ON), portable UTF-8 .session "
         "folder projections, OS Secret Service keyring + 0600 fallback vault, OpenSSL EVP_aes_256_gcm + scrypt."),
        ("Sandboxing, Tools & Delegated Harness: ",
         "Linux Bubblewrap 0.12.0 (--unshare-all), Mozilla Firefox 128+ headless WebDriver BiDi with gated "
         "recording proxy, source-adapted DeepSeek Harness ACP worker (Node.js 24.16.0)."),
        ("External Providers & Remote Workers: ",
         "Gemini Interactions API (v1beta, store=false), OpenSSH local port-forwarding tunnels, pinned TLS 1.2+ "
         "mTLS/HMAC-SHA256 (fyp.worker.v1 protocol), systemd/Docker-coexistent VPS worker agent."),
    ]:
        b.bullet(body, bold_prefix=pref, size_pt=11.0)

    # 7. Acronyms and Abbreviations
    b.front_heading("Acronyms and Abbreviations", new_page=True, add_rule=True)
    acronyms = [
        ("ACP", "Agent Client Protocol (delegated coding harness transport protocol)"),
        ("AES-GCM", "Advanced Encryption Standard in Galois/Counter Mode (256-bit authenticated encryption)"),
        ("API", "Application Programming Interface"),
        ("BiDi", "WebDriver BiDirectional Protocol (modern W3C browser automation protocol)"),
        ("CLI", "Command-Line Interface"),
        ("CPU", "Central Processing Unit"),
        ("CRUD", "Create, Read, Update, and Delete"),
        ("DFD", "Data Flow Diagram"),
        ("ERD", "Entity-Relationship Diagram"),
        ("FR / NFR", "Functional Requirement / Non-Functional Requirement"),
        ("FTS5", "SQLite Full-Text Search Version 5 (BM25 lexical indexing extension)"),
        ("FYP", "Final Year Project"),
        ("GCE", "Google Compute Engine"),
        ("GGUF", "GPT-Generated Unified Format (quantized local LLM weight container)"),
        ("GPU", "Graphics Processing Unit"),
        ("HMAC-SHA256", "Hash-based Message Authentication Code using SHA-256"),
        ("HTTP / SSE", "Hypertext Transfer Protocol / Server-Sent Events"),
        ("IPC", "Inter-Process Communication"),
        ("JSON", "JavaScript Object Notation"),
        ("LLM", "Large Language Model"),
        ("OS", "Operating System"),
        ("RPD / RPM", "Requests Per Day / Requests Per Minute (provider quota metrics)"),
        ("SSH / TLS", "Secure Shell / Transport Layer Security"),
        ("UI / UX", "User Interface / User Experience"),
        ("UOL", "The University of Lahore"),
        ("VPS", "Virtual Private Server"),
        ("WAL", "Write-Ahead Logging (SQLite concurrency and crash-recovery journaling mode)"),
        ("WCAG", "Web Content Accessibility Guidelines (W3C 2.1 Level AA)"),
    ]
    for idx, (abbr, exp) in enumerate(acronyms, 1):
        b.numbered_item(idx, exp, bold_prefix=f"{abbr} — ", size_pt=10.5)

    # 8. Table of Content
    b.front_heading("Table of Content", new_page=True, add_rule=True)
    b.add_index_placeholder_block(all_toc_entries, b.toc_pages)

    # 9. List of Figures
    b.front_heading("List of Figures", new_page=True, add_rule=True)
    fig_tuples = [(0, cap) for cap in all_figure_entries]
    for _, cap in fig_tuples:
        pg = b.fig_pages.get(cap, "—")
        b.add_dot_leader_line(cap, pg, indent_in=0.0, bold=False)

    # 10. List of Tables
    b.front_heading("List of Tables", new_page=True, add_rule=True)
    for cap in all_table_entries:
        pg = b.tbl_pages.get(cap, "—")
        b.add_dot_leader_line(cap, pg, indent_in=0.0, bold=False)


def build_chapters_1_to_4(b: DocBuilder):
    # ==================== MAIN BODY (Section 2, Arabic 1, 2, 3, ...) ====================
    b.start_body_section()

    # =========================================================================
    # CHAPTER 1: INTRODUCTION
    # =========================================================================
    b.chapter(1, "Introduction", first_chapter=True)

    b.para(
        "Personal computing has entered a transition in which Large Language Models (LLMs) no longer serve "
        "merely as web-based question-answering utilities; they increasingly act as continuous partners for "
        "writing, software engineering, file organization, personal planning, and automated information "
        "monitoring [1], [2]. Despite rapid progress in compact open-weight models capable of running on "
        "consumer laptops [5], everyday users still face a stark dichotomy. Commercial cloud assistants "
        "deliver polished interfaces and persistent memory, yet they centralize private documents, "
        "credentials, and behavioral histories on third-party infrastructure while remaining unusable without "
        "internet connectivity or paid subscriptions. Conversely, existing local AI stacks require users to "
        "manually install and coordinate separate model daemons, command-line wrappers, vector stores, and "
        "unconfined scripts, creating high operational friction and opaque security boundaries [3], [4]."
    )
    b.para(
        "This Final Year Project presents the design and Phase-I implementation of a Local-First Personal AI "
        "Assistant engineered from the ground up as a single, rootless desktop product. Rather than wrapping "
        "an external inference server or routing user workspaces to a remote cloud by default, the system "
        "embeds a source-adapted native inference worker (fyp-inference) backed by llama.cpp/ggml [5], "
        "manages all conversation, tool, and memory state inside an inspectable SQLite v19 database paired "
        "with portable folder-scoped .session projections, confines file, shell, browser, and coding-harness "
        "actions inside Linux Bubblewrap namespaces [13], and enforces explicit user consent before any "
        "request leaves the local device. When heavier reasoning or always-on background monitoring is "
        "desired, users may optionally configure free or paid external providers or pair their own Virtual "
        "Private Server (VPS) or cloud GPU worker without exposing a single inbound public TCP port."
    )

    b.h2("1.1", "Problem Statement")
    b.para(
        "Everyday users who wish to integrate an AI assistant into their real personal files, coding "
        "projects, and recurring workflows encounter five interrelated engineering problems in current "
        "solutions:"
    )
    b.numbered_item(
        1,
        "Cloud-hosted assistants upload private project files, personal notes, and conversational memory to "
        "vendor-controlled servers by default, denying users verifiable offline operation, granular sensitivity "
        "exclusion, and complete local erasure.",
        bold_prefix="Loss of Data Sovereignty and Privacy: ",
    )
    b.numbered_item(
        2,
        "Local open-weight runners (such as stock Ollama servers paired with separate web frontends) split "
        "installation, process lifecycle, model downloads, and authentication across independent tools, "
        "resulting in port conflicts, stale zombie processes, and high setup failure rates for non-technical users.",
        bold_prefix="Fragmented Local Toolchain Setup: ",
    )
    b.numbered_item(
        3,
        "Existing desktop chat clients either keep unstructured global chat logs that bleed unrelated context "
        "across projects or hide extracted user facts inside opaque embeddings that cannot be inspected, "
        "moved alongside a project folder, edited, or deleted cleanly.",
        bold_prefix="Unportable and Uninspectable Memory: ",
    )
    b.numbered_item(
        4,
        "Emerging agentic tools frequently grant LLMs direct shell or filesystem privileges without OS-level "
        "sandboxing, diff previews, or capability policies, exposing users to prompt-injection data "
        "exfiltration and accidental destructive mutations [16].",
        bold_prefix="Unsafe Tool and Agent Execution: ",
    )
    b.numbered_item(
        5,
        "Users with modest laptop hardware (CPU-only, 16 GiB RAM) lack an assistant that adapts thread "
        "headroom, prunes tool definitions to save prompt tokens, prioritizes interactive chat over background "
        "jobs, and seamlessly hands off heavy or always-on work to user-owned remote compute only when approved.",
        bold_prefix="Hardware Bottlenecks Without Controlled Offloading: ",
    )

    b.h2("1.2", "Objectives")
    b.para(
        "The primary objective of this project is to architect, build, and empirically validate a unified "
        "local-first personal AI assistant that operates reliably offline on consumer laptop hardware while "
        "supporting optional, strictly governed external and remote extensions. The specific engineering "
        "objectives are:"
    )
    b.numbered_item(1, "Deliver a single rootless desktop application (Tauri + React + Python/FastAPI supervisor) with guided hardware-aware onboarding, zero external daemon dependencies, and verified offline operation.")
    b.numbered_item(2, "Embed a source-adapted native C++ inference engine (fyp-inference built on llama.cpp/ggml) supporting GGUF models, streaming chat, structured tool calling, atomic binary swaps, and adaptive CPU/CUDA resource scheduling.")
    b.numbered_item(3, "Implement dual-layer inspectable memory combining folder-scoped portable .session projections (with rename/copy reconciliation) and user-editable, approval-gated personal memory backed by SQLite v19 WAL/FTS5 and encrypted export/restore.")
    b.numbered_item(4, "Provide capability-gated local tools—filesystem diff edits, Linux Bubblewrap (--unshare-all) command execution, headless Firefox WebDriver BiDi browsing, and a sandboxed DeepSeek ACP coding harness—with explicit user approval and full audit traces.")
    b.numbered_item(5, "Support opt-in external model routing (e.g., Gemini Free Tier with key-pool rotation, quota enforcement, and automatic local_only sensitivity exclusion) alongside Strict Local Mode that hard-blocks all external egress.")
    b.numbered_item(6, "Enable persistent wake-up responsibilities (scheduled monitors and background agents) with fingerprint-based unchanged-run suppression and zero-open-port remote worker execution over pinned OpenSSH tunnels and TLS 1.2+.")

    b.h2("1.3", "Scope and Delimitations")
    b.para(
        "In accordance with the Department of CS & IT Phase-I guidelines, this documentation specifies the "
        "complete system requirements and architecture (Chapters 1–4) while reporting verified Phase-I "
        "implementation, testing, and evaluation evidence (Chapters 5–8) alongside a transparent Phase-II "
        "completion plan."
    )
    b.para(
        "All 16 product requirement domains (R01–R16) are in scope, spanning "
        "single-installer desktop UX, managed native inference (CPU and CUDA), hybrid SQLite + .session "
        "workspace persistence, personal memory governance, encrypted portability, sandboxed local tools, "
        "delegated ACP coding harness, external free/paid provider routing, persistent wake-up agents, "
        "zero-port remote VPS/cloud GPU workers, and WCAG 2.1 AA accessibility.",
        bold_prefix="Full Product Scope: ",
    )
    b.para(
        "By the Phase-I submission checkpoint, 44 of 49 core backlog tasks (~90%)—covering Milestones M0 "
        "through M7 and M9 packaging/UX (B901–B903)—are fully implemented and verified by 591 automated tests "
        "and live evidence bundles. This substantially exceeds the departmental Phase-I requirement of "
        "30–40% coded interfaces and 2–3 core features.",
        bold_prefix="Phase-I Delivered Scope: ",
    )
    b.para(
        "Five remaining backlog items are scheduled explicitly for Phase-II verification: live cloud VM "
        "provisioning tests on Google Compute Engine and Microsoft Azure (B801–B803, whose provisioning code "
        "and dry-run diagnostics are already implemented), interactive user-assisted browser sign-in and "
        "authenticated service connectors (F404-1, F404-2), full multi-host release acceptance benchmarking "
        "(B904), and final release candidate packaging with broader glibc baseline testing (B905).",
        bold_prefix="Phase-II Remaining Scope: ",
    )
    b.para(
        "First, version 1 targets Linux x86_64 rootless desktop distributions (verified on Fedora 44 and "
        "Ubuntu 24.04.5 LTS) with cross-platform Windows/macOS installer packaging deferred beyond FYP v1. "
        "Second, the assistant never trains or fine-tunes foundation model weights from scratch; it performs "
        "quantized inference and retrieval-augmented orchestration. Third, the system explicitly forbids "
        "unattended destructive OS modifications, CAPTCHA bypass, credential harvesting, or financial "
        "transactions without direct human confirmation. Fourth, an earlier academic screen-time proposal "
        "draft stored in archive folders is formally excluded from project scope.",
        bold_prefix="Delimitations: ",
    )

    b.h2("1.4", "Significance")
    b.para(
        "The significance of this project spans practical user autonomy, systems security, and applied "
        "software engineering:"
    )
    b.bullet(
        "Demonstrates that everyday users on standard 16 GiB CPU-only laptops can own a capable, offline-first "
        "personal AI workspace without recurring API fees or unconsented data exposure.",
        bold_prefix="Practical Privacy Sovereignty: ",
    )
    b.bullet(
        "Bridges the gap between low-level C++ inference engines and human-centered desktop software by "
        "introducing portable .session workspace folders, human-readable approval diffs, and atomic "
        "renameat2(RENAME_EXCHANGE) runtime upgrades.",
        bold_prefix="Systems Architecture Contribution: ",
    )
    b.bullet(
        "Establishes a reproducible, source-audited defense-in-depth blueprint combining Linux user-namespace "
        "sandboxing (Bubblewrap), strict local egress locks, sensitivity-aware prompt filtering, and "
        "zero-open-port remote workers—mitigating real-world prompt injection and credential leakage threats "
        "cataloged by OWASP [16].",
        bold_prefix="Security & Governance Reference: ",
    )

    # =========================================================================
    # CHAPTER 2: LITERATURE REVIEW
    # =========================================================================
    b.chapter(2, "Literature Review")

    b.para(
        "Building a trustworthy local-first personal AI assistant requires synthesizing advances across five "
        "active technical domains: commercial AI desktop ecosystems, native on-device LLM inference engines, "
        "agentic tool-calling and coding-harness protocols, structured long-term memory systems, and "
        "operating-system confinement and secure remote networking. This chapter critically reviews existing "
        "platforms and scholarly/technical foundations, contrasts their capabilities, and isolates the "
        "architectural gap addressed by our system."
    )

    b.h2("2.1", "Review of Existing Work")

    b.h3("2.1.1", "Commercial Cloud-First Desktop Assistants")
    b.para(
        "Commercial desktop applications such as ChatGPT Desktop [1] and Claude Desktop [2] established the "
        "modern interaction paradigm for conversational AI, offering streaming Markdown responses, tool "
        "connectors via the Model Context Protocol (MCP) [9], and managed user memory. While these systems "
        "excel in frontier reasoning quality and visual polish, their core inference, conversation storage, "
        "and memory indexing execute entirely on proprietary cloud servers. Users cannot operate offline, "
        "cannot cryptographically verify whether local project directories remain excluded from external "
        "telemetry, and face vendor lock-in when migrating personal memory or workflows across providers."
    )

    b.h3("2.1.2", "Local LLM Inference Engines and Desktop Runners")
    b.para(
        "The open-weight LLM ecosystem was transformed by Gerganov's llama.cpp and ggml tensor runtime [5], "
        "which enabled 4-bit to 8-bit quantized GGUF inference directly on consumer CPUs (AVX2/ARM NEON) and "
        "consumer GPUs without Python ML framework bloat. Built atop llama.cpp, Ollama [3] simplified model "
        "pulling and OpenAI-compatible HTTP serving through a background system daemon, while LM Studio [4] "
        "provided a polished proprietary desktop GUI for model discovery and chat. However, stock Ollama "
        "operates as a separate daemon exposing local HTTP endpoints without integrated per-workspace "
        "permission controls, persistent agent scheduling, or native file-diff approval workflows; meanwhile, "
        "LM Studio is closed-source and focuses primarily on single-turn local chat rather than sandboxed "
        "autonomous responsibilities or zero-port remote workers."
    )

    b.h3("2.1.3", "Agentic Frameworks and Delegated Coding Harnesses")
    b.para(
        "Recent open-source agent frameworks—including OpenJarvis [6], OpenClaw [7], and DeepSeek Harness [8]—"
        "demonstrate how LLMs can plan multi-step tool invocations, edit repositories, browse web pages, and "
        "delegate complex coding tasks over standardized transports such as the Agent Client Protocol (ACP) [8] "
        "and MCP [9]. Empirical security analyses, including the OWASP Top 10 for LLM Applications [16], "
        "nevertheless reveal critical vulnerabilities when agents execute shell commands or browse untrusted "
        "web pages directly in the user's host environment: indirect prompt injection can coerce an unconfined "
        "agent into reading SSH keys, exfiltrating private folders, or running destructive commands. "
        "Consequently, production-grade personal assistants require hard OS-level confinement rather than "
        "prompt-level safety reminders alone."
    )

    b.h3("2.1.4", "Long-Term AI Memory and Local-First Persistence")
    b.para(
        "Packer et al. introduced MemGPT (later Letta) [10], modeling LLM memory analogously to virtual "
        "operating-system memory with explicit paging between working context and archival storage. While "
        "conceptually influential, typical MemGPT deployments depend on heavy external databases and store "
        "memories in opaque embeddings that ordinary users cannot inspect or version alongside project "
        "folders. In parallel, Kleppmann et al.'s Local-First Software principles [17] advocate keeping "
        "primary user data on local storage with full offline usability, inspectable formats, and optional "
        "synchronization. SQLite 3 configured with Write-Ahead Logging (WAL) [11] and FTS5 BM25 full-text "
        "search [12] delivers ACID durability, sub-millisecond local retrieval, and single-file portability "
        "ideal for local-first AI memory when paired with human-readable folder projections."
    )

    b.h3("2.1.5", "OS-Level Sandboxing and Zero-Port Remote Execution")
    b.para(
        "On Linux desktops, Bubblewrap (bwrap) [13] leverages unprivileged user, mount, PID, and network "
        "namespaces (--unshare-all) to confine untrusted child processes without root privileges or heavyweight "
        "container daemons—forming the isolation backbone of Flatpak. For browser automation, the W3C "
        "WebDriver BiDi specification [18] enables structured headless browser control inside controlled "
        "profiles. When offloading compute to a user's own VPS or cloud GPU, traditional server deployments "
        "expose public HTTPS ports vulnerable to credential stuffing and scanning; by contrast, OpenSSH "
        "local port forwarding [14] paired with pinned TLS 1.2+ certificates [15] and mutual HMAC-SHA256 "
        "message authentication [19] allows a desktop client to reach a remote inference or agent worker with "
        "zero publicly exposed TCP ports."
    )

    b.h2("2.2", "Comparative Analysis")
    b.para(
        "Table 1 synthesizes the technical comparison between representative existing platforms and our "
        "proposed Local-First Personal AI Assistant across nine architectural and privacy criteria essential "
        "to everyday personal computing."
    )

    b.add_table(
        "Comparative Analysis of Existing AI Platforms and Proposed System",
        ["Evaluation Criterion", "Cloud Assistants (ChatGPT / Claude)", "Ollama + WebUI", "LM Studio", "OpenClaw / Agent CLIs", "Proposed System"],
        [
            ["Offline Local-First Default", "No (cloud required)", "Yes (local daemon)", "Yes (local GUI)", "Partial (API-first)", "Yes (verified bwrap offline)"],
            ["Managed Native Engine (No External Daemon)", "N/A (cloud)", "No (stock daemon)", "Proprietary bundle", "No (external API/daemon)", "Yes (source-built fyp-inference)"],
            ["Portable Folder-Scoped .session Memory", "No (cloud workspace)", "No", "No", "Partial (local logs)", "Yes (with rename/copy sync)"],
            ["Inspectable & Editable Personal Memory", "Partial (cloud list)", "No", "No", "Partial (markdown/DB)", "Yes (approval + cascade delete)"],
            ["OS-Level Tool & Harness Sandboxing", "Cloud sandbox only", "None built-in", "None built-in", "Optional Docker/none", "Yes (rootless bwrap --unshare-all)"],
            ["Strict-Local Network Egress Lock", "No", "Manual firewall", "Partial", "No", "Yes (hard backend + net gate)"],
            ["Sensitivity-Filtered External Escalation", "No (all cloud)", "No", "No", "Partial", "Yes (local_only auto-excluded)"],
            ["Persistent Wake-Up Responsibilities", "Limited cloud tasks", "No", "No", "Yes (cron/daemon)", "Yes (fingerprint + budget guard)"],
            ["Zero-Open-Port Remote Workers", "No (vendor cloud)", "Manual SSH", "No", "Manual deployment", "Yes (SSH tunnel / pinned TLS)"],
        ],
        col_widths=[1.45, 0.98, 0.92, 0.88, 1.02, 1.25],
        keep_together=True,
        font_size=8.3,
    )

    b.h2("2.3", "Identified Gap")
    b.para(
        "As evidenced by Table 1, no existing open or commercial solution simultaneously satisfies four "
        "critical requirements for a trustworthy personal AI assistant:"
    )
    b.numbered_item(1, "Everyday usability via a single rootless desktop installer that embeds its own source-built native inference engine rather than requiring users to maintain stock Ollama servers or command-line scripts.")
    b.numbered_item(2, "Dual-layer human-inspectable memory that keeps project context portable inside each workspace's .session folder while maintaining approval-gated, cascade-deletable personal memory in an ACID SQLite store.")
    b.numbered_item(3, "Capability-gated, OS-sandboxed tool and coding-harness execution (Bubblewrap) paired with human-readable diff previews and automatic prompt-token pruning so small 1.7B–4B local models remain responsive on CPU-only laptops.")
    b.numbered_item(4, "A unified privacy governance plane combining a verifiable Strict Local Mode, sensitivity-filtered opt-in external escalation (e.g., Gemini Free Tier), persistent background responsibilities, and zero-open-port remote compute offloading.")

    b.h2("2.4", "Proposed Solution")
    b.para(
        "To close these gaps, we propose a four-plane Local-First Personal AI Assistant architecture, "
        "illustrated conceptually in Figure 2.1. At the Presentation Plane, a Tauri/React desktop application "
        "exposes 11 accessible workspaces (Guided Setup, Chat, Models & Engine, Memory, Projects & Sessions, "
        "Tools & Approvals, Activity & Traces, Your Data, Responsibilities, Remote Workers, and "
        "Troubleshooting) backed by a global live status strip. At the Orchestration & Policy Plane, a local "
        "Python/FastAPI supervisor arbitrates interactive-first compute slots, enforces Strict Local Mode and "
        "sensitivity labels, routes tool subsets, and persists immutable audit events into SQLite v19."
    )
    b.para(
        "At the Local Execution & Persistence Plane, our source-adapted native C++ binary (fyp-inference) runs "
        "GGUF models over stdio IPC with atomic renameat2(RENAME_EXCHANGE) upgrade safety, while local tools, "
        "headless Firefox WebDriver BiDi browsing, and a source-adapted DeepSeek ACP coding harness execute "
        "under rootless Linux Bubblewrap confinement. Finally, at the Optional External & Remote Plane—strictly "
        "disabled by default and blocked under Strict Local Mode—the supervisor supports sensitivity-filtered "
        "calls to external providers (such as Gemini Free Tier with key-pool rotation) and zero-open-port "
        "task dispatch to user-owned VPS or cloud GPU workers over pinned OpenSSH tunnels or pinned TLS 1.2+."
    )

    b.add_figure(
        "2.1",
        "Conceptual Architecture of the Local-First Personal AI Assistant",
        DIAG_DIR / "fig_2_1_conceptual_architecture.png",
        max_width_in=6.25,
        max_height_in=4.30,
    )

    # =========================================================================
    # CHAPTER 3: REQUIREMENTS & ANALYSIS
    # =========================================================================
    b.chapter(3, "Requirements & Analysis")

    b.para(
        "This chapter formalizes the operational environment, engineering constraints, atomic functional "
        "requirements, measurable non-functional requirements, and structured UML use case specifications "
        "governing the Local-First Personal AI Assistant. All requirements trace directly to the product "
        "specification domains (R01–R16) and acceptance criteria (A01–A24)."
    )

    b.h2("3.1", "System Environment and Interfaces")
    b.para(
        "The system is engineered to run comfortably on mainstream personal laptops without dedicated GPUs "
        "while scaling opportunistically when local CUDA GPUs or user-owned remote servers are attached:"
    )
    b.bullet(
        "Minimum verified laptop target: x86_64 Linux (Fedora 44 / Ubuntu 24.04.5 LTS), 8-core CPU (baseline: "
        "AMD Ryzen 7 4700U), 14.97 GiB RAM with swap, 512 MiB integrated GPU (CPU inference default), and "
        "10 GiB free local disk. Optional GPU acceleration: NVIDIA CUDA GPU (verified on RTX PRO 6000 "
        "Blackwell 94.97 GiB VRAM, compute capability sm_120). Optional remote VPS target: Linux x86_64 host "
        "with 2 vCPU and 8 GiB RAM.",
        bold_prefix="Hardware Interfaces: ",
    )
    b.bullet(
        "The Tauri 2.12 Rust desktop shell renders the React 19.3 WebKitGTK interface and communicates solely "
        "with the loopback-bound FastAPI supervisor (127.0.0.1, ephemeral bearer token) over REST JSON, "
        "Server-Sent Events (SSE), and WebSockets. The supervisor spawns fyp-inference over private pipes, "
        "invokes bwrap 0.12.0 for confined child processes, controls headless Firefox >= 128 via WebDriver "
        "BiDi, and accesses OS Secret Service keyring APIs with 0600 file-vault fallback.",
        bold_prefix="Software & System Interfaces: ",
    )
    b.bullet(
        "Outbound network connectivity is disabled by default during local inference. Optional model downloads "
        "use HTTPS with SHA-256 checksum verification; optional external provider calls use HTTPS TLS 1.2+ "
        "(e.g., Gemini Interactions API with store=false); optional remote workers use pinned OpenSSH port "
        "forwarding or pinned TLS 1.2+ with mutual HMAC-SHA256 signing (fyp.worker.v1).",
        bold_prefix="Communication Interfaces: ",
    )

    b.h2("3.2", "Constraints and Assumptions")
    b.bullet(
        "Per our Source Reuse Policy, the product must execute inference through its own source-built "
        "native worker (fyp-inference) adapted from llama.cpp/ggml; stock Ollama servers or third-party "
        "assistant applications are prohibited as runtime dependencies.",
        bold_prefix="Source-Reuse & Independence Constraint: ",
    )
    b.bullet(
        "Installation and everyday execution must operate completely rootless (no sudo, no global system "
        "daemons, no inbound firewall holes) and must not disturb coexisting user containers or services.",
        bold_prefix="Rootless Safety Constraint: ",
    )
    b.bullet(
        "Any file write, command execution outside read-only allowlists, external provider dispatch, or "
        "remote worker delegation requires explicit policy authorization or interactive user approval.",
        bold_prefix="Explicit Consent Constraint: ",
    )
    b.bullet(
        "Assumes a modern Linux kernel supporting unprivileged user namespaces for Bubblewrap confinement, "
        "at least one GGUF model downloaded during initial setup (or pre-staged offline), and valid user-"
        "supplied credentials only when the user voluntarily enables external providers or remote SSH hosts.",
        bold_prefix="Operational Assumptions: ",
    )

    b.h2("3.3", "Functional Requirements")
    b.para(
        "Each functional requirement below specifies a single atomic, verifiable system behavior mapped to "
        "its parent product requirement domain (R01–R16):"
    )
    fr_list = [
        ("FR-01 (R01): ", "The system shall detect host CPU cores, RAM, disk headroom, and GPU availability during first-run onboarding."),
        ("FR-02 (R01): ", "The system shall recommend a compatible GGUF model tier based on the detected hardware profile."),
        ("FR-03 (R02): ", "The system shall verify the SHA-256 digest of every downloaded model artifact before registering it as active."),
        ("FR-04 (R02): ", "The system shall spawn the source-built native fyp-inference worker without requiring any external model daemon."),
        ("FR-05 (R02): ", "The system shall stream assistant responses token-by-token to the desktop chat interface over loopback IPC."),
        ("FR-06 (R02): ", "The system shall allow the user to cancel an active inference stream immediately."),
        ("FR-07 (R03): ", "The system shall render assistant Markdown safely without executing raw HTML or script tags."),
        ("FR-08 (R03): ", "The system shall attach a 'How this was made' provenance summary to every completed assistant message."),
        ("FR-09 (R04): ", "The system shall attach any user-selected local directory as a workspace backed by a portable .session projection file."),
        ("FR-10 (R04): ", "The system shall reconcile workspace identity cleanly when an attached project folder is renamed or copied on disk."),
        ("FR-11 (R05): ", "The system shall propose candidate personal memories for explicit user approval before activating them in future prompts."),
        ("FR-12 (R05): ", "The system shall support inspecting, editing, sensitivity-labeling, and cascade-deleting any stored personal memory."),
        ("FR-13 (R06): ", "The system shall export complete user data into either a plain JSON bundle or an AES-256-GCM encrypted archive."),
        ("FR-14 (R06): ", "The system shall restore a previously exported archive into a clean profile with integrity verification."),
        ("FR-15 (R07): ", "The system shall classify every tool invocation into read-only, workspace-write, external-network, or privileged tiers."),
        ("FR-16 (R07): ", "The system shall display a unified diff preview requiring explicit user approval prior to committing file edits."),
        ("FR-17 (R08): ", "The system shall execute shell commands and the delegated ACP coding harness inside a rootless Bubblewrap (--unshare-all) sandbox."),
        ("FR-18 (R08): ", "The system shall restrict browser automation via headless Firefox WebDriver BiDi to allowlisted domains unless approved."),
        ("FR-19 (R09): ", "The system shall block all outbound external model calls whenever Strict Local Mode is enabled."),
        ("FR-20 (R10): ", "The system shall automatically exclude memories or files labeled local_only before transmitting any external provider prompt."),
        ("FR-21 (R11): ", "The system shall rotate across configured external provider API keys while enforcing per-key daily and minute quota caps."),
        ("FR-22 (R12): ", "The system shall schedule persistent background responsibilities that suppress redundant LLM calls when input fingerprints remain unchanged."),
        ("FR-23 (R13): ", "The system shall pair a user-owned remote worker using pinned OpenSSH port forwarding or pinned TLS 1.2+ with mutual HMAC-SHA256 authentication."),
        ("FR-24 (R14–R16): ", "The system shall record a tamper-evident chronological audit trace for every inference, tool call, approval decision, and remote dispatch."),
    ]
    for pref, body in fr_list:
        b.bullet(body, bold_prefix=pref, size_pt=10.5)

    b.h2("3.4", "Non-Functional Requirements")
    b.para(
        "All non-functional requirements are defined with objective, testable quantitative criteria:"
    )
    nfr_list = [
        ("NFR-01 (Interactive Latency Arbitration): ", "While a local LLM stream is saturating CPU cores, supervisor status queries and stream cancellation requests shall complete in <= 100 ms."),
        ("NFR-02 (CPU Decode Headroom): ", "The native inference worker shall reserve at least one logical CPU core for the desktop UI and achieve >= 8.0 tokens/second decode throughput on 1.7B Q4_K_M models on an 8-core Ryzen 7 4700U."),
        ("NFR-03 (Tool-Subset Token Efficiency): ", "Automatic tool-subset selection shall reduce prompt token count by >= 50% compared to exposing the full tool catalog on single-domain prompts."),
        ("NFR-04 (Offline Survivability): ", "When executed inside a network-unshared namespace (errno 101 ENETUNREACH), local onboarding verification, native tool probes, and chat completion shall succeed with 0 unhandled network exceptions."),
        ("NFR-05 (Data-at-Rest Encryption): ", "Encrypted exports shall use OpenSSL EVP_aes_256_gcm with scrypt key derivation (N=16384, r=8, p=1) and random per-export nonces; raw secrets and API keys shall appear in 0 bytes of SQLite tables, logs, or .session files."),
        ("NFR-06 (Secret Storage Protection): ", "Provider credentials and worker HMAC secrets shall be stored in the OS Secret Service keyring or a fallback file vault restricted to POSIX mode 0600."),
        ("NFR-07 (Filesystem & Sandbox Isolation): ", "Sandboxed shell and ACP coding-harness executions shall run under Bubblewrap --unshare-all with .session mounted read-only, blocking unauthorized reads of ~/.ssh or parent directories outside the workspace root."),
        ("NFR-08 (Atomic Runtime Updates): ", "Swapping the native inference binary under active concurrent verification shall use atomic renameat2(RENAME_EXCHANGE) and O_DIRECTORY|O_NOFOLLOW checks, yielding 0 verification errors across >= 40 consecutive swaps."),
        ("NFR-09 (Database Durability & Integrity): ", "SQLite v19 storage shall enforce WAL journaling, PRAGMA foreign_keys=ON, and PRAGMA secure_delete=ON across all 61 tables, preserving zero orphaned foreign keys after cascade deletion."),
        ("NFR-10 (Remote Transport Zero-Exposure): ", "Remote VPS and cloud GPU workers shall bind strictly to loopback (127.0.0.1) behind pinned OpenSSH tunnels or pinned TLS 1.2+, opening 0 new publicly reachable TCP ports on the remote host."),
        ("NFR-11 (Reproducible Packaging): ", "Two independent builds of the Linux x86_64 rootless installer archive under fixed SOURCE_DATE_EPOCH shall produce bit-for-bit identical SHA-256 digests and remain <= 50 MiB compressed."),
        ("NFR-12 (Automated Test Reliability): ", "Core unit, integration, frontend, and Rust bridge test suites shall maintain >= 500 passing automated checks with 0 failing tests prior to milestone promotion."),
        ("NFR-13 (Visual Accessibility — WCAG 2.1 AA): ", "All desktop UI text-to-background color pairs across all 11 workspaces shall meet or exceed a 4.5:1 WCAG 2.1 Level AA contrast ratio, accompanied by full keyboard focus navigation and Escape modal dismissal."),
        ("NFR-14 (Coexistence Safety): ", "Deploying or validating a remote worker on a multi-service Linux host shall preserve 100% of pre-existing containers, systemd units, and firewall rules without modification."),
    ]
    for pref, body in nfr_list:
        b.bullet(body, bold_prefix=pref, size_pt=10.5)

    b.h2("3.5", "Use Case Analysis")

    b.h3("3.5.1", "System Level Use Case")
    b.para(
        "Figure 3.1 depicts the system-level use case boundary of the Local-First Personal AI Assistant, "
        "mapping interactions among the Primary User, the Scheduled Wake-Up Timer, the Managed Native Engine "
        "(fyp-inference), Optional External Providers (Gemini Free Tier / OpenAI-compatible APIs), and "
        "Optional Remote Workers (VPS / Cloud GPU) across eight core functional capabilities."
    )
    b.add_figure(
        "3.1",
        "System-Level Use Case Diagram",
        DIAG_DIR / "fig_3_1_system_use_case.png",
        max_width_in=6.25,
        max_height_in=4.35,
    )

    b.h3("3.5.2", "Functional Use Cases")
    b.para(
        "Each of the eight core system use cases (UC-01 through UC-08) is decomposed below with its dedicated "
        "UML diagram (Figures 3.2–3.9) and complete structured UOL Use Case Specification Table (Tables 2–9)."
    )

    use_cases = [
        (
            "3.2", "UC-01", "Guided Hardware Setup & Local Model Management",
            "fig_3_2_uc01_setup_models.png",
            "Primary User", "Managed Native Engine (fyp-inference), Model Catalog / Checksum Verifier",
            "Detect host hardware, verify and activate a compatible local GGUF model, and confirm offline readiness.",
            "Rootless desktop application is installed and local supervisor daemon is running on loopback.",
            "Selected GGUF model is SHA-256 verified, registered in SQLite, and probed ready by fyp-inference.",
            "1. User opens Guided Setup or Models & Engine view.\n"
            "2. Supervisor probes CPU cores, RAM, swap, disk headroom, and CUDA GPU availability.\n"
            "3. System recommends an appropriate quantized model tier (e.g., Qwen3 1.7B/4B).\n"
            "4. User initiates model download or selects a pre-staged local GGUF file.\n"
            "5. Supervisor verifies SHA-256 checksum, registers the model, and runs a native worker health probe.\n"
            "6. UI displays 'Ready Offline' status in the global status strip.",
            "A1: User switches active local model or enables CUDA backend when a supported GPU is present.\n"
            "A2: User updates fyp-inference via atomic renameat2(RENAME_EXCHANGE) without interrupting verification.",
            "E1: SHA-256 mismatch aborts registration, deletes corrupt partial file, and notifies user.\n"
            "E2: Insufficient disk space or RAM warns user and suggests a smaller quantization tier.",
            "Supports NFR-04 (offline survivability) and NFR-08 (atomic runtime updates).",
        ),
        (
            "3.3", "UC-02", "Local Streaming Chat & Provenance Inspection",
            "fig_3_3_uc02_local_chat.png",
            "Primary User", "Managed Native Engine (fyp-inference), SQLite v19 Store",
            "Conduct a streaming local conversation with safe Markdown rendering, immediate cancel, and provenance inspection.",
            "At least one verified local GGUF model is active and a chat thread is open.",
            "User and assistant messages, token metrics, and 'How this was made' provenance are persisted in SQLite.",
            "1. User types a prompt in Chat and submits the turn.\n"
            "2. Supervisor assembles workspace .session context, approved memories, and pruned tool subset.\n"
            "3. Compute arbiter grants an interactive priority slot and streams tokens from fyp-inference over SSE.\n"
            "4. Desktop UI renders sanitized Markdown (escaping literal HTML/script tags) in real time.\n"
            "5. Supervisor persists final response, latency, token counts, and model/context provenance.\n"
            "6. User expands 'How this was made' to inspect exact context sources and execution route.",
            "A1: User clicks Stop mid-generation; arbiter cancels worker stream in <= 100 ms.\n"
            "A2: User toggles Qwen3 reasoning mode on/off per conversation preference.",
            "E1: Inference worker crashes unexpectedly; supervisor records error event and offers one-click retry.\n"
            "E2: Context window limit reached; supervisor compacts oldest turns while keeping recent pins.",
            "Supports NFR-01 (<= 100 ms cancel), NFR-02 (>= 8 tok/s), and FR-07 (XSS-safe Markdown).",
        ),
        (
            "3.4", "UC-03", "Folder-Scoped Workspace Attachment & .session Sync",
            "fig_3_4_uc03_folder_memory.png",
            "Primary User", "Local Filesystem, SQLite v19 Store",
            "Attach a local project folder so its context, notes, and threads remain portable via a .session projection.",
            "User has read/write access to a local directory on disk.",
            "Workspace is registered in SQLite and synchronized with a UTF-8 .session JSON projection inside the folder.",
            "1. User opens Projects & Sessions and selects a local folder to attach.\n"
            "2. Supervisor computes workspace fingerprint and creates or imports the folder's .session projection.\n"
            "3. Subsequent threads, pinned notes, and folder-scoped summaries sync deterministically to .session.\n"
            "4. User inspects coverage badge and workspace files inside Projects & Sessions.\n"
            "5. If the folder is later renamed or copied externally, supervisor detects identity drift.\n"
            "6. User selects 'Relink Moved Folder' or 'Fork Copied Workspace' from the reconciliation card.",
            "A1: User detaches a workspace while choosing whether to retain the portable .session file on disk.\n"
            "A2: User opens a workspace containing an existing .session file created on another machine.",
            "E1: Malformed .session JSON triggers schema validation warning and preserves backup before repair.\n"
            "E2: Folder path is missing on disk; workspace enters 'Missing Path' state with relink prompt.",
            "Supports FR-09, FR-10, and NFR-05 (zero raw secrets inside .session files).",
        ),
        (
            "3.5", "UC-04", "Personal Memory Governance & Encrypted Portability",
            "fig_3_5_uc04_personal_memory.png",
            "Primary User", "SQLite v19 Store, OpenSSL AES-256-GCM Exporter",
            "Review, approve, label, delete, export, and restore personal memories with complete user ownership.",
            "User profile and SQLite v19 database are initialized.",
            "Memory records reflect exact user approvals/deletions; exported archive passes integrity verification.",
            "1. Supervisor extracts a candidate preference or personal fact from conversation and queues it as Pending.\n"
            "2. User opens Memory view, reviews source citation, edits text if desired, assigns sensitivity (e.g., local_only), and approves.\n"
            "3. Approved memory is indexed in SQLite FTS5 for future scoped recall.\n"
            "4. When deleting a memory, supervisor performs cascading purge across FTS5 and link tables.\n"
            "5. In Your Data view, user selects Plain JSON or AES-256-GCM Encrypted Export and enters passphrase.\n"
            "6. Supervisor derives key via scrypt, writes authenticated .enc.json archive, and verifies restore checksum.",
            "A1: User rejects a pending memory candidate; it is discarded without entering prompt context.\n"
            "A2: User restores an encrypted archive into a fresh installation using the original passphrase.",
            "E1: Incorrect restore passphrase fails GCM authentication tag verification and aborts cleanly.\n"
            "E2: Passphrase is never logged or written to disk at any stage.",
            "Supports FR-11–FR-14, NFR-05 (AES-256-GCM + scrypt), and NFR-09 (cascade integrity).",
        ),
        (
            "3.6", "UC-05", "Sandboxed Tool Execution, Diff Approval & ACP Harness",
            "fig_3_6_uc05_tools_harness.png",
            "Primary User", "Bubblewrap Sandbox, Firefox WebDriver BiDi, DeepSeek ACP Worker",
            "Safely execute read-only tools, diff-approved workspace writes, allowlisted browsing, and delegated coding tasks.",
            "A workspace is attached and capability policies are configured in Tools & Approvals.",
            "Approved tool action completes within Bubblewrap confinement and writes full trace record to SQLite.",
            "1. Model emits a structured tool call (e.g., time.now, files.read, files.write, shell.run, web.fetch, or acp.code).\n"
            "2. Supervisor classifies tool tier and checks active policy allowlist.\n"
            "3. Read-only allowed tools execute immediately; workspace mutations generate a unified diff approval card.\n"
            "4. User inspects diff/command in Tools & Approvals (or inline in Chat) and clicks Approve or Deny.\n"
            "5. Supervisor spawns child worker inside bwrap --unshare-all (with .session read-only) or BiDi proxy.\n"
            "6. Structured output returns to the model and immutable audit record is stored in Activity & Traces.",
            "A1: User delegates a multi-file coding task to the sandboxed DeepSeek ACP harness worker.\n"
            "A2: User enables per-workspace 'Always allow read-only' policy to reduce prompts.",
            "E1: Tool attempts path traversal outside workspace root or access to ~/.ssh; sandbox rejects call.\n"
            "E2: User denies pending approval; model receives explicit 'denied_by_user' tool result.",
            "Supports FR-15–FR-18, NFR-03 (tool subsetting), and NFR-07 (Bubblewrap isolation).",
        ),
        (
            "3.7", "UC-06", "External Provider Routing & Strict Local Enforcement",
            "fig_3_7_uc06_external_models.png",
            "Primary User", "Secret Vault (Keyring/0600), External Provider API (Gemini Free Tier)",
            "Optionally escalate heavy tasks to an external provider while enforcing quotas, sensitivity exclusion, and Strict Local Mode.",
            "User has configured at least one external provider profile and API key in the secret vault.",
            "External call executes with store=false and redacted local_only items, or falls back locally on lock/quota.",
            "1. User adds an external provider (e.g., Gemini Free Tier) and stores API key(s) in OS Keyring / 0600 vault.\n"
            "2. User explicitly requests external escalation for a complex turn (while Strict Local Mode is Off).\n"
            "3. Supervisor checks Strict Local Mode gate, strips all local_only memories/files, and selects an eligible key from the key pool.\n"
            "4. Supervisor sends HTTPS request (e.g., Gemini Interactions API with store=false) and streams reply.\n"
            "5. Usage counters (RPM/RPD) and provenance badge ('External: gemini-3.5-flash-lite') are recorded.\n"
            "6. Follow-up turns default back to local inference unless re-authorized.",
            "A1: Primary key hits quota limit; key pool rotates seamlessly to next eligible key.\n"
            "A2: User activates Strict Local Mode; all outbound provider routes immediately lock.",
            "E1: Strict Local Mode enabled or quota exhausted returns HTTP 409 / local fallback without leaking bytes.\n"
            "E2: Invalid API key records sanitized error code without printing raw key material.",
            "Supports FR-19–FR-21, NFR-05 (zero raw key leaks), and NFR-06 (0600/keyring storage).",
        ),
        (
            "3.8", "UC-07", "Persistent Wake-Up Responsibilities & Monitoring",
            "fig_3_8_uc07_persistent_agents.png",
            "Primary User / Scheduled Wake-Up Timer", "Supervisor Scheduler, Local Engine / Remote Worker, SQLite v19",
            "Run recurring background responsibilities safely with fingerprint suppression, budget caps, and notification summaries.",
            "At least one responsibility definition (cadence, workspace scope, tool permissions, budget cap) is active.",
            "Wake-up run evaluates state fingerprint, skips unchanged work or executes bounded run, and logs outcome.",
            "1. User creates a persistent responsibility in Responsibilities view (goal, schedule, workspace, allowed tools, token/call budget).\n"
            "2. Supervisor scheduler triggers wake-up at the configured interval or manual 'Run Now' click.\n"
            "3. Pre-flight probe computes deterministic fingerprint of monitored targets (files, feeds, status).\n"
            "4. If fingerprint is unchanged, run logs 'skipped_unchanged' using 0 LLM tokens.\n"
            "5. If state changed and budget permits, compute arbiter assigns a low-priority slot (yielding to interactive chat).\n"
            "6. Completed run writes summary, artifacts, and trace into Responsibilities and Activity & Traces.",
            "A1: Interactive user chat begins mid-run; arbiter pauses/yields background compute to keep UI responsive.\n"
            "A2: User pauses, edits budget cap, or permanently archives a responsibility.",
            "E1: Budget cap reached halts further wake-ups and notifies user until budget is reset.\n"
            "E2: Unapproved mutating tool requested during background run pauses run into 'Awaiting Approval' state.",
            "Supports FR-22, FR-24, and NFR-01 (interactive-first arbitration).",
        ),
        (
            "3.9", "UC-08", "Zero-Port Remote Worker Pairing & Task Delegation",
            "fig_3_9_uc08_remote_workers.png",
            "Primary User", "Remote VPS / Cloud GPU Host, OpenSSH Tunnel / Pinned TLS, HMAC Verifier",
            "Pair and dispatch inference or background workloads to a user-owned remote server with zero public ports.",
            "User owns SSH access (or pinned TLS credentials) to a Linux VPS or cloud GPU host.",
            "Remote worker is paired via loopback-only tunnel, authenticated with fyp.worker.v1 HMAC-SHA256, and verified healthy.",
            "1. User opens Remote Workers view and supplies host alias, SSH key/port-forward config, or pinned TLS fingerprint.\n"
            "2. Supervisor establishes outbound OpenSSH local port-forward tunnel (remote worker bound solely to 127.0.0.1).\n"
            "3. Supervisor and remote worker complete mutual fyp.worker.v1 HMAC-SHA256 challenge handshake.\n"
            "4. Health probe reports remote CPU/RAM/GPU metrics and verifies 0 new public TCP ports opened.\n"
            "5. User assigns an eligible heavy chat turn or always-on responsibility to the paired remote worker.\n"
            "6. Supervisor streams remote results back into local SQLite storage and updates provenance.",
            "A1: Remote worker becomes unreachable mid-session; supervisor falls back transparently to local fyp-inference.\n"
            "A2: User unpairs and cleanly stops the remote worker while leaving all coexisting host containers untouched.",
            "E1: Host key / TLS certificate pin mismatch immediately aborts connection to prevent MITM.\n"
            "E2: Strict Local Mode enabled automatically suspends remote worker dispatch.",
            "Supports FR-23, NFR-10 (zero open ports), and NFR-14 (100% coexistence safety).",
        ),
    ]

    for fig_no, uc_id, uc_name, img_file, pri, sec, goal, pre, post, main_flow, alt_flow, exc_flow, nfr_note in use_cases:
        b.page_break()
        b.add_figure(
            fig_no,
            f"{uc_id} — {uc_name}",
            DIAG_DIR / img_file,
            max_width_in=5.80,
            max_height_in=2.15,
            space_after_cap=4.0,
        )
        b.add_table(
            f"Use Case {uc_id} — {uc_name}",
            ["Field", "Description"],
            [
                ["Use Case ID", uc_id],
                ["Use Case Name", uc_name],
                ["Primary Actor", pri],
                ["Secondary Actors", sec],
                ["Goal", goal],
                ["Preconditions", pre],
                ["Postconditions", post],
                ["Main Success Scenario", main_flow],
                ["Alternative Flows", alt_flow],
                ["Exception Flows", exc_flow],
                ["Quality & Security Notes", nfr_note],
            ],
            col_widths=[1.60, 4.90],
            keep_together=True,
            font_size=8.3,
            key_value=True,
            cell_pad_v=40,
        )

    # =========================================================================
    # CHAPTER 4: SYSTEM DESIGN
    # =========================================================================
    b.chapter(4, "System Design")

    b.para(
        "This chapter translates the requirements and use cases from Chapter 3 into concrete software "
        "architecture, relational persistence schema, object-oriented module structure, dynamic interaction "
        "sequences, control-flow activity logic, and multi-level data flow models. All diagrams directly "
        "reflect the implemented production codebase in apps/desktop, services/supervisor, services/inference, "
        "and services/remote."
    )

    b.h2("4.1", "System Architecture Diagram")
    b.para(
        "Figure 4.1 presents the layered process and trust-boundary architecture of the Local-First Personal "
        "AI Assistant. Process boundaries isolate untrusted LLM outputs and tool side effects from sensitive "
        "credentials and user files: the desktop WebView never touches raw filesystem paths or API keys "
        "directly; instead, all commands pass through the authenticated loopback FastAPI supervisor, which "
        "enforces policy gates, secret redaction, Bubblewrap confinement, and atomic engine lifecycle control."
    )
    b.add_figure(
        "4.1",
        "Multi-Layer System Architecture and Trust Boundaries",
        DIAG_DIR / "fig_4_1_system_architecture.png",
        max_width_in=6.25,
        max_height_in=4.35,
    )
    b.add_table(
        "Architectural Layer Responsibilities and Trust Boundaries",
        ["Architectural Layer", "Primary Components", "IPC / Transport", "Enforced Trust Boundary"],
        [
            ["Desktop Carrier & UI", "Tauri 2.12 (Rust), WebKitGTK, React 19.3 (11 Views)", "Loopback HTTP / SSE / WS + ephemeral token", "Untrusted Markdown sanitized; zero direct FS or secret-vault access."],
            ["Local Supervisor Core", "FastAPI, Compute Arbiter, Router, Policy Engine, Audit Logger", "In-process Python 3.11 modules", "Authoritative enforcement of Strict Local Mode, approvals, and sensitivity labels."],
            ["Persistence & Vault", "SQLite v19 (61 tables, WAL, FTS5), .session Sync, Keyring/0600 Vault", "POSIX file I/O + D-Bus Secret Service", "Secrets isolated from DB/logs; AES-256-GCM + scrypt for encrypted exports."],
            ["Native Inference Plane", "fyp-inference (C++20, llama.cpp/ggml CPU+CUDA, Jinja templates)", "Private stdio JSON-lines IPC", "No network capability; atomic renameat2 binary swaps; adaptive thread caps."],
            ["Sandboxed Execution", "Bubblewrap (--unshare-all), Firefox BiDi Proxy, DeepSeek ACP", "Isolated namespaces + allowlisted proxy", "Read-only .session; workspace-rooted mounts; ~/.ssh and host secrets invisible."],
            ["Optional Cloud & Remote", "Gemini Interactions Adapter, SSH/Pinned-TLS fyp.worker.v1", "HTTPS TLS 1.2+ / OpenSSH local forward", "Disabled in Strict Local Mode; local_only stripped; 0 public remote ports."],
        ],
        col_widths=[1.25, 1.85, 1.45, 1.95],
        keep_together=True,
        font_size=8.6,
    )

    b.h2("4.2", "Entity-Relationship Diagram")
    b.para(
        "All durable application state resides in a single SQLite 3 database initialized at Schema Version 19 "
        "(61 total tables operating with WAL journaling, PRAGMA foreign_keys=ON, PRAGMA secure_delete=ON, and "
        "FTS5 BM25 virtual indexes). Figure 4.2 depicts the core Entity-Relationship model spanning workspaces, "
        "conversations, messages, provenance metadata, personal memory items, tool approval queues, audit "
        "traces, external provider key pools, persistent responsibilities, and remote worker registrations, "
        "while Table 11 summarizes the persistence semantics of each domain table group."
    )
    b.add_figure(
        "4.2",
        "Entity-Relationship Diagram of SQLite Schema v19 Core Domain",
        DIAG_DIR / "fig_4_2_erd_sqlite_v19.png",
        max_width_in=6.25,
        max_height_in=4.45,
    )
    b.add_table(
        "SQLite v19 Database Entity Groups and Persistence Semantics",
        ["Domain Group", "Representative Tables (61 Total)", "Key Constraints & Indexes", "Retention / Sync Policy"],
        [
            ["Workspaces & Sessions", "workspaces, workspace_session_links, workspace_notes, reconciliation_events", "UNIQUE(canonical_path), FK CASCADE on workspace_id", "Bidirectionally synced with portable folder .session UTF-8 JSON."],
            ["Conversations & Chat", "threads, messages, message_provenance, message_fts (FTS5)", "FK(thread_id) CASCADE, BM25 full-text index", "Stored locally; supports thread export and cascade purge."],
            ["Personal Memory", "memories, memory_proposals, memory_links, memory_fts (FTS5)", "CHECK(status IN pending/approved/rejected), sensitivity enum", "Explicit user approval required; cascade delete purges FTS5."],
            ["Models & Engine", "models, engine_binaries, hardware_profiles, inference_runs", "SHA-256 unique digest, atomic active-slot pointer", "Verified locally before activation; tracks tok/s telemetry."],
            ["Tools & Approvals", "tool_policies, tool_calls, approval_requests, diff_snapshots", "Tier enum + decision state machine (pending/approved/denied)", "Immutable decision timestamps; diff stored before mutation."],
            ["External & Remote", "providers, provider_keys, quota_windows, remote_workers, remote_jobs", "Key vault reference ID only (0 raw secret columns)", "Vault stores secret material; DB holds counters & fingerprints."],
            ["Agents & Audit", "responsibilities, responsibility_runs, audit_events, diagnostics_checks", "Monotonic event sequence, JSON payload, state fingerprint", "Append-only audit trail powering Activity & Traces UI."],
        ],
        col_widths=[1.20, 2.00, 1.65, 1.65],
        keep_together=True,
        font_size=8.4,
    )

    b.h2("4.3", "Class Diagram")
    b.para(
        "Figure 4.3 illustrates the core object-oriented class architecture of the Python/FastAPI supervisor "
        "and C++ native inference worker, highlighting clean separation of concerns among API orchestration "
        "(SupervisorApp), storage abstraction (SQLiteStore and SessionProjector), compute scheduling "
        "(ComputeArbiter and InferenceManager), capability enforcement (ToolRegistry, BubblewrapRunner, "
        "ACPWorkerBridge), privacy/provider routing (PrivacyGate, ExternalProviderRouter), autonomous "
        "scheduling (ResponsibilityScheduler), and remote transport (RemoteWorkerClient)."
    )
    b.add_figure(
        "4.3",
        "Class Diagram of Core Supervisor and Native Inference Components",
        DIAG_DIR / "fig_4_3_class_diagram.png",
        max_width_in=6.25,
        max_height_in=4.55,
    )

    b.h2("4.4", "Sequence Diagrams")
    b.para(
        "Figures 4.4 through 4.8 specify the exact runtime message exchanges for the five critical end-to-end "
        "execution workflows: (1) local streaming chat with native tool invocation and diff approval, "
        "(2) workspace attachment and rename/copy reconciliation, (3) personal memory approval and cascade "
        "deletion, (4) sensitivity-filtered external provider escalation, and (5) zero-open-port remote worker "
        "pairing and fallback."
    )
    b.add_figure(
        "4.4",
        "Sequence Diagram — Local Chat Turn, Native Tool Call, and Diff Approval",
        DIAG_DIR / "fig_4_4_seq_chat_tools.png",
        max_width_in=6.25,
        max_height_in=4.15,
    )
    b.add_figure(
        "4.5",
        "Sequence Diagram — Workspace Attachment and .session Reconciliation",
        DIAG_DIR / "fig_4_5_seq_workspace_session.png",
        max_width_in=6.25,
        max_height_in=3.95,
    )
    b.add_figure(
        "4.6",
        "Sequence Diagram — Personal Memory Lifecycle and Cascade Deletion",
        DIAG_DIR / "fig_4_6_seq_memory_lifecycle.png",
        max_width_in=6.25,
        max_height_in=3.95,
    )
    b.add_figure(
        "4.7",
        "Sequence Diagram — External Escalation, Sensitivity Filter, and Key Pool",
        DIAG_DIR / "fig_4_7_seq_external_call.png",
        max_width_in=6.25,
        max_height_in=4.15,
    )
    b.add_figure(
        "4.8",
        "Sequence Diagram — Zero-Port Remote Worker Pairing and Fallback",
        DIAG_DIR / "fig_4_8_seq_remote_handoff.png",
        max_width_in=6.25,
        max_height_in=4.15,
    )

    b.h2("4.5", "Activity Diagrams")
    b.para(
        "Figures 4.9 through 4.11 model the branching decision logic inside the three safety-critical control "
        "planes: (1) inference routing with Strict Local Mode gating and interactive-first compute arbitration, "
        "(2) tool risk classification, Bubblewrap confinement, and diff confirmation, and (3) persistent "
        "responsibility wake-up with fingerprint unchanged-run suppression and budget guards."
    )
    b.add_figure(
        "4.9",
        "Activity Diagram — Routing, Strict-Local Gate, and Arbitration",
        DIAG_DIR / "fig_4_9_act_routing_arbitration.png",
        max_width_in=6.20,
        max_height_in=4.45,
    )
    b.add_figure(
        "4.10",
        "Activity Diagram — Tool Confinement and Mutation Diff Approval",
        DIAG_DIR / "fig_4_10_act_tool_confinement.png",
        max_width_in=6.20,
        max_height_in=4.45,
    )
    b.add_figure(
        "4.11",
        "Activity Diagram — Persistent Agent Wake-Up and Budget Guard",
        DIAG_DIR / "fig_4_11_act_agent_wakeup.png",
        max_width_in=6.20,
        max_height_in=4.45,
    )

    b.h2("4.6", "Data Flow Diagrams")
    b.para(
        "To document how user data, context artifacts, tool outputs, and credentials traverse trust boundaries, "
        "Figures 4.12 through 4.17 decompose the system progressively from the Level 0 Context Diagram "
        "through Level 1 Subsystem Decomposition into four Level 2 process expansions covering Inference, "
        "Memory, Sandboxed Tools, and Remote/External Execution."
    )
    b.add_figure(
        "4.12",
        "Data Flow Diagram — Level 0 Context Diagram",
        DIAG_DIR / "fig_4_12_dfd_level0.png",
        max_width_in=6.25,
        max_height_in=3.85,
    )
    b.add_figure(
        "4.13",
        "Data Flow Diagram — Level 1 System Decomposition",
        DIAG_DIR / "fig_4_13_dfd_level1.png",
        max_width_in=6.25,
        max_height_in=4.35,
    )
    b.add_figure(
        "4.14",
        "Level 2 DFD — Native Inference and Model Management Pipeline",
        DIAG_DIR / "fig_4_14_dfd_level2_inference.png",
        max_width_in=6.25,
        max_height_in=3.40,
    )
    b.add_figure(
        "4.15",
        "Level 2 DFD — Workspace (.session) and Personal Memory Pipeline",
        DIAG_DIR / "fig_4_15_dfd_level2_memory.png",
        max_width_in=6.25,
        max_height_in=3.40,
    )
    b.add_figure(
        "4.16",
        "Level 2 DFD — Sandboxed Tool, Browser, and ACP Harness Pipeline",
        DIAG_DIR / "fig_4_16_dfd_level2_tools.png",
        max_width_in=6.25,
        max_height_in=3.40,
    )
    b.add_figure(
        "4.17",
        "Level 2 DFD — External Provider and Remote Worker Pipeline",
        DIAG_DIR / "fig_4_17_dfd_level2_remote.png",
        max_width_in=6.25,
        max_height_in=3.40,
    )
