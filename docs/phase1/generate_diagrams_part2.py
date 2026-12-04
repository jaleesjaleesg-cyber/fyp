"""Generate crisp Chapter 4 System Design diagrams (Architecture, ERD, Class, Sequence, Activity, DFDs)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_diagrams_part1 import (
    AMBER, AMBER_BG, BORDER, CRIMSON, CRIMSON_BG, FONT, MONO, MUTED,
    NAVY, NAVY_BG, SAGE, SAGE_BG, SLATE, SLATE_BG, TEXT,
    box, esc, label_pill, line, multiline_text, render_svg, svg_wrap,
)


def poly_path(pts: list[tuple[float, float]], stroke: str = SLATE, width: float = 1.4,
              dashed: bool = False, marker_end: str = "") -> str:
    d = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in pts)
    dash = ' stroke-dasharray="5,4"' if dashed else ""
    me = f' marker-end="url(#{marker_end})"' if marker_end else ""
    return f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{width}"{dash}{me}/>'


# ---------------------------------------------------------------------------
# Figure 4.1: Layered System Architecture Diagram (7 Layers)
# ---------------------------------------------------------------------------
def build_fig_4_1() -> tuple[str, int, int]:
    w, h = 980, 680
    parts = [
        f'<rect x="14" y="14" width="{w-28}" height="{h-28}" rx="8" fill="#ffffff" stroke="#cbd5e0" stroke-width="1.2"/>',
        # Layer 1: Desktop Presentation
        f'<rect x="28" y="28" width="924" height="76" rx="7" fill="{NAVY_BG}" stroke="{NAVY}" stroke-width="1.5"/>',
        multiline_text(490, 46, ["Layer 1: Desktop Presentation Layer (React 19.3 + TypeScript 7.0 + Vite 8.3 · WCAG 2.1 AA)"], size=12, weight="bold", fill=NAVY),
        box(42, 60, 142, 34, "Onboarding & Chat", fill="#ffffff", stroke=NAVY, title_size=10),
        box(194, 60, 142, 34, "Models & Providers", fill="#ffffff", stroke=NAVY, title_size=10),
        box(346, 60, 142, 34, "Memory & Projects", fill="#ffffff", stroke=NAVY, title_size=10),
        box(498, 60, 142, 34, "Tools & Activity", fill="#ffffff", stroke=NAVY, title_size=10),
        box(650, 60, 142, 34, "Responsibilities", fill="#ffffff", stroke=NAVY, title_size=10),
        box(802, 60, 136, 34, "Workers & Help", fill="#ffffff", stroke=NAVY, title_size=10),

        # Layer 2: Tauri Native Carrier
        f'<rect x="28" y="122" width="924" height="58" rx="7" fill="{SLATE_BG}" stroke="{SLATE}" stroke-width="1.5"/>',
        multiline_text(490, 141, ["Layer 2: Native Desktop Carrier & IPC Bridge (Tauri 2.12 / Rust 1.98 · WebKitGTK 4.1)"], size=12, weight="bold", fill=SLATE),
        multiline_text(490, 162, ["Spawns/attaches frozen supervisor · Per-launch bearer secret (0600 connection.json) · Authenticated loopback REST + WS · Background service toggle"], size=10, fill=TEXT),

        # Layer 3: Product Supervisor Control Plane
        f'<rect x="28" y="198" width="924" height="114" rx="7" fill="{SAGE_BG}" stroke="{SAGE}" stroke-width="1.5"/>',
        multiline_text(490, 216, ["Layer 3: Product Supervisor & Policy Control Plane (Python 3.11 + FastAPI 0.162 + Pydantic 2.14)"], size=12, weight="bold", fill=SAGE),
        box(42, 232, 168, 68, "Policy & Grants", ["Direct-user parser", "Strict-local boundary", "Turn/Agent grants"], fill="#ffffff", stroke=SAGE, title_size=10.5, sub_size=9.5),
        box(222, 232, 168, 68, "Conversations & Routing", ["Capability routing", "Tool subset (auto)", "Arbitrator (SIGUSR1)"], fill="#ffffff", stroke=SAGE, title_size=10.5, sub_size=9.5),
        box(402, 232, 168, 68, "Memory & Workspaces", ["FTS5 scope retrieval", "Fact extraction queue", ".session projector"], fill="#ffffff", stroke=SAGE, title_size=10.5, sub_size=9.5),
        box(582, 232, 168, 68, "Tool & ACP Gateway", ["Schema validation", "Changesets & undo", "Versioned skills"], fill="#ffffff", stroke=SAGE, title_size=10.5, sub_size=9.5),
        box(762, 232, 176, 68, "Agents & Orchestration", ["Responsibilities FSM", "Wakeups & A14 guard", "External & Workers"], fill="#ffffff", stroke=SAGE, title_size=10.5, sub_size=9.5),

        # Layer 4: Execution & Confinement Gateways (4 pillars)
        box(28, 336, 220, 130, "Layer 4A: Native Inference",
            ["Source-built fyp-inference", "llama.cpp / ggml (b8763)", "CPU headroom + CUDA sm_120", "Private inherited pipe IPC", "Atomic renameat2 publication"],
            fill=NAVY_BG, stroke=NAVY, title_size=11, sub_size=9.8),
        box(262, 336, 220, 130, "Layer 4B: OS Confinement",
            ["bubblewrap --unshare-all", "Read-only .session overlay", "Headless Firefox >= 128 BiDi", "Gated recording HTTP proxy", "Confined DeepSeek ACP worker"],
            fill=NAVY_BG, stroke=NAVY, title_size=11, sub_size=9.8),
        box(496, 336, 220, 130, "Layer 4C: External Providers",
            ["Gemini Interactions v1beta", "Anthropic Messages v1", "OpenAI-Compatible adapter", "DNS-pinned TLS 1.2+", "SHA-256 outbound manifest"],
            fill=AMBER_BG, stroke=AMBER, title_size=11, sub_size=9.8, dashed=True),
        box(730, 336, 222, 130, "Layer 4D: Remote Workers",
            ["fyp.worker.v1 mutual HMAC", "Pinned OpenSSH (0 open ports)", "Pinned TLS 1.2+ transport", "VPS (M7) · GCE/Azure (M8)", "Fencing tokens & cursor sync"],
            fill=AMBER_BG, stroke=AMBER, title_size=11, sub_size=9.8, dashed=True),

        # Layer 5: Canonical Persistence & Security Storage
        f'<rect x="28" y="492" width="924" height="106" rx="7" fill="{SLATE_BG}" stroke="{SLATE}" stroke-width="1.5"/>',
        multiline_text(490, 510, ["Layer 5: Canonical Persistence, Credentials & Portability Layer"], size=12, weight="bold", fill=SLATE),
        box(42, 526, 212, 60, "Canonical SQLite (v19)", ["WAL + secure_delete + FTS5", "61 tables · transactional outbox"], fill="#ffffff", stroke=SLATE, title_size=10.5, sub_size=9.5),
        box(268, 526, 212, 60, "Folder .session Projections", ["Compact UTF-8 JSON per folder", "Atomic temp+fsync+rename"], fill="#ffffff", stroke=SLATE, title_size=10.5, sub_size=9.5),
        box(494, 526, 212, 60, "Credential Vault (Opaque)", ["OS Secret Service Keyring", "0600 profile vault fallback"], fill="#ffffff", stroke=SLATE, title_size=10.5, sub_size=9.5),
        box(720, 526, 218, 60, "Models, Artifacts & Exports", ["Verified GGUF / OCI store", "Plain & AES-256-GCM exports"], fill="#ffffff", stroke=SLATE, title_size=10.5, sub_size=9.5),

        # Layer 6: Packaging & Verification footer bar
        f'<rect x="28" y="614" width="924" height="38" rx="6" fill="#f7faf8" stroke="{SAGE}" stroke-width="1.2"/>',
        multiline_text(490, 633, ["Release & Packaging Layer: Rootless POSIX Installer (install.sh) · Reproducible tar.gz · NOTICES/ · ELF ABI & Model Manifests · 591 Automated Tests"], size=10.2, weight="bold", fill=SAGE),

        # Vertical connectors
        line(490, 104, 490, 122, stroke=NAVY, marker_end="arrow", marker_start="arrow"),
        line(490, 180, 490, 198, stroke=SLATE, marker_end="arrow", marker_start="arrow"),
        line(138, 312, 138, 336, stroke=NAVY, marker_end="arrow"),
        line(372, 312, 372, 336, stroke=NAVY, marker_end="arrow"),
        line(606, 312, 606, 336, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        line(841, 312, 841, 336, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        line(138, 466, 138, 492, stroke=SLATE, marker_end="arrow"),
        line(372, 466, 372, 492, stroke=SLATE, marker_end="arrow"),
        line(606, 466, 606, 492, stroke=SLATE, marker_end="arrow"),
        line(841, 466, 841, 492, stroke=SLATE, marker_end="arrow"),
    ]
    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# Figure 4.2: Entity-Relationship Diagram (Canonical SQLite Schema v19)
# ---------------------------------------------------------------------------
def erd_entity(x: float, y: float, w: float, title: str, fields: list[str], hdr_fill: str = NAVY) -> tuple[str, float]:
    row_h = 16.5
    h = 26 + len(fields) * row_h + 6
    out = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="#ffffff" stroke="{hdr_fill}" stroke-width="1.4"/>',
        f'<path d="M {x} {y+5} Q {x} {y} {x+5} {y} L {x+w-5} {y} Q {x+w} {y} {x+w} {y+5} L {x+w} {y+24} L {x} {y+24} Z" fill="{hdr_fill}"/>',
        f'<text x="{x+w/2:.1f}" y="{y+16:.1f}" font-family="{FONT}" font-size="11" font-weight="bold" fill="#ffffff" text-anchor="middle">{esc(title)}</text>',
    ]
    cy = y + 38
    for f in fields:
        is_key = f.startswith("PK ") or f.startswith("FK ")
        out.append(f'<text x="{x+8:.1f}" y="{cy:.1f}" font-family="{MONO}" font-size="9.2" font-weight="{"bold" if is_key else "normal"}" fill="{TEXT}">{esc(f)}</text>')
        cy += row_h
    return "\n".join(out), h


def build_fig_4_2() -> tuple[str, int, int]:
    w, h = 1040, 720
    parts = [f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#fcfdfe" stroke="#cbd5e0"/>']

    # Row 1: Core Identity, Projects, Workspaces & Folders
    e1, _ = erd_entity(24, 26, 215, "users & machines", [
        "PK users.id (UUIDv7)",
        "PK machines.id",
        "FK machines.user_id",
        "   settings(key, value)",
    ], NAVY)
    e2, _ = erd_entity(274, 26, 225, "projects & workspaces", [
        "PK projects.id",
        "FK user_id -> users.id",
        "   root_path (UNIQUE)",
        "   privacy_policy, state",
        "   custom_exclusions_json",
    ], NAVY)
    e3, _ = erd_entity(534, 26, 225, "folders & projections", [
        "PK folders.id",
        "FK project_id -> projects",
        "FK parent_id -> folders",
        "   relative_path, status",
        "   projection_rev, status",
    ], SAGE)
    e4, _ = erd_entity(794, 26, 222, "sessions & details", [
        "PK sessions.id",
        "FK user_id, project_id",
        "   title, outcome, summary",
        "   execution_locations_json",
        "   session_folder_links(M:N)",
    ], SAGE)

    # Row 2: Conversations, Memory, Context Manifests, Events/Outbox
    e5, _ = erd_entity(24, 186, 215, "conversations & messages", [
        "PK conversations.id",
        "FK session_id (UNIQUE)",
        "PK messages.id",
        "FK conversation_id, grant_id",
        "   role, content, status",
        "   message_traces(config_sha)",
    ], NAVY)
    e6, _ = erd_entity(274, 186, 225, "memory_items & extractions", [
        "PK memory_items.id",
        "FK user_id, project_id",
        "   text, category, scope_type",
        "   status, trust, sensitivity",
        "FK supersedes_id -> self",
        "   memory_extractions(queue)",
    ], SAGE)
    e7, _ = erd_entity(534, 186, 225, "context_manifests & traces", [
        "PK context_manifests.id",
        "FK session_id, message_id",
        "   manifest_sha256, entries",
        "PK configurations.sha256",
        "   body_json (content-addr)",
        "   deletion_records(tombst.)",
    ], SLATE)
    e8, _ = erd_entity(794, 186, 222, "events, outbox & jobs", [
        "PK events.seq (AUTOINC)",
        "FK session_id, job_id",
        "   kind, data, machine_id",
        "PK event_consumers.id",
        "   cursor_seq (per-consumer)",
        "PK jobs.id (status, steps)",
    ], SLATE)

    # Row 3: Commands/Grants, Tools/Changesets/Customizations, External Providers, Responsibilities
    e9, _ = erd_entity(24, 376, 215, "commands & grants", [
        "PK commands.id",
        "   idempotency_key, sha256",
        "   source = 'direct_ui'",
        "PK grants.id",
        "FK command_id -> commands",
        "   capability, location",
        "   expires_at, revoked_at",
    ], CRIMSON)
    e10, _ = erd_entity(274, 376, 225, "tool_calls & changesets", [
        "PK tool_calls.id",
        "FK session_id, grant_id",
        "   tool, side_effect, status",
        "PK changesets.id",
        "   path, before/after_sha256",
        "   diff, state (applied/undo)",
        "   skills & custom_revisions",
    ], NAVY)
    e11, _ = erd_entity(534, 376, 225, "external_providers & calls", [
        "PK external_providers.id",
        "   provider_kind (gem/ant/oai)",
        "   credential_ref (opaque)",
        "PK external_grants.id",
        "   scope, limits, allowlist",
        "PK external_calls.id",
        "   manifest_sha256, tokens",
    ], AMBER)
    e12, _ = erd_entity(794, 376, 222, "responsibilities & runs", [
        "PK responsibilities.id",
        "FK project_id, session_id",
        "   state, limits, checkpoint",
        "PK agent_runs.id",
        "FK responsibility_id, parent",
        "   agent_wakeups (dedup_key)",
        "   agent_steerings & notifs",
    ], SAGE)

    # Row 4: Remote Workers & Continuity (M7/M8)
    e13, _ = erd_entity(120, 566, 250, "remote_workers & diagnostics", [
        "PK remote_workers.id",
        "   profile_kind (vps/gcp/azure)",
        "   transport, host, pin_sha256",
        "   allow_tools, allow_inference",
        "   worker_diagnostics(6-check)",
    ], AMBER)
    e14, _ = erd_entity(408, 566, 250, "remote_dispatches & fences", [
        "PK remote_dispatches.id",
        "FK worker_id, responsibility_id",
        "   logical_task_id, snapshot_id",
        "PK remote_task_fences.task_id",
        "   current_fencing_token (mono)",
    ], AMBER)
    e15, _ = erd_entity(696, 566, 256, "remote_sync, changesets & purge", [
        "PK remote_sync_events(w, ev)",
        "PK remote_changesets.id",
        "   conflict_status, resolution",
        "PK remote_deletion_queue.id",
        "   state (pending/acknowledged)",
    ], AMBER)

    parts.extend([e1, e2, e3, e4, e5, e6, e7, e8, e9, e10, e11, e12, e13, e14, e15])

    # Key FK relationship arrows with cardinality labels
    rels = [
        (239, 70, 274, 70, "1:N"),
        (499, 70, 534, 70, "1:N"),
        (759, 70, 794, 70, "M:N"),
        (132, 128, 132, 186, "1:N"),
        (386, 145, 386, 186, "1:N"),
        (890, 145, 890, 186, "1:N"),
        (646, 145, 646, 186, "1:N"),
        (239, 250, 274, 250, "1:N"),
        (499, 250, 534, 250, "1:N"),
        (759, 250, 794, 250, "1:N"),
        (132, 336, 132, 376, "1:N"),
        (239, 446, 274, 446, "1:N"),
        (499, 446, 534, 446, "1:N"),
        (759, 446, 794, 446, "1:N"),
        (370, 622, 408, 622, "1:N"),
        (658, 622, 696, 622, "1:N"),
        (905, 530, 824, 566, "1:N"),
    ]
    for x1, y1, x2, y2, card in rels:
        parts.append(line(x1, y1, x2, y2, stroke=SLATE, width=1.2, marker_end="arrow"))
        parts.append(label_pill((x1 + x2) / 2, (y1 + y2) / 2 - 7, card, color=NAVY, size=8.5))

    parts.append(multiline_text(520, 706, ["Canonical SQLite v19 (WAL, foreign_keys=ON, secure_delete=ON) · 61 schema tables across 19 checked migrations · All raw secrets excluded"], size=9.8, fill=MUTED))
    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# Figure 4.3: UML Class Diagram of Core Supervisor Services & Gateways
# ---------------------------------------------------------------------------
def uml_class(x: float, y: float, w: float, name: str, attrs: list[str], methods: list[str],
              hdr_fill: str = NAVY_BG, stroke: str = NAVY, stereo: str = "") -> tuple[str, float]:
    lh = 14.5
    top_h = 34 if stereo else 24
    attr_h = max(18, len(attrs) * lh + 8)
    meth_h = max(20, len(methods) * lh + 8)
    h = top_h + attr_h + meth_h
    out = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="3" fill="#ffffff" stroke="{stroke}" stroke-width="1.4"/>',
        f'<rect x="{x}" y="{y}" width="{w}" height="{top_h}" rx="3" fill="{hdr_fill}" stroke="{stroke}" stroke-width="1.4"/>',
    ]
    if stereo:
        out.append(f'<text x="{x+w/2:.1f}" y="{y+12:.1f}" font-family="{FONT}" font-size="8.8" font-style="italic" fill="{MUTED}" text-anchor="middle">{esc(stereo)}</text>')
        out.append(f'<text x="{x+w/2:.1f}" y="{y+26:.1f}" font-family="{FONT}" font-size="11" font-weight="bold" fill="{stroke}" text-anchor="middle">{esc(name)}</text>')
    else:
        out.append(f'<text x="{x+w/2:.1f}" y="{y+16:.1f}" font-family="{FONT}" font-size="11" font-weight="bold" fill="{stroke}" text-anchor="middle">{esc(name)}</text>')
    y1 = y + top_h
    out.append(line(x, y1, x + w, y1, stroke=stroke, width=1.1))
    cy = y1 + 13
    for a in attrs:
        out.append(f'<text x="{x+7:.1f}" y="{cy:.1f}" font-family="{MONO}" font-size="8.8" fill="{TEXT}">{esc(a)}</text>')
        cy += lh
    y2 = y1 + attr_h
    out.append(line(x, y2, x + w, y2, stroke=stroke, width=1.1))
    cy = y2 + 13
    for m in methods:
        out.append(f'<text x="{x+7:.1f}" y="{cy:.1f}" font-family="{MONO}" font-size="8.8" fill="{TEXT}">{esc(m)}</text>')
        cy += lh
    return "\n".join(out), h


def build_fig_4_3() -> tuple[str, int, int]:
    w, h = 1040, 680
    parts = [f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#fcfdfe" stroke="#cbd5e0"/>']

    # Top Core Layer: Store, Gateway (Policy), Arbitrator, CredentialStore
    c_store, _ = uml_class(24, 24, 232, "Store (store.py)", [
        "- path: Path (WAL SQLite)",
        "- schema_version: int = 19",
    ], [
        "+ transaction() -> ContextMgr",
        "+ migrate_with_backup()",
        "+ pending_events_for(consumer)",
        "+ acknowledge(seq, consumer)",
    ], NAVY_BG, NAVY)

    c_pol, _ = uml_class(280, 24, 232, "Gateway (policy.py)", [
        "- store: Store",
        "- policy_version: int",
    ], [
        "+ evaluate(caller, cap, loc)",
        "+ issue_grant(cmd, scope)",
        "+ revoke_grant(grant_id)",
        "+ enforce_strict_local()",
    ], CRIMSON_BG, CRIMSON)

    c_arb, _ = uml_class(536, 24, 228, "Arbitrator (arbitration.py)", [
        "- interactive_active: int",
        "- background_deferred: list",
    ], [
        "+ acquire_interactive()",
        "+ wait_for_background(job)",
        "+ preempt_with_sigusr1()",
        "+ notify()",
    ], SAGE_BG, SAGE)

    c_cred, _ = uml_class(788, 24, 228, "CredentialStore", [
        "- primary: SecretServiceVault",
        "- fallback: ProfileFileVault",
    ], [
        "+ put_secret(kind, val) -> ref",
        "+ get_secret(ref) -> str",
        "+ redact_secrets(text) -> str",
        "+ scan_for_secrets(text)",
    ], AMBER_BG, AMBER)

    # Middle Services Layer
    c_rt, _ = uml_class(24, 186, 232, "NativeRuntime & Models", [
        "- backend_dir: Path (dir_fd)",
        "- worker_proc: Popen (pipes)",
        "- catalog: list[CatalogEntry]",
    ], [
        "+ verify_backend() -> Status",
        "+ start() / stop() / probe()",
        "+ stream_generate(req, cancel)",
        "+ download_or_import_gguf()",
    ], NAVY_BG, NAVY)

    c_conv, _ = uml_class(280, 186, 232, "Conversations & Context", [
        "- runtime: NativeRuntime",
        "- memory: Memory",
        "- tools: ToolGateway",
    ], [
        "+ send_message(conv, text)",
        "+ assemble_local_budget()",
        "+ prepare_outbound(provider)",
        "+ route_tool_subset(prompt)",
    ], NAVY_BG, NAVY)

    c_mem, _ = uml_class(536, 186, 228, "Memory & Workspaces", [
        "- fts5_index: EphemeralFTS5",
        "- watcher: WorkspaceScanner",
    ], [
        "+ enqueue_extraction(msg)",
        "+ confirm / correct / forget()",
        "+ register_workspace(root)",
        "+ project_folder_session()",
    ], SAGE_BG, SAGE)

    c_tool, _ = uml_class(788, 186, 228, "ToolGateway & Harness", [
        "- registry: Registry",
        "- browser: Browser (BiDi)",
        "- acp: _AcpProcess (bwrap)",
    ], [
        "+ authorize_and_execute()",
        "+ approve / undo_changeset()",
        "+ pin_customization_rev()",
        "+ run_confined_acp_task()",
    ], SAGE_BG, SAGE)

    # Bottom Provider Hierarchy & Agent/Worker Orchestration
    c_pa, _ = uml_class(24, 378, 236, "ProviderAdapter", [
        "- endpoint_url: str",
        "- pinned_tls: _PinnedHTTPS",
    ], [
        "+ test_connection() -> Probe",
        "+ invoke(payload, cancel)",
    ], AMBER_BG, AMBER, stereo="«abstract»")

    c_gem, _ = uml_class(24, 528, 146, "GeminiInteractions", [
        "- api_rev: 2026-05-20",
    ], [
        "+ invoke(store=False)",
    ], AMBER_BG, AMBER)

    c_ant, _ = uml_class(182, 528, 146, "AnthropicMessages", [
        "- ver: 2023-06-01",
    ], [
        "+ invoke(thinking)",
    ], AMBER_BG, AMBER)

    c_oai, _ = uml_class(340, 528, 146, "OpenAICompatible", [
        "- coalesce_tools: bool",
    ], [
        "+ invoke(chat_comp)",
    ], AMBER_BG, AMBER)

    c_ext, _ = uml_class(284, 378, 224, "ExternalDispatcher", [
        "- grants: ExternalGrants",
        "- providers: Providers",
    ], [
        "+ parse_command(text)",
        "+ dispatch_turn(manifest_sha)",
        "+ enforce_continuation_gate()",
        "+ cancel_all_inflight()",
    ], AMBER_BG, AMBER)

    c_resp, _ = uml_class(536, 378, 228, "Responsibilities (agents.py)", [
        "- scheduler: BackgroundLoop",
        "- arbitrator: Arbitrator",
    ], [
        "+ create_draft() / start()",
        "+ schedule_wakeup(dedup_key)",
        "+ check_unchanged_digest()",
        "+ steer / pause / stop_all()",
    ], SAGE_BG, SAGE)

    c_wrk, _ = uml_class(788, 378, 228, "Workers & WorkerState", [
        "- protocol: 'fyp.worker.v1'",
        "- transport: SSH / PinnedTLS",
    ], [
        "+ enroll_and_verify_dmi()",
        "+ stage_snapshot_and_fence()",
        "+ move_responsibility()",
        "+ sync_cursor_and_conflicts()",
    ], AMBER_BG, AMBER)

    c_port, _ = uml_class(536, 540, 480, "Portability & Deletion (portability.py / deletion.py)", [
        "- cipher: OpenSSL EVP_aes_256_gcm + scrypt(n=16384,r=8,p=1)",
    ], [
        "+ export_archive(dir, passphrase?)  + inspect_and_import(sha256, quarantine=True)",
        "+ erase_conversation_or_session()   + queue_remote_deletion_tombstone()",
    ], SLATE_BG, SLATE)

    parts.extend([c_store, c_pol, c_arb, c_cred, c_rt, c_conv, c_mem, c_tool,
                  c_pa, c_gem, c_ant, c_oai, c_ext, c_resp, c_wrk, c_port])

    # Inheritance arrows (ProviderAdapter <- Gemini / Anthropic / OpenAI)
    parts.append(poly_path([(97, 528), (97, 505), (142, 505), (142, 482)], stroke=AMBER, marker_end="arrow-white"))
    parts.append(poly_path([(255, 528), (255, 505), (142, 505), (142, 482)], stroke=AMBER, marker_end="arrow-white"))
    parts.append(poly_path([(413, 528), (413, 505), (142, 505), (142, 482)], stroke=AMBER, marker_end="arrow-white"))

    # Dependency / composition arrows
    parts.append(line(256, 250, 280, 250, stroke=NAVY, marker_end="arrow"))
    parts.append(line(512, 250, 536, 250, stroke=NAVY, marker_end="arrow"))
    parts.append(line(764, 250, 788, 250, stroke=SAGE, marker_end="arrow"))
    parts.append(line(396, 154, 396, 186, stroke=CRIMSON, marker_end="arrow"))
    parts.append(line(650, 154, 650, 186, stroke=SAGE, marker_end="arrow"))
    parts.append(line(284, 430, 260, 430, stroke=AMBER, marker_end="arrow-amber"))
    parts.append(line(396, 336, 396, 378, stroke=AMBER, dashed=True, marker_end="arrow-amber"))
    parts.append(line(650, 336, 650, 378, stroke=SAGE, marker_end="arrow"))
    parts.append(line(764, 436, 788, 436, stroke=AMBER, marker_end="arrow-amber"))
    parts.append(line(140, 154, 140, 186, stroke=NAVY, marker_end="arrow"))
    parts.append(line(902, 154, 902, 186, stroke=AMBER, dashed=True, marker_end="arrow-amber"))

    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# Generic Sequence Diagram Builder (Figures 4.4 – 4.8)
# ---------------------------------------------------------------------------
def build_sequence(title: str, participants: list[tuple[str, str]],
                   steps: list[tuple[int, int, str, str]]) -> tuple[str, int, int]:
    """steps: (from_idx, to_idx, label, style) where style in {'sync','ret','self','note'}."""
    n = len(participants)
    col_w = 165 if n <= 6 else 148
    w = max(860, n * col_w + 60)
    step_h = 38
    top_y = 92
    h = top_y + len(steps) * step_h + 62
    xs = [30 + col_w / 2 + i * col_w for i in range(n)]

    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        multiline_text(w / 2, 30, [title], size=12.5, weight="bold", fill=NAVY),
    ]
    # Participant header boxes & lifelines
    for i, (pname, psub) in enumerate(participants):
        bw = col_w - 18
        parts.append(box(xs[i] - bw / 2, 46, bw, 42, pname, [psub] if psub else None,
                         fill=NAVY_BG if i < 2 else (SAGE_BG if i < n - 1 else AMBER_BG),
                         stroke=NAVY if i < 2 else (SAGE if i < n - 1 else AMBER),
                         rx=5, title_size=10.5, sub_size=8.8))
        parts.append(line(xs[i], 88, xs[i], h - 32, stroke="#9aa5b1", width=1.2, dashed=True))

    y = top_y + 24
    for idx, (src, dst, lbl, style) in enumerate(steps, 1):
        if style == "self":
            x = xs[src]
            parts.append(poly_path([(x, y), (x + 36, y), (x + 36, y + 18), (x, y + 18)], stroke=NAVY, marker_end="arrow"))
            parts.append(f'<text x="{x+42:.1f}" y="{y+12:.1f}" font-family="{FONT}" font-size="9.8" fill="{TEXT}" text-anchor="start">{idx}. {esc(lbl)}</text>')
        elif style == "note":
            bx = min(xs[src], xs[dst]) - 55
            bw = abs(xs[dst] - xs[src]) + 110
            parts.append(f'<rect x="{bx:.1f}" y="{y-12:.1f}" width="{bw:.1f}" height="24" rx="4" fill="{AMBER_BG}" stroke="{AMBER}" stroke-width="1"/>')
            parts.append(multiline_text(bx + bw / 2, y, [lbl], size=9.5, weight="bold", fill=AMBER))
        else:
            x1, x2 = xs[src], xs[dst]
            is_ret = style == "ret"
            col = SAGE if is_ret else NAVY
            parts.append(line(x1, y, x2, y, stroke=col, width=1.35, dashed=is_ret, marker_end="arrow-open" if is_ret else "arrow"))
            mx = (x1 + x2) / 2
            parts.append(label_pill(mx, y - 10, f"{idx}. {lbl}", fill="#ffffff", color=TEXT if not is_ret else SAGE, size=9.5))
        y += step_h

    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# Generic Activity Diagram Builder (Figures 4.9 – 4.11)
# ---------------------------------------------------------------------------
def activity_node(cx: float, cy: float, w: float, h: float, lines: list[str],
                  fill: str = NAVY_BG, stroke: str = NAVY) -> str:
    return (
        f'<rect x="{cx-w/2:.1f}" y="{cy-h/2:.1f}" width="{w:.1f}" height="{h:.1f}" rx="14" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>\n'
        + multiline_text(cx, cy, lines, size=10.2, fill=TEXT)
    )


def diamond(cx: float, cy: float, rx: float, ry: float, lines: list[str], fill: str = AMBER_BG, stroke: str = AMBER) -> str:
    pts = f"{cx},{cy-ry} {cx+rx},{cy} {cx},{cy+ry} {cx-rx},{cy}"
    return f'<polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>\n' + multiline_text(cx, cy, lines, size=9.5, weight="bold", fill=stroke)


def build_fig_4_9() -> tuple[str, int, int]:
    """Activity Diagram: Capability-Aware Model Routing & Interactive-First Arbitration."""
    w, h = 920, 560
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        multiline_text(w / 2, 30, ["Activity Diagram: Capability-Aware Routing & Interactive-First Arbitration (B406 / B605)"], size=12, weight="bold", fill=NAVY),
        # Start node
        f'<circle cx="460" cy="64" r="10" fill="{NAVY}"/>',
        activity_node(460, 114, 300, 42, ["Receive User Request & Inspect", "Attachments / Required Modalities / Policy"]),
        line(460, 74, 460, 93, marker_end="arrow"),
        diamond(460, 186, 118, 36, ["Background Work", "Holding Worker?"]),
        line(460, 135, 460, 150, marker_end="arrow"),
        # Yes branch (right): Preempt
        activity_node(745, 186, 225, 48, ["Preempt Background Job", "(SIGUSR1 mid-decode / defer 120s)"], fill=SAGE_BG, stroke=SAGE),
        line(578, 186, 632, 186, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(604, 174, "Yes", color=SAGE),
        poly_path([(745, 210), (745, 260), (578, 260)], stroke=SAGE, marker_end="arrow-sage"),
        # Decision 2: Local model supports capability?
        diamond(460, 260, 118, 38, ["Installed Local Model", "Satisfies Capability?"]),
        line(460, 222, 460, 222),
        line(460, 222, 460, 222),
        line(460, 222, 460, 222),
        line(460, 222, 460, 222),
        line(460, 222, 460, 222),
    ]
    # Clean vertical edge from diamond 1 -> diamond 2
    parts.append(line(460, 222, 460, 222))
    # wait: diamond 1 bottom is 186+36=222, diamond 2 top is 260-38=222! Let's space them nicely!
    return build_fig_4_9_clean()


def build_fig_4_9_clean() -> tuple[str, int, int]:
    w, h = 940, 610
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        multiline_text(w / 2, 30, ["Activity Diagram: Capability-Aware Routing & Interactive-First Arbitration"], size=12, weight="bold", fill=NAVY),
        f'<circle cx="470" cy="60" r="10" fill="{NAVY}"/>',
        line(470, 70, 470, 88, marker_end="arrow"),
        activity_node(470, 110, 320, 42, ["Receive Prompt, Attachments & Policy Mode", "(Strip Ambient External API Keys)"]),
        line(470, 131, 470, 152, marker_end="arrow"),
        diamond(470, 188, 124, 34, ["Background Job", "Active on Worker?"]),
        # Right branch: Preempt
        line(594, 188, 660, 188, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(626, 176, "Yes", color=SAGE),
        activity_node(780, 188, 236, 50, ["Arbitrator Preempts Background", "(SIGUSR1 Mid-Decode / Defer 120s)"], fill=SAGE_BG, stroke=SAGE),
        poly_path([(780, 213), (780, 266), (594, 266)], stroke=SAGE, marker_end="arrow-sage"),
        # Down from diamond 1 to diamond 2
        line(470, 222, 470, 244, marker_end="arrow"),
        label_pill(452, 233, "No", color=MUTED),
        diamond(470, 282, 124, 38, ["Local Model Matches", "Required Capability?"]),
        # Left branch: No -> Check explicit external grant
        line(346, 282, 272, 282, stroke=AMBER, marker_end="arrow-amber"),
        label_pill(310, 270, "No", color=AMBER),
        diamond(162, 282, 108, 38, ["Valid Explicit", "External Grant?"]),
        # Grant No -> Fail closed missing_capability
        line(162, 320, 162, 372, stroke=CRIMSON, marker_end="arrow-crimson"),
        label_pill(144, 346, "No", color=CRIMSON),
        activity_node(162, 404, 240, 62, ["Fail Closed (missing_capability)", "Suggest Local Alternative or Manual", "/external Command — Zero Fabrication"], fill=CRIMSON_BG, stroke=CRIMSON),
        # Grant Yes -> External Dispatcher
        poly_path([(162, 244), (162, 210), (260, 210)], stroke=AMBER),
        # Actually put Yes branch down-right from diamond 3 to keep super tidy!
        line(270, 282, 270, 282),
    ]
    # Redo cleanly with zero crossed wires!
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        multiline_text(w / 2, 30, ["Activity Diagram: Capability-Aware Routing & Interactive-First Arbitration"], size=12, weight="bold", fill=NAVY),
        f'<circle cx="470" cy="60" r="10" fill="{NAVY}"/>',
        line(470, 70, 470, 90, marker_end="arrow"),
        activity_node(470, 112, 330, 42, ["Inspect Request, Attachments & Privacy Mode", "(Strip Ambient Provider Env Keys)"]),
        line(470, 133, 470, 155, marker_end="arrow"),
        diamond(470, 190, 125, 34, ["Background Task", "Using Native Worker?"]),
        line(595, 190, 668, 190, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(630, 178, "Yes", color=SAGE),
        activity_node(790, 190, 232, 48, ["Arbitrator Preempts Background", "(SIGUSR1 Mid-Decode · Notify)"], fill=SAGE_BG, stroke=SAGE),
        poly_path([(790, 214), (790, 260), (470, 260)], stroke=SAGE),
        line(470, 224, 470, 276, marker_end="arrow"),
        label_pill(450, 242, "No", color=MUTED),
        diamond(470, 314, 130, 38, ["Active Local Model", "Qualified & Capable?"]),
        # Left branch: No -> Missing capability or explicit external
        line(340, 314, 246, 314, stroke=CRIMSON, marker_end="arrow-crimson"),
        label_pill(294, 302, "No", color=CRIMSON),
        diamond(146, 314, 100, 38, ["Explicit Manual", "External Grant?"]),
        line(146, 352, 146, 404, stroke=CRIMSON, marker_end="arrow-crimson"),
        label_pill(128, 378, "No", color=CRIMSON),
        activity_node(146, 438, 244, 62, ["Fail Closed (missing_capability)", "Explain Limit & Suggest Alternative", "(Zero Silent Fallback / Fabrication)"], fill=CRIMSON_BG, stroke=CRIMSON),
        line(146, 276, 146, 224, stroke=AMBER, marker_end="arrow-amber"),
        label_pill(128, 250, "Yes", color=AMBER),
        activity_node(146, 194, 240, 56, ["Route via ExternalDispatcher", "(Preview SHA-256 Manifest First)"], fill=AMBER_BG, stroke=AMBER),
        # Down branch: Yes -> Tool subset routing & local generation
        line(470, 352, 470, 396, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(490, 374, "Yes", color=SAGE),
        activity_node(470, 424, 340, 54, ["Select Auto Tool Subset (Saves ~1,191 Tokens)", "Apply Reasoning Mode (off / auto / on) & Reserve Budget"]),
        line(470, 451, 470, 484, marker_end="arrow"),
        activity_node(470, 512, 340, 52, ["Stream Native fyp-inference Tokens (CPU Headroom)", "Persist Reply Trace, Config SHA & Release Arbitrator"], fill=SAGE_BG, stroke=SAGE),
        # Merge to final node
        poly_path([(146, 469), (146, 574), (456, 574)], stroke=SLATE, marker_end="arrow"),
        line(470, 538, 470, 560, marker_end="arrow"),
        f'<circle cx="470" cy="574" r="11" fill="#ffffff" stroke="{NAVY}" stroke-width="2"/>',
        f'<circle cx="470" cy="574" r="6" fill="{NAVY}"/>',
    ]
    return svg_wrap(w, h, "\n".join(parts)), w, h


def build_fig_4_10() -> tuple[str, int, int]:
    """Activity Diagram: Tool Authorization, Bubblewrap Confinement & Undoable Changeset."""
    w, h = 940, 610
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        multiline_text(w / 2, 30, ["Activity Diagram: Tool Gateway Authorization, Bubblewrap Confinement & Undoable Changeset"], size=12, weight="bold", fill=NAVY),
        f'<circle cx="470" cy="58" r="10" fill="{NAVY}"/>',
        line(470, 68, 470, 86, marker_end="arrow"),
        activity_node(470, 110, 350, 44, ["Receive Tool Call Request (Model Proposal or Owner)", "Validate Closed JSON Schema & Workspace Boundary"]),
        line(470, 132, 470, 152, marker_end="arrow"),
        diamond(470, 186, 126, 34, ["Policy & Path", "Check Passed?"]),
        line(596, 186, 680, 186, stroke=CRIMSON, marker_end="arrow-crimson"),
        label_pill(636, 174, "Denied", color=CRIMSON),
        activity_node(795, 186, 224, 52, ["Record tool.denied Event", "& Return Structured Denial"], fill=CRIMSON_BG, stroke=CRIMSON),
        line(470, 220, 470, 246, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(496, 232, "Allowed", color=SAGE),
        diamond(470, 282, 134, 36, ["Mutating Tool", "(Write / Shell / Press)?"]),
        # Left branch: Approval gate
        line(336, 282, 260, 282, stroke=AMBER, marker_end="arrow-amber"),
        label_pill(298, 270, "Yes", color=AMBER),
        activity_node(148, 282, 220, 56, ["Stage Proposed Diff / Cmd", "Set Status: needs_approval", "Wait for Owner Decision"], fill=AMBER_BG, stroke=AMBER),
        line(148, 310, 148, 352, marker_end="arrow"),
        diamond(148, 386, 98, 34, ["Owner Approves", "(Unexpired)?"]),
        line(148, 420, 148, 472, stroke=CRIMSON, marker_end="arrow-crimson"),
        label_pill(116, 444, "Decline/Stale", color=CRIMSON),
        activity_node(148, 502, 214, 52, ["Mark Declined / Expired", "Zero Filesystem Changes"], fill=CRIMSON_BG, stroke=CRIMSON),
        # Approved -> merge into execution
        poly_path([(246, 386), (316, 386), (316, 396), (308, 396)], stroke=SAGE),
        poly_path([(246, 386), (308, 386)], stroke=SAGE, marker_end="arrow-sage"),
        label_pill(278, 374, "Approve", color=SAGE),
        # Direct read-only execution
        line(470, 318, 470, 356, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(502, 336, "Read-only", color=SAGE),
        activity_node(470, 392, 324, 68, ["Commit tool_calls Row Before Execution", "Launch Inside /usr/bin/bwrap --unshare-all", "(No Net · Cleared Env · --ro-bind .session · Limits)"]),
        line(470, 426, 470, 456, marker_end="arrow"),
        activity_node(470, 492, 324, 62, ["Record Result / Changeset (before & after SHA-256)", "Enable Owner Undo · Queue .session Projection", "Mark Interrupted Writes as 'uncertain' for Review"], fill=SAGE_BG, stroke=SAGE),
        # Final node
        line(470, 523, 470, 560, marker_end="arrow"),
        poly_path([(795, 212), (795, 574), (484, 574)], stroke=SLATE, marker_end="arrow"),
        poly_path([(148, 528), (148, 574), (456, 574)], stroke=SLATE, marker_end="arrow"),
        f'<circle cx="470" cy="574" r="11" fill="#ffffff" stroke="{NAVY}" stroke-width="2"/>',
        f'<circle cx="470" cy="574" r="6" fill="{NAVY}"/>',
    ]
    return svg_wrap(w, h, "\n".join(parts)), w, h


def build_fig_4_11() -> tuple[str, int, int]:
    """Activity Diagram: Persistent Responsibility Wakeup, A14 Guard & Crash Reconciliation."""
    w, h = 940, 580
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        multiline_text(w / 2, 30, ["Activity Diagram: Persistent Responsibility Wakeup, Unchanged-State Guard (A14) & Recovery"], size=12, weight="bold", fill=NAVY),
        f'<circle cx="470" cy="58" r="10" fill="{NAVY}"/>',
        line(470, 68, 470, 88, marker_end="arrow"),
        activity_node(470, 112, 350, 44, ["Durable Wakeup Fires (Interval / FS Event / Follow-up)", "Apply Burst Coalescing, Dedup Key & Quiet Hours"]),
        line(470, 134, 470, 156, marker_end="arrow"),
        diamond(470, 190, 128, 34, ["Policy, Grants &", "Budgets Still Valid?"]),
        line(598, 190, 676, 190, stroke=CRIMSON, marker_end="arrow-crimson"),
        label_pill(636, 178, "Revoked/Cap", color=CRIMSON),
        activity_node(794, 190, 228, 54, ["Set State: needs_input", "Cancel Pending Wakeups", "Record Meaningful Alert"], fill=CRIMSON_BG, stroke=CRIMSON),
        line(470, 224, 470, 250, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(492, 236, "Valid", color=SAGE),
        activity_node(470, 274, 350, 44, ["Compute Scoped Workspace & Memory Digest", "Compare cursor_sha256 Against Last Checkpoint"]),
        line(470, 296, 470, 316, marker_end="arrow"),
        diamond(470, 350, 128, 34, ["Actionable State", "Changed Since Last?"]),
        # Left branch: A14 Unchanged Guard
        line(342, 350, 256, 350, stroke=AMBER, marker_end="arrow-amber"),
        label_pill(299, 338, "Unchanged", color=AMBER),
        activity_node(142, 350, 224, 62, ["A14 Loop Guard Triggered", "Record skipped_unchanged", "0 LLM Calls · 0 Notifications", "Schedule Backoff Wakeup"], fill=AMBER_BG, stroke=AMBER),
        # Down branch: Bounded Execution
        line(470, 384, 470, 412, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(502, 398, "Changed", color=SAGE),
        activity_node(470, 444, 358, 60, ["Execute Bounded Steps (Apply Pending Steerings)", "Commit Step Checkpoints · Preempt on Interactive Chat", "On Crash Restart: Resume Checkpoint or Flag Uncertain Tool"], fill=SAGE_BG, stroke=SAGE),
        line(470, 474, 470, 496, marker_end="arrow"),
        activity_node(470, 518, 358, 40, ["Emit Notification (Result/Failure) & Schedule Next Wakeup"]),
        # End node
        poly_path([(142, 381), (142, 554), (456, 554)], stroke=SLATE, marker_end="arrow"),
        poly_path([(794, 217), (794, 554), (484, 554)], stroke=SLATE, marker_end="arrow"),
        line(470, 538, 470, 542, marker_end="arrow"),
        f'<circle cx="470" cy="554" r="10" fill="#ffffff" stroke="{NAVY}" stroke-width="2"/>',
        f'<circle cx="470" cy="554" r="5.5" fill="{NAVY}"/>',
    ]
    return svg_wrap(w, h, "\n".join(parts)), w, h


# ---------------------------------------------------------------------------
# DFD Helpers & Diagrams (Figures 4.12 – 4.17)
# ---------------------------------------------------------------------------
def dfd_entity(x: float, y: float, w: float, h: float, lines: list[str], fill: str = AMBER_BG, stroke: str = AMBER) -> str:
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>\n'
        + multiline_text(x + w / 2, y + h / 2, lines, size=10.5, weight="bold", fill=stroke)
    )


def dfd_process(cx: float, cy: float, r_w: float, r_h: float, pid: str, lines: list[str],
                fill: str = NAVY_BG, stroke: str = NAVY) -> str:
    x, y = cx - r_w / 2, cy - r_h / 2
    return (
        f'<rect x="{x}" y="{y}" width="{r_w}" height="{r_h}" rx="12" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>'
        f'<line x1="{x}" y1="{y+20}" x2="{x+r_w}" y2="{y+20}" stroke="{stroke}" stroke-width="1.1"/>'
        f'<text x="{cx}" y="{y+14}" font-family="{FONT}" font-size="10" font-weight="bold" fill="{stroke}" text-anchor="middle">{esc(pid)}</text>'
        + multiline_text(cx, y + 20 + (r_h - 20) / 2, lines, size=10.2, fill=TEXT)
    )


def dfd_store(x: float, y: float, w: float, h: float, sid: str, label: str) -> str:
    # Open-ended right rectangle (Gane & Sarson / Yourdon hybrid)
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{SLATE_BG}" stroke="none"/>'
        f'<line x1="{x}" y1="{y}" x2="{x+w}" y2="{y}" stroke="{SLATE}" stroke-width="1.5"/>'
        f'<line x1="{x}" y1="{y+h}" x2="{x+w}" y2="{y+h}" stroke="{SLATE}" stroke-width="1.5"/>'
        f'<line x1="{x}" y1="{y}" x2="{x}" y2="{y+h}" stroke="{SLATE}" stroke-width="1.5"/>'
        f'<line x1="{x+34}" y1="{y}" x2="{x+34}" y2="{y+h}" stroke="{SLATE}" stroke-width="1.2"/>'
        f'<text x="{x+17}" y="{y+h/2+4}" font-family="{FONT}" font-size="10" font-weight="bold" fill="{SLATE}" text-anchor="middle">{esc(sid)}</text>'
        f'<text x="{x+42}" y="{y+h/2+4}" font-family="{FONT}" font-size="10" fill="{TEXT}" text-anchor="start">{esc(label)}</text>'
    )


def build_fig_4_12() -> tuple[str, int, int]:
    """DFD Level-0 (Context Diagram)."""
    w, h = 920, 440
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        # Central Process 0.0
        dfd_process(460, 220, 230, 118, "0.0", ["Local-First Personal", "AI Assistant System", "(Tauri + Supervisor +", "Native Worker)"], NAVY_BG, NAVY),
        # External entities
        dfd_entity(34, 175, 146, 90, ["End User", "(Owner)"], NAVY_BG, NAVY),
        dfd_entity(350, 32, 220, 54, ["Local OS Filesystem,", "Sandbox & Keyring"], SAGE_BG, SAGE),
        dfd_entity(724, 62, 162, 66, ["Official OCI", "Model Registries"], AMBER_BG, AMBER),
        dfd_entity(724, 187, 162, 66, ["External LLM", "Providers (Opt-in)"], AMBER_BG, AMBER),
        dfd_entity(724, 312, 162, 66, ["User-Owned Remote", "VPS / Cloud Workers"], AMBER_BG, AMBER),
        dfd_entity(350, 358, 220, 52, ["Public HTTPS Sites", "(Dedicated Reader / BiDi)"], AMBER_BG, AMBER),

        # Data flows
        line(180, 204, 345, 204, stroke=NAVY, marker_end="arrow"),
        label_pill(262, 192, "Prompts, Commands, Approvals", color=NAVY, size=9),
        line(345, 236, 180, 236, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(262, 249, "Replies, Traces, Diffs, Alerts", color=SAGE, size=9),

        line(432, 161, 432, 86, stroke=SAGE, marker_end="arrow-sage"),
        line(488, 86, 488, 161, stroke=SAGE, marker_end="arrow-sage"),
        label_pill(372, 124, ".session, Edits", color=SAGE, size=8.8),
        label_pill(550, 124, "Files, Keys, Specs", color=SAGE, size=8.8),

        line(575, 182, 724, 95, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        label_pill(648, 124, "Verified GGUF Pull", color=AMBER, size=8.8),

        line(575, 212, 724, 212, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        line(724, 232, 575, 232, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        label_pill(650, 200, "Manifest Context", color=AMBER, size=8.8),
        label_pill(650, 244, "Completion & Usage", color=AMBER, size=8.8),

        line(575, 256, 724, 340, stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        label_pill(668, 300, "Snapshots / Sync Events", color=AMBER, size=8.8),

        line(460, 279, 460, 358, stroke=AMBER, dashed=True, marker_end="arrow-amber", marker_start="arrow-amber"),
        label_pill(378, 320, "Gated HTTPS Read / BiDi", color=AMBER, size=8.8),
    ]
    return svg_wrap(w, h, "\n".join(parts)), w, h


def build_fig_4_13() -> tuple[str, int, int]:
    """DFD Level-1 (System Overview: 8 Processes & 5 Data Stores)."""
    w, h = 1040, 650
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        # External entities
        dfd_entity(24, 260, 114, 84, ["End User", "(Owner)"], NAVY_BG, NAVY),
        dfd_entity(902, 54, 116, 56, ["OCI Model", "Registries"], AMBER_BG, AMBER),
        dfd_entity(902, 212, 116, 60, ["External LLM", "Providers"], AMBER_BG, AMBER),
        dfd_entity(902, 366, 116, 60, ["Remote VPS /", "Cloud VM"], AMBER_BG, AMBER),
        dfd_entity(902, 536, 116, 56, ["OS Sandbox", "& Firefox"], SAGE_BG, SAGE),

        # 5 Left Processes
        dfd_process(256, 82, 174, 70, "1.0", ["Hardware, Runtime", "& Model Manager"], NAVY_BG, NAVY),
        dfd_process(256, 200, 174, 70, "2.0", ["Context Assembly,", "Policy & Inference"], NAVY_BG, NAVY),
        dfd_process(256, 318, 174, 70, "3.0", ["Memory, Workspaces", "& .session Projector"], SAGE_BG, SAGE),
        dfd_process(256, 436, 174, 70, "4.0", ["Confined Tool &", "ACP Harness Gateway"], SAGE_BG, SAGE),
        dfd_process(256, 558, 174, 68, "5.0", ["Traces, Portability", "& Full Erasure"], SLATE_BG, SLATE),

        # 3 Right Processes (generous spacing from stores)
        dfd_process(746, 242, 176, 72, "6.0", ["External Model", "Dispatcher & Quotas"], AMBER_BG, AMBER),
        dfd_process(746, 396, 176, 72, "7.0", ["Remote Snapshot,", "Fencing & Sync"], AMBER_BG, AMBER),
        dfd_process(746, 564, 176, 68, "8.0", ["Persistent Agent", "Scheduler & Arbitrator"], SAGE_BG, SAGE),

        # 5 Central Data Stores (clean gap left & right)
        dfd_store(390, 58, 184, 44, "D1", "Model Store (GGUF)"),
        dfd_store(390, 178, 184, 44, "D2", "Canonical SQLite v19"),
        dfd_store(390, 296, 184, 44, "D3", "Folder .session Files"),
        dfd_store(390, 414, 184, 44, "D4", "Credential Vault (0600)"),
        dfd_store(390, 536, 184, 44, "D5", "Artifacts & Exports"),

        # User flows
        line(138, 276, 169, 82, stroke=NAVY, marker_end="arrow"),
        line(138, 288, 169, 200, stroke=NAVY, marker_end="arrow"),
        line(138, 300, 169, 318, stroke=NAVY, marker_end="arrow"),
        line(138, 312, 169, 436, stroke=NAVY, marker_end="arrow"),
        line(138, 324, 169, 558, stroke=NAVY, marker_end="arrow"),

        # Left Process <-> Store flows
        line(343, 80, 390, 80, stroke=NAVY, marker_end="arrow", marker_start="arrow"),
        line(343, 200, 390, 200, stroke=NAVY, marker_end="arrow", marker_start="arrow"),
        line(343, 318, 390, 318, stroke=SAGE, marker_end="arrow-sage", marker_start="arrow-sage"),
        line(343, 296, 390, 212, stroke=SAGE, marker_end="arrow-sage"),
        line(343, 428, 390, 218, stroke=SLATE, marker_end="arrow"),
        line(343, 558, 390, 558, stroke=SLATE, marker_end="arrow", marker_start="arrow"),

        # Store <-> Right Process flows (clean non-overlapping routing in x=574..658 corridor)
        poly_path([(574, 192), (618, 192), (618, 232), (658, 232)], stroke=AMBER, marker_end="arrow-amber"),
        poly_path([(574, 428), (628, 428), (628, 256), (658, 256)], stroke=AMBER, marker_end="arrow-amber"),
        poly_path([(574, 442), (636, 442), (636, 412), (658, 412)], stroke=AMBER, marker_end="arrow-amber"),
        poly_path([(574, 204), (608, 204), (608, 384), (658, 384)], stroke=AMBER, marker_end="arrow-amber"),
        poly_path([(574, 214), (596, 214), (596, 558), (658, 558)], stroke=SAGE, marker_end="arrow-sage"),

        # External flows
        poly_path([(343, 54), (600, 30), (902, 82)], stroke=AMBER, dashed=True, marker_end="arrow-amber"),
        line(834, 242, 902, 242, stroke=AMBER, dashed=True, marker_end="arrow-amber", marker_start="arrow-amber"),
        line(834, 396, 902, 396, stroke=AMBER, dashed=True, marker_end="arrow-amber", marker_start="arrow-amber"),
        poly_path([(343, 464), (614, 492), (864, 492), (902, 556)], stroke=SAGE, marker_end="arrow-sage"),
    ]
    return svg_wrap(w, h, "\n".join(parts)), w, h


def build_dfd_level2(title: str, subprocs: list[tuple[str, list[str]]],
                     left_entity: list[str], right_entity: list[str],
                     stores: list[tuple[str, str]], flows: list[str]) -> tuple[str, int, int]:
    """Clean horizontal 4-stage DFD Level-2 diagram with stores below."""
    w, h = 1020, 405
    parts = [
        f'<rect x="10" y="10" width="{w-20}" height="{h-20}" rx="8" fill="#ffffff" stroke="#cbd5e0"/>',
        multiline_text(w / 2, 30, [title], size=12, weight="bold", fill=NAVY),
        dfd_entity(24, 126, 108, 66, left_entity, NAVY_BG, NAVY),
        dfd_entity(888, 126, 108, 66, right_entity, AMBER_BG, AMBER),
    ]
    xs = [232, 412, 592, 772]
    bw = 136
    for i, (pid, plines) in enumerate(subprocs):
        parts.append(dfd_process(xs[i], 158, bw, 84, pid, plines, NAVY_BG if i < 2 else SAGE_BG, NAVY if i < 2 else SAGE))
    # Horizontal flow arrows + clean elevated labels
    parts.append(line(132, 158, xs[0] - bw / 2, 158, stroke=NAVY, marker_end="arrow"))
    for i in range(3):
        x_mid = (xs[i] + bw / 2 + xs[i+1] - bw / 2) / 2
        parts.append(line(xs[i] + bw / 2, 158, xs[i+1] - bw / 2, 158, stroke=SLATE, marker_end="arrow"))
        if i < len(flows):
            parts.append(label_pill(x_mid, 100, flows[i], color=NAVY, size=8.6))
            parts.append(line(x_mid, 110, x_mid, 152, stroke="#cbd5e0", width=0.9, dashed=True))
    x_last = (xs[3] + bw / 2 + 888) / 2
    parts.append(line(xs[3] + bw / 2, 158, 888, 158, stroke=AMBER, marker_end="arrow-amber"))
    if len(flows) >= 4:
        parts.append(label_pill(x_last, 100, flows[3], color=AMBER, size=8.6))
        parts.append(line(x_last, 110, x_last, 152, stroke="#cbd5e0", width=0.9, dashed=True))

    # Data stores along the bottom
    ns = len(stores)
    sw = 240
    gap = (w - 80 - ns * sw) / max(1, ns - 1) if ns > 1 else 0
    for idx, (sid, slbl) in enumerate(stores):
        sx = 40 + idx * (sw + gap) if ns > 1 else (w - sw) / 2
        parts.append(dfd_store(sx, 298, sw, 44, sid, slbl))
        px = xs[min(idx * (3 // max(1, ns - 1)) if ns > 1 else 1, 3)]
        parts.append(line(px, 200, sx + sw / 2, 298, stroke=SLATE, width=1.2, marker_end="arrow", marker_start="arrow"))

    return svg_wrap(w, h, "\n".join(parts)), w, h


def main() -> None:
    jobs = [
        ("fig_4_1_system_architecture", build_fig_4_1()),
        ("fig_4_2_erd_sqlite_v19", build_fig_4_2()),
        ("fig_4_3_class_diagram", build_fig_4_3()),
        ("fig_4_4_seq_chat_tools", build_sequence(
            "Sequence Diagram: Local Streamed Chat with Scoped Retrieval, Tool Execution & Approval",
            [("User / UI", "Chat.tsx"), ("Supervisor", "Conversations"), ("Policy & Memory", "SQLite FTS5"), ("Native Worker", "fyp-inference"), ("ToolGateway", "bwrap Sandbox")],
            [
                (0, 1, "send_message(conversation_id, prompt, reasoning_mode)", "sync"),
                (1, 2, "authorize(model.generate, tool.observe) & FTS5 scoped query", "sync"),
                (2, 1, "grants + exact-token budgeted context_manifest", "ret"),
                (1, 3, "stream_generate(prompt, auto 4-tool subset) over private pipe", "sync"),
                (3, 1, "structured tool proposal: files.read / files.write", "ret"),
                (1, 4, "validate schema & policy; check side-effect class", "sync"),
                (4, 0, "if files.write -> stage diff & pause as needs_approval", "ret"),
                (0, 4, "owner clicks Approve -> atomic write + changeset SHA-256", "sync"),
                (4, 1, "return tool result summary -> synthesis round", "ret"),
                (1, 3, "synthesize final answer with bounded round_max_tokens", "sync"),
                (3, 1, "stream tokens (reasoning_hex + answer)", "ret"),
                (1, 0, "persist message_trace, config SHA-256 & display reply", "ret"),
            ],
        )),
        ("fig_4_5_seq_workspace_session", build_sequence(
            "Sequence Diagram: Workspace Registration, .session Projection Outbox & Crash Recovery",
            [("User / UI", "Projects.tsx"), ("Workspaces", "workspaces.py"), ("Canonical Store", "SQLite v19"), ("Projector", "projections.py"), ("OS Filesystem", "Project Tree")],
            [
                (0, 1, "register_workspace(root_path, exclusions)", "sync"),
                (1, 4, "incremental scan (skip .git, node_modules, symlinks out)", "sync"),
                (4, 1, "eligible directories + device_inode fingerprints", "ret"),
                (1, 2, "commit folders + session_folder_links + projection outbox", "sync"),
                (2, 3, "dequeue pending folder projection job (serialized)", "sync"),
                (3, 4, "write temp .fyp-session-*.tmp, fsync(), atomic rename -> .session", "sync"),
                (3, 2, "record projected_revision = revision in folders", "sync"),
                (0, 4, "if foreign .session or folder renamed/copied -> mark reconcile_needed", "note"),
                (1, 0, "surface coverage counts & interactive reconciliation choices", "ret"),
            ],
        )),
        ("fig_4_6_seq_memory_lifecycle", build_sequence(
            "Sequence Diagram: Personal Memory Extraction, Owner Confirmation & Suppression",
            [("User / UI", "Memory.tsx"), ("Memory Service", "memory.py"), ("Arbitrator", "arbitration.py"), ("Native Worker", "fyp-inference"), ("Context & Store", "SQLite v19")],
            [
                (0, 1, "send direct user message (learning = on)", "sync"),
                (1, 4, "commit durable memory_extractions queue row", "sync"),
                (1, 2, "wait until chat idle & worker already loaded (no idle wake)", "sync"),
                (2, 3, "run local extraction prompt under memory.extract grant", "sync"),
                (3, 1, "return exact-quote candidate fact proposal (trust=inferred)", "ret"),
                (1, 4, "persist status='proposed' (excluded from prompt retrieval)", "sync"),
                (0, 1, "owner reviews proposal -> Approve / Correct / Forget", "sync"),
                (1, 4, "on Forget: erase text/index, suppress source & invalidate manifests", "sync"),
                (4, 0, "future sessions & FTS5 queries exclude forgotten fact", "ret"),
            ],
        )),
        ("fig_4_7_seq_external_call", build_sequence(
            "Sequence Diagram: Bounded External Model Call with Outbound Manifest Preview & Grant",
            [("User / UI", "Chat / Models"), ("ExternalDispatcher", "external.py"), ("Context & Vault", "context.py"), ("ProviderAdapter", "Gemini / Claude"), ("Canonical Store", "SQLite v19")],
            [
                (0, 1, "/external ask or UI Preview (provider, model, prompt)", "sync"),
                (1, 2, "prepare_outbound(): exclude local_only, lineage & secrets", "sync"),
                (2, 0, "return OutboundPreview + manifest_sha256 for inspection", "ret"),
                (0, 1, "owner confirms with expected_manifest_sha256 & scoped grant", "sync"),
                (1, 1, "re-verify grant, RPD/TPM/spend cap & manifest freshness", "self"),
                (1, 2, "fetch secret via opaque credential_ref (never logged)", "sync"),
                (1, 3, "POST over DNS-pinned TLS 1.2+ (store=false, Api-Revision)", "sync"),
                (3, 1, "return response + token usage (or tool_call -> re-check)", "ret"),
                (1, 4, "commit external_calls, usage totals & reply provenance", "sync"),
                (1, 0, "render external reply badge; subsequent turns stay local", "ret"),
            ],
        )),
        ("fig_4_8_seq_remote_handoff", build_sequence(
            "Sequence Diagram: Remote Worker Handoff, Laptop-Off Execution, Fencing & Conflict Sync",
            [("User / UI", "Workers / Agents"), ("Workers Service", "workers.py"), ("Canonical Store", "SQLite v19"), ("Pinned SSH/TLS", "fyp.worker.v1"), ("Remote Daemon", "worker_daemon.py")],
            [
                (0, 1, "/agent move <name> --target ubuntu-vps (or UI Handoff)", "sync"),
                (1, 1, "pre-validate strict_local, enrollment, DMI & R12 classes", "self"),
                (1, 2, "stage approved snapshot (no .session/secrets) + fencing_token++", "sync"),
                (1, 3, "mutual HMAC-SHA256 dispatch(snapshot_sha256, lease, fence)", "sync"),
                (3, 4, "verify HMAC, store snapshot & persist durable worker_jobs", "sync"),
                (4, 1, "durable worker_ack -> mark ownership = remote_worker", "ret"),
                (0, 4, "LAPTOP POWERED OFF — Remote daemon executes wakeups independently", "note"),
                (0, 1, "laptop reconnects -> /remote sync (cursor-based resumable)", "sync"),
                (1, 4, "fetch new events, SHA-256 verified artifacts & changesets", "sync"),
                (4, 1, "detect local edits -> hold as conflict_local_modified (A19)", "ret"),
                (1, 0, "owner resolves keep_local / apply_remote; zero silent overwrite", "ret"),
            ],
        )),
        ("fig_4_9_act_routing_arbitration", build_fig_4_9_clean()),
        ("fig_4_10_act_tool_confinement", build_fig_4_10()),
        ("fig_4_11_act_agent_wakeup", build_fig_4_11()),
        ("fig_4_12_dfd_level0", build_fig_4_12()),
        ("fig_4_13_dfd_level1", build_fig_4_13()),
        ("fig_4_14_dfd_level2_inference", build_dfd_level2(
            "DFD Level-2: Context Assembly, Policy Filtering & Inference (Process 2.0)",
            [
                ("2.1", ["Parse Direct-User", "Command & Policy"]),
                ("2.2", ["Scope-First FTS5", "Retrieval & Filter"]),
                ("2.3", ["Exact Tokenizer", "Budget & Manifest"]),
                ("2.4", ["Route to Native", "or Granted Model"]),
            ],
            ["End User", "(Prompt)"], ["Native Worker /", "Ext. Provider"],
            [("D2", "Canonical SQLite (Memory/Grants)"), ("D1", "Verified GGUF Models"), ("D5", "Reply Traces & Manifests")],
            ["Auth Scope", "Allowed Sources", "Budgeted Prompt", "Streamed Tokens"],
        )),
        ("fig_4_15_dfd_level2_memory", build_dfd_level2(
            "DFD Level-2: Folder .session Projection & Memory Lifecycle (Process 3.0)",
            [
                ("3.1", ["Scan Workspace", "& Exclusions"]),
                ("3.2", ["Idle Local Fact", "Extraction Queue"]),
                ("3.3", ["Owner Review,", "Correct & Forget"]),
                ("3.4", ["Atomic .session", "JSON Projector"]),
            ],
            ["OS Watcher /", "User Chat"], ["Project Folder", ".session Files"],
            [("D2", "Canonical SQLite (Folders/Facts)"), ("D3", "Shadow & On-Disk .session"), ("D5", "Encrypted Export Archives")],
            ["Folder Fingerprints", "Proposed Facts", "Committed State", "fsync + rename"],
        )),
        ("fig_4_16_dfd_level2_tools", build_dfd_level2(
            "DFD Level-2: Confined Tool Execution & Approval Gateway (Process 4.0)",
            [
                ("4.1", ["Closed Schema", "& Path Check"]),
                ("4.2", ["Side-Effect Gate", "& Diff Approval"]),
                ("4.3", ["Bubblewrap /", "BiDi / ACP Exec"]),
                ("4.4", ["Changeset Hash,", "Undo & Trace"]),
            ],
            ["Model Proposal /", "Owner Request"], ["Confined OS", "Sandbox / Web"],
            [("D2", "SQLite (tool_calls / changesets)"), ("D3", "Read-Only .session Overlay"), ("D5", "Private Tool Artifacts")],
            ["Validated Args", "Approved Call", "Bounded Output", "Audited Effect"],
        )),
        ("fig_4_17_dfd_level2_remote", build_dfd_level2(
            "DFD Level-2: Remote Snapshot Packaging, Fencing & Resumable Sync (Process 7.0)",
            [
                ("7.1", ["Pin Host Key,", "DMI & HMAC Auth"]),
                ("7.2", ["Stage Snapshot", "& Fencing Token"]),
                ("7.3", ["Laptop-Off Job", "& Wakeup Exec"]),
                ("7.4", ["Cursor Sync,", "Conflicts & Purge"]),
            ],
            ["Owner /", "Supervisor"], ["User-Owned VPS /", "Cloud Linux VM"],
            [("D4", "Credential Vault (SSH/HMAC)"), ("D2", "SQLite (Dispatches/Fences)"), ("D5", "Verified Remote Artifacts")],
            ["Verified Worker", "Manifest+Fence", "Signed Events", "Conflict Review"],
        )),
    ]
    for name, (svg_text, w, h) in jobs:
        out = render_svg(name, svg_text, w, h)
        print(f"Rendered {out.name} ({w}x{h} -> {out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
