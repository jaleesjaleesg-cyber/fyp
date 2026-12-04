"""Canonical SQLite store with transactional events/outbox and checked migration."""
from contextlib import contextmanager, closing
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import threading
from fyp_contracts.models import identifier, now

MIGRATION = """
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE users (id TEXT PRIMARY KEY);
CREATE TABLE machines (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id));
CREATE TABLE projects (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), name TEXT NOT NULL);
CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), project_id TEXT REFERENCES projects(id), created_at TEXT NOT NULL);
CREATE TABLE commands (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), idempotency_key TEXT NOT NULL, request_sha256 TEXT NOT NULL, source TEXT NOT NULL CHECK(source='direct_ui'), created_at TEXT NOT NULL, UNIQUE(user_id,idempotency_key));
CREATE TABLE grants (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), command_id TEXT NOT NULL REFERENCES commands(id), job_id TEXT NOT NULL, capability TEXT NOT NULL, location TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT, policy_version INTEGER NOT NULL);
CREATE TABLE jobs (id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), user_id TEXT NOT NULL REFERENCES users(id), grant_id TEXT NOT NULL REFERENCES grants(id), command_id TEXT NOT NULL UNIQUE REFERENCES commands(id), status TEXT NOT NULL CHECK(status IN ('queued','running','cancel_requested','cancelled','completed','failed')), progress INTEGER NOT NULL DEFAULT 0, steps INTEGER NOT NULL CHECK(steps BETWEEN 1 AND 100), delay_ms INTEGER NOT NULL CHECK(delay_ms BETWEEN 20 AND 500), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT);
CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL REFERENCES sessions(id), session_sequence INTEGER NOT NULL, job_id TEXT REFERENCES jobs(id), user_id TEXT NOT NULL REFERENCES users(id), machine_id TEXT NOT NULL REFERENCES machines(id), created_at TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, UNIQUE(session_id,session_sequence));
CREATE TABLE outbox (event_seq INTEGER PRIMARY KEY REFERENCES events(seq), state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','delivered')));
CREATE TABLE artifacts (id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), sha256 TEXT NOT NULL, byte_size INTEGER NOT NULL CHECK(byte_size>=0), media_type TEXT NOT NULL);
CREATE INDEX events_session ON events(session_id,seq);
"""
CHECKSUM = hashlib.sha256(MIGRATION.encode()).hexdigest()

# v2: durable conversations. One session per conversation; messages keep their
# generation outcome (partial text survives cancellation/interruption).
MIGRATION_2 = """
CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), session_id TEXT NOT NULL UNIQUE REFERENCES sessions(id), title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id), command_id TEXT REFERENCES commands(id), grant_id TEXT REFERENCES grants(id), role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('complete','pending','streaming','cancel_requested','cancelled','failed')), model TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT);
CREATE INDEX messages_conversation ON messages(conversation_id,created_at);
CREATE INDEX conversations_updated ON conversations(user_id,updated_at);
"""
CHECKSUM_2 = hashlib.sha256(MIGRATION_2.encode()).hexdigest()

# v3 (M3): personal and folder memory, workspaces, .session projection outbox,
# FTS5 local retrieval, context manifests, durable fact extraction, and deletion tombstones.
MIGRATION_3 = """
CREATE TABLE IF NOT EXISTS workspace_projects (
    project_id TEXT PRIMARY KEY REFERENCES projects(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    root_path TEXT NOT NULL UNIQUE,
    privacy_policy TEXT NOT NULL DEFAULT 'local_only',
    registration_state TEXT NOT NULL DEFAULT 'ready' CHECK(registration_state IN ('scanning','ready','paused','error')),
    vcs_exclusion_configured INTEGER NOT NULL DEFAULT 0,
    custom_exclusions_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS folders (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    parent_id TEXT REFERENCES folders(id),
    relative_path TEXT NOT NULL,
    device_inode TEXT,
    content_fingerprint TEXT,
    location_history_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'eligible' CHECK(status IN ('eligible','excluded','read_only','foreign_conflict','missing','reconcile_needed')),
    status_reason TEXT,
    projection_revision INTEGER NOT NULL DEFAULT 0,
    projected_revision INTEGER NOT NULL DEFAULT 0,
    projection_status TEXT NOT NULL DEFAULT 'pending' CHECK(projection_status IN ('pending','current','shadow_only','conflict','failed')),
    last_projection_sha256 TEXT,
    conflict_source_folder_id TEXT,
    shadow_projection_json TEXT,
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id, relative_path)
);
CREATE INDEX IF NOT EXISTS folders_project ON folders(project_id, relative_path);
CREATE TABLE IF NOT EXISTS session_details (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
    title TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'in_progress' CHECK(outcome IN ('in_progress','succeeded','failed','interrupted','cancelled','mixed')),
    summary TEXT NOT NULL DEFAULT '',
    participants_json TEXT NOT NULL DEFAULT '["user","assistant"]',
    execution_locations_json TEXT NOT NULL DEFAULT '["local_runtime"]',
    temporary INTEGER NOT NULL DEFAULT 0,
    extract_facts INTEGER NOT NULL DEFAULT 1,
    folder_id TEXT,
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS session_folder_links (
    session_id TEXT NOT NULL REFERENCES sessions(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    folder_id TEXT NOT NULL REFERENCES folders(id),
    relationship TEXT NOT NULL CHECK(relationship IN ('direct','descendant_rollup')),
    activity_kind TEXT NOT NULL CHECK(activity_kind IN ('observed','modified','attempted','failed','completed','mixed')),
    first_event_id TEXT,
    last_event_id TEXT,
    first_activity_at TEXT NOT NULL,
    last_activity_at TEXT NOT NULL,
    summary TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('in_progress','succeeded','failed','interrupted','cancelled','mixed')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    completed_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, folder_id)
);
CREATE INDEX IF NOT EXISTS session_folder_links_folder ON session_folder_links(folder_id, last_activity_at DESC);
CREATE TABLE IF NOT EXISTS session_actions (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    job_id TEXT,
    event_id TEXT,
    tool_identity TEXT NOT NULL,
    operation_kind TEXT NOT NULL CHECK(operation_kind IN ('observe','modify','execute','analyze')),
    arguments_json TEXT NOT NULL DEFAULT '{}',
    grant_id TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('attempted','succeeded','failed','cancelled','interrupted')),
    target_paths_json TEXT NOT NULL DEFAULT '[]',
    result_summary TEXT NOT NULL DEFAULT '',
    error TEXT,
    side_effect_status TEXT NOT NULL DEFAULT 'none' CHECK(side_effect_status IN ('none','committed','reverted','uncertain'))
);
CREATE INDEX IF NOT EXISTS session_actions_session ON session_actions(session_id, started_at);
CREATE TABLE IF NOT EXISTS session_artifacts (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    job_id TEXT,
    event_id TEXT,
    folder_id TEXT,
    relative_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK(byte_size >= 0),
    media_type TEXT NOT NULL,
    source_revision TEXT,
    storage_location TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_artifacts_session ON session_artifacts(session_id, created_at);
CREATE TABLE IF NOT EXISTS session_decisions (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    source_event_id TEXT,
    project_id TEXT,
    folder_id TEXT,
    statement TEXT NOT NULL,
    effective_scope TEXT NOT NULL DEFAULT 'project',
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','superseded','revoked')),
    superseded_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_open_items (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    project_id TEXT,
    folder_id TEXT,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
    resolved_by_session_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_open_items_folder ON session_open_items(folder_id, status);
CREATE TABLE IF NOT EXISTS projection_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    folder_id TEXT NOT NULL REFERENCES folders(id),
    target_revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','writing','completed','shadow_only','conflict','failed')),
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(folder_id, target_revision)
);
CREATE INDEX IF NOT EXISTS projection_outbox_state ON projection_outbox(state, id);
CREATE TABLE IF NOT EXISTS memory_items (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    fact_key TEXT NOT NULL,
    text TEXT NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('preference','decision','ongoing_work','fact')),
    scope_type TEXT NOT NULL CHECK(scope_type IN ('user','project','folder')),
    scope_id TEXT,
    project_id TEXT,
    status TEXT NOT NULL CHECK(status IN ('proposed','active','superseded','expired','deleted')),
    trust_state TEXT NOT NULL CHECK(trust_state IN ('user_confirmed','observed','inferred','imported_untrusted')),
    sensitivity TEXT NOT NULL DEFAULT 'user_private' CHECK(sensitivity IN ('local_only','user_private','project_private','shareable')),
    source_session_id TEXT,
    source_message_id TEXT,
    source_event_id TEXT,
    source_excerpt TEXT,
    supersedes_id TEXT,
    superseded_by_id TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    freshness_checked_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS memory_items_scope ON memory_items(user_id, status, scope_type, project_id);
CREATE TABLE IF NOT EXISTS memory_extraction_queue (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    message_id TEXT,
    project_id TEXT,
    folder_id TEXT,
    content TEXT NOT NULL,
    role TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','processing','completed','failed','skipped')),
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS memory_extraction_state ON memory_extraction_queue(state, created_at);
CREATE TABLE IF NOT EXISTS context_manifests (
    id TEXT PRIMARY KEY,
    session_id TEXT,
    message_id TEXT,
    project_id TEXT,
    folder_id TEXT,
    destination TEXT NOT NULL DEFAULT 'local_runtime',
    total_budget_tokens INTEGER NOT NULL,
    reserved_output_tokens INTEGER NOT NULL,
    used_input_tokens INTEGER NOT NULL,
    system_tokens INTEGER NOT NULL,
    memory_tokens INTEGER NOT NULL,
    retrieval_tokens INTEGER NOT NULL,
    history_tokens INTEGER NOT NULL,
    history_turns_included INTEGER NOT NULL,
    history_turns_trimmed INTEGER NOT NULL,
    embeddings_used INTEGER NOT NULL DEFAULT 0,
    entries_json TEXT NOT NULL DEFAULT '[]',
    omitted_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS context_manifests_session ON context_manifests(session_id, created_at DESC);
CREATE TABLE IF NOT EXISTS deletion_records (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    affected_derived_json TEXT NOT NULL DEFAULT '{}',
    remote_sync_state TEXT NOT NULL DEFAULT 'not_applicable' CHECK(remote_sync_state IN ('not_applicable','pending_remote_ack','acknowledged')),
    created_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    item_id UNINDEXED,
    user_id UNINDEXED,
    scope_type UNINDEXED,
    scope_id UNINDEXED,
    project_id UNINDEXED,
    fact_key,
    text,
    category
);
CREATE VIRTUAL TABLE IF NOT EXISTS session_fts USING fts5(
    record_id UNINDEXED,
    session_id UNINDEXED,
    user_id UNINDEXED,
    project_id UNINDEXED,
    folder_id UNINDEXED,
    record_type UNINDEXED,
    title,
    content
);
"""
CHECKSUM_3 = hashlib.sha256(MIGRATION_3.encode()).hexdigest()
MIGRATION_4 = """
ALTER TABLE projection_outbox RENAME TO projection_outbox_v3;
CREATE TABLE projection_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    folder_id TEXT NOT NULL REFERENCES folders(id),
    target_revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','writing','completed','shadow_only','conflict','failed','superseded')),
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(folder_id,target_revision)
);
INSERT INTO projection_outbox SELECT * FROM projection_outbox_v3;
DROP TABLE projection_outbox_v3;
CREATE INDEX projection_outbox_state ON projection_outbox(state,id);
ALTER TABLE projection_outbox ADD COLUMN staging_name TEXT;
ALTER TABLE projection_outbox ADD COLUMN staging_identity TEXT;
ALTER TABLE workspace_projects ADD COLUMN disabled_defaults_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE folders ADD COLUMN scan_generation INTEGER NOT NULL DEFAULT 0;
CREATE TABLE workspace_scans (
    project_id TEXT PRIMARY KEY REFERENCES workspace_projects(project_id),
    root_identity TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE workspace_scan_queue (
    project_id TEXT NOT NULL REFERENCES workspace_projects(project_id),
    relative_path TEXT NOT NULL,
    parent_id TEXT REFERENCES folders(id),
    generation INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','done')),
    PRIMARY KEY(project_id, relative_path)
);
CREATE INDEX workspace_scan_pending ON workspace_scan_queue(project_id,state);
"""
CHECKSUM_4 = hashlib.sha256(MIGRATION_4.encode()).hexdigest()
MIGRATION_5 = "ALTER TABLE context_manifests ADD COLUMN accounting_json TEXT NOT NULL DEFAULT '{}';"
CHECKSUM_5 = hashlib.sha256(MIGRATION_5.encode()).hexdigest()
MIGRATION_6 = """
ALTER TABLE memory_items ADD COLUMN source_type TEXT NOT NULL DEFAULT 'imported_untrusted';
ALTER TABLE memory_items ADD COLUMN source_sha256 TEXT;
ALTER TABLE memory_items ADD COLUMN source_command_id TEXT REFERENCES commands(id);
ALTER TABLE memory_extraction_queue ADD COLUMN command_id TEXT REFERENCES commands(id);
ALTER TABLE memory_extraction_queue ADD COLUMN source_sha256 TEXT;
ALTER TABLE memory_extraction_queue ADD COLUMN model TEXT;
ALTER TABLE memory_extraction_queue ADD COLUMN grant_id TEXT REFERENCES grants(id);
ALTER TABLE memory_extraction_queue ADD COLUMN available_at TEXT;
CREATE INDEX memory_expiry ON memory_items(expires_at) WHERE expires_at IS NOT NULL AND status IN ('active','proposed');
CREATE TABLE memory_mutations (
    command_id TEXT PRIMARY KEY REFERENCES commands(id),
    operation TEXT NOT NULL,
    target_id TEXT,
    result_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE memory_suppressions (
    source_type TEXT NOT NULL CHECK(source_type IN ('conversation_turn','personal_fact')),
    source_id TEXT NOT NULL,
    reason TEXT NOT NULL CHECK(reason IN ('corrected','forgotten','expired','derived')),
    created_at TEXT NOT NULL,
    PRIMARY KEY(source_type,source_id)
);
"""
CHECKSUM_6 = hashlib.sha256(MIGRATION_6.encode()).hexdigest()
# v7 (B305): a durable explicit owner decision to keep an existing .session file
# unchanged; it applies only while that exact file content is still present.
MIGRATION_7 = """
ALTER TABLE folders ADD COLUMN owner_resolution TEXT CHECK(owner_resolution IS NULL OR owner_resolution IN ('keep_shadow'));
ALTER TABLE folders ADD COLUMN owner_resolution_sha256 TEXT;
"""
CHECKSUM_7 = hashlib.sha256(MIGRATION_7.encode()).hexdigest()
# v8 (B306): portable export/import provenance, content-free deletion records,
# known projection hashes, and retired folder identities. A directory replaced
# at the same path can start a new identity while the old history is retained,
# so path uniqueness applies only to current (non-retired) folder records.
# SQLite needs a table rebuild to change CHECK/UNIQUE constraints; the
# migration runs with foreign keys deferred and is verified before commit.
MIGRATION_8 = """
CREATE TABLE folders_v8 (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    parent_id TEXT REFERENCES folders(id),
    relative_path TEXT NOT NULL,
    device_inode TEXT,
    content_fingerprint TEXT,
    location_history_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'eligible' CHECK(status IN ('eligible','excluded','read_only','foreign_conflict','missing','reconcile_needed','retired')),
    status_reason TEXT,
    projection_revision INTEGER NOT NULL DEFAULT 0,
    projected_revision INTEGER NOT NULL DEFAULT 0,
    projection_status TEXT NOT NULL DEFAULT 'pending' CHECK(projection_status IN ('pending','current','shadow_only','conflict','failed')),
    last_projection_sha256 TEXT,
    conflict_source_folder_id TEXT,
    shadow_projection_json TEXT,
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    scan_generation INTEGER NOT NULL DEFAULT 0,
    owner_resolution TEXT CHECK(owner_resolution IS NULL OR owner_resolution IN ('keep_shadow')),
    owner_resolution_sha256 TEXT,
    retired_at TEXT,
    retired_reason TEXT
);
INSERT INTO folders_v8(id,project_id,parent_id,relative_path,device_inode,content_fingerprint,location_history_json,status,status_reason,
    projection_revision,projected_revision,projection_status,last_projection_sha256,conflict_source_folder_id,shadow_projection_json,summary,
    created_at,updated_at,scan_generation,owner_resolution,owner_resolution_sha256)
  SELECT id,project_id,parent_id,relative_path,device_inode,content_fingerprint,location_history_json,status,status_reason,
    projection_revision,projected_revision,projection_status,last_projection_sha256,conflict_source_folder_id,shadow_projection_json,summary,
    created_at,updated_at,scan_generation,owner_resolution,owner_resolution_sha256 FROM folders;
DROP TABLE folders;
ALTER TABLE folders_v8 RENAME TO folders;
CREATE INDEX folders_project ON folders(project_id, relative_path);
CREATE UNIQUE INDEX folders_current_path ON folders(project_id, relative_path) WHERE retired_at IS NULL;
CREATE TABLE projection_known_hashes (
    folder_id TEXT NOT NULL REFERENCES folders(id),
    sha256 TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(folder_id, sha256)
);
CREATE TABLE imports (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    command_id TEXT NOT NULL UNIQUE REFERENCES commands(id),
    mode TEXT NOT NULL CHECK(mode IN ('restore','merge')),
    file_sha256 TEXT NOT NULL,
    format_version INTEGER NOT NULL,
    source_user_id TEXT NOT NULL,
    source_machine_id TEXT NOT NULL,
    exported_at TEXT NOT NULL,
    fact_policy TEXT NOT NULL CHECK(fact_policy IN ('keep_confirmed','review_each')),
    counts_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE imported_sessions (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
    import_id TEXT NOT NULL REFERENCES imports(id)
);
ALTER TABLE memory_items ADD COLUMN import_id TEXT REFERENCES imports(id);
ALTER TABLE deletion_records ADD COLUMN reason TEXT NOT NULL DEFAULT 'owner_request';
ALTER TABLE deletion_records ADD COLUMN command_id TEXT REFERENCES commands(id);
CREATE INDEX deletion_records_target ON deletion_records(target_id);
"""
CHECKSUM_8 = hashlib.sha256(MIGRATION_8.encode()).hexdigest()
# v9 (B401): durable tool calls. One row per attempted call, committed before the
# tool runs, so a crash leaves an interrupted/uncertain record, never a silent
# success. Events stay content-free; arguments/results live here (results of
# tools that read private memory keep only a content-free summary).
MIGRATION_9 = """
CREATE TABLE tool_calls (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    message_id TEXT,
    command_id TEXT REFERENCES commands(id),
    grant_id TEXT REFERENCES grants(id),
    idempotency_key TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('direct_ui','model_proposal')),
    tool_name TEXT NOT NULL,
    tool_version INTEGER NOT NULL,
    side_effect TEXT NOT NULL CHECK(side_effect IN ('observe','local_edit','external_communication','publication','deletion','spending')),
    arguments_json TEXT NOT NULL,
    arguments_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('denied','invalid','running','cancel_requested','succeeded','failed','timed_out','cancelled','interrupted','uncertain')),
    error_kind TEXT CHECK(error_kind IS NULL OR error_kind IN ('denied','missing_capability','invalid_arguments','unknown_tool','missing_data','tool_error','timeout','cancelled','interrupted','uncertain_effect')),
    error TEXT,
    policy_json TEXT NOT NULL,
    result_json TEXT,
    result_summary_json TEXT,
    result_sha256 TEXT,
    side_effect_status TEXT NOT NULL DEFAULT 'none' CHECK(side_effect_status IN ('none','committed','reverted','uncertain')),
    timeout_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    reconciliation TEXT,
    reconciled_at TEXT,
    UNIQUE(session_id, idempotency_key)
);
CREATE INDEX tool_calls_session ON tool_calls(session_id, created_at);
CREATE INDEX tool_calls_message ON tool_calls(message_id) WHERE message_id IS NOT NULL;
CREATE INDEX tool_calls_active ON tool_calls(status) WHERE status IN ('running','cancel_requested');
"""
CHECKSUM_9 = hashlib.sha256(MIGRATION_9.encode()).hexdigest()
# v10 (B402): tool calls can wait for the owner's approval and carry their
# folder scope; changesets keep each file write's diff, hashes and the previous
# content so the owner can undo it. SQLite needs a rebuild to widen a CHECK.
COLUMNS_9 = ("id,user_id,session_id,message_id,command_id,grant_id,idempotency_key,source,tool_name,tool_version,side_effect,arguments_json,"
             "arguments_sha256,status,error_kind,error,policy_json,result_json,result_summary_json,result_sha256,side_effect_status,timeout_ms,"
             "created_at,started_at,ended_at,reconciliation,reconciled_at")
MIGRATION_10 = """
CREATE TABLE tool_calls_v10 (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    message_id TEXT,
    command_id TEXT REFERENCES commands(id),
    grant_id TEXT REFERENCES grants(id),
    idempotency_key TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('direct_ui','model_proposal')),
    tool_name TEXT NOT NULL,
    tool_version INTEGER NOT NULL,
    side_effect TEXT NOT NULL CHECK(side_effect IN ('observe','local_edit','external_communication','publication','deletion','spending')),
    arguments_json TEXT NOT NULL,
    arguments_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('needs_approval','denied','invalid','running','cancel_requested','succeeded','failed','timed_out','cancelled','interrupted','uncertain')),
    error_kind TEXT CHECK(error_kind IS NULL OR error_kind IN ('denied','missing_capability','invalid_arguments','unknown_tool','missing_data','tool_error','timeout','cancelled','interrupted','uncertain_effect')),
    error TEXT,
    policy_json TEXT NOT NULL,
    result_json TEXT,
    result_summary_json TEXT,
    result_sha256 TEXT,
    side_effect_status TEXT NOT NULL DEFAULT 'none' CHECK(side_effect_status IN ('none','committed','reverted','uncertain')),
    timeout_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    reconciliation TEXT,
    reconciled_at TEXT,
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    approved_at TEXT,
    UNIQUE(session_id, idempotency_key)
);
INSERT INTO tool_calls_v10(""" + COLUMNS_9 + """) SELECT """ + COLUMNS_9 + """ FROM tool_calls;
DROP TABLE tool_calls;
ALTER TABLE tool_calls_v10 RENAME TO tool_calls;
CREATE INDEX tool_calls_session ON tool_calls(session_id, created_at);
CREATE INDEX tool_calls_message ON tool_calls(message_id) WHERE message_id IS NOT NULL;
CREATE INDEX tool_calls_active ON tool_calls(status) WHERE status IN ('running','cancel_requested','needs_approval');
CREATE TABLE changesets (
    id TEXT PRIMARY KEY,
    call_id TEXT NOT NULL UNIQUE REFERENCES tool_calls(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    folder_id TEXT NOT NULL REFERENCES folders(id),
    relative_path TEXT NOT NULL,
    before_sha256 TEXT,
    after_sha256 TEXT NOT NULL,
    before_bytes INTEGER,
    after_bytes INTEGER NOT NULL,
    before_content BLOB,
    after_content BLOB,
    diff TEXT NOT NULL,
    diff_truncated INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK(state IN ('proposed','applied','reverted','declined','stale','failed')),
    created_at TEXT NOT NULL,
    applied_at TEXT,
    reverted_at TEXT,
    revert_command_id TEXT REFERENCES commands(id)
);
CREATE INDEX changesets_session ON changesets(session_id);
"""
CHECKSUM_10 = hashlib.sha256(MIGRATION_10.encode()).hexdigest()
# v11 (B403): traces. A configuration is a content-addressed record of what
# produced an output (model file digest, engine, compute plan, context budget,
# system prompt, offered tool versions, policy and relevant settings). Replies
# record theirs and a classified error kind; tool calls record theirs.
MIGRATION_11 = """
CREATE TABLE configurations (
    sha256 TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('reply','tool')),
    body_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE message_traces (
    message_id TEXT PRIMARY KEY REFERENCES messages(id),
    configuration_sha256 TEXT REFERENCES configurations(sha256),
    error_kind TEXT,
    updated_at TEXT NOT NULL
);
ALTER TABLE tool_calls ADD COLUMN configuration_sha256 TEXT REFERENCES configurations(sha256);
"""
CHECKSUM_11 = hashlib.sha256(MIGRATION_11.encode()).hexdigest()
# v12 (B404): sites the owner allows the dedicated web reader to use without
# asking each time. It is a permission, so it is never imported from an export.
MIGRATION_12 = """
CREATE TABLE connector_sites (
    host TEXT PRIMARY KEY,
    added_at TEXT NOT NULL,
    command_id TEXT NOT NULL REFERENCES commands(id)
);
"""
CHECKSUM_12 = hashlib.sha256(MIGRATION_12.encode()).hexdigest()
# v13 (F404-1): private artifacts produced by tool calls (browser screenshots).
MIGRATION_13 = """
CREATE TABLE tool_artifacts (
    id TEXT PRIMARY KEY,
    call_id TEXT NOT NULL REFERENCES tool_calls(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    media_type TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK(byte_size >= 0),
    content BLOB NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX tool_artifacts_call ON tool_artifacts(call_id);
CREATE INDEX tool_artifacts_session ON tool_artifacts(session_id);
"""
CHECKSUM_13 = hashlib.sha256(MIGRATION_13.encode()).hexdigest()
# v14 (B405/B406): versioned prompts, tool settings, and skills with rollback
# and pinned job/reply/delegation revisions; confined DeepSeek ACP harness runs.
MIGRATION_14 = """
CREATE TABLE skills (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    instructions TEXT NOT NULL,
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    restrict_to_allowed_tools INTEGER NOT NULL DEFAULT 0 CHECK(restrict_to_allowed_tools IN (0, 1)),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
    built_in INTEGER NOT NULL DEFAULT 0 CHECK(built_in IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE customization_revisions (
    revision_number INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    command_id TEXT REFERENCES commands(id),
    action TEXT NOT NULL CHECK(action IN ('initial','update','rollback','import')),
    rolled_back_to_revision INTEGER REFERENCES customization_revisions(revision_number),
    summary TEXT NOT NULL DEFAULT '',
    effective_sha256 TEXT NOT NULL,
    body_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX customization_revisions_sha ON customization_revisions(effective_sha256);
CREATE TABLE pinned_customizations (
    target_type TEXT NOT NULL CHECK(target_type IN ('message','job','harness_run')),
    target_id TEXT NOT NULL,
    revision_number INTEGER NOT NULL REFERENCES customization_revisions(revision_number),
    effective_sha256 TEXT NOT NULL,
    pinned_at TEXT NOT NULL,
    PRIMARY KEY (target_type, target_id)
);
CREATE TABLE harness_runs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    command_id TEXT REFERENCES commands(id),
    grant_id TEXT REFERENCES grants(id),
    tool_grant_id TEXT REFERENCES grants(id),
    adapter TEXT NOT NULL DEFAULT 'adapted_acp',
    acp_session_id TEXT,
    prompt TEXT NOT NULL,
    response_text TEXT NOT NULL DEFAULT '',
    thought_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN ('queued','running','cancel_requested','cancelled','completed','failed')),
    stop_reason TEXT,
    error_kind TEXT,
    error TEXT,
    model TEXT,
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    skill_id TEXT,
    customization_revision INTEGER REFERENCES customization_revisions(revision_number),
    customization_sha256 TEXT,
    configuration_sha256 TEXT REFERENCES configurations(sha256),
    tool_calls_count INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER,
    output_tokens INTEGER,
    seconds REAL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX harness_runs_session ON harness_runs(session_id, created_at);
CREATE INDEX harness_runs_user ON harness_runs(user_id, created_at DESC);
ALTER TABLE message_traces ADD COLUMN reasoning_text TEXT;
"""
CHECKSUM_14 = hashlib.sha256(MIGRATION_14.encode()).hexdigest()
# v15 (M5 B501-B504): external model provider connections (opaque credential_ref
# only, never raw keys), content-free daily/model usage accounting, explicit
# manual turn/job/responsibility external grants, and durable external call records.
MIGRATION_15 = """
CREATE TABLE external_providers (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    provider_kind TEXT NOT NULL CHECK(provider_kind IN ('gemini','openai_compatible')),
    display_name TEXT NOT NULL,
    credential_ref TEXT NOT NULL UNIQUE,
    credential_backend TEXT NOT NULL CHECK(credential_backend IN ('os_keyring_secret_service','profile_vault_0600','memory_test')),
    credential_fingerprint TEXT NOT NULL,
    endpoint_url TEXT NOT NULL,
    api_version TEXT NOT NULL,
    residency_region TEXT NOT NULL,
    retention_policy TEXT NOT NULL,
    store_remote INTEGER NOT NULL DEFAULT 0 CHECK(store_remote IN (0, 1)),
    billing_tier TEXT NOT NULL DEFAULT 'free_quota' CHECK(billing_tier IN ('free_quota','paid')),
    timeout_ms INTEGER NOT NULL DEFAULT 30000 CHECK(timeout_ms >= 500 AND timeout_ms <= 300000),
    allowed_models_json TEXT NOT NULL DEFAULT '[]',
    default_model TEXT NOT NULL,
    daily_call_limit INTEGER NOT NULL DEFAULT 20 CHECK(daily_call_limit >= 1),
    daily_token_limit INTEGER NOT NULL DEFAULT 250000 CHECK(daily_token_limit >= 100),
    daily_spend_usd_limit REAL NOT NULL DEFAULT 0.0 CHECK(daily_spend_usd_limit >= 0.0),
    model_daily_call_limits_json TEXT NOT NULL DEFAULT '{}',
    allow_loopback_test INTEGER NOT NULL DEFAULT 0 CHECK(allow_loopback_test IN (0, 1)),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
    last_tested_at TEXT,
    last_test_status TEXT CHECK(last_test_status IS NULL OR last_test_status IN ('passed','failed','denied')),
    last_test_detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX external_providers_user ON external_providers(user_id, created_at);
CREATE TABLE external_usage_totals (
    provider_id TEXT NOT NULL REFERENCES external_providers(id),
    day_utc TEXT NOT NULL,
    model TEXT NOT NULL,
    calls_count INTEGER NOT NULL DEFAULT 0 CHECK(calls_count >= 0),
    succeeded_count INTEGER NOT NULL DEFAULT 0 CHECK(succeeded_count >= 0),
    failed_count INTEGER NOT NULL DEFAULT 0 CHECK(failed_count >= 0),
    input_tokens INTEGER NOT NULL DEFAULT 0 CHECK(input_tokens >= 0),
    output_tokens INTEGER NOT NULL DEFAULT 0 CHECK(output_tokens >= 0),
    thought_tokens INTEGER NOT NULL DEFAULT 0 CHECK(thought_tokens >= 0),
    cached_tokens INTEGER NOT NULL DEFAULT 0 CHECK(cached_tokens >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK(total_tokens >= 0),
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0 CHECK(estimated_cost_usd >= 0.0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider_id, day_utc, model)
);
CREATE TABLE external_grants (
    id TEXT PRIMARY KEY REFERENCES grants(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    command_id TEXT NOT NULL REFERENCES commands(id),
    provider_id TEXT NOT NULL REFERENCES external_providers(id),
    scope_type TEXT NOT NULL CHECK(scope_type IN ('turn','job','responsibility')),
    scope_id TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id),
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    task_summary TEXT NOT NULL DEFAULT '',
    allowed_models_json TEXT NOT NULL,
    allowed_sensitivities_json TEXT NOT NULL DEFAULT '["shareable","project_private","user_private"]',
    allow_local_only INTEGER NOT NULL DEFAULT 0 CHECK(allow_local_only IN (0, 1)),
    allow_tool_results INTEGER NOT NULL DEFAULT 0 CHECK(allow_tool_results IN (0, 1)),
    allow_retries INTEGER NOT NULL DEFAULT 0 CHECK(allow_retries IN (0, 1)),
    allow_child_calls INTEGER NOT NULL DEFAULT 0 CHECK(allow_child_calls IN (0, 1)),
    max_calls INTEGER NOT NULL DEFAULT 1 CHECK(max_calls >= 1 AND max_calls <= 100),
    calls_used INTEGER NOT NULL DEFAULT 0 CHECK(calls_used >= 0),
    max_input_tokens INTEGER NOT NULL DEFAULT 32768 CHECK(max_input_tokens >= 64),
    max_output_tokens INTEGER NOT NULL DEFAULT 4096 CHECK(max_output_tokens >= 16),
    input_tokens_used INTEGER NOT NULL DEFAULT 0 CHECK(input_tokens_used >= 0),
    output_tokens_used INTEGER NOT NULL DEFAULT 0 CHECK(output_tokens_used >= 0),
    max_spend_usd REAL NOT NULL DEFAULT 0.0 CHECK(max_spend_usd >= 0.0),
    spend_used_usd REAL NOT NULL DEFAULT 0.0 CHECK(spend_used_usd >= 0.0),
    approved_manifest_sha256 TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoke_reason TEXT,
    policy_version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX external_grants_scope ON external_grants(user_id, scope_type, scope_id);
CREATE INDEX external_grants_provider ON external_grants(provider_id, created_at DESC);
CREATE TABLE external_calls (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_id TEXT REFERENCES sessions(id),
    message_id TEXT,
    job_id TEXT,
    run_id TEXT,
    command_id TEXT REFERENCES commands(id),
    grant_id TEXT REFERENCES grants(id),
    provider_id TEXT NOT NULL REFERENCES external_providers(id),
    provider_kind TEXT NOT NULL,
    model TEXT NOT NULL,
    endpoint_url TEXT NOT NULL,
    residency_region TEXT NOT NULL,
    store_remote INTEGER NOT NULL DEFAULT 0 CHECK(store_remote IN (0, 1)),
    call_kind TEXT NOT NULL CHECK(call_kind IN ('connection_test','turn','tool_continuation','retry','child_call')),
    manifest_id TEXT,
    outbound_sha256 TEXT,
    status TEXT NOT NULL CHECK(status IN ('denied','running','cancel_requested','succeeded','failed','timed_out','cancelled','revoked')),
    error_kind TEXT,
    error TEXT,
    http_status INTEGER,
    remote_interaction_id TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    thought_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    latency_ms INTEGER,
    timeout_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT
);
CREATE INDEX external_calls_session ON external_calls(session_id, created_at) WHERE session_id IS NOT NULL;
CREATE INDEX external_calls_provider ON external_calls(provider_id, created_at DESC);
CREATE INDEX external_calls_message ON external_calls(message_id) WHERE message_id IS NOT NULL;
"""
CHECKSUM_15 = hashlib.sha256(MIGRATION_15.encode()).hexdigest()
MIGRATION_16 = """
CREATE TABLE responsibilities (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    name TEXT NOT NULL,
    objective TEXT NOT NULL,
    completion_condition TEXT NOT NULL DEFAULT '',
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    skill_id TEXT,
    state TEXT NOT NULL CHECK(state IN ('draft','active','waiting','needs_input','paused','completed','stopped','failed')),
    execution_target TEXT NOT NULL DEFAULT 'local' CHECK(execution_target IN ('local','external_granted')),
    external_provider_id TEXT REFERENCES external_providers(id),
    external_model TEXT,
    external_grant_id TEXT REFERENCES grants(id),
    suggested_external_model TEXT,
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    limits_json TEXT NOT NULL,
    trigger_config_json TEXT NOT NULL,
    notification_policy_json TEXT NOT NULL,
    saved_permissions_json TEXT NOT NULL DEFAULT '{}',
    persistent_notes TEXT NOT NULL DEFAULT '',
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    unresolved_dependencies_json TEXT NOT NULL DEFAULT '[]',
    last_observation TEXT NOT NULL DEFAULT '',
    last_obs_sha256 TEXT,
    unchanged_streak INTEGER NOT NULL DEFAULT 0 CHECK(unchanged_streak >= 0),
    next_action TEXT NOT NULL DEFAULT '',
    next_action_reason TEXT NOT NULL DEFAULT '',
    runs_completed INTEGER NOT NULL DEFAULT 0 CHECK(runs_completed >= 0),
    tokens_used INTEGER NOT NULL DEFAULT 0 CHECK(tokens_used >= 0),
    external_calls_used INTEGER NOT NULL DEFAULT 0 CHECK(external_calls_used >= 0),
    external_spend_used_usd REAL NOT NULL DEFAULT 0.0 CHECK(external_spend_used_usd >= 0.0),
    customization_revision INTEGER,
    customization_sha256 TEXT,
    created_command_id TEXT REFERENCES commands(id),
    started_command_id TEXT REFERENCES commands(id),
    created_at TEXT NOT NULL,
    started_at TEXT,
    updated_at TEXT NOT NULL,
    stopped_at TEXT,
    last_error TEXT
);
CREATE INDEX responsibilities_user_state ON responsibilities(user_id, state, updated_at DESC);
CREATE INDEX responsibilities_session ON responsibilities(session_id);
CREATE TABLE agent_runs (
    id TEXT PRIMARY KEY,
    responsibility_id TEXT NOT NULL REFERENCES responsibilities(id),
    parent_run_id TEXT REFERENCES agent_runs(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    command_id TEXT REFERENCES commands(id),
    grant_id TEXT REFERENCES grants(id),
    tool_grant_id TEXT REFERENCES grants(id),
    external_grant_id TEXT REFERENCES grants(id),
    wakeup_id TEXT,
    attempt_number INTEGER NOT NULL DEFAULT 1 CHECK(attempt_number >= 1),
    logical_task_id TEXT NOT NULL,
    trigger_kind TEXT NOT NULL CHECK(trigger_kind IN ('manual_start','manual_run','one_time','interval','filesystem_change','dependent_run','agent_followup','recovery','child_delegation')),
    trigger_reason TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued','leased','running','waiting_input','checkpointed','succeeded','failed','cancelled','needs_reconciliation')),
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    max_steps INTEGER NOT NULL CHECK(max_steps >= 1 AND max_steps <= 64),
    steps_completed INTEGER NOT NULL DEFAULT 0 CHECK(steps_completed >= 0),
    max_tokens INTEGER NOT NULL CHECK(max_tokens >= 64),
    tokens_used INTEGER NOT NULL DEFAULT 0 CHECK(tokens_used >= 0),
    max_seconds INTEGER NOT NULL CHECK(max_seconds >= 1 AND max_seconds <= 3600),
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    steering_applied_seq INTEGER NOT NULL DEFAULT 0,
    output_summary TEXT NOT NULL DEFAULT '',
    reasoning_text TEXT,
    state_changed INTEGER NOT NULL DEFAULT 0 CHECK(state_changed IN (0, 1)),
    error_kind TEXT,
    error TEXT,
    model_used TEXT,
    location_used TEXT NOT NULL DEFAULT 'local_runtime',
    customization_revision INTEGER,
    customization_sha256 TEXT,
    configuration_sha256 TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    updated_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE INDEX agent_runs_resp ON agent_runs(responsibility_id, created_at DESC);
CREATE INDEX agent_runs_parent ON agent_runs(parent_run_id, created_at) WHERE parent_run_id IS NOT NULL;
CREATE INDEX agent_runs_status ON agent_runs(status, created_at);
CREATE INDEX agent_runs_session ON agent_runs(session_id, created_at);
CREATE TABLE agent_wakeups (
    id TEXT PRIMARY KEY,
    responsibility_id TEXT NOT NULL REFERENCES responsibilities(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK(kind IN ('one_time','interval','filesystem_change','dependent_run','agent_followup','manual')),
    reason TEXT NOT NULL,
    next_action_reason TEXT NOT NULL DEFAULT '',
    scope_json TEXT NOT NULL DEFAULT '{}',
    dedup_key TEXT NOT NULL,
    dependent_run_id TEXT REFERENCES agent_runs(id),
    eligible_at TEXT NOT NULL,
    coalesced_count INTEGER NOT NULL DEFAULT 1 CHECK(coalesced_count >= 1),
    backoff_attempt INTEGER NOT NULL DEFAULT 0 CHECK(backoff_attempt >= 0),
    cursor_sha256 TEXT,
    state TEXT NOT NULL CHECK(state IN ('scheduled','processing','fired','skipped_unchanged','cancelled','superseded')),
    resulting_run_id TEXT REFERENCES agent_runs(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX agent_wakeups_active_dedup ON agent_wakeups(responsibility_id, dedup_key) WHERE state IN ('scheduled','processing');
CREATE INDEX agent_wakeups_due ON agent_wakeups(state, eligible_at);
CREATE INDEX agent_wakeups_resp ON agent_wakeups(responsibility_id, created_at DESC);
CREATE TABLE agent_steerings (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    responsibility_id TEXT NOT NULL REFERENCES responsibilities(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    command_id TEXT REFERENCES commands(id),
    instruction TEXT NOT NULL,
    invalidate_grants INTEGER NOT NULL DEFAULT 0 CHECK(invalidate_grants IN (0, 1)),
    state TEXT NOT NULL CHECK(state IN ('pending','applied','superseded','cancelled')),
    applied_run_id TEXT REFERENCES agent_runs(id),
    created_at TEXT NOT NULL,
    applied_at TEXT
);
CREATE INDEX agent_steerings_resp ON agent_steerings(responsibility_id, seq DESC);
CREATE TABLE agent_notifications (
    id TEXT PRIMARY KEY,
    responsibility_id TEXT NOT NULL REFERENCES responsibilities(id),
    run_id TEXT REFERENCES agent_runs(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK(kind IN ('result','failure','needs_input','material_change')),
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    read_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX agent_notifications_user ON agent_notifications(user_id, created_at DESC);
CREATE TABLE event_consumers (
    consumer_id TEXT PRIMARY KEY,
    cursor_seq INTEGER NOT NULL DEFAULT 0 CHECK(cursor_seq >= 0),
    updated_at TEXT NOT NULL
);
"""
CHECKSUM_16 = hashlib.sha256(MIGRATION_16.encode()).hexdigest()
MIGRATION_17 = """
CREATE TABLE remote_workers (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    profile_kind TEXT NOT NULL CHECK(profile_kind IN ('vps','gcp_vm','azure_vm')),
    qualification TEXT NOT NULL CHECK(qualification IN ('verified_m7','pending_m8_verification')),
    transport_kind TEXT NOT NULL CHECK(transport_kind IN ('ssh','https_worker')),
    host TEXT NOT NULL,
    port INTEGER NOT NULL CHECK(port >= 1 AND port <= 65535),
    ssh_user TEXT,
    ssh_auth_mode TEXT NOT NULL DEFAULT 'none' CHECK(ssh_auth_mode IN ('password','private_key','agent','none')),
    ssh_private_key_path TEXT,
    endpoint_url TEXT,
    remote_state_dir TEXT NOT NULL,
    auth_credential_ref TEXT,
    auth_credential_backend TEXT,
    hmac_credential_ref TEXT NOT NULL,
    hmac_credential_backend TEXT,
    pinned_host_key TEXT,
    pinned_host_key_fingerprint TEXT,
    pinned_tls_cert_sha256 TEXT,
    enrollment_id TEXT,
    worker_instance_id TEXT,
    worker_identity_fingerprint TEXT,
    protocol_version TEXT,
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    allow_remote_inference INTEGER NOT NULL DEFAULT 0 CHECK(allow_remote_inference IN (0, 1)),
    allow_remote_tools INTEGER NOT NULL DEFAULT 0 CHECK(allow_remote_tools IN (0, 1)),
    cost_owner TEXT NOT NULL DEFAULT 'user_owned' CHECK(cost_owner IN ('user_owned')),
    cost_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','enrolled','unreachable','incompatible','impostor_detected','revoked')),
    last_verified_at TEXT,
    last_seen_at TEXT,
    last_error_kind TEXT,
    last_error TEXT,
    revoked_at TEXT,
    revoke_reason TEXT,
    created_command_id TEXT REFERENCES commands(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX remote_workers_user ON remote_workers(user_id, updated_at DESC);
CREATE TABLE remote_grants (
    id TEXT PRIMARY KEY REFERENCES grants(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    command_id TEXT NOT NULL REFERENCES commands(id),
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    scope_type TEXT NOT NULL CHECK(scope_type IN ('job','responsibility')),
    scope_id TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id),
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    allow_remote_inference INTEGER NOT NULL DEFAULT 0 CHECK(allow_remote_inference IN (0, 1)),
    allow_remote_tools INTEGER NOT NULL DEFAULT 0 CHECK(allow_remote_tools IN (0, 1)),
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    allowed_sensitivities_json TEXT NOT NULL DEFAULT '["shareable","project_private","user_private"]',
    allow_local_only INTEGER NOT NULL DEFAULT 0 CHECK(allow_local_only IN (0, 1)),
    approved_manifest_sha256 TEXT,
    max_runs INTEGER NOT NULL CHECK(max_runs >= 1),
    runs_used INTEGER NOT NULL DEFAULT 0 CHECK(runs_used >= 0),
    max_steps INTEGER NOT NULL CHECK(max_steps >= 1),
    max_seconds INTEGER NOT NULL CHECK(max_seconds >= 1),
    lease_seconds INTEGER NOT NULL CHECK(lease_seconds >= 1),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoke_reason TEXT,
    policy_version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX remote_grants_worker ON remote_grants(worker_id, created_at DESC);
CREATE INDEX remote_grants_scope ON remote_grants(scope_type, scope_id);
CREATE TABLE remote_snapshots (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    manifest_id TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    files_json TEXT NOT NULL DEFAULT '[]',
    selected_memory_json TEXT NOT NULL DEFAULT '[]',
    excluded_items_json TEXT NOT NULL DEFAULT '[]',
    bundle_path TEXT,
    byte_size INTEGER NOT NULL DEFAULT 0 CHECK(byte_size >= 0),
    created_at TEXT NOT NULL
);
CREATE INDEX remote_snapshots_session ON remote_snapshots(session_id, created_at DESC);
CREATE TABLE remote_task_fences (
    logical_task_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    current_fencing_token INTEGER NOT NULL CHECK(current_fencing_token >= 1),
    owner_location TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE remote_dispatches (
    id TEXT PRIMARY KEY,
    logical_task_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id),
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    responsibility_id TEXT REFERENCES responsibilities(id),
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    command_id TEXT REFERENCES commands(id),
    grant_id TEXT NOT NULL REFERENCES grants(id),
    snapshot_id TEXT NOT NULL REFERENCES remote_snapshots(id),
    manifest_sha256 TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('one_off_job','agent_handoff')),
    objective TEXT NOT NULL,
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    allow_remote_inference INTEGER NOT NULL DEFAULT 0 CHECK(allow_remote_inference IN (0, 1)),
    allow_remote_tools INTEGER NOT NULL DEFAULT 0 CHECK(allow_remote_tools IN (0, 1)),
    limits_json TEXT NOT NULL DEFAULT '{}',
    wakeup_interval_seconds INTEGER,
    required_laptop_paths_json TEXT NOT NULL DEFAULT '[]',
    remote_actions_json TEXT NOT NULL DEFAULT '[]',
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    fencing_token INTEGER NOT NULL CHECK(fencing_token >= 1),
    owner_location TEXT NOT NULL CHECK(owner_location IN ('local_pending_ack','remote_worker','reclaimed_local','settled')),
    submission_state TEXT NOT NULL CHECK(submission_state IN ('intent_committed','ack_uncertain','acknowledged','rejected')),
    remote_status TEXT NOT NULL CHECK(remote_status IN ('queued','leased','running','waiting_input','checkpointed','succeeded','failed','cancelled','lease_expired','needs_reconciliation')),
    cancel_state TEXT NOT NULL DEFAULT 'none' CHECK(cancel_state IN ('none','cancel_requested_pending_ack','confirmed_cancelled','lease_expired')),
    lease_seconds INTEGER NOT NULL CHECK(lease_seconds >= 1),
    lease_expires_at TEXT,
    ack_worker_instance_id TEXT,
    ack_at TEXT,
    remote_event_cursor INTEGER NOT NULL DEFAULT 0 CHECK(remote_event_cursor >= 0),
    output_summary TEXT NOT NULL DEFAULT '',
    missing_dependency TEXT,
    error_kind TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE UNIQUE INDEX remote_dispatches_user_idem ON remote_dispatches(user_id, idempotency_key);
CREATE INDEX remote_dispatches_worker ON remote_dispatches(worker_id, updated_at DESC);
CREATE INDEX remote_dispatches_session ON remote_dispatches(session_id, created_at DESC);
CREATE INDEX remote_dispatches_logical ON remote_dispatches(logical_task_id, fencing_token DESC);
CREATE TABLE remote_sync_events (
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    remote_event_seq INTEGER NOT NULL,
    remote_event_id TEXT NOT NULL,
    dispatch_id TEXT,
    local_event_id TEXT,
    imported_at TEXT NOT NULL,
    PRIMARY KEY(worker_id, remote_event_id)
);
CREATE TABLE remote_artifacts (
    id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL REFERENCES remote_dispatches(id),
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    remote_artifact_id TEXT NOT NULL,
    relative_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK(byte_size >= 0),
    media_type TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(worker_id, remote_artifact_id)
);
CREATE INDEX remote_artifacts_session ON remote_artifacts(session_id, created_at DESC);
CREATE TABLE remote_changesets (
    id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL REFERENCES remote_dispatches(id),
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    remote_changeset_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    base_sha256 TEXT,
    remote_after_sha256 TEXT NOT NULL,
    local_current_sha256 TEXT,
    after_content TEXT NOT NULL,
    diff TEXT NOT NULL,
    conflict_status TEXT NOT NULL CHECK(conflict_status IN ('clean','conflict_local_modified')),
    resolution_state TEXT NOT NULL DEFAULT 'pending_review' CHECK(resolution_state IN ('pending_review','applied','kept_local','dismissed')),
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE(worker_id, remote_changeset_id)
);
CREATE INDEX remote_changesets_session ON remote_changesets(session_id, created_at DESC);
CREATE TABLE remote_deletion_queue (
    id TEXT PRIMARY KEY,
    deletion_id TEXT NOT NULL REFERENCES deletion_records(id),
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    dispatch_ids_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','acknowledged')),
    created_at TEXT NOT NULL,
    acked_at TEXT,
    UNIQUE(deletion_id, worker_id)
);
CREATE INDEX remote_deletion_pending ON remote_deletion_queue(worker_id, state);
CREATE TABLE responsibilities_v17 (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    name TEXT NOT NULL,
    objective TEXT NOT NULL,
    completion_condition TEXT NOT NULL DEFAULT '',
    project_id TEXT REFERENCES projects(id),
    folder_id TEXT REFERENCES folders(id),
    skill_id TEXT,
    state TEXT NOT NULL CHECK(state IN ('draft','active','waiting','needs_input','paused','completed','stopped','failed')),
    execution_target TEXT NOT NULL DEFAULT 'local' CHECK(execution_target IN ('local','external_granted','remote_worker')),
    external_provider_id TEXT REFERENCES external_providers(id),
    external_model TEXT,
    external_grant_id TEXT REFERENCES grants(id),
    suggested_external_model TEXT,
    remote_worker_id TEXT REFERENCES remote_workers(id),
    remote_grant_id TEXT REFERENCES grants(id),
    remote_dispatch_id TEXT,
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    limits_json TEXT NOT NULL,
    trigger_config_json TEXT NOT NULL,
    notification_policy_json TEXT NOT NULL,
    saved_permissions_json TEXT NOT NULL DEFAULT '{}',
    persistent_notes TEXT NOT NULL DEFAULT '',
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    unresolved_dependencies_json TEXT NOT NULL DEFAULT '[]',
    last_observation TEXT NOT NULL DEFAULT '',
    last_obs_sha256 TEXT,
    unchanged_streak INTEGER NOT NULL DEFAULT 0 CHECK(unchanged_streak >= 0),
    next_action TEXT NOT NULL DEFAULT '',
    next_action_reason TEXT NOT NULL DEFAULT '',
    runs_completed INTEGER NOT NULL DEFAULT 0 CHECK(runs_completed >= 0),
    tokens_used INTEGER NOT NULL DEFAULT 0 CHECK(tokens_used >= 0),
    external_calls_used INTEGER NOT NULL DEFAULT 0 CHECK(external_calls_used >= 0),
    external_spend_used_usd REAL NOT NULL DEFAULT 0.0 CHECK(external_spend_used_usd >= 0.0),
    customization_revision INTEGER,
    customization_sha256 TEXT,
    created_command_id TEXT REFERENCES commands(id),
    started_command_id TEXT REFERENCES commands(id),
    created_at TEXT NOT NULL,
    started_at TEXT,
    updated_at TEXT NOT NULL,
    stopped_at TEXT,
    last_error TEXT
);
INSERT INTO responsibilities_v17(
    id,user_id,session_id,name,objective,completion_condition,project_id,folder_id,skill_id,state,execution_target,
    external_provider_id,external_model,external_grant_id,suggested_external_model,allowed_tools_json,limits_json,
    trigger_config_json,notification_policy_json,saved_permissions_json,persistent_notes,checkpoint_json,
    unresolved_dependencies_json,last_observation,last_obs_sha256,unchanged_streak,next_action,next_action_reason,
    runs_completed,tokens_used,external_calls_used,external_spend_used_usd,customization_revision,customization_sha256,
    created_command_id,started_command_id,created_at,started_at,updated_at,stopped_at,last_error
) SELECT
    id,user_id,session_id,name,objective,completion_condition,project_id,folder_id,skill_id,state,execution_target,
    external_provider_id,external_model,external_grant_id,suggested_external_model,allowed_tools_json,limits_json,
    trigger_config_json,notification_policy_json,saved_permissions_json,persistent_notes,checkpoint_json,
    unresolved_dependencies_json,last_observation,last_obs_sha256,unchanged_streak,next_action,next_action_reason,
    runs_completed,tokens_used,external_calls_used,external_spend_used_usd,customization_revision,customization_sha256,
    created_command_id,started_command_id,created_at,started_at,updated_at,stopped_at,last_error
FROM responsibilities;
DROP TABLE responsibilities;
ALTER TABLE responsibilities_v17 RENAME TO responsibilities;
CREATE INDEX responsibilities_user_state ON responsibilities(user_id, state, updated_at DESC);
CREATE INDEX responsibilities_session ON responsibilities(session_id);
"""
CHECKSUM_17 = hashlib.sha256(MIGRATION_17.encode()).hexdigest()
# v18 (M8 B801-B803): provider-specific Google Cloud Compute Engine & Microsoft Azure VM
# profile metadata, honest live-verification state, and durable worker connection diagnostics.
MIGRATION_18 = """
ALTER TABLE remote_workers ADD COLUMN profile_configured INTEGER NOT NULL DEFAULT 1 CHECK(profile_configured IN (0, 1));
ALTER TABLE remote_workers ADD COLUMN live_verification_status TEXT NOT NULL DEFAULT 'pending_live_vm' CHECK(live_verification_status IN ('verified_live_vps','verified_live_cloud_vm','pending_live_vm'));
ALTER TABLE remote_workers ADD COLUMN cloud_profile_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE remote_workers ADD COLUMN last_diagnosed_at TEXT;
ALTER TABLE remote_workers ADD COLUMN last_diagnostic_status TEXT CHECK(last_diagnostic_status IS NULL OR last_diagnostic_status IN ('healthy','degraded','blocked','unreachable','impostor_detected','incompatible'));
UPDATE remote_workers SET live_verification_status='verified_live_vps', profile_configured=1 WHERE profile_kind='vps';
UPDATE remote_workers SET profile_configured=0 WHERE profile_kind IN ('gcp_vm','azure_vm') AND cloud_profile_json='{}';
CREATE TABLE worker_diagnostics (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    worker_id TEXT NOT NULL REFERENCES remote_workers(id),
    command_id TEXT REFERENCES commands(id),
    overall_status TEXT NOT NULL CHECK(overall_status IN ('healthy','degraded','blocked','unreachable','impostor_detected','incompatible')),
    summary TEXT NOT NULL,
    checks_json TEXT NOT NULL DEFAULT '[]',
    remediation_json TEXT NOT NULL DEFAULT '[]',
    cleanup_json TEXT NOT NULL DEFAULT '{}',
    latency_ms INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX worker_diagnostics_worker ON worker_diagnostics(worker_id, created_at DESC);
CREATE INDEX worker_diagnostics_user ON worker_diagnostics(user_id, created_at DESC);
"""
CHECKSUM_18 = hashlib.sha256(MIGRATION_18.encode()).hexdigest()
# v19 (M9 B901): expand external_providers.provider_kind CHECK constraint to
# support the second first-class external model adapter ('anthropic' Messages API)
# alongside 'gemini' and 'openai_compatible' without altering grants, calls, or usage rows.
MIGRATION_19 = """
CREATE TABLE external_providers_new (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    provider_kind TEXT NOT NULL CHECK(provider_kind IN ('gemini','anthropic','openai_compatible')),
    display_name TEXT NOT NULL,
    credential_ref TEXT NOT NULL UNIQUE,
    credential_backend TEXT NOT NULL CHECK(credential_backend IN ('os_keyring_secret_service','profile_vault_0600','memory_test')),
    credential_fingerprint TEXT NOT NULL,
    endpoint_url TEXT NOT NULL,
    api_version TEXT NOT NULL,
    residency_region TEXT NOT NULL,
    retention_policy TEXT NOT NULL,
    store_remote INTEGER NOT NULL DEFAULT 0 CHECK(store_remote IN (0, 1)),
    billing_tier TEXT NOT NULL DEFAULT 'free_quota' CHECK(billing_tier IN ('free_quota','paid')),
    timeout_ms INTEGER NOT NULL DEFAULT 30000 CHECK(timeout_ms >= 500 AND timeout_ms <= 300000),
    allowed_models_json TEXT NOT NULL DEFAULT '[]',
    default_model TEXT NOT NULL,
    daily_call_limit INTEGER NOT NULL DEFAULT 20 CHECK(daily_call_limit >= 1),
    daily_token_limit INTEGER NOT NULL DEFAULT 250000 CHECK(daily_token_limit >= 100),
    daily_spend_usd_limit REAL NOT NULL DEFAULT 0.0 CHECK(daily_spend_usd_limit >= 0.0),
    model_daily_call_limits_json TEXT NOT NULL DEFAULT '{}',
    allow_loopback_test INTEGER NOT NULL DEFAULT 0 CHECK(allow_loopback_test IN (0, 1)),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
    last_tested_at TEXT,
    last_test_status TEXT CHECK(last_test_status IS NULL OR last_test_status IN ('passed','failed','denied')),
    last_test_detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT INTO external_providers_new SELECT
    id, user_id, provider_kind, display_name, credential_ref, credential_backend,
    credential_fingerprint, endpoint_url, api_version, residency_region, retention_policy,
    store_remote, billing_tier, timeout_ms, allowed_models_json, default_model,
    daily_call_limit, daily_token_limit, daily_spend_usd_limit, model_daily_call_limits_json,
    allow_loopback_test, enabled, last_tested_at, last_test_status, last_test_detail,
    created_at, updated_at
FROM external_providers;
DROP TABLE external_providers;
ALTER TABLE external_providers_new RENAME TO external_providers;
CREATE INDEX external_providers_user ON external_providers(user_id, created_at);
"""
CHECKSUM_19 = hashlib.sha256(MIGRATION_19.encode()).hexdigest()
REBUILDS = {8, 10, 17, 19}  # Migrations that rebuild a referenced table (foreign keys deferred).
SCHEMA_VERSION = 19


class Store:
    def __init__(self, path, *, isolated_secrets: bool = False):
        self.path = Path(path)
        self.isolated_secrets = bool(isolated_secrets)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("Database symlinks are not accepted")
        self.path.touch(mode=0o600, exist_ok=True)
        self.path.chmod(0o600)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        try:
            self._migrate()
        except BaseException:
            self.db.close()
            raise
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        # Deleted or erased content is overwritten in the file rather than left
        # in free pages; FTS5 removes deleted tokens from its index immediately.
        self.db.execute("PRAGMA secure_delete=ON")
        with self.transaction() as db:
            for table in ("memory_fts", "session_fts"):
                db.execute(f"INSERT INTO {table}({table}, rank) VALUES ('secure-delete', 1)")
        with self.transaction() as db:
            values = dict(db.execute("SELECT key,value FROM metadata"))
            if "user_id" not in values:
                user, machine = identifier(), identifier()
                db.execute("INSERT INTO users VALUES (?)", (user,))
                db.execute("INSERT INTO machines VALUES (?,?)", (machine, user))
                db.executemany("INSERT INTO metadata VALUES (?,?)", [("user_id", user), ("machine_id", machine)])
            self.identity = {"version": 1, **dict(db.execute("SELECT key,value FROM metadata"))}

    def _checksum(self, number, expected):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (f"migration_{number}_sha256",)).fetchone()
        if row is None or row[0] != expected:
            raise RuntimeError("Migration checksum mismatch")

    def _upgrade_backup(self, version):
        backup = self.path.with_name(self.path.name + f".before-v{version}-" + identifier())
        # Backups contain private conversations too, even under a permissive umask.
        backup.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(backup)) as destination:
            self.db.backup(destination)

    def _migrate(self):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError("Database is newer than this supervisor; restore with a compatible build")
        migrations = [(MIGRATION, CHECKSUM), (MIGRATION_2, CHECKSUM_2), (MIGRATION_3, CHECKSUM_3), (MIGRATION_4, CHECKSUM_4), (MIGRATION_5, CHECKSUM_5), (MIGRATION_6, CHECKSUM_6), (MIGRATION_7, CHECKSUM_7), (MIGRATION_8, CHECKSUM_8), (MIGRATION_9, CHECKSUM_9), (MIGRATION_10, CHECKSUM_10), (MIGRATION_11, CHECKSUM_11), (MIGRATION_12, CHECKSUM_12), (MIGRATION_13, CHECKSUM_13), (MIGRATION_14, CHECKSUM_14), (MIGRATION_15, CHECKSUM_15), (MIGRATION_16, CHECKSUM_16), (MIGRATION_17, CHECKSUM_17), (MIGRATION_18, CHECKSUM_18), (MIGRATION_19, CHECKSUM_19)]
        for number in range(1, version + 1):
            self._checksum(number, migrations[number - 1][1])
        if version == 0 and self.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
            self._upgrade_backup(1)
            raise RuntimeError("Unversioned database has existing tables; preserved backup, refusing destructive migration")
        for number in range(version + 1, SCHEMA_VERSION + 1):
            script, checksum = migrations[number - 1]
            if version:
                self._upgrade_backup(number)
            # Recover the unfinished M3 draft: it applied checked additive tables
            # under user_version=2. Preserve them and advance the real version.
            existing = self.db.execute("SELECT value FROM metadata WHERE key=?", (f"migration_{number}_sha256",)).fetchone() if number > 1 else None
            if existing is not None:
                self._checksum(number, checksum)
                self.db.execute(f"PRAGMA user_version={number}")
                continue
            rebuild = number in REBUILDS
            try:
                if rebuild:
                    # PRAGMA foreign_keys is ignored inside a transaction.
                    self.db.execute("PRAGMA foreign_keys=OFF")
                self.db.executescript("BEGIN IMMEDIATE;" + script
                    + f"INSERT INTO metadata VALUES ('migration_{number}_sha256','{checksum}');"
                    + f"PRAGMA user_version={number};")
                if rebuild and self.db.execute("PRAGMA foreign_key_check").fetchone():
                    raise RuntimeError(f"Migration {number} would break existing references; database left unchanged")
                self.db.execute("COMMIT")
            except BaseException:
                if self.db.in_transaction:
                    self.db.rollback()
                raise
            finally:
                if rebuild:
                    self.db.execute("PRAGMA foreign_keys=ON")

    @contextmanager
    def transaction(self):
        with self.lock:
            nested = self.db.in_transaction
            if nested:
                # A failed nested operation must not leak half its writes when
                # the outer caller catches the exception and commits.
                self.db.execute("SAVEPOINT nested_" + (key := identifier().replace("-", "")))
            else:
                self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                if nested:
                    self.db.execute("RELEASE nested_" + key)
                else:
                    self.db.commit()
            except BaseException:
                if nested:
                    self.db.execute("ROLLBACK TO nested_" + key)
                    self.db.execute("RELEASE nested_" + key)
                else:
                    self.db.rollback()
                raise

    def event(self, db, *, session_id, job_id, kind, data):
        ordinal = db.execute("SELECT COALESCE(MAX(session_sequence),0)+1 FROM events WHERE session_id=?", (session_id,)).fetchone()[0]
        cursor = db.execute("INSERT INTO events(id,session_id,session_sequence,job_id,user_id,machine_id,created_at,kind,data) VALUES (?,?,?,?,?,?,?,?,?)",
                            (identifier(), session_id, ordinal, job_id, self.identity["user_id"], self.identity["machine_id"], now(), kind, json.dumps(data)))
        db.execute("INSERT INTO outbox(event_seq) VALUES (?)", (cursor.lastrowid,))
        from fyp_supervisor.history import capture_event
        capture_event(db, session_id=session_id, kind=kind, data=data)
        if kind.startswith(('message.', 'job.', 'agent.')):
            db.execute("UPDATE session_folder_links SET outcome=(SELECT outcome FROM session_details WHERE session_id=?),last_activity_at=? WHERE session_id=? AND attempt_count=0", (session_id, now(), session_id))
        from fyp_supervisor.projections import queue_session
        queue_session(db, session_id)
        return db.execute("SELECT id FROM events WHERE seq=?", (cursor.lastrowid,)).fetchone()[0]

    def events(self, after=0, limit=256):
        with self.lock:
            rows = self.db.execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?", (after, limit)).fetchall()
        return [{"version": 1, "event_id": r["id"], "seq": r["seq"], "session_sequence": r["session_sequence"],
                 "session_id": r["session_id"], "job_id": r["job_id"], "user_id": r["user_id"], "machine_id": r["machine_id"],
                 "created_at": r["created_at"], "kind": r["kind"], "data": json.loads(r["data"]),
                 "privacy": "local_only", "configuration_version": 1} for r in rows]

    def close(self):
        with self.lock:
            self.db.close()

    def flush_erased(self):
        """Move committed erasures out of the write-ahead log into the zeroed main file."""
        with self.lock:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def consumer_cursor(self, consumer="desktop_ui"):
        name = str(consumer or "desktop_ui").strip()
        if not re.fullmatch(r"[a-z0-9_.-]{1,64}", name):
            raise ValueError("Invalid event consumer identifier")
        with self.lock:
            row = self.db.execute("SELECT cursor_seq FROM event_consumers WHERE consumer_id=?", (name,)).fetchone()
            if row is not None:
                return int(row[0])
            if name == "desktop_ui":
                legacy = self.db.execute("SELECT COALESCE(MAX(event_seq), 0) FROM outbox WHERE state='delivered'").fetchone()
                return int(legacy[0] or 0)
            return 0

    def pending_events_for(self, consumer="desktop_ui", limit=256):
        cursor = self.consumer_cursor(consumer)
        return self.events(after=cursor, limit=limit)

    def acknowledge(self, through, consumer="desktop_ui"):
        # Per-consumer delivery cursors (FLG-008): desktop UI, background agent
        # scheduler, and future sync consumers advance independent cursors without
        # hiding canonical events from one another.
        name = str(consumer or "desktop_ui").strip()
        if not re.fullmatch(r"[a-z0-9_.-]{1,64}", name):
            raise ValueError("Invalid event consumer identifier")
        through_i = int(through)
        with self.transaction() as db:
            exists_now = db.execute("SELECT 1 FROM events WHERE seq=?", (through_i,)).fetchone() is not None
            if not exists_now:
                max_known = int(
                    db.execute(
                        """SELECT MAX(m) FROM (
                               SELECT COALESCE(MAX(seq), 0) AS m FROM events
                               UNION ALL
                               SELECT COALESCE(MAX(event_seq), 0) AS m FROM outbox
                               UNION ALL
                               SELECT COALESCE(MAX(cursor_seq), 0) AS m FROM event_consumers
                           )"""
                    ).fetchone()[0]
                    or 0
                )
                if through_i < 1 or through_i > max_known:
                    raise ValueError("Unknown event cursor")
            stamp = now()
            db.execute(
                """INSERT INTO event_consumers(consumer_id, cursor_seq, updated_at) VALUES (?,?,?)
                   ON CONFLICT(consumer_id) DO UPDATE SET
                       cursor_seq=MAX(event_consumers.cursor_seq, excluded.cursor_seq),
                       updated_at=excluded.updated_at""",
                (name, through_i, stamp),
            )
            if name == "desktop_ui":
                db.execute("UPDATE outbox SET state='delivered' WHERE event_seq<=? AND state='pending'", (through_i,))

    SETTINGS = {"source_access": ("on_request", {"on_request", "strict_local"}),
                "compute_mode": ("auto", {"auto", "gpu", "cpu"}),
                "gpu_layers": ("-1", {str(n) for n in range(-1,1001)}),
                "context_tokens": ("4096", None),
                "compute_device": ("auto", {"auto", *('CUDA'+str(n) for n in range(100))}),
                "idle_unload_minutes": ("30", {str(n) for n in range(0,1441)}),
                "source_monitor": ("off", {"off", "on"}),
                "monitor_hours": ("24", {str(n) for n in range(1,169)}),
                "active_model": ("", None),
                "assistant_name": ("", None),
                "onboarding_completed": ("false", {"false", "true"}),
                "personal_fact_extraction": ("on", {"on", "off"}),
                "assistant_tools": ("off", {"off", "read_only"}),
                "tool_routing": ("auto", {"auto", "all"}),
                "reasoning_mode": ("off", {"off", "auto", "on"}),
                "browser_account_label": ("", None),
                "assistant_browser": ("off", {"off", "on"}),
                "local_embeddings": ("off", {"on", "off"}),
                "background_service": ("off", {"off", "enabled"}),
                "retention_days_messages": ("0", {str(n) for n in range(0,3651)}),
                "retention_days_events": ("0", {str(n) for n in range(0,3651)})}

    def setting(self, name):
        default, _ = self.SETTINGS[name]
        with self.lock:
            row = self.db.execute("SELECT value FROM metadata WHERE key=?", ("setting." + name,)).fetchone()
        return row[0] if row else default

    def check_setting(self, name, value):
        _, allowed = self.SETTINGS[name]
        if name=="context_tokens" and (not str(value).isdigit() or not 512<=int(value)<=262144):raise ValueError("Context must be 512..262144 tokens")
        if name=="assistant_name":
            if not isinstance(value, str) or not re.fullmatch(r"[^\x00-\x1f\x7f]{0,60}", value):
                raise ValueError("Assistant name must be 0..60 printable characters")
            return
        if (allowed is not None and value not in allowed) or (allowed is None and value and not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,200}", value)):
            raise ValueError("Unsupported setting value")

    def set_setting(self, name, value):
        self.set_settings([(name, value)])

    def set_settings(self, pairs):
        # All values are validated before one transaction writes any of them.
        for name, value in pairs:
            self.check_setting(name, value)
        with self.transaction() as db:
            for name, value in pairs:
                db.execute("INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("setting." + name, value))

    def public_identity(self):
        return {key: self.identity[key] for key in ["version", "user_id", "machine_id"]}

    def backup(self, target):
        target = Path(target)
        if target.exists():
            raise FileExistsError("Backups never overwrite existing files")
        with self.lock, closing(sqlite3.connect(target)) as destination:
            self.db.backup(destination)
