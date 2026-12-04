"""Chapters 5–10 (Implementation, Testing, User Manual, Evaluation, Conclusion, References)."""
from __future__ import annotations

from pathlib import Path
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt

from doc_helpers import DocBuilder, set_run_font

BASE_DIR = Path("/home/goraya/Desktop/fyp/docs/phase1")
FIG_DIR = BASE_DIR / "figures"
UI_DIR = FIG_DIR / "ui"
DIAG_DIR = FIG_DIR / "diagrams"


def build_chapters_5_to_10(b: DocBuilder):
    # =========================================================================
    # CHAPTER 5: IMPLEMENTATION
    # =========================================================================
    b.chapter(5, "Implementation")

    b.para(
        "While departmental Phase-I guidelines mandate complete Chapters 1 through 5 accompanied by "
        "approximately 30–40% of Phase-II implementation (coded user interfaces plus 2–3 core features), our "
        "engineering team prioritized early architectural risk retirement. Consequently, 44 of 49 core backlog "
        "tasks (~90%) spanning Milestones M0 through M7 and M9 packaging/UX (B901–B903) are implemented and "
        "verified at Phase-I submission. This chapter documents the verified development environment, pinned "
        "technology stack, milestone completion status, source module architecture, and live desktop user "
        "interface across all 11 workspaces."
    )

    b.h2("5.1", "Development Environment")
    b.para(
        "All primary development, automated testing, and offline installer verification were executed against "
        "explicitly recorded hardware baselines (docs/development/HARDWARE_BASELINE.md) so performance claims "
        "reflect realistic student and consumer hardware rather than high-end server workstations:"
    )
    b.bullet(
        "Fedora Linux 44 x86_64 (kernel 7.2.7-200.fc44.x86_64), AMD Ryzen 7 4700U (8 cores / 8 threads), "
        "14.97 GiB RAM with 12 GiB swap, integrated AMD Radeon Vega GPU (512 MiB; CPU inference default).",
        bold_prefix="Primary Local Development & Laptop Baseline: ",
    )
    b.bullet(
        "Google Colab G4 instance equipped with NVIDIA RTX PRO 6000 Blackwell GPU (94.97 GiB VRAM, compute "
        "capability sm_120), 176.88 GiB host RAM, and 48 vCPUs, used to qualify the CUDA build of fyp-inference.",
        bold_prefix="Optional CUDA GPU Qualification Host: ",
    )
    b.bullet(
        "Ubuntu 24.04.5 LTS x86_64 host (2 vCPUs, 7.75 GiB RAM, 79.85 GiB free disk, hosting 10 pre-existing "
        "production Docker containers), used to verify zero-open-port SSH-tunneled remote worker execution "
        "and coexistence safety.",
        bold_prefix="Live Remote VPS Qualification Host: ",
    )
    b.bullet(
        "Deterministic build timestamps (SOURCE_DATE_EPOCH=1794700800), locked package manifests (81 npm "
        "packages, 450 Cargo crates, 35 Python wheels), and zero external runtime daemon assumptions.",
        bold_prefix="Reproducible Build Discipline: ",
    )

    b.h2("5.2", "Technology Stack")
    b.para(
        "Table 12 enumerates the exact pinned software stack, third-party notice compliance, and architectural "
        "role of every major component integrated into the product."
    )
    b.add_table(
        "Pinned Technology Stack, Versions, and Licensing Basis",
        ["Layer / Subsystem", "Technology & Pinned Version", "License / Origin", "Role in System"],
        [
            ["Desktop Frontend UI", "React 19.3.0, TypeScript 7.0.2, Vite 8.3.4", "MIT (81 locked npm pkgs)", "11 accessible views, sanitized Markdown, live status strip."],
            ["Desktop Carrier Shell", "Tauri 2.12.1 [22], Rust 1.98.1, WebKitGTK 4.1", "MIT / Apache-2.0 (450 crates)", "Native windowing, supervisor spawning, OS dialogs."],
            ["Local Supervisor API", "Python 3.11.15, FastAPI 0.162.2 [23], Uvicorn 0.54.0, Pydantic 2.14.3", "MIT / PSF (35 locked wheels)", "Loopback REST/SSE/WS orchestration, routing, policy & audit."],
            ["Native Inference Engine", "C++20 fyp-inference + llama.cpp/ggml b8763 [5], Qwen3 Jinja [24]", "Source-adapted MIT / Apache-2.0", "Offline CPU (AVX2) & CUDA (sm_120) GGUF inference + tools."],
            ["Persistence & Search", "SQLite 3 Schema v19 (61 tables, WAL, FTS5) [11], [12]", "Public Domain", "ACID threads, memories, approvals, traces, .session sync."],
            ["Encryption & Secrets", "OpenSSL EVP_aes_256_gcm [20], scrypt [21], OS Secret Service", "Apache-2.0 / System API", "Encrypted .enc.json exports; keyring + 0600 secret vault."],
            ["OS Sandboxing", "Bubblewrap 0.12.0 (--unshare-all) [13]", "LGPL-2.0+ (system binary)", "Rootless isolation for shell tools & ACP coding harness."],
            ["Browser & Coding Harness", "Firefox 156.0 WebDriver BiDi [18], DeepSeek Harness ACP [8]", "MPL-2.0 / Source-adapted MIT", "Allowlisted web reads & sandboxed multi-file coding tasks."],
            ["External & Remote Plane", "Gemini Interactions API v1beta [25], OpenSSH [14], TLS 1.2+ [15]", "HTTPS / HMAC-SHA256 [19]", "Opt-in cloud escalation (store=false) & zero-port VPS workers."],
            ["Rootless Packaging", "PyInstaller 6.17.0, reproducible tar.gz (SOURCE_DATE_EPOCH)", "GPL-2.0-with-boot-exc / MIT", "33.8 MB single-archive rootless Linux x86_64 installer."],
        ],
        col_widths=[1.30, 1.85, 1.35, 2.00],
        keep_together=True,
        font_size=8.3,
    )

    b.h2("5.3", "Phase-I Completion Status and Module Description")
    b.para(
        "Table 13 summarizes milestone-by-milestone completion across the project backlog (M0 through M9 plus "
        "scheduled follow-up tasks), transparently distinguishing what is fully implemented and verified in "
        "Phase-I from the five live-cloud and final-release tasks scheduled for Phase-II."
    )
    b.add_table(
        "Milestone-Level Phase-I Implementation vs. Phase-II Roadmap Matrix",
        ["Milestone", "Scope Summary", "Tasks", "Phase-I Status", "Verification Basis"],
        [
            ["M0 (B001–B005)", "Contracts, repo layout, reuse boundary audit, hardware baseline", "5 / 5 Done", "Complete (Phase-I)", "32 M0 regression tests; 0 reuse findings."],
            ["M1 (B101–B105)", "Desktop shell, supervisor lifecycle, SQLite v19, guided setup", "5 / 5 Done", "Complete (Phase-I)", "Tauri WebKitGTK + offline smoke verified."],
            ["M2 (B201–B205)", "Source-adapted fyp-inference (CPU+CUDA), atomic renameat2 swap", "5 / 5 Done", "Complete (Phase-I)", "40/40 atomic swaps; Qwen3 CPU & sm_120 CUDA."],
            ["M3 (B301–B305)", "Folder .session projections, personal memory, AES-256-GCM export", "5 / 5 Done", "Complete (Phase-I)", "Rename/copy reconcile & cascade purge tests."],
            ["M4 (B401–B406)", "Bubblewrap tools, diff approvals, Firefox BiDi, ACP, tool subsetting", "6 / 6 Done", "Complete (Phase-I)", "2.37× prompt speedup; sandbox isolation tests."],
            ["M5 (B501–B504)", "Strict Local Mode, secret vault, Gemini Free Tier & key rotation", "4 / 4 Done", "Complete (Phase-I)", "Live Gemini b504 test: store=false, 0 leaks."],
            ["M6 (B601–B605)", "Persistent wake-up agents, fingerprint skip, CPU thread headroom", "5 / 5 Done", "Complete (Phase-I)", "8.77× decode gain; 0.0014 s status latency."],
            ["M7 (B701–B705)", "Zero-port remote workers (SSH tunnel / pinned TLS + HMAC)", "5 / 5 Done", "Complete (Phase-I)", "Live Ubuntu 24.04 VPS: 0 open ports, 10/10 ok."],
            ["M8 (B801–B803)", "Cloud GPU VM provisioning (GCE / Azure) & remote dispatch", "0 / 3 Live", "Code Ready / Phase-II", "Dry-run & diagnostics pass; awaits live GCE/Azure VM."],
            ["M9 (B901–B905)", "UX polish (WCAG AA), reproducible installer, full RC & acceptance", "3 / 5 Done", "B901–B903 Done; B904–B905 Phase-II", "591 tests, 33.8 MB reproducible tar.gz, 5.48:1 AA."],
            ["F404-1 / F404-2", "Interactive browser sign-in & authenticated service connectors", "0 / 2 Live", "Scheduled Phase-II", "Awaits owner browser sign-in & target service."],
        ],
        col_widths=[1.05, 2.05, 0.78, 1.12, 1.50],
        keep_together=True,
        font_size=8.1,
    )

    b.para(
        "The production codebase spans 37 audited Python supervisor modules (with 0 upstream reuse-boundary "
        "violations), a type-safe React/TypeScript frontend with generated API contracts, a Rust Tauri bridge, "
        "a native C++20 inference worker, and a standalone remote worker service. Table 14 details the "
        "implemented software modules."
    )
    b.add_table(
        "Implemented Production Codebase Modules and Responsibilities",
        ["Module Path", "Language", "Core Responsibilities Implemented"],
        [
            ["apps/desktop/src/App.tsx & views/*", "TypeScript / React 19", "11 complete desktop workspaces, WCAG 2.1 AA theme, keyboard shortcuts, Escape dismissal, and global live status strip."],
            ["apps/desktop/src/generated/contracts.ts", "TypeScript", "Generated Pydantic-synced API request/response schemas eliminating frontend-backend drift."],
            ["apps/desktop/src-tauri/src/main.rs", "Rust / Tauri 2.12", "Loopback supervisor lifecycle management, ephemeral token injection, native file/folder dialogs, 5 Rust bridge tests."],
            ["services/supervisor/src/fyp_supervisor/app.py", "Python / FastAPI", "HTTP REST, SSE token streaming, and WebSocket event hub bound strictly to 127.0.0.1 with bearer authentication."],
            ["services/supervisor/src/fyp_supervisor/store.py", "Python / SQLite 3", "Schema v19 (61 tables) DDL/migrations, WAL, foreign_keys=ON, secure_delete=ON, FTS5 BM25 memory/message search."],
            ["services/supervisor/src/fyp_supervisor/session_sync.py", "Python", "Bidirectional UTF-8 .session JSON projection writer/reader and external folder rename/copy drift reconciliation."],
            ["services/supervisor/src/fyp_supervisor/memory.py & export.py", "Python / OpenSSL", "Approval-gated personal memory lifecycle, cascade purge, and plain / AES-256-GCM + scrypt encrypted archive export/restore."],
            ["services/supervisor/src/fyp_supervisor/inference.py & arbiter.py", "Python", "Native worker process pool, interactive-first compute arbitration, adaptive CPU thread caps, and atomic renameat2 upgrades."],
            ["services/supervisor/src/fyp_supervisor/tools.py & sandbox.py", "Python / bwrap", "Tool risk classification, automatic tool-subset routing (auto vs all), unified diff approvals, and bwrap --unshare-all execution."],
            ["services/supervisor/src/fyp_supervisor/browser_bidi.py", "Python / Firefox", "Headless Firefox 128+ WebDriver BiDi controller with domain-allowlisted recording proxy."],
            ["services/supervisor/src/fyp_supervisor/harness.py & acp_worker.mjs", "Python / Node.js", "Source-adapted DeepSeek Harness ACP worker confined inside Bubblewrap for bounded multi-file coding delegation."],
            ["services/supervisor/src/fyp_supervisor/providers.py & vault.py", "Python", "Strict Local Mode hard gate, local_only sensitivity scrubber, Gemini Interactions adapter, key-pool rotation, OS Keyring / 0600 vault."],
            ["services/supervisor/src/fyp_supervisor/agents.py", "Python", "Persistent wake-up responsibility scheduler, deterministic state-fingerprint unchanged-run suppression, and token/call budget guards."],
            ["services/supervisor/src/fyp_supervisor/remote.py & services/remote/", "Python / SSH / TLS", "fyp.worker.v1 mutual HMAC-SHA256 client/server over pinned OpenSSH tunnels and pinned TLS 1.2+ with automatic local fallback."],
            ["services/inference/worker.cpp & tools.hpp", "C++20 / CMake", "Source-adapted native fyp-inference statically linked with llama.cpp/ggml (CPU AVX2 + CUDA sm_120) and Qwen3 tool-call parser."],
            ["packaging/build_installer.py", "Python / PyInstaller", "Reproducible rootless Linux x86_64 tarball builder (33.8 MB, verified bit-for-bit identical SHA-256 across independent builds)."],
        ],
        col_widths=[2.15, 1.15, 3.20],
        keep_together=False,
        font_size=8.3,
    )

    b.h2("5.4", "User Interface Screenshots")
    b.para(
        "Figures 5.1 through 5.11 display all 11 implemented desktop workspaces captured directly from the live "
        "React 19.3 / Vite 8.3.4 application at 2× HiDPI resolution using deterministic fixture state aligned "
        "with the verified Tauri WebKitGTK runtime contracts (generated/contracts.ts). Every view shares the "
        "accessible left navigation rail, persistent live status strip (reporting active local engine, "
        "Strict Local Mode posture, pending approvals, and worker health), and WCAG 2.1 AA typography."
    )

    ui_screens = [
        ("5.1", "Guided Setup — Hardware Detection and Model Recommendation", "01_guided_setup.png",
         "Guided Setup probes CPU cores, RAM, swap, disk headroom, and GPU support, presenting an instant "
         "hardware-matched GGUF recommendation and offline readiness checklist for non-technical users."),
        ("5.2", "Chat — Streaming Local Reply, Safe Markdown, Tool Chip, and Provenance", "02_chat.png",
         "The Chat workspace renders streaming local replies with XSS-safe Markdown (displaying literal HTML "
         "safely), structured tool execution chips (e.g., time.now), and an expandable 'How this was made' "
         "provenance drawer citing exact models, memories, and workspace context."),
        ("5.3", "Models & Engine — Native fyp-inference Management and Resource Controls", "03_models_engine.png",
         "Models & Engine manages verified local GGUF weights, native fyp-inference CPU/CUDA runtime health, "
         "adaptive thread headroom, Qwen3 reasoning toggles, and optional external provider profiles."),
        ("5.4", "Memory — Approval-Gated Personal Memory and Sensitivity Labels", "04_memory.png",
         "The Memory workspace surfaces pending extracted memories for explicit approval or rejection, allows "
         "inline editing and local_only sensitivity tagging, and supports one-click cascade deletion."),
        ("5.5", "Projects & Sessions — .session Coverage and Rename/Copy Reconciliation", "05_projects_sessions.png",
         "Projects & Sessions manages attached local folders (such as the selected Novel workspace), displays "
         "live .session file coverage badges, and surfaces actionable reconciliation cards when folders are "
         "moved or copied outside the app."),
        ("5.6", "Tools & Approvals — Unified Diff Preview and Capability Governance", "06_tools_approvals.png",
         "Tools & Approvals enforces capability tiers and displays clear unified diff previews (e.g., pending "
         "files.write mutation) requiring explicit user approval or denial before modifying any workspace file."),
        ("5.7", "Activity & Traces — Chronological Security and Execution Audit Trail", "07_activity_traces.png",
         "Activity & Traces records a filterable, append-only timeline of inference runs, tool invocations, "
         "approval decisions, sensitivity exclusions, and remote dispatches for complete transparency."),
        ("5.8", "Your Data — Plain JSON and AES-256-GCM Encrypted Export/Restore", "08_your_data.png",
         "Your Data provides user-controlled backup and migration via plain JSON or OpenSSL AES-256-GCM + "
         "scrypt encrypted archives (.enc.json), alongside verified restore and permanent erasure controls."),
        ("5.9", "Responsibilities — Persistent Wake-Up Agents and Run Telemetry", "09_responsibilities.png",
         "Responsibilities configures recurring background agents with explicit workspace scopes, schedules, "
         "token budgets, deterministic fingerprint suppression logs, and manual 'Run Now' inspection."),
        ("5.10", "Remote Workers — Zero-Open-Port SSH/TLS Pairing and Fallback Status", "10_remote_workers.png",
         "Remote Workers pairs user-owned VPS or cloud GPU hosts over pinned OpenSSH tunnels or pinned TLS 1.2+ "
         "with mutual HMAC-SHA256 verification, confirming zero open public TCP ports and local fallback readiness."),
        ("5.11", "Troubleshooting — Self-Diagnostics and Guided Recovery Playbooks", "11_troubleshooting.png",
         "Troubleshooting executes automated runtime health checks (supervisor, native worker, Bubblewrap "
         "namespaces, SQLite integrity, vault permissions) and exposes five structured user recovery playbooks."),
    ]
    for fig_no, cap, fname, desc in ui_screens:
        b.para(desc, space_after=3.5, keep_with_next=True)
        b.add_figure(
            fig_no,
            cap,
            UI_DIR / fname,
            max_width_in=6.05,
            max_height_in=3.35,
            frame_border=True,
            space_after_cap=8.0,
        )

    # =========================================================================
    # CHAPTER 6: TESTING AND VALIDATION
    # =========================================================================
    b.chapter(6, "Testing and Validation")

    b.para(
        "Verification of the Local-First Personal AI Assistant follows a three-tier testing strategy: "
        "(1) automated unit testing across Python supervisor, React frontend, M0 contract regressions, and "
        "Rust Tauri bridge layers; (2) end-to-end integration testing covering offline rootless installation, "
        "live Gemini Free Tier routing, and live Ubuntu 24.04.5 LTS VPS worker delegation; and (3) quantitative "
        "quality testing validating all 14 Non-Functional Requirements (NFR-01 through NFR-14). Every test "
        "result reported below originates directly from executed repository test suites and archived JSON "
        "verification artifacts under docs/development/evidence/."
    )

    b.h2("6.1", "Unit Testing")
    b.para(
        "Table 15 summarizes the 591 automated unit and component tests executed across the four codebase "
        "layers (recorded in docs/development/evidence/m9-b903-verification.json). In addition, a clean "
        "fresh-source test verification recorded 507 passed, 22 environment-gated skipped, and 0 failed tests."
    )
    b.add_table(
        "Automated Test Suite Execution Summary (Phase-I Verified)",
        ["Test Suite", "Framework & Scope", "Passed", "Skipped (Opt-In Live)", "Failed", "Status"],
        [
            ["Supervisor Foundation & Integration", "pytest (tests/test_*.py — storage, memory, tools, routing, vault, agents, remote)", "524", "5", "0", "Pass"],
            ["Desktop Frontend Unit Suite", "Node.js test runner (apps/desktop — Markdown XSS, state, contracts, a11y helpers)", "30", "0", "0", "Pass"],
            ["M0 Architecture & Reuse Guard", "Python unittest (reuse boundary audit, schema contracts, policy invariants)", "32", "0", "0", "Pass"],
            ["Tauri Rust Native Bridge", "cargo test (apps/desktop/src-tauri — loopback IPC token, process supervision)", "5", "0", "0", "Pass"],
            ["Total Verified Automated Checks", "Combined Phase-I Automated Regression Suite", "591", "5", "0", "Pass"],
        ],
        col_widths=[1.65, 2.35, 0.58, 0.88, 0.48, 0.56],
        keep_together=True,
        font_size=8.4,
    )

    b.para(
        "Tables 16 through 27 document 12 representative formal unit test cases (TC-U01 through TC-U12) "
        "covering positive workflows, negative security boundaries, cryptographic integrity, and crash-safe "
        "runtime mechanics."
    )

    unit_tcs = [
        ("TC-U01", "Hardware Probe & Recommendation", "Hardware Detection & Model Tier Match",
         "Supervisor running on baseline AMD Ryzen 7 4700U / 14.97 GiB RAM / CPU-only host.",
         "GET /api/hardware/profile",
         "1. Invoke hardware probe.\n2. Inspect reported CPU cores, RAM, disk, GPU, and recommended GGUF tier.",
         "Returns 8 cores, ~15 GiB RAM, CUDA unavailable, and recommends compact Qwen3 1.7B/4B Q4_K_M CPU tier.",
         "Detected 8 cores, 14.97 GiB RAM, CPU default; recommended Qwen3 1.7B/4B tier accurately.", "Pass"),
        ("TC-U02", "Model Registry", "Corrupted GGUF SHA-256 Rejection (Negative)",
         "Model catalog configured with expected SHA-256 digest for target GGUF file.",
         "Tampered GGUF artifact with 1 flipped byte in payload.",
         "1. Submit artifact to model verifier.\n2. Check registration table and staging directory.",
         "Verifier rejects artifact with ChecksumMismatchError, refuses DB activation, and removes corrupt file.",
         "ChecksumMismatchError raised; 0 corrupt entries added to models table; partial file cleaned.", "Pass"),
        ("TC-U03", "Frontend Markdown Renderer", "XSS / Raw HTML Sanitization (Negative)",
         "Desktop chat renderer mounted with untrusted assistant message payload.",
         'Assistant text containing `<script>alert(1)</script><img src=x onerror="pwn()">`.',
         "1. Render message through sanitized Markdown pipeline.\n2. Inspect DOM nodes and event handlers.",
         "Raw HTML tags render strictly as inert escaped text; 0 executable script or onerror attributes exist.",
         "Literal HTML escaped cleanly; zero DOM script execution verified in frontend Node test & UI snapshot.", "Pass"),
        ("TC-U04", "Workspace & .session Sync", "Folder Rename & Copy Drift Reconciliation",
         "Workspace 'Novel' attached with valid .session JSON projection on disk.",
         "Move directory externally to 'Novel_Renamed' and duplicate copy to 'Novel_Copy'.",
         "1. Trigger workspace integrity scan.\n2. Execute relink on moved path and fork on copied path.",
         "Drift detector flags both paths without corrupting threads; relink preserves ID, fork assigns new workspace ID.",
         "Relinked moved workspace with 0 thread loss; forked copy cleanly with distinct canonical UUID.", "Pass"),
        ("TC-U05", "Personal Memory & FTS5", "Approval Gating and Cascade Deletion",
         "SQLite v19 initialized with PRAGMA foreign_keys=ON and secure_delete=ON.",
         "Candidate memory 'Prefers metric units' queued as Pending, approved, then deleted.",
         "1. Confirm Pending memory excluded from prompt recall.\n2. Approve and verify FTS5 recall.\n3. Delete memory and query FTS5/link tables.",
         "Pending item excluded; approved item recalled via BM25; delete leaves 0 rows in memories, links, and FTS5.",
         "Exact gating observed; cascade purge left 0 orphaned rows or FTS5 index tokens.", "Pass"),
        ("TC-U06", "Encrypted Export / Restore", "AES-256-GCM Export & Wrong-Key Rejection",
         "Profile populated with threads, workspaces, and approved memories.",
         "Passphrase 'correct-horse-test' for export; wrong passphrase 'wrong-pass' on first restore attempt.",
         "1. Export encrypted .enc.json via OpenSSL EVP_aes_256_gcm + scrypt(16384,8,1).\n2. Attempt restore with wrong passphrase.\n3. Restore with correct passphrase.",
         "Wrong passphrase fails GCM auth tag cleanly with 0 partial writes; correct passphrase restores 100% state; 0 passphrase bytes on disk.",
         "GCM auth failure aborted cleanly; valid restore matched source checksum 100%; raw passphrase absent on disk.", "Pass"),
        ("TC-U07", "Tool Router (B406)", "Automatic Tool-Subset Prompt Pruning",
         "Full catalog of 16 tools registered; Qwen3 1.7B native worker active.",
         "Single-domain prompt requiring time/read tools under mode='auto' vs mode='all'.",
         "1. Dispatch prompt with tool_mode='all' (16 tools).\n2. Dispatch identical prompt with tool_mode='auto' (4 tools).\n3. Compare prompt tokens and wall time.",
         "auto mode reduces prompt tokens by >= 50% and decreases prefill latency without losing tool accuracy.",
         "all: 1,914 tokens / 57.087 s vs auto: 723 tokens / 24.108 s (1,191 tokens saved; 2.37× faster).", "Pass"),
        ("TC-U08", "Bubblewrap Sandbox", "Blocking ~/.ssh Read & .session Write (Neg)",
         "Linux Bubblewrap 0.12.0 installed; workspace attached with .session file.",
         "Shell tool attempting `cat ~/.ssh/id_ed25519` and `echo hijack >> .session`.",
         "1. Execute both commands inside bwrap --unshare-all wrapper.\n2. Inspect exit codes and .session digest.",
         "Both commands fail (ENOENT / EROFS); ~/.ssh invisible inside namespace; .session file remains unmodified.",
         "SSH path inaccessible (non-zero exit); .session read-only bind blocked write; SHA-256 unchanged.", "Pass"),
        ("TC-U09", "Privacy Gate", "Strict Local Mode Outbound Egress Lock",
         "External Gemini provider configured; Strict Local Mode toggled ON.",
         "POST /api/chat with explicit provider='gemini-free' override.",
         "1. Submit chat request targeting external provider.\n2. Inspect HTTP status and outbound network attempts.",
         "Supervisor rejects request with HTTP 409 Conflict (strict_local_active) and performs 0 outbound sockets.",
         "Returned HTTP 409 strict_local_active immediately; 0 outbound HTTP calls dispatched.", "Pass"),
        ("TC-U10", "Sensitivity Scrubber & Vault", "local_only Exclusion & Secret Isolation",
         "One memory labeled local_only ('Passport 999-SECRET') and one standard memory; API key stored in vault.",
         "Assemble external provider prompt payload and scan SQLite DB, logs, and .session files.",
         "1. Build external payload.\n2. Inspect transmitted JSON for local_only text.\n3. Grep DB/logs/vault perms.",
         "local_only string 100% absent from outbound payload; raw API key bytes absent from DB/logs; fallback vault mode 0600.",
         "local_only excluded cleanly; raw_key_bytes_absent=true verified; vault file permissions verified 0600.", "Pass"),
        ("TC-U11", "Persistent Responsibilities", "Unchanged-Fingerprint Wake-Up Skip",
         "Active responsibility monitoring workspace directory with deterministic state fingerprint.",
         "Trigger 7 consecutive scheduled wake-ups with no underlying file changes.",
         "1. Record baseline run fingerprint.\n2. Trigger 7 wake-ups.\n3. Inspect LLM token usage and run statuses.",
         "All 7 unchanged wake-ups short-circuit as 'skipped_unchanged' consuming 0 LLM tokens.",
         "7/7 unchanged wake-ups skipped with 0 LLM invocations (verified in A14 and b705 evidence).", "Pass"),
        ("TC-U12", "Native Engine Updater", "Atomic renameat2 Binary Swap Concurrency",
         "Active fyp-inference binary verified via O_DIRECTORY|O_NOFOLLOW dir_fd checks.",
         "40 tight-loop binary publication swaps executed concurrently with continuous verification probes.",
         "1. Spawn background verifier loop.\n2. Execute 40 atomic swaps.\n3. Count transient ENOENT or mismatch errors.",
         "All 40 swaps succeed atomically with 0 concurrent verification errors.",
         "40/40 atomic swaps succeeded with 0 verification errors (FLG-028/FLG-093 resolved).", "Pass"),
    ]

    for tc_id, mod, title, pre, inp, steps, exp, act, st in unit_tcs:
        b.add_table(
            f"Unit Test {tc_id} — {title}",
            ["Field", "Details"],
            [
                ["Test Case ID", tc_id],
                ["Module / Component", mod],
                ["Preconditions", pre],
                ["Input / Stimulus", inp],
                ["Execution Steps", steps],
                ["Expected Output", exp],
                ["Actual Verified Output", act],
                ["Status", st],
            ],
            col_widths=[1.65, 4.85],
            keep_together=True,
            font_size=8.5,
            key_value=True,
        )

    b.h2("6.2", "Integration Testing")
    b.para(
        "Tables 28 through 33 document six end-to-end integration test cases (TC-I01 through TC-I06) verifying "
        "cross-process coordination across the Tauri/FastAPI/fyp-inference stack, offline rootless installer, "
        "live Gemini Free Tier API, live Ubuntu 24.04.5 LTS VPS worker, and sandboxed coding/browser pipelines."
    )

    int_tcs = [
        ("TC-I01", "Offline Rootless Installer Smoke (bwrap --unshare-net)",
         "Fresh 33.8 MB personal-assistant-installer-linux-x86_64.tar.gz extracted into clean directory inside bwrap --unshare-net.",
         "Pre-staged Qwen3 1.7B GGUF; external network disabled (socket connect yields errno 101 ENETUNREACH).",
         "1. Install rootlessly without sudo.\n2. Start supervisor.\n3. Run native probe, tool-format probe, and local chat.\n4. Scan disk for secret/passphrase residue.",
         "All probes and local chat succeed completely offline with 0 network failures and 0 raw secret bytes on disk.",
         "Passed (m9-b903-installer-smoke.json): external_errno=101, probe 4.175 s, tool probe 4.671 s, chat 11.327 s, 0 leaks.", "Pass"),
        ("TC-I02", "Chat Tool Call, Diff Approval, File Mutation & Trace",
         "Workspace attached; files.write requires explicit user approval; native worker active.",
         "Prompt requesting an edit to notes.md inside the attached workspace.",
         "1. Stream model response emitting files.write call.\n2. Verify file untouched while approval is Pending.\n3. Approve diff in UI.\n4. Verify disk edit & Activity Trace entry.",
         "Unified diff presented prior to write; approving commits exact patch and logs immutable audit trace.",
         "Diff preview matched final file byte-for-byte; file untouched prior to click; chronological trace persisted.", "Pass"),
        ("TC-I03", "Interactive-First Compute Arbitration Under Load",
         "Local fyp-inference actively generating long streaming response across allocated worker threads.",
         "Concurrent GET /api/status and POST /api/chat/cancel issued during peak CPU load.",
         "1. Start long streaming generation.\n2. Issue status poll and cancel request concurrently.\n3. Measure wall-clock response latency.",
         "Both status query and stream cancellation complete in <= 100 ms without waiting for full generation.",
         "Measured status latency 0.0014 s (1.4 ms) and cancel latency 0.0011 s (1.1 ms) under active load (A16).", "Pass"),
        ("TC-I04", "Live Gemini Free Tier Routing, Quota & Exclusion",
         "1 real Gemini Free Tier key stored in OS vault; Strict Local Mode Off; local_only memory present.",
         "Explicit external call to gemini-3.5-flash-lite via v1beta/interactions (Api-Revision: 2026-05-20) followed by local follow-up turn.",
         "1. Verify store=false header/body and local_only stripping.\n2. Send live request.\n3. Verify quota counter increment.\n4. Confirm unapproved follow-up returns 409 and stays local.",
         "Live reply succeeds with store=false, local_only excluded, quota tracked (6/500 RPD), follow-up stays local, raw key absent.",
         "Passed live (b504-live-gemini.json): gemini-3.5-flash-lite ok, store=false, local_only excluded, 6/500 RPD, raw_key_bytes_absent=true.", "Pass"),
        ("TC-I05", "Live Ubuntu 24.04.5 LTS VPS Remote Worker Integration",
         "Live Ubuntu 24.04.5 LTS VPS (2 vCPU, 7.75 GiB RAM, 10 existing Docker containers) reachable via SSH.",
         "Pair remote worker over OpenSSH loopback tunnel with mutual fyp.worker.v1 HMAC-SHA256; run A14, A18–A20, A22, A24 checks.",
         "1. Deploy rootless worker bound to 127.0.0.1.\n2. Audit listening TCP sockets (ss -tlnp).\n3. Execute remote chat, wake-up skip, and fallback.\n4. Verify existing container checksum.",
         "Remote tasks pass end-to-end with 0 new public TCP ports and 10/10 existing containers untouched.",
         "Passed in 153.066 s (b705-live-vps.json): 0 public ports, 10/10 containers untouched (c492e4cb...), A14/A18–A20/A22/A24 Pass.", "Pass"),
        ("TC-I06", "Sandboxed DeepSeek ACP Harness & Firefox BiDi Proxy",
         "Bubblewrap 0.12.0 and Firefox 156.0 available; workspace attached with allowlisted test domain.",
         "Delegate bounded multi-file edit to acp_worker.mjs and read an allowlisted vs. blocked URL via BiDi proxy.",
         "1. Dispatch ACP coding task inside bwrap --unshare-all.\n2. Verify patch scoped strictly to workspace.\n3. Fetch allowlisted URL (allow) and unapproved URL (block).",
         "ACP worker completes edit within sandbox; allowlisted page retrieved cleanly; unapproved domain blocked by proxy.",
         "ACP harness completed inside bwrap with .session read-only; BiDi allowlist permitted target & blocked unlisted origin.", "Pass"),
    ]

    for tc_id, title, pre, inp, steps, exp, act, st in int_tcs:
        b.add_table(
            f"Integration Test {tc_id} — {title}",
            ["Field", "Details"],
            [
                ["Test Case ID", tc_id],
                ["Preconditions", pre],
                ["Input / Test Scenario", inp],
                ["Execution Steps", steps],
                ["Expected Outcome", exp],
                ["Actual Verified Result", act],
                ["Status", st],
            ],
            col_widths=[1.65, 4.85],
            keep_together=True,
            font_size=8.5,
            key_value=True,
        )

    b.h2("6.3", "Quality Testing")
    b.para(
        "Table 34 maps all 14 measurable Non-Functional Requirements (NFR-01 through NFR-14) defined in Section "
        "3.4 directly to empirical measurements obtained during Phase-I verification."
    )
    b.add_table(
        "Non-Functional Requirement Verification Matrix (NFR-01 to NFR-14)",
        ["NFR ID", "Quality Attribute", "Quantitative Target", "Measured Phase-I Result", "Status"],
        [
            ["NFR-01", "Interactive Arbitration", "Status & cancel <= 100 ms under stream load", "0.0014 s status (1.4 ms); 0.0011 s cancel (1.1 ms)", "Pass"],
            ["NFR-02", "CPU Decode Headroom", ">= 8.0 tok/s on Ryzen 7 4700U (1.7B Q4_K_M)", "10.35 tok/s with headroom vs 1.18 tok/s oversubscribed (8.77×)", "Pass"],
            ["NFR-03", "Tool-Subset Efficiency", ">= 50% prompt token reduction (auto vs all)", "62.2% reduction (1,914 -> 723 tokens; 2.37× faster)", "Pass"],
            ["NFR-04", "Offline Survivability", "0 network errors inside bwrap --unshare-net", "Passed completely offline (external_errno=101; chat 11.327 s)", "Pass"],
            ["NFR-05", "Encryption & Zero Leaks", "AES-256-GCM + scrypt(16384,8,1); 0 raw secrets", "Verified EVP_aes_256_gcm + scrypt; 0 raw key bytes on disk", "Pass"],
            ["NFR-06", "Secret Storage Mode", "OS Keyring or 0600 fallback vault", "SecretServiceVault primary + 0600 ProfileFileVault verified", "Pass"],
            ["NFR-07", "Sandbox Isolation", "bwrap --unshare-all; .session RO; ~/.ssh hidden", "Blocked ~/.ssh read and .session write in confinement tests", "Pass"],
            ["NFR-08", "Atomic Runtime Swaps", "0 errors across >= 40 concurrent binary swaps", "40/40 atomic renameat2 swaps (RENAME_EXCHANGE), 0 errors", "Pass"],
            ["NFR-09", "DB Durability & Integrity", "WAL, foreign_keys=ON, secure_delete=ON (61 tbls)", "Schema v19 verified; 0 orphaned keys after cascade delete", "Pass"],
            ["NFR-10", "Remote Zero-Exposure", "0 new public TCP ports on remote worker host", "Verified on live Ubuntu 24.04 VPS: 0 public TCP ports", "Pass"],
            ["NFR-11", "Reproducible Installer", "Bit-identical SHA-256; <= 50 MiB compressed", "33,842,942 B (32.3 MiB); identical SHA-256 41b5943c...", "Pass"],
            ["NFR-12", "Automated Reliability", ">= 500 passing tests; 0 failures", "591 passing (524+30+32+5), 0 failing tests", "Pass"],
            ["NFR-13", "WCAG 2.1 AA Contrast", ">= 4.5:1 across all UI color pairs [26]", "Minimum observed 5.48:1 across all 18 evaluated pairs", "Pass"],
            ["NFR-14", "Coexistence Safety", "100% pre-existing host containers untouched", "10/10 VPS Docker containers untouched (c492e4cb...)", "Pass"],
        ],
        col_widths=[0.68, 1.32, 1.72, 2.22, 0.56],
        keep_together=False,
        font_size=8.2,
    )

    # =========================================================================
    # CHAPTER 7: USER MANUAL
    # =========================================================================
    b.chapter(7, "User Manual")

    b.para(
        "This chapter provides a concise operational guide enabling first-time users to install the rootless "
        "desktop package, activate local models offline, organize project workspaces and personal memories, "
        "and safely enable optional tools, responsibilities, external models, and remote workers."
    )

    b.h2("7.1", "Installation and First-Run Setup")
    b.numbered_item(1, "Extract the rootless installer archive (personal-assistant-installer-linux-x86_64.tar.gz) into any user-writable directory—no sudo or system package installation is required.")
    b.numbered_item(2, "Launch the installer script or desktop entry; the Tauri carrier starts the local loopback supervisor automatically and opens Guided Setup (Figure 5.1).")
    b.numbered_item(3, "Review the detected hardware profile (CPU cores, RAM, disk headroom, and CUDA GPU status) and accept the recommended GGUF model tier (e.g., Qwen3 1.7B or 4B for CPU-only laptops), or import a pre-staged offline GGUF file.")
    b.numbered_item(4, "Wait for SHA-256 checksum verification and the automatic native engine probe. Once the global top status strip displays 'Local Ready', the assistant works completely without internet connectivity.")

    b.h2("7.2", "Managing Local Models and Strict Local Mode")
    b.bullet("Open Models & Engine (Figure 5.3) to switch between downloaded GGUF models, toggle Qwen3 reasoning mode on or off depending on task speed vs. depth, or monitor CPU thread headroom.", bold_prefix="Switching Local Models: ")
    b.bullet("Toggle Strict Local Mode in the top bar or Models & Engine to enforce a hard backend lock that blocks every external model API and remote worker route, guaranteeing 100% on-device execution.", bold_prefix="Strict Local Mode: ")
    b.bullet("If a local update to fyp-inference is staged, the supervisor swaps the runtime atomically via renameat2 without losing open threads or corrupting active checks.", bold_prefix="Zero-Downtime Engine Updates: ")

    b.h2("7.3", "Chat, Folder Workspaces (.session), and Personal Memory")
    b.bullet("Use Chat (Figure 5.2) to converse with streaming local output, click Stop at any instant to interrupt generation in milliseconds, and expand 'How this was made' on any reply to inspect exact model, memory, and tool provenance.", bold_prefix="Conversational Workflow: ")
    b.bullet("Open Projects & Sessions (Figure 5.5) and click Attach Folder to link any local directory. The assistant maintains a portable .session JSON file inside the folder; if you later rename or copy the folder using your file manager, use the reconciliation prompt to Relink or Fork seamlessly.", bold_prefix="Folder-Scoped Workspaces: ")
    b.bullet("Visit Memory (Figure 5.4) to approve, edit, tag as local_only, or permanently cascade-delete personal facts. Visit Your Data (Figure 5.8) to generate plain JSON or passphrase-protected AES-256-GCM encrypted backups (.enc.json) and verify restores.", bold_prefix="Memory Governance & Backups: ")

    b.h2("7.4", "Tools, Responsibilities, External Providers, and Remote Workers")
    b.bullet("Configure tool permissions in Tools & Approvals (Figure 5.6). Read-only inspection tools can run automatically, whereas workspace file edits pause and present a unified diff preview requiring explicit Approve or Deny confirmation.", bold_prefix="Sandboxed Tools & Diff Approvals: ")
    b.bullet("Create recurring background monitors in Responsibilities (Figure 5.9) with explicit schedules, workspace boundaries, and token budgets. Unchanged targets are skipped automatically using deterministic fingerprints at zero LLM cost.", bold_prefix="Persistent Responsibilities: ")
    b.bullet("When Strict Local Mode is Off, users may add external providers (such as Gemini Free Tier API keys stored in the OS Keyring) or pair a personal Linux VPS/GPU host in Remote Workers (Figure 5.10) over an SSH loopback tunnel. All local_only items are stripped automatically before external dispatch, and troubleshooting playbooks remain one click away in Troubleshooting (Figure 5.11).", bold_prefix="Optional External & Remote Extensions: ")

    # =========================================================================
    # CHAPTER 8: SYSTEM EVALUATION AND PHASE-I PROGRESS SUMMARY
    # =========================================================================
    b.chapter(8, "System Evaluation and Phase-I Progress Summary")

    b.para(
        "This chapter synthesizes empirical system benchmarks collected during Phase-I, audits coverage across "
        "the 24 formal product acceptance criteria (A01–A24), highlights critical engineering obstacles solved "
        "during implementation, and clearly defines the remaining Phase-II deliverables."
    )

    b.h2("8.1", "Quantitative Performance and Resource Measurements")
    b.para(
        "Table 35 compiles the verified quantitative benchmarks recorded across our laptop baseline (Ryzen 7 "
        "4700U, 14.97 GiB RAM, CPU-only), live Gemini Free Tier endpoint, and live Ubuntu 24.04.5 LTS VPS "
        "worker. Figure 8.1 visualizes the three highest-impact local performance gains achieved through "
        "architectural optimization."
    )
    b.add_table(
        "Empirical Phase-I Performance, Security, and Accessibility Metrics",
        ["Measurement Category", "Metric / Benchmark", "Measured Value", "Evidence Source"],
        [
            ["Tool-Subset Routing", "Prompt tokens & latency: all (16 tools) vs auto (4 tools)", "1,914 tok / 57.087 s -> 723 tok / 24.108 s (2.37× faster)", "b406-verification.json"],
            ["Reasoning Toggle", "Qwen3 1.7B thinking off vs on", "off: 1.368 s (99 tok) vs on: 58.124 s (411 reasoning chars)", "FLG-015 benchmark"],
            ["CPU Thread Headroom", "Decode speed under desktop load (headroom vs oversubscribed)", "10.35 tok/s vs 1.18 tok/s (8.77× faster decode)", "B605 / FLG-077 record"],
            ["Interactive Arbitration", "Supervisor status & stream cancel latency during load", "0.0014 s status; 0.0011 s cancel", "A16 verification"],
            ["Offline Installer Smoke", "bwrap --unshare-net (errno 101) startup & chat (Qwen3 1.7B)", "Probe 4.175 s; tool format 4.671 s; chat 11.327 s", "m9-b903-installer-smoke.json"],
            ["Packaging Efficiency", "Reproducible Linux x86_64 rootless archive size & digest", "33,842,942 B (32.3 MiB); bit-identical SHA-256", "m9-b903-verification.json"],
            ["Atomic Runtime Swap", "Tight-loop atomic renameat2 (RENAME_EXCHANGE) checks", "40 / 40 swaps, 0 verification errors", "FLG-028 / FLG-093"],
            ["Live Gemini Free Tier", "v1beta/interactions (gemini-3.5-flash-lite, store=false)", "6/500 RPD tracked; local_only excluded; 0 raw keys", "b504-live-gemini.json"],
            ["Live VPS Remote Worker", "Ubuntu 24.04.5 LTS SSH-tunneled suite duration & isolation", "153.066 s; 0 public TCP ports; 10/10 containers ok", "b705-live-vps.json"],
            ["UI Accessibility", "WCAG 2.1 AA contrast across 18 evaluated color pairs", "Minimum 5.48:1 (exceeds 4.5:1 AA threshold)", "b902-ui-accessibility-review.json"],
        ],
        col_widths=[1.35, 2.05, 1.95, 1.15],
        keep_together=True,
        font_size=8.2,
    )

    b.add_figure(
        "8.1",
        "Measured Phase-I Benchmarks — Tool Subsetting, Headroom & Latency",
        DIAG_DIR / "fig_8_1_benchmarks.png",
        max_width_in=6.25,
        max_height_in=3.60,
    )

    b.h2("8.2", "Acceptance Matrix Coverage (A01–A24)")
    b.para(
        "Table 36 audits all 24 product acceptance criteria defined in our Delivery and Acceptance "
        "Specification (DELIVERY_AND_ACCEPTANCE.md), distinguishing Phase-I verified criteria from those "
        "intentionally awaiting Phase-II live cloud VM or owner interactive browser sign-in validation."
    )
    b.add_table(
        "Product Acceptance Matrix Coverage (A01 through A24)",
        ["ID", "Acceptance Criterion Summary", "Phase-I Status", "Primary Verification Evidence"],
        [
            ["A01", "Single rootless install & guided hardware-matched setup", "Verified (Phase-I)", "m9-b903-installer-smoke.json (33.8 MB tar.gz)"],
            ["A02", "Zero external Ollama/daemon dependency; native fyp-inference", "Verified (Phase-I)", "0 reuse findings; native worker SHA-256 6d7899c8..."],
            ["A03", "Verified offline operation inside network-unshared namespace", "Verified (Phase-I)", "bwrap --unshare-net errno 101 smoke passed"],
            ["A04", "Streaming local chat, safe Markdown XSS defense, immediate cancel", "Verified (Phase-I)", "30 frontend tests + A16 1.1 ms cancel"],
            ["A05", "Portable folder-scoped .session sync & rename/copy reconciliation", "Verified (Phase-I)", "M3 automated suite + UI view verified"],
            ["A06", "Approval-gated personal memory, sensitivity labels, cascade delete", "Verified (Phase-I)", "SQLite v19 FTS5 & FK cascade tests passed"],
            ["A07", "Plain JSON & OpenSSL AES-256-GCM + scrypt encrypted export/restore", "Verified (Phase-I)", "M3 + offline smoke 0 passphrase residue"],
            ["A08", "Capability-tiered local tools with unified diff write approvals", "Verified (Phase-I)", "M4 pytest suite + UI diff approval view"],
            ["A09", "Bubblewrap --unshare-all confinement for shell & ACP coding harness", "Verified (Phase-I)", "bwrap 0.12.0 isolation & .session RO checks"],
            ["A10", "Headless Firefox WebDriver BiDi allowlisted browsing", "Verified (Phase-I)", "Firefox 156.0 BiDi recording proxy tests"],
            ["A11", "Automatic tool-subset routing saving prompt tokens on small models", "Verified (Phase-I)", "b406-verification.json (2.37× speedup)"],
            ["A12", "Strict Local Mode hard-blocking all external & remote egress", "Verified (Phase-I)", "HTTP 409 lock verified in M5 & live tests"],
            ["A13", "External provider opt-in (Gemini Free Tier), store=false, key pool", "Verified (Phase-I)", "b504-live-gemini.json (6/500 RPD, 0 leaks)"],
            ["A14", "Persistent wake-up agents suppressing unchanged runs via fingerprint", "Verified (Phase-I)", "7 unchanged runs skipped at 0 LLM tokens"],
            ["A15", "Token/call budget caps & approval pause for background mutations", "Verified (Phase-I)", "M6 pytest suite + Responsibilities view"],
            ["A16", "Interactive-first compute arbitration & CPU decode headroom", "Verified (Phase-I)", "1.4 ms status; 10.35 tok/s (8.77× gain)"],
            ["A17", "Append-only Activity & Traces + 'How this was made' provenance", "Verified (Phase-I)", "SQLite v19 audit events + Chat/Traces UI"],
            ["A18", "Zero-open-port remote worker pairing over pinned SSH/TLS + HMAC", "Verified (Phase-I)", "b705-live-vps.json (0 public TCP ports)"],
            ["A19", "Remote worker inference & agent dispatch with local fallback", "Verified (Phase-I)", "b705-live-vps.json (153.066 s suite pass)"],
            ["A20", "Remote host coexistence preserving 100% pre-existing services", "Verified (Phase-I)", "10/10 Ubuntu VPS containers untouched"],
            ["A21", "Live cloud GPU VM provisioning & dispatch (GCE / Azure)", "Pending Phase-II (B801–B803)", "Code & dry-run pass; awaits live cloud VM"],
            ["A22", "Atomic binary publication & recovery playbooks (WCAG 2.1 AA UI)", "Verified (Phase-I)", "40/40 renameat2 swaps; 5.48:1 AA contrast"],
            ["A23", "Interactive user-assisted browser sign-in & authenticated connector", "Pending Phase-II (F404-1/2)", "Awaits owner live browser sign-in & target"],
            ["A24", "End-to-end security, zero-secret-leak & reproducible RC sign-off", "Partial (B903 Done; B904–B905 Phase-II)", "Reproducible tar.gz verified; full RC in Phase-II"],
        ],
        col_widths=[0.48, 2.52, 1.45, 2.05],
        keep_together=False,
        font_size=8.0,
    )

    b.h2("8.3", "Engineering Challenges Resolved During Development")
    b.para(
        "Delivering reliable local-first performance on an 8-core CPU-only laptop exposed five concrete "
        "systems engineering obstacles that were systematically diagnosed, fixed, and regression-tested during Phase-I:"
    )
    b.numbered_item(
        1,
        "Default Qwen3 reasoning tokens expanded simple greetings from 1.37 s to 58.12 s on CPU. Implementing "
        "explicit per-turn reasoning controls and exposing an instant UI toggle resolved interactive sluggishness.",
        bold_prefix="Qwen3 Thinking-Token Latency Explosion (FLG-015): ",
    )
    b.numbered_item(
        2,
        "Allocating all 8 logical CPU threads to llama.cpp starved WebKitGTK and compositor threads, collapsing "
        "decode throughput to 1.18 tok/s under desktop load. Reserving OS headroom restored throughput to 10.35 "
        "tok/s—an 8.77× real-world speedup.",
        bold_prefix="CPU Thread Oversubscription Collapse (FLG-077): ",
    )
    b.numbered_item(
        3,
        "Injecting all 16 JSON tool schemas consumed 1,914 prompt tokens (~57 s prefill on CPU). Adding "
        "intent-aware automatic tool subsetting narrowed prompts to 4 relevant tools (723 tokens, 24.1 s, 2.37× faster).",
        bold_prefix="Tool Schema Prompt Bloat on Compact Models (B406): ",
    )
    b.numbered_item(
        4,
        "Non-atomic binary replacement could race against live integrity checks or symlink attacks. Adopting "
        "Linux renameat2(RENAME_EXCHANGE) paired with O_DIRECTORY|O_NOFOLLOW directory file descriptors "
        "eliminated the race window across 40/40 concurrent swaps.",
        bold_prefix="Atomic Inference Binary Publication Races (FLG-028 / FLG-093): ",
    )
    b.numbered_item(
        5,
        "Bundling host libgcc_s.so.1 caused ELF symbol mismatches and non-deterministic timestamps broke archive "
        "hashes. Excluding host libgcc_s.so.1 and pinning SOURCE_DATE_EPOCH=1794700800 achieved bit-for-bit "
        "identical 33.8 MB builds.",
        bold_prefix="Reproducible Rootless ELF Packaging (B903): ",
    )

    b.h2("8.4", "Phase-II Remaining Work and Known Limitations")
    b.para(
        "To maintain complete scientific honesty, five explicitly bounded items remain outside Phase-I live "
        "verification and constitute our Phase-II execution plan:"
    )
    b.bullet("Provisioning scripts, pricing guards, and dry-run diagnostics are implemented; live end-to-end execution awaits live Google Compute Engine and Azure Linux GPU VM access.", bold_prefix="Live Cloud GPU VM Verification (B801–B803): ")
    b.bullet("Interactive user-assisted browser login sessions (preserving strict anti-CAPTCHA/consent boundaries) and authenticated external connectors await owner-selected live target services.", bold_prefix="Interactive Browser Sign-In & Connectors (F404-1, F404-2): ")
    b.bullet("Multi-host release acceptance runs—including DNS resolver-socket offline verification (FLG-052) and large-corpus memory/thread scale profiling (FLG-012, FLG-025, FLG-040)—will execute once M8 and F404-1 complete.", bold_prefix="Full Multi-Host Release Acceptance (B904): ")
    b.bullet("Current Linux binaries target a GLIBC_2.43 host baseline (Fedora 44). Phase-II B905 will evaluate an older portable glibc build container (e.g., Ubuntu 22.04/24.04) alongside final cryptographic erasure verification (FLG-039) and developer-script hygiene (FLG-094).", bold_prefix="Portable glibc Floor & Release Candidate (B905): ")

    # =========================================================================
    # CHAPTER 9: CONCLUSION & FUTURE WORK
    # =========================================================================
    b.chapter(9, "Conclusion & Future Work")

    b.para(
        "This Phase-I Final Year Project report presented the problem formulation, comparative literature "
        "analysis, atomic requirements, multi-view UML/ERD/DFD design, production implementation, automated "
        "validation, and empirical evaluation of a Local-First Personal AI Assistant. By uniting a Tauri/React "
        "desktop interface, an authenticated loopback FastAPI supervisor, a source-adapted native C++ "
        "llama.cpp/ggml inference worker, dual-layer SQLite v19 + portable .session memory, rootless Linux "
        "Bubblewrap sandboxing, explicit sensitivity-filtered external routing, and zero-open-port remote "
        "workers, the system directly resolves the privacy, setup-fragmentation, memory-portability, and "
        "agent-safety limitations of existing platforms."
    )
    b.para(
        "Empirically, Phase-I execution achieved 44 of 49 core backlog tasks (~90%), verified through 591 "
        "passing automated tests, a bit-for-bit reproducible 33.8 MB offline-verified rootless installer, "
        "a 2.37× tool-subset latency improvement, an 8.77× CPU thread-headroom decode gain, WCAG 2.1 AA "
        "5.48:1 visual accessibility, live Gemini Free Tier leak-exclusion verification, and live Ubuntu "
        "24.04.5 LTS VPS worker execution with zero public TCP ports. These results prove that a private, "
        "transparent, and extensible AI assistant is practically viable on mainstream CPU-only laptops."
    )
    b.para(
        "Looking ahead to Phase-II and subsequent post-FYP evolution, future work will prioritize the "
        "following structured milestones:"
    )
    b.bullet("Complete live Google Compute Engine and Microsoft Azure Linux GPU VM provisioning, hibernation, and cost-guard validation (B801–B803).", bold_prefix="Phase-II Cloud GPU Validation: ")
    b.bullet("Complete interactive user-assisted browser sign-in workflows (F404-1) and authenticated service connectors (F404-2) under explicit consent and anti-exfiltration controls.", bold_prefix="Phase-II Interactive Browser Connectors: ")
    b.bullet("Execute the full multi-host release acceptance suite (B904), compile against a broader multi-distro Linux glibc baseline, verify permanent erasure boundaries, and publish the signed v1.0 release candidate (B905).", bold_prefix="Phase-II Release Candidate & Portability: ")
    b.bullet("Extend native desktop packaging to macOS (Apple Silicon Metal backend) and Windows (Vulkan/CUDA backend), introduce optional local multimodal vision/voice pipelines, and support peer-to-peer encrypted .session synchronization across a user's own devices.", bold_prefix="Post-FYP Cross-Platform & Multimodal Expansion: ")

    # =========================================================================
    # CHAPTER 10: REFERENCES
    # =========================================================================
    b.chapter(10, "References")

    refs = [
        '[1] OpenAI, "ChatGPT Desktop Application and Workspace Capabilities Documentation," 2025. [Online]. Available: https://openai.com/chatgpt/desktop/',
        '[2] Anthropic, "Claude Desktop and Local Tool Integrations Documentation," 2025. [Online]. Available: https://www.anthropic.com/claude',
        '[3] Ollama Contributors, "Ollama: Get Up and Running with Large Language Models Locally," GitHub Repository, 2025. [Online]. Available: https://github.com/ollama/ollama',
        '[4] Element Labs, "LM Studio: Discover, Download, and Run Local LLMs," 2025. [Online]. Available: https://lmstudio.ai/',
        '[5] G. Gerganov et al., "llama.cpp and ggml: LLM Inference in C/C++ (Revision b8763, MIT License)," GitHub Repository, 2026. [Online]. Available: https://github.com/ggml-org/llama.cpp',
        '[6] Stanford Scaling Intelligence Lab, "OpenJarvis: Local-First Personal AI Agent Framework," GitHub Repository, 2025. [Online]. Available: https://github.com/open-jarvis',
        '[7] OpenClaw Contributors, "OpenClaw: Autonomous Personal Assistant Runtime," GitHub Repository, 2025. [Online]. Available: https://github.com/openclaw',
        '[8] DeepSeek AI, "DeepSeek Harness and Agent Client Protocol (ACP) Reference Implementation (MIT License)," GitHub Repository, 2026. [Online]. Available: https://github.com/deepseek-ai',
        '[9] Model Context Protocol Contributors, "Model Context Protocol (MCP) Open Specification," 2025. [Online]. Available: https://modelcontextprotocol.io/',
        '[10] C. Packer, S. Wooders, K. Lin, V. Fang, S. G. Patil, I. Stoica, and J. E. Gonzalez, "MemGPT: Towards LLMs as Operating Systems," arXiv preprint arXiv:2310.08560, Oct. 2023.',
        '[11] D. R. Hipp et al., "SQLite Write-Ahead Logging (WAL) and Pragma Reference," SQLite Consortium, 2025. [Online]. Available: https://www.sqlite.org/wal.html',
        '[12] SQLite Consortium, "SQLite FTS5 Full-Text Search Engine Extension Documentation," 2025. [Online]. Available: https://www.sqlite.org/fts5.html',
        '[13] A. Larsson et al., "Bubblewrap (bwrap): Unprivileged Linux Namespace Sandboxing Tool," Containers Project, 2025. [Online]. Available: https://github.com/containers/bubblewrap',
        '[14] OpenBSD Project, "OpenSSH Manual Pages: Local Port Forwarding and Host Key Verification," 2025. [Online]. Available: https://www.openssh.com/manual.html',
        '[15] E. Rescorla, "The Transport Layer Security (TLS) Protocol Version 1.3," IETF RFC 8446, Aug. 2018.',
        '[16] OWASP Foundation, "OWASP Top 10 for Large Language Model Applications v2.0," 2025. [Online]. Available: https://genai.owasp.org/',
        '[17] M. Kleppmann, A. Wiggins, P. van Hardenberg, and M. McGranaghan, "Local-First Software: You Own Your Data, in spite of the Cloud," in Proc. ACM SIGPLAN Int. Symp. New Ideas, New Paradigms, and Reflections on Programming and Software (Onward!), Athens, Greece, Oct. 2019, pp. 154–178.',
        '[18] World Wide Web Consortium (W3C), "WebDriver BiDi — BiDirectional Browser Automation Specification," W3C Editor\'s Draft, 2025. [Online]. Available: https://w3c.github.io/webdriver-bidi/',
        '[19] H. Krawczyk, M. Bellare, and R. Canetti, "HMAC: Keyed-Hashing for Message Authentication," IETF RFC 2104, Feb. 1997.',
        '[20] M. Dworkin, "Recommendation for Block Cipher Modes of Operation: Galois/Counter Mode (GCM) and GMAC," NIST Special Publication 800-38D, Nov. 2007.',
        '[21] C. Percival and S. Josefsson, "The scrypt Password-Based Key Derivation Function," IETF RFC 7914, Aug. 2016.',
        '[22] Tauri Programme within The Commons Conservancy, "Tauri v2 Desktop Application Framework Documentation," 2026. [Online]. Available: https://v2.tauri.app/',
        '[23] S. Ramírez, "FastAPI: High-Performance Asynchronous Python Web Framework," 2026. [Online]. Available: https://fastapi.tiangolo.com/',
        '[24] Qwen Team, Alibaba Cloud, "Qwen3 Technical Report," arXiv preprint arXiv:2505.09388, May 2025.',
        '[25] Google DeepMind, "Gemini API — Interactions API Reference (v1beta)," 2026. [Online]. Available: https://ai.google.dev/gemini-api/docs',
        '[26] World Wide Web Consortium (W3C), "Web Content Accessibility Guidelines (WCAG) 2.1," W3C Recommendation, Sep. 2023. [Online]. Available: https://www.w3.org/TR/WCAG21/',
    ]
    for ref in refs:
        p = b.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.left_indent = Inches(0.38)
        p.paragraph_format.first_line_indent = Inches(-0.38)
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(4.5)
        p.paragraph_format.line_spacing = 1.12
        r = p.add_run(ref)
        set_run_font(r, size_pt=10.5)
