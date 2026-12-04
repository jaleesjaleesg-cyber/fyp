from __future__ import annotations
"""Canonical v1 wire records. Caller authority is not a JSON field."""
from datetime import datetime, timezone
from enum import StrEnum
import os
import re
import time
from typing import Any, Literal, Annotated
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime, model_validator


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_z(value: str | datetime | None = None) -> str:
    if value is None:
        dt = datetime.now(timezone.utc)
    elif isinstance(value, datetime):
        dt = value.astimezone(timezone.utc)
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def uuid7() -> UUID:
    """RFC 9562 UUIDv7 with 48-bit Unix epoch ms timestamp and 74 random bits."""
    ms = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_bytes = int.from_bytes(os.urandom(10), "big")
    rand_a = (rand_bytes >> 62) & 0x0FFF
    rand_b = rand_bytes & ((1 << 62) - 1)
    value = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return UUID(int=value)


def identifier() -> str:
    return str(uuid7())


def stable_uuid_str(raw: str | UUID) -> str:
    text = str(raw).strip().lower()
    if "_" in text:
        text = text.split("_", 1)[1]
    u = UUID(text)
    if u.version == 7:
        return str(u)
    # Existing v4 identities are retained verbatim; changing their version bits
    # would break references and could collide with a real UUIDv7.
    return str(u)


def prefixed_id(prefix: str, raw: str | UUID) -> str:
    return f"{prefix}_{stable_uuid_str(raw)}"


def strip_prefix(value: str | UUID, expected_prefix: str | None = None) -> str:
    text = str(value).strip().lower()
    if "_" in text:
        prefix, rest = text.split("_", 1)
        if expected_prefix and prefix != expected_prefix:
            raise ValueError(f"Expected {expected_prefix}_ prefix, got {prefix}_")
        return str(UUID(rest))
    return str(UUID(text))


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1] = 1


class Identity(Record):
    user_id: UUID
    machine_id: UUID


class Project(Record):
    project_id: UUID
    user_id: UUID
    name: str = Field(min_length=1, max_length=200)


class Session(Record):
    session_id: UUID
    user_id: UUID
    project_id: UUID | None = None
    created_at: AwareDatetime


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    FAILED = "failed"


class StartCheck(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    steps: int = Field(default=20, ge=1, le=100)
    delay_ms: int = Field(default=150, ge=20, le=500)


class Job(Record):
    job_id: UUID
    session_id: UUID
    user_id: UUID
    grant_id: UUID
    status: JobStatus
    progress: int = Field(ge=0)
    steps: int = Field(ge=1, le=100)
    delay_ms: int = Field(ge=20, le=500)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    error: str | None = None


class Grant(Record):
    grant_id: UUID
    user_id: UUID
    command_id: UUID
    job_id: UUID
    capability: Literal["synthetic.run", "model.generate"]
    location: Literal["local_process", "local_runtime"]
    created_at: AwareDatetime
    expires_at: AwareDatetime
    revoked_at: AwareDatetime | None = None
    policy_version: Literal[1] = 1


class Event(Record):
    event_id: UUID
    seq: int = Field(ge=1)
    session_sequence: int = Field(ge=1)
    session_id: UUID
    job_id: UUID | None
    user_id: UUID
    machine_id: UUID
    created_at: AwareDatetime
    kind: str
    data: dict[str, Any]
    privacy: Literal["local_only"] = "local_only"
    configuration_version: Literal[1] = 1


class Artifact(Record):
    artifact_id: UUID
    job_id: UUID
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    byte_size: int = Field(ge=0)
    media_type: str


class Health(Record):
    status: Literal["ready"]
    identity: Identity
    mode: Literal["local_only"]
    capabilities: list[str]
    model_ready: bool


class EventPage(Record):
    events: list[Event]


class EventAck(Record):
    through: int = Field(ge=1, le=2**63-1)
    consumer: str = Field(default="desktop_ui", min_length=1, max_length=64, pattern=r"^[a-z0-9_.-]+$")


class JobPage(Record):
    jobs: list[Job]


class Accelerator(Record):
    vendor: Literal["nvidia", "amd", "intel", "other"]
    name: str = Field(max_length=200)
    vram_bytes: int | None = Field(default=None, ge=0)
    source: Literal["nvidia-smi", "sysfs"]
    vram_available_bytes: int | None = Field(default=None, ge=0)


class Hardware(Record):
    """Read-only inspection. Estimates are not performance guarantees."""
    architecture: str = Field(max_length=40)
    os: str = Field(max_length=40)
    cpu_model: str | None = Field(default=None, max_length=200)
    logical_cpus: int = Field(ge=1)
    memory_total_bytes: int = Field(ge=0)
    memory_available_bytes: int = Field(ge=0)
    profile_disk_free_bytes: int = Field(ge=0)
    accelerators: list[Accelerator]
    # "unavailable": explicit GPU mode cannot run; nothing falls back to CPU.
    selected_compute: Literal["cpu", "gpu", "unavailable"]
    compute_reason: str = Field(max_length=300)
    inspected_at: AwareDatetime


class RuntimeState(StrEnum):
    NOT_INSTALLED = "not_installed"
    INVALID = "invalid"
    STOPPED = "stopped"
    STARTING = "starting"
    HEALTHY = "healthy"
    PROBING = "probing"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"


class InferenceProbe(Record):
    model: str = Field(max_length=200)
    passed: bool
    seconds: float = Field(ge=0)
    detail: str = Field(max_length=300)
    checked_at: AwareDatetime


class ToolProbe(Record):
    """FLG-003: one exact structured tool request from the loaded model; nothing runs."""
    model: str = Field(max_length=200)
    format: Literal["qwen3_json", "qwen3_coder_xml"] | None = None
    passed: bool
    seconds: float = Field(ge=0)
    detail: str = Field(max_length=300)
    checked_at: AwareDatetime


class ExistingRuntime(Record):
    """A runtime the product did not start. Detected read-only; never modified."""
    endpoint: str = Field(max_length=100)
    version: str | None = Field(default=None, max_length=40)
    responded: bool
    reusable: bool
    reason: str = Field(max_length=300)


class ArbitrationStatus(Record):
    priority_policy: Literal["interactive_first"] = "interactive_first"
    state: Literal["idle", "interactive_active", "interactive_preempting", "interactive_queued_next", "background_active"]
    detail: str = Field(max_length=300)
    interactive_active: int = Field(ge=0)
    interactive_waiting_io: int = Field(ge=0)
    background_active: list[str] = Field(default_factory=list)
    background_deferred: list[str] = Field(default_factory=list)
    preemptions_count: int = Field(ge=0)
    deferrals_count: int = Field(ge=0)
    last_preempted_source: str | None = Field(default=None, max_length=120)
    last_preempted_at: AwareDatetime | None = None


class RuntimeStatus(Record):
    engine: Literal["fyp-native", "ollama"] = "fyp-native"
    state: RuntimeState
    owned: bool
    pinned_version: str = Field(max_length=40)
    reported_version: str | None = Field(default=None, max_length=40)
    endpoint: str | None = Field(default=None, max_length=100)
    pid: int | None = Field(default=None, ge=1)
    installed_models: list[str]
    probe: InferenceProbe | None = None
    tool_probe: ToolProbe | None = None
    tool_format: Literal["qwen3_json", "qwen3_coder_xml"] | None = None
    detail: str = Field(max_length=300)
    failure_kind: Literal["out_of_memory", "crash"] | None = None
    recovery_guidance: str | None = Field(default=None, max_length=300)
    restart_attempts: int = Field(default=0, ge=0, le=10)
    idle_unloaded: bool = False
    arbitration: ArbitrationStatus | None = None
    updated_at: AwareDatetime


class ComputeSettings(Record):
    mode: Literal["auto", "gpu", "cpu"] = "auto"
    gpu_layers: int = Field(default=-1, ge=-1, le=1000)
    context_tokens: int = Field(default=4096, ge=512, le=262144)
    device: str = Field(default="auto", pattern=r"^(auto|CUDA(?:0|[1-9][0-9]?))$")
    idle_unload_minutes: int = Field(default=30, ge=0, le=1440)


class RuntimeOverview(Record):
    runtime: RuntimeStatus
    hardware: Hardware
    existing: list[ExistingRuntime]
    compute_settings: ComputeSettings = Field(default_factory=ComputeSettings)
    backend: dict = Field(default_factory=dict)
    execution: dict | None = None


class ProbeRequest(Record):
    model: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9._:/-]+$")


class MessageStatus(StrEnum):
    COMPLETE = "complete"
    PENDING = "pending"
    STREAMING = "streaming"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    FAILED = "failed"


class MessageToolUse(Record):
    call_id: UUID
    tool: str = Field(max_length=64)
    title: str = Field(max_length=120)
    status: Literal["needs_approval", "denied", "invalid", "running", "cancel_requested", "succeeded", "failed", "timed_out", "cancelled", "interrupted", "uncertain"]


class Message(Record):
    message_id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: MessageStatus
    model: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    error: str | None = None
    error_kind: str | None = Field(default=None, max_length=40)
    tools_used: list[MessageToolUse] = Field(default_factory=list)


class ConversationSummary(Record):
    conversation_id: UUID
    session_id: UUID | None = None
    project_id: UUID | None = None
    folder_id: UUID | None = None
    temporary: bool = False
    title: str = Field(max_length=200)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    message_count: int = Field(ge=0)


class ConversationPage(Record):
    conversations: list[ConversationSummary]


class ConversationDetail(Record):
    conversation: ConversationSummary
    messages: list[Message]
    latest_manifest: ContextManifest | None = None


class RenameConversation(Record):
    title: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$")


class AttachmentHint(Record):
    """Metadata-only attachment descriptor for fail-closed local modality checks."""
    kind: Literal["image", "audio", "video", "file"] = "file"
    name: str = Field(default="", max_length=260, pattern=r"^[^\x00-\x1f\x7f]*$")
    media_type: str = Field(default="", max_length=120, pattern=r"^[^\x00-\x1f\x7f]*$")
    byte_size: int | None = Field(default=None, ge=0, le=1_099_511_627_776)


class SendMessage(Record):
    """Direct user input. The caller and grant come from the authenticated route, never the body."""
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    # JSON carries UUIDs as strings; parse them (still validated as UUIDs).
    conversation_id: UUID | None = Field(default=None, strict=False)
    content: str = Field(min_length=1, max_length=4000)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    target_folders: list[str] = Field(default_factory=list)
    attachments: list[AttachmentHint] = Field(default_factory=list, max_length=16)
    temporary: bool = False


class SendResult(Record):
    conversation_id: UUID
    user_message: Message
    assistant_message: Message


class Settings(Record):
    """on_request: the app contacts official sources only when the user starts a download or check.
    strict_local: no source traffic at all; only files placed in the import folder are used."""
    source_access: Literal["on_request", "strict_local"] | None = None
    assistant_name: str | None = Field(default=None, max_length=60, pattern=r"^[^\x00-\x1f\x7f]*$")
    onboarding_completed: bool | None = None
    personal_fact_extraction: Literal["on", "off"] | None = None
    assistant_tools: Literal["off", "read_only"] | None = None
    assistant_browser: Literal["off", "on"] | None = None
    tool_routing: Literal["auto", "all"] | None = None
    reasoning_mode: Literal["off", "auto", "on"] | None = None
    local_embeddings: Literal["on", "off"] | None = None
    background_service: Literal["off", "enabled"] | None = None
    retention_days_messages: int | None = Field(default=None, ge=0, le=3650)
    retention_days_events: int | None = Field(default=None, ge=0, le=3650)


class InstallRequest(Record):
    source: Literal["download", "local_archive"]


class InstallStatus(Record):
    state: Literal["idle", "running", "complete", "failed", "cancelled"]
    phase: Literal["checking", "downloading", "verifying", "extracting", "recording", "publishing", "verifying_installed"] | None
    source: Literal["download", "local_archive"] | None
    bytes_done: int = Field(ge=0)
    bytes_total: int = Field(ge=0)
    detail: str = Field(max_length=400)
    updated_at: AwareDatetime
    import_folder: str
    local_archive_present: bool
    download_bytes: int = Field(ge=0)
    source_access: Literal["on_request", "strict_local"]


class ModelRequest(Record):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9._-]*$")


class ModelName(Record):
    name: str = Field(min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9._:/-]+$")


class OfficialVariant(Record):
    repository: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    tag: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")


class PinVariant(OfficialVariant):
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SourceMonitor(Record):
    enabled: bool
    interval_hours: int = Field(default=24, ge=1, le=168)


class WorkspaceRegisterRequest(Record):
    project_id: UUID | None = Field(default=None, strict=False)
    name: str = Field(min_length=1, max_length=200)
    root_path: str = Field(min_length=1, max_length=4096)
    configure_vcs_exclude: bool = False
    custom_exclusions: list[str] = Field(default_factory=list, max_length=64)
    disabled_default_exclusions: list[str] = Field(default_factory=list, max_length=32)


class WorkspaceExclusionsRequest(Record):
    custom_exclusions: list[str] = Field(default_factory=list, max_length=64)
    disabled_default_exclusions: list[str] = Field(default_factory=list, max_length=32)
    configure_vcs_exclude: bool = False


class FolderRecord(Record):
    folder_id: UUID
    prefixed_folder_id: str
    project_id: UUID
    prefixed_project_id: str
    parent_id: UUID | None = None
    relative_path: str = Field(min_length=1, max_length=4096)
    status: Literal["eligible", "excluded", "read_only", "foreign_conflict", "missing", "reconcile_needed", "retired"]
    status_reason: str | None = None
    projection_revision: int = Field(ge=0)
    projected_revision: int = Field(ge=0)
    projection_status: Literal["pending", "current", "shadow_only", "conflict", "failed"]
    summary: str = Field(max_length=1000)
    recent_session_count: int = Field(ge=0)
    open_item_count: int = Field(ge=0)
    location_history: list[dict[str, Any]] = Field(default_factory=list)
    conflict_source_folder_id: UUID | None = None
    conflict_source_relative_path: str | None = None
    conflict_source_status: str | None = None
    suggested_resolution: Literal["confirm_rename", "assign_new_identity", "accept_identity"] | None = None
    owner_resolution: Literal["keep_shadow"] | None = None
    retired_at: AwareDatetime | None = None
    retired_reason: Literal["replaced_directory"] | None = None
    # Set when a copied .session came from a folder in another workspace:
    # history never moves between workspaces, so only a separate copy is offered.
    conflict_source_workspace: str | None = None
    updated_at: AwareDatetime


class WorkspaceCoverage(Record):
    folder_offset: int = Field(ge=0)
    folder_limit: int = Field(ge=1, le=500)
    has_more_folders: bool
    scan_pending_count: int = Field(ge=0)
    missing_count: int = Field(ge=0)
    retired_count: int = Field(default=0, ge=0)
    last_error: str | None = None
    disabled_default_exclusions: list[str] = Field(default_factory=list)
    project_id: UUID
    prefixed_project_id: str
    name: str = Field(min_length=1, max_length=200)
    root_path: str = Field(min_length=1, max_length=4096)
    registration_state: Literal["scanning", "ready", "paused", "error"]
    vcs_exclusion_configured: bool
    custom_exclusions: list[str] = Field(default_factory=list)
    total_discovered: int = Field(ge=0)
    eligible_count: int = Field(ge=0)
    projected_current_count: int = Field(ge=0)
    pending_count: int = Field(ge=0)
    excluded_count: int = Field(ge=0)
    read_only_count: int = Field(ge=0)
    conflict_or_foreign_count: int = Field(ge=0)
    reconcile_needed_count: int = Field(ge=0)
    folders: list[FolderRecord] = Field(default_factory=list)
    updated_at: AwareDatetime


class WorkspacePage(Record):
    workspaces: list[WorkspaceCoverage]


class ReconcileFolderRequest(Record):
    """Explicit owner decision for a folder whose identity or metadata needs reconciliation.

    confirm_rename: this folder (and its subfolders) moved here from source_folder_id.
    assign_new_identity: a copy; keep its own history and replace the copied .session.
    accept_identity: the directory at this location was replaced; keep its history.
    split_history: the directory at this location was replaced by a different folder;
        retire the old identity with its history and start a new empty one here.
    keep_shadow: leave the existing .session file untouched; history stays central.
    rebuild_projection: retry writing this folder's .session after a failure.
    """
    folder_id: UUID = Field(strict=False)
    action: Literal["assign_new_identity", "confirm_rename", "keep_shadow", "rebuild_projection", "accept_identity", "split_history"]
    source_folder_id: UUID | None = Field(default=None, strict=False)


class RelocateWorkspaceRequest(Record):
    """Point a registered workspace at its renamed/moved root directory."""
    root_path: str = Field(min_length=1, max_length=4096)
    accept_new_identity: bool = False


class SessionActionRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    session_id: UUID = Field(strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    tool_identity: str = Field(min_length=1, max_length=120)
    operation_kind: Literal["observe", "modify", "execute", "analyze"] = "observe"
    status: Literal["attempted", "succeeded", "failed", "cancelled", "interrupted"] = "attempted"
    target_paths: list[str] = Field(default_factory=list, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    result_summary: str = Field(default="", max_length=1000)
    error: str | None = Field(default=None, max_length=500)
    open_item: str | None = Field(default=None, max_length=400)
    resolve_open_items: bool = False
    decision: str | None = Field(default=None, max_length=500)
    artifact_name: str | None = Field(default=None, max_length=260)
    artifact_content: str | None = Field(default=None, max_length=8000)
    artifact_media_type: str = Field(default="text/plain", max_length=100)


class SessionFolderLinkRecord(Record):
    session_id: UUID
    prefixed_session_id: str
    project_id: UUID
    folder_id: UUID
    prefixed_folder_id: str
    relative_path: str
    relationship: Literal["direct", "descendant_rollup"]
    activity_kind: Literal["observed", "modified", "attempted", "failed", "completed", "mixed"]
    summary: str = Field(max_length=400)
    outcome: Literal["in_progress", "succeeded", "failed", "interrupted", "cancelled", "mixed"]
    attempt_count: int = Field(ge=0)
    failure_count: int = Field(ge=0)
    completed_count: int = Field(ge=0)
    first_activity_at: AwareDatetime
    last_activity_at: AwareDatetime


class SessionResolverRequest(Record):
    """Resolve exactly one reference: a session id, a folder id, or a registered .session file path."""
    session_id: str | None = Field(default=None, max_length=120)
    project_id: str | None = Field(default=None, max_length=120)
    folder_id: str | None = Field(default=None, max_length=120)
    session_file_path: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def one_reference(self):
        if sum(value is not None and value.strip() != "" for value in (self.session_id, self.folder_id, self.session_file_path)) != 1:
            raise ValueError("Provide exactly one session, folder or .session file reference")
        return self


class ResolvedSessionView(Record):
    status: Literal["resolved", "detail_unavailable", "invalid_schema"]
    kind: Literal["session", "folder"] | None = None
    detail_message: str | None = None
    project_id: str | None = None
    folder_id: str | None = None
    session_id: str | None = None
    conversation_id: str | None = None
    folder: FolderRecord | None = None
    projection: dict[str, Any] | None = None
    projection_matches_canonical: bool | None = None
    session: HistorySessionSummary | None = None
    sessions: list[dict[str, Any]] = Field(default_factory=list)
    folder_links: list[SessionFolderLinkRecord] = Field(default_factory=list)
    actions: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    decisions: list[dict[str, Any]] = Field(default_factory=list)
    open_items: list[dict[str, Any]] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    messages: list[Message] = Field(default_factory=list)
    latest_manifest: ContextManifest | None = None


class MemoryFactRecord(Record):
    fact_id: UUID
    fact_key: str
    text: str
    category: Literal["preference", "decision", "ongoing_work", "fact"]
    scope_type: Literal["user", "project", "folder"]
    scope_id: UUID | None = None
    project_id: UUID | None = None
    status: Literal["proposed", "active", "superseded", "expired", "deleted"]
    trust_state: Literal["user_confirmed", "observed", "inferred", "imported_untrusted"]
    sensitivity: Literal["local_only", "user_private", "project_private", "shareable"]
    source_type: Literal["direct_owner", "user_message", "imported_untrusted"]
    source_session_id: UUID | None = None
    source_message_id: UUID | None = None
    source_event_id: UUID | None = None
    source_command_id: UUID | None = None
    source_excerpt: str | None = None
    source_sha256: str | None = None
    supersedes_id: UUID | None = None
    superseded_by_id: UUID | None = None
    revision: int = Field(ge=1)
    freshness: Literal["fresh", "stale_summary", "file_modified_since"] = "fresh"
    created_at: AwareDatetime
    updated_at: AwareDatetime


class MemoryFactPage(Record):
    facts: list[MemoryFactRecord]
    proposals_waiting_total: int = Field(default=0, ge=0)
    extraction_queue_pending: int = Field(ge=0)
    extraction_queue_failed: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1)
    has_more: bool


class MemoryMutationRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    expected_revision: int = Field(ge=1)


class CreateMemoryFactRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    text: str = Field(min_length=1, max_length=1000)
    fact_key: str | None = Field(default=None, max_length=120)
    category: Literal["preference", "decision", "ongoing_work", "fact"] = "preference"
    scope_type: Literal["user", "project", "folder"] = "user"
    scope_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    sensitivity: Literal["local_only", "user_private", "project_private", "shareable"] = "user_private"
    confirm_immediately: bool = True


class CorrectMemoryFactRequest(MemoryMutationRequest):
    text: str = Field(min_length=1, max_length=1000)
    reason: str | None = Field(default=None, max_length=400)


class MemoryExtractionRequest(Record):
    message_id: UUID = Field(strict=False)


class MemoryExtractionRecord(Record):
    extraction_id: UUID
    session_id: UUID
    message_id: UUID | None
    project_id: UUID | None
    folder_id: UUID | None
    state: Literal["pending", "processing", "completed", "failed", "skipped"]
    attempts: int = Field(ge=0)
    error: str | None
    model: str | None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class MemoryExtractionPage(Record):
    extractions: list[MemoryExtractionRecord]
    offset: int = Field(ge=0)
    limit: int = Field(ge=1)
    has_more: bool


class MemoryRetryRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")


class MemoryQueryRequest(Record):
    query: str = Field(default="", max_length=500)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    session_id: UUID | None = Field(default=None, strict=False)
    budget_tokens: int | None = Field(default=None, ge=128, le=262144)
    use_embeddings: bool | None = None


class ContextManifestEntry(Record):
    source_type: Literal["personal_fact", "folder_summary", "session_event", "conversation_turn", "artifact"]
    source_id: str
    title_or_label: str
    revision_or_hash: str
    reason: str
    token_count: int = Field(ge=0)
    byte_size: int = Field(ge=0)
    sensitivity: Literal["local_only", "user_private", "project_private", "shareable"]
    destination_eligibility: list[str]
    freshness: Literal["fresh", "stale_summary", "file_modified_since"]
    excerpt: str
    excerpt_truncated: bool = False
    freshness_basis: Literal["canonical_record", "historical_report", "pending_summary"] = "canonical_record"
    source_session_id: str | None = None


class OutboundOmittedItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_type: Literal["personal_fact", "folder_summary", "session_event", "conversation_turn", "artifact"]
    source_id: str = Field(max_length=128)
    title_or_label: str = Field(max_length=200)
    sensitivity: Literal["local_only", "user_private", "project_private", "shareable", "secret"]
    reason: Literal[
        "local_only_restricted",
        "derived_local_only_restricted",
        "secret_detected",
        "excluded_by_owner",
        "unselected_scope",
        "budget_trimmed",
    ]
    detail: str = Field(max_length=300)


class ContextManifest(Record):
    manifest_id: UUID
    session_id: UUID | None = None
    message_id: UUID | None = None
    project_id: UUID | None = None
    folder_id: UUID | None = None
    created_at: AwareDatetime
    destination: Literal["local_runtime", "external_provider"] = "local_runtime"
    total_budget_tokens: int = Field(ge=1)
    reserved_output_tokens: int = Field(ge=0)
    used_input_tokens: int = Field(ge=0)
    system_tokens: int = Field(ge=0)
    memory_tokens: int = Field(ge=0)
    retrieval_tokens: int = Field(ge=0)
    history_tokens: int = Field(ge=0)
    history_turns_included: int = Field(ge=0)
    history_turns_trimmed: int = Field(ge=0)
    embeddings_used: bool
    entries: list[ContextManifestEntry]
    omitted_count: int = Field(ge=0)
    omitted_items: list[OutboundOmittedItem] = Field(default_factory=list)
    outbound_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    model: str | None = None
    system_prompt_sha256: str | None = None
    prompt_sha256: str | None = None
    accounting_method: Literal["native_tokenizer", "utf8_upper_bound"] = "utf8_upper_bound"
    candidate_limit_reached: bool = False
    checked_at: AwareDatetime
    request_tokens: int = Field(ge=0)
    framing_tokens: int = Field(ge=0)
    # Tool declarations offered to the model for this reply (counted in framing).
    tools_offered: list[str] = Field(default_factory=list, max_length=32)


class MemoryQueryResult(Record):
    accounting_method: Literal["utf8_upper_bound"] = "utf8_upper_bound"
    entries: list[ContextManifestEntry]
    candidate_limit_reached: bool
    embeddings_used: bool = False
    selection_method: Literal["scoped_fts5"] = "scoped_fts5"


# ----- B306 portability, retention and deletion -----

class DeleteHistoryRequest(Record):
    """Erase one conversation or history session and what was derived from it.

    keep_confirmed_facts keeps memory facts the owner approved from it, without
    their link to the erased source; unapproved suggestions are always erased."""
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    keep_confirmed_facts: bool = False


class DeletionRecord(Record):
    """Content-free proof that something was erased (identifiers and counts only)."""
    deletion_id: UUID
    target_type: Literal["session", "conversation", "backup"]
    target_id: str
    reason: Literal["owner_request", "retention", "import_tombstone"]
    created_at: AwareDatetime
    erased: dict[str, int] = Field(default_factory=dict)
    derived_replies_excluded: int = Field(default=0, ge=0)
    facts_forgotten: int = Field(default=0, ge=0)
    facts_kept: int = Field(default=0, ge=0)
    folders_updating: int = Field(default=0, ge=0)
    folders_not_rewritable: int = Field(default=0, ge=0)
    remote_sync_state: Literal["not_applicable", "pending_remote_ack", "acknowledged"]


class BackupRecord(Record):
    name: str = Field(pattern=r"^[A-Za-z0-9._-]+$", max_length=200)
    byte_size: int = Field(ge=0)
    created_at: AwareDatetime
    kind: Literal["before_upgrade"]


class DeleteBackupRequest(Record):
    name: str = Field(pattern=r"^[A-Za-z0-9._-]+$", max_length=200)


class ImportRecord(Record):
    import_id: UUID
    mode: Literal["restore", "merge"]
    file_sha256: str
    source_machine_id: UUID
    exported_at: AwareDatetime
    fact_policy: Literal["keep_confirmed", "review_each"]
    counts: dict[str, int] = Field(default_factory=dict)
    created_at: AwareDatetime


class DataOverview(Record):
    retention_days_messages: int = Field(ge=0, le=3650)
    retention_days_events: int = Field(ge=0, le=3650)
    suggested_export_directory: str
    database_bytes: int = Field(ge=0)
    retention_error: str | None = None
    backups: list[BackupRecord] = Field(default_factory=list)
    deletions: list[DeletionRecord] = Field(default_factory=list)
    imports: list[ImportRecord] = Field(default_factory=list)
    remote_copies: Literal["none", "active", "pending_deletion_ack"] = "none"


class ExportRequest(Record):
    """Write a portable export into an existing directory chosen by the owner."""
    directory: str = Field(min_length=1, max_length=4096)
    passphrase: str | None = Field(default=None, min_length=8, max_length=256)


class ExportResult(Record):
    path: str
    file_sha256: str
    byte_size: int = Field(ge=0)
    encrypted: bool = False
    counts: dict[str, int] = Field(default_factory=dict)


class ImportInspectRequest(Record):
    path: str = Field(min_length=1, max_length=4096)
    passphrase: str | None = Field(default=None, min_length=1, max_length=256)


class ImportSummary(Record):
    """What an import would do. Nothing is changed until the owner approves this exact file."""
    path: str
    file_sha256: str
    format_version: int
    exported_at: AwareDatetime
    source_machine_id: UUID
    same_profile: bool
    mode: Literal["restore", "merge"]
    encrypted: bool = False
    counts: dict[str, int] = Field(default_factory=dict)
    skipped_existing: int = Field(ge=0)
    skipped_deleted_here: int = Field(ge=0)
    confirmed_facts: int = Field(ge=0)
    workspaces_to_locate: list[str] = Field(default_factory=list)


class ImportRequest(Record):
    path: str = Field(min_length=1, max_length=4096)
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    fact_policy: Literal["keep_confirmed", "review_each"] = "review_each"
    passphrase: str | None = Field(default=None, min_length=1, max_length=256)


class ImportResult(Record):
    record: ImportRecord
    summary: ImportSummary



class HistoryProjectRequest(Record):
    """Logical history namespace. Disk registration/permission is separate (B302)."""
    name: str = Field(min_length=1, max_length=200)


class HistoryFolderRequest(Record):
    project_id: UUID = Field(strict=False)
    relative_path: str = Field(min_length=1, max_length=4096)


class HistorySessionRequest(Record):
    title: str = Field(min_length=1, max_length=200)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_ids: list[Annotated[UUID, Field(strict=False)]] = Field(default_factory=list, max_length=64)


class HistoryOutcomeRequest(Record):
    outcome: Literal["succeeded", "failed", "interrupted", "cancelled", "mixed"]
    summary: str = Field(min_length=1, max_length=1000)


class SessionActionResult(Record):
    action_id: UUID
    event_id: UUID
    artifact_id: UUID | None = None
    record_source: Literal["owner_report"]


class HistorySessionSummary(Record):
    participants: list[str]
    execution_locations: list[str]
    session_id: UUID
    user_id: UUID
    project_id: UUID | None = None
    title: str
    outcome: Literal["in_progress", "succeeded", "failed", "interrupted", "cancelled", "mixed"]
    summary: str
    started_at: AwareDatetime
    updated_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    event_count: int = Field(ge=0)


class HistorySessionPage(Record):
    sessions: list[HistorySessionSummary]


class HistoryDetail(Record):
    session: HistorySessionSummary
    folder_links: list[SessionFolderLinkRecord]
    actions: list[dict[str, Any]]
    artifacts: list[dict[str, Any]]
    decisions: list[dict[str, Any]]
    open_items: list[dict[str, Any]]
    events: list[Event]
    messages: list[Message]
    events_after: int = Field(ge=0)
    has_more_events: bool


PROJECT_REF = r"^project_[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
FOLDER_REF = PROJECT_REF.replace("project_", "folder_")
SESSION_REF = PROJECT_REF.replace("project_", "session_")


class ProjectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProjectionDetails(ProjectionRecord):
    resolver: Literal["local-history-v1"] = "local-history-v1"
    project_id: str = Field(pattern=PROJECT_REF)
    folder_id: str = Field(pattern=FOLDER_REF)


class ProjectionSession(ProjectionRecord):
    session_id: str = Field(pattern=SESSION_REF)
    last_activity_at: str = Field(pattern=r"Z$")
    summary: str = Field(min_length=1, max_length=400)
    outcome: Literal["in_progress", "succeeded", "failed", "interrupted", "cancelled", "mixed"]


class ProjectionOpenItem(ProjectionRecord):
    text: str = Field(min_length=1, max_length=400)
    source_session_id: str = Field(pattern=SESSION_REF)


class FolderProjection(ProjectionRecord):
    schema_version: Literal[1] = 1
    project_id: str = Field(pattern=PROJECT_REF)
    folder_id: str = Field(pattern=FOLDER_REF)
    relative_path: str = Field(min_length=1, max_length=4096)
    created_at: str = Field(pattern=r"Z$")
    updated_at: str = Field(pattern=r"Z$")
    revision: int = Field(ge=1)
    summary: str = Field(max_length=1000)
    recent_sessions: list[ProjectionSession] = Field(max_length=20)
    open_items: list[ProjectionOpenItem] = Field(max_length=20)
    details: ProjectionDetails

    @model_validator(mode="after")
    def semantic_checks(self):
        from pathlib import PurePosixPath
        if (self.relative_path.startswith("/") or "\\" in self.relative_path or re.match(r"^[A-Za-z]:", self.relative_path)
                or ".." in PurePosixPath(self.relative_path).parts or str(PurePosixPath(self.relative_path)) != self.relative_path):
            raise ValueError("Invalid project-relative path")
        if self.project_id != self.details.project_id or self.folder_id != self.details.folder_id:
            raise ValueError("Resolver identities must match the projection")
        for stamp in [self.created_at, self.updated_at, *(s.last_activity_at for s in self.recent_sessions)]:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("UTC timestamps require a date and time")
        return self


class WorkspaceProjectionView(Record):
    folder_id: UUID
    projection: FolderProjection
    projection_status: Literal["pending", "current", "shadow_only", "conflict", "failed"]


class WorkspaceControl(Record):
    paused: bool


# ----- B401 tool registry and gateway -----
ToolSideEffect = Literal["observe", "local_edit", "external_communication", "publication", "deletion", "spending"]
ToolCallStatus = Literal["needs_approval", "denied", "invalid", "running", "cancel_requested", "succeeded", "failed", "timed_out", "cancelled", "interrupted", "uncertain"]
ToolErrorKind = Literal["denied", "missing_capability", "invalid_arguments", "unknown_tool", "missing_data", "tool_error", "timeout", "cancelled", "interrupted", "uncertain_effect"]
TOOL_NAME = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"


class ToolDescription(Record):
    """A registered tool's stable identity, declared access and behaviour."""
    name: str = Field(max_length=64, pattern=TOOL_NAME)
    tool_version: int = Field(ge=1)
    title: str = Field(max_length=120)
    description: str = Field(max_length=500)
    side_effect: ToolSideEffect
    side_effect_label: str = Field(max_length=80)
    capability: str = Field(max_length=64)
    location: Literal["local_supervisor"]
    filesystem: Literal["none", "folder_read", "folder_write"]
    network: list[Literal["owner_allowed_sites"]] = Field(max_length=1)
    timeout_ms: int = Field(ge=100, le=600000)
    cancellation: Literal["cooperative"]
    result_retention: Literal["full", "summary"]
    model_visible: bool
    owner_invocable: bool
    input_schema: dict
    available: bool
    unavailable_reason: str | None = Field(default=None, max_length=300)
    scope: Literal["none", "folder"] = "none"
    needs_approval_from_assistant: bool = False


class ToolCatalog(Record):
    tools: list[ToolDescription]
    assistant_tools: Literal["off", "read_only"]
    model_support: ToolProbe | None = None
    model: str | None = Field(default=None, max_length=200)


class ToolCallRequest(Record):
    """A direct owner request to run one tool. Authority comes from the authenticated route."""
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    tool: str = Field(min_length=1, max_length=64, pattern=TOOL_NAME)
    tool_version: int | None = Field(default=None, ge=1, le=1000)
    arguments: dict = Field(default_factory=dict)
    # Folder tools run only inside this registered workspace folder.
    folder_id: UUID | None = Field(default=None, strict=False)


class ToolPolicyDecision(Record):
    allowed: bool
    reason: str = Field(max_length=300)
    capability: str | None = Field(default=None, max_length=64)
    location: Literal["local_supervisor"]
    policy_version: Literal[1] = 1


class ToolChangeset(Record):
    """One file write: its diff and hashes; the previous content stays private."""
    changeset_id: UUID
    path: str = Field(max_length=1000)
    state: Literal["proposed", "applied", "reverted", "declined", "stale", "failed"]
    created_file: bool
    before_sha256: str | None = None
    after_sha256: str
    diff: str = Field(max_length=70000)
    diff_truncated: bool
    can_undo: bool


class ToolOwnerAction(Record):
    """Approve, decline or undo: a direct owner command with its own idempotency key."""
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")


class ToolCallRecord(Record):
    call_id: UUID
    session_id: UUID
    message_id: UUID | None = None
    source: Literal["direct_ui", "model_proposal"]
    tool: str = Field(max_length=64)
    tool_version: int = Field(ge=0)
    title: str = Field(max_length=120)
    side_effect: ToolSideEffect
    arguments: dict
    status: ToolCallStatus
    error_kind: ToolErrorKind | None = None
    error: str | None = Field(default=None, max_length=300)
    policy: ToolPolicyDecision
    result: Any = None
    result_summary: dict | None = None
    result_retention: Literal["full", "summary"]
    side_effect_status: Literal["none", "committed", "reverted", "uncertain"]
    timeout_ms: int = Field(ge=0)
    created_at: AwareDatetime
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    reconciliation: str | None = Field(default=None, max_length=300)
    reconciled_at: AwareDatetime | None = None
    project_id: UUID | None = None
    folder_id: UUID | None = None
    approved_at: AwareDatetime | None = None
    changeset: ToolChangeset | None = None
    configuration_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ConnectorSite(Record):
    host: str = Field(max_length=253)
    added_at: AwareDatetime


class ConnectorSites(Record):
    """Sites the dedicated web reader may read without asking, and its profile."""
    profile: dict
    sites: list[ConnectorSite]


class SiteRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    host: str = Field(min_length=1, max_length=300)


class BrowserStatus(Record):
    """The dedicated browser: never the owner's own browser or profile."""
    running: bool
    sign_in_window_open: bool
    profile: str = Field(max_length=80)
    profile_bytes: int = Field(ge=0)
    account_label: str = Field(max_length=200)
    background_requests_refused: int = Field(ge=0)
    available: bool
    unavailable_reason: str | None = Field(default=None, max_length=300)
    firefox_version: str | None = Field(default=None, max_length=64)
    min_firefox_major: int = Field(default=128, ge=1)


class BrowserSignInRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    # What the owner calls the account they will sign in to (shown before the assistant acts).
    account_label: str = Field(default="", max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$")


class ToolImage(Record):
    call_id: UUID
    media_type: Literal["image/png"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_size: int = Field(ge=0)
    data_base64: str


class ToolCallPage(Record):
    calls: list[ToolCallRecord]


class ToolEffects(Record):
    call_id: UUID
    side_effect: ToolSideEffect
    side_effect_status: Literal["none", "committed", "reverted", "uncertain"]
    status: ToolCallStatus
    reconciliation: str | None = None
    reconciled_at: AwareDatetime | None = None
    evidence: str = Field(max_length=500)
    can_reconcile: bool


class ToolReconcileRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    outcome: Literal["committed", "none"]


# ----- B403 traces -----
TraceErrorKind = Literal["permission", "engine_not_ready", "engine_stopped", "engine_error", "out_of_memory", "timeout", "context_budget",
                         "empty_answer", "tool_request_unreadable", "interrupted", "missing_capability"]


class Configuration(Record):
    """Content-addressed record of what produced an output; no conversation content."""
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    kind: Literal["reply", "tool"]
    created_at: AwareDatetime
    body: dict


class GrantView(Record):
    grant_id: UUID
    capability: str = Field(max_length=64)
    location: str = Field(max_length=40)
    created_at: AwareDatetime
    expires_at: AwareDatetime
    revoked_at: AwareDatetime | None = None
    state: Literal["active", "expired", "revoked"]
    policy_version: int


class TraceEvent(Record):
    seq: int = Field(ge=1)
    event_id: UUID
    kind: str = Field(max_length=120)
    created_at: AwareDatetime
    data: dict


class TraceError(Record):
    kind: TraceErrorKind | None = None
    message: str = Field(max_length=2000)


class TraceTimings(Record):
    queued_at: AwareDatetime
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    seconds: float | None = None
    prompt_tokens: int | None = None
    output_tokens: int | None = None


class TracedToolCall(ToolCallRecord):
    configuration: Configuration | None = None


class MessageTrace(Record):
    """How one reply was made: request, permission, context, configuration, tools, timing and outcome."""
    message_id: UUID
    conversation_id: UUID
    conversation_title: str = Field(max_length=200)
    session_id: UUID
    project_id: UUID | None = None
    folder_id: UUID | None = None
    status: MessageStatus
    model: str | None = None
    request_message_id: UUID | None = None
    request_excerpt: str | None = Field(default=None, max_length=280)
    output_characters: int = Field(ge=0)
    reasoning_text: str | None = None
    error: TraceError | None = None
    timings: TraceTimings
    location: Literal["local_runtime", "external_provider"]
    configuration: Configuration | None = None
    grants: list[GrantView]
    context: ContextManifest | None = None
    tool_calls: list[TracedToolCall]
    external_calls: list["ExternalCallRecord"] = Field(default_factory=list)
    events: list[TraceEvent]


class TraceItem(Record):
    kind: Literal["message", "tool_call", "external_call", "job", "report", "artifact", "harness_run", "agent_run"]
    id: str = Field(max_length=64)
    at: AwareDatetime
    title: str = Field(max_length=1200)
    status: str = Field(max_length=40)
    excerpt: str = Field(max_length=1200)
    error_kind: str | None = Field(default=None, max_length=40)
    configuration_sha256: str | None = None
    detail: str | None = Field(default=None, max_length=4000)
    parent_id: str | None = Field(default=None, max_length=64)


class SessionTrace(Record):
    session_id: UUID
    title: str = Field(max_length=400)
    outcome: str | None = None
    project_id: UUID | None = None
    folder_id: UUID | None = None
    folder_label: str | None = Field(default=None, max_length=4300)
    conversation_id: UUID | None = None
    created_at: AwareDatetime
    execution_locations: list[str]
    items: list[TraceItem]
    configurations: list[Configuration]
    event_count: int = Field(ge=0)
    events: list[TraceEvent]


# ----- B405 customization, skills, and source-adapted ACP harness -----
class SkillSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=2, max_length=48, pattern=r"^[a-z0-9][a-z0-9_-]{1,47}$")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=240)
    instructions: str = Field(min_length=1, max_length=2000)
    allowed_tools: list[str] = Field(default_factory=list, max_length=32)
    restrict_to_allowed_tools: bool = False
    enabled: bool = False
    built_in: bool = False
    version: int = Field(default=1, ge=1)


class ActiveSkillSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    name: str
    version: int = Field(ge=1)
    restrict_to_allowed_tools: bool
    allowed_tools: list[str]


class ConfigurableToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str
    title: str
    side_effect: ToolSideEffect
    default_timeout_ms: int = Field(ge=100)
    mandatory_approval: bool


class CustomizationRevisionSummary(Record):
    revision_number: int = Field(ge=1)
    action: Literal["initial", "update", "rollback", "import"]
    rolled_back_to_revision: int | None = Field(default=None, ge=1)
    summary: str = Field(max_length=240)
    effective_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: AwareDatetime


class CustomizationRevision(CustomizationRevisionSummary):
    custom_instructions: str = Field(max_length=2000)
    tool_settings: dict[str, dict[str, Any]] = Field(title="ToolSettingsMap")
    skills: list[SkillSpec]
    active_skills: list[ActiveSkillSummary]


class CustomizationState(Record):
    current: CustomizationRevision
    revisions: list[CustomizationRevisionSummary]
    configurable_tools: list[ConfigurableToolSpec]


class CustomizationUpdateRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    summary: str = Field(default="Updated assistant customization", max_length=300)
    custom_instructions: str | None = None
    tool_settings: dict[str, dict[str, Any]] | None = Field(default=None, title="ToolSettingsUpdateMap")
    skills: list[dict[str, Any]] | None = None


class CustomizationRollbackRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    target_revision: int = Field(ge=1)


class HarnessStatus(Record):
    adapter: str = Field(max_length=64)
    label: str = Field(max_length=160)
    upstream_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    available: bool
    reason: str | None = Field(default=None, max_length=300)
    node_version: str | None = Field(default=None, max_length=40)
    sandbox: str = Field(max_length=64)
    companion_app_required: bool
    mcp_servers_allowed: bool
    additional_directories_allowed: bool
    running_runs: int = Field(ge=0)


class HarnessRun(Record):
    run_id: UUID
    session_id: UUID
    adapter: str = Field(max_length=64)
    acp_session_id: str | None = Field(default=None, max_length=120)
    prompt: str = Field(max_length=4000)
    response_text: str
    thought_text: str
    status: Literal["queued", "running", "cancel_requested", "cancelled", "completed", "failed"]
    stop_reason: str | None = Field(default=None, max_length=64)
    error_kind: str | None = Field(default=None, max_length=40)
    error: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    project_id: UUID | None = None
    folder_id: UUID | None = None
    skill_id: str | None = Field(default=None, max_length=64)
    customization_revision: int | None = None
    customization_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    configuration_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    tool_calls_count: int = Field(ge=0)
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    seconds: float | None = None
    created_at: AwareDatetime
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    updated_at: AwareDatetime


class HarnessRunPage(Record):
    status: HarnessStatus
    runs: list[HarnessRun]


class HarnessRunRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    prompt: str = Field(min_length=1, max_length=4000)
    session_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    skill_id: str | None = Field(default=None, max_length=64)
    allow_tools: bool = True
    background: bool = True
    max_rounds: int = Field(default=3, ge=1, le=5)
    mcp_servers: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    additional_directories: list[str] = Field(default_factory=list, max_length=16)


class HarnessTrace(Record):
    run: HarnessRun
    location: Literal["local_runtime"]
    configuration: Configuration | None = None
    grants: list[GrantView]
    context: ContextManifest | None = None
    tool_calls: list[TracedToolCall]
    events: list[TraceEvent]


# ----- B406 routing & qualification -----
class ModelQualification(Record):
    model: str | None = Field(default=None, max_length=200)
    tier: Literal["qualified", "qualified_high_tier", "format_only_unqualified", "unverified", "imported_unverified", "none"]
    tool_format: Literal["qwen3_json", "qwen3_coder_xml"] | None = None
    tool_format_ready: bool
    task_qualified: bool
    modalities: list[str]
    reasoning_capable: bool
    summary: str = Field(max_length=500)
    recommended_alternatives: list[str] = Field(default_factory=list)
    warning: str | None = Field(default=None, max_length=500)


class RoutingOverview(Record):
    active: ModelQualification
    installed_qualifications: list[ModelQualification]
    settings: dict[str, Any] = Field(title="RoutingSettingsMap")
    ignored_external_env: list[str]
    arbitration: ArbitrationStatus | None = None


# ----- B501 external model providers, credential references & usage accounting -----
class ProviderModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=160)
    summary: str = Field(max_length=400)
    context_tokens: int = Field(ge=1)
    max_output_tokens: int = Field(ge=1)
    modalities: list[str]
    supports_tools: bool
    supports_thinking: bool
    thinking_levels: list[str] = Field(default_factory=list)
    free_daily_calls_preset: int = Field(ge=0)
    free_rpm_preset: int = Field(default=0, ge=0)
    free_tpm_preset: int = Field(default=0, ge=0)
    input_usd_per_1m: float = Field(ge=0.0, strict=False)
    output_usd_per_1m: float = Field(ge=0.0, strict=False)


class ProviderTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider_kind: Literal["gemini", "anthropic", "openai_compatible"]
    title: str = Field(max_length=160)
    recommended: bool
    api_version: str = Field(max_length=80)
    default_endpoint: str = Field(max_length=500)
    endpoint_host: str = Field(max_length=253)
    key_setup_host: str = Field(max_length=253)
    key_setup_instructions: str = Field(max_length=800)
    residency_region: str = Field(max_length=300)
    retention_free_quota: str = Field(max_length=600)
    retention_paid: str = Field(max_length=600)
    store_remote: bool
    default_model: str = Field(max_length=120)
    default_allowed_models: list[str]
    default_model_daily_call_limits: dict[str, int] = Field(title="DefaultModelDailyCallLimits")
    default_daily_call_limit: int = Field(ge=1)
    default_daily_token_limit: int = Field(ge=100)
    models: list[ProviderModelSpec]


class ProviderModelUsage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    calls_count: int = Field(ge=0)
    succeeded_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    thought_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0.0, strict=False)


class ProviderDailyUsage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    day_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    calls_count: int = Field(ge=0)
    succeeded_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    thought_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0.0, strict=False)
    by_model: dict[str, ProviderModelUsage] = Field(title="ProviderUsageByModel")


class ProviderRecord(Record):
    """Configured external provider profile. Never contains raw secret values."""
    provider_id: UUID
    provider_kind: Literal["gemini", "anthropic", "openai_compatible"]
    display_name: str = Field(max_length=120)
    credential_ref: str = Field(pattern=r"^cred_[0-9a-f-]{36}$")
    credential_backend: Literal["os_keyring_secret_service", "profile_vault_0600", "memory_test"]
    credential_fingerprint: str = Field(pattern=r"^[0-9a-f]{16}$")
    endpoint_url: str = Field(max_length=500)
    endpoint_host: str = Field(max_length=253)
    api_version: str = Field(max_length=80)
    residency_region: str = Field(max_length=300)
    retention_policy: str = Field(max_length=600)
    store_remote: bool
    billing_tier: Literal["free_quota", "paid"]
    timeout_ms: int = Field(ge=500, le=300000)
    allowed_models: list[str]
    default_model: str = Field(max_length=120)
    daily_call_limit: int = Field(ge=1)
    daily_token_limit: int = Field(ge=100)
    daily_spend_usd_limit: float = Field(ge=0.0, strict=False)
    model_daily_call_limits: dict[str, int] = Field(title="ModelDailyCallLimitsMap")
    enabled: bool
    last_tested_at: AwareDatetime | None = None
    last_test_status: Literal["passed", "failed", "denied"] | None = None
    last_test_detail: str | None = Field(default=None, max_length=300)
    today_usage: ProviderDailyUsage
    created_at: AwareDatetime
    updated_at: AwareDatetime


class ExternalCallRecord(Record):
    call_id: UUID
    session_id: UUID | None = None
    message_id: UUID | None = None
    job_id: UUID | None = None
    run_id: UUID | None = None
    grant_id: UUID | None = None
    provider_id: UUID
    provider_kind: Literal["gemini", "anthropic", "openai_compatible"]
    model: str = Field(max_length=120)
    endpoint_url: str = Field(max_length=500)
    residency_region: str = Field(max_length=300)
    store_remote: bool
    call_kind: Literal["connection_test", "turn", "tool_continuation", "retry", "child_call"]
    manifest_id: UUID | None = None
    outbound_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    status: Literal["denied", "running", "cancel_requested", "succeeded", "failed", "timed_out", "cancelled", "revoked"]
    error_kind: str | None = Field(default=None, max_length=64)
    error: str | None = Field(default=None, max_length=300)
    http_status: int | None = None
    remote_interaction_id: str | None = Field(default=None, max_length=160)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    thought_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0.0, strict=False)
    latency_ms: int | None = None
    timeout_ms: int = Field(ge=1)
    created_at: AwareDatetime
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None


class ProvidersOverview(Record):
    strict_local: bool
    templates: list[ProviderTemplate]
    providers: list[ProviderRecord]
    recent_calls: list[ExternalCallRecord]


class ProviderSaveRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    provider_id: UUID | None = Field(default=None, strict=False)
    provider_kind: Literal["gemini", "anthropic", "openai_compatible"] = "gemini"
    display_name: str | None = Field(default=None, max_length=120)
    api_key: str | None = Field(default=None, max_length=512)
    endpoint_url: str | None = Field(default=None, max_length=500)
    billing_tier: Literal["free_quota", "paid"] = "free_quota"
    residency_region: str | None = Field(default=None, max_length=300)
    retention_policy: str | None = Field(default=None, max_length=600)
    store_remote: bool = False
    timeout_ms: int = Field(default=30000, ge=500, le=300000)
    allowed_models: list[str] | None = Field(default=None, max_length=32)
    default_model: str | None = Field(default=None, max_length=120)
    daily_call_limit: int = Field(default=520, ge=1, le=100000)
    daily_token_limit: int = Field(default=500000, ge=100, le=50000000)
    daily_spend_usd_limit: float = Field(default=0.0, ge=0.0, le=10000.0, strict=False)
    model_daily_call_limits: dict[str, int] | None = Field(default=None, title="ProviderSaveModelLimits")
    enabled: bool = True


class ProviderTestRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    model: str | None = Field(default=None, max_length=120)


class ProviderRemoveRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")


class ProviderTestResult(Record):
    provider: ProviderRecord
    call: ExternalCallRecord | None = None


class ProviderRemoveResult(Record):
    removed: bool
    provider_id: UUID


class ExternalGrantRecord(Record):
    grant_id: UUID
    provider_id: UUID
    provider_display_name: str = Field(max_length=120)
    provider_kind: Literal["gemini", "anthropic", "openai_compatible"]
    endpoint_host: str = Field(max_length=255)
    scope_type: Literal["turn", "job", "responsibility"]
    scope_id: str = Field(min_length=1, max_length=128)
    session_id: UUID | None = None
    project_id: UUID | None = None
    folder_id: UUID | None = None
    task_summary: str = Field(default="", max_length=300)
    allowed_models: list[str]
    allowed_sensitivities: list[Literal["shareable", "project_private", "user_private", "local_only"]]
    allow_local_only: bool = False
    allow_tool_results: bool = False
    allow_retries: bool = False
    allow_child_calls: bool = False
    max_calls: int = Field(ge=1, le=100)
    calls_used: int = Field(ge=0)
    max_input_tokens: int = Field(ge=64, le=1048576)
    max_output_tokens: int = Field(ge=16, le=65536)
    input_tokens_used: int = Field(ge=0)
    output_tokens_used: int = Field(ge=0)
    max_spend_usd: float = Field(ge=0.0, strict=False)
    spend_used_usd: float = Field(ge=0.0, strict=False)
    approved_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    status: Literal["active", "exhausted", "expired", "revoked"]
    created_at: AwareDatetime
    expires_at: AwareDatetime
    revoked_at: AwareDatetime | None = None
    revoke_reason: str | None = Field(default=None, max_length=200)


class ExternalGrantsOverview(Record):
    strict_local: bool
    grants: list[ExternalGrantRecord]


class ExternalGrantCreateRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    provider_id: UUID = Field(strict=False)
    scope_type: Literal["turn", "job", "responsibility"] = "turn"
    scope_id: str | None = Field(default=None, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    session_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    task_summary: str = Field(default="", max_length=300)
    allowed_models: list[str] | None = Field(default=None, max_length=16)
    minutes: int = Field(default=10, ge=1, le=1440)
    max_calls: int = Field(default=1, ge=1, le=100)
    max_input_tokens: int = Field(default=16384, ge=64, le=1048576)
    max_output_tokens: int = Field(default=2048, ge=16, le=65536)
    max_spend_usd: float = Field(default=0.0, ge=0.0, le=1000.0, strict=False)
    allow_local_only: bool = False
    allow_tool_results: bool = False
    allow_retries: bool = False
    allow_child_calls: bool = False
    approved_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ExternalGrantRevokeRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    reason: str = Field(default="owner_revoked", max_length=200)


class ExternalGrantRevokeResult(Record):
    revoked: bool
    grant_ids: list[UUID]
    cancelled_inflight_calls: int = Field(ge=0)


class ExternalCommandRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    command_text: str = Field(min_length=2, max_length=2000)
    conversation_id: UUID | None = Field(default=None, strict=False)
    session_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)


class ExternalCommandResult(Record):
    action: Literal["mode_local", "grant_issued", "grant_revoked"]
    summary: str = Field(max_length=500)
    strict_local: bool
    grant: ExternalGrantRecord | None = None
    revoked_grant_ids: list[UUID] = Field(default_factory=list)
    cancelled_inflight_calls: int = Field(default=0, ge=0)
    revoked_remote_grant_ids: list[UUID] = Field(default_factory=list)
    outstanding_remote_dispatches: int = Field(default=0, ge=0)


# ----- B503 outbound context preview, manifest binding & re-checked execution -----
class ExternalPreviewRequest(Record):
    provider_id: UUID = Field(strict=False)
    model: str | None = Field(default=None, max_length=120)
    content: str = Field(min_length=1, max_length=4000)
    conversation_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    grant_id: UUID | None = Field(default=None, strict=False)
    allow_local_only: bool = False
    enable_tools: bool = False
    max_output_tokens: int = Field(default=2048, ge=16, le=65536)
    excluded_source_ids: list[str] = Field(default_factory=list, max_length=64)


class ExternalPreviewResult(Record):
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider_id: UUID
    provider_display_name: str = Field(max_length=120)
    provider_kind: Literal["gemini", "anthropic", "openai_compatible"]
    endpoint_url: str = Field(max_length=500)
    endpoint_host: str = Field(max_length=253)
    residency_region: str = Field(max_length=300)
    retention_policy: str = Field(max_length=600)
    store_remote: bool
    model: str = Field(max_length=120)
    project_id: UUID | None = None
    folder_id: UUID | None = None
    allow_local_only: bool
    tools_offered: list[str]
    total_budget_tokens: int = Field(ge=1)
    reserved_output_tokens: int = Field(ge=16)
    estimated_input_tokens: int = Field(ge=0)
    entries: list[ContextManifestEntry]
    omitted_items: list[OutboundOmittedItem]
    omitted_count: int = Field(ge=0)
    matching_grant: ExternalGrantRecord | None = None


class ExternalSendRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    provider_id: UUID = Field(strict=False)
    model: str | None = Field(default=None, max_length=120)
    content: str = Field(min_length=1, max_length=4000)
    expected_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    conversation_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    grant_id: UUID | None = Field(default=None, strict=False)
    approve_one_turn: bool = False
    allow_local_only: bool = False
    enable_tools: bool = False
    allow_tool_results: bool = False
    allow_retries: bool = False
    max_retries: int = Field(default=0, ge=0, le=2)
    max_calls: int = Field(default=1, ge=1, le=10)
    max_output_tokens: int = Field(default=2048, ge=16, le=65536)
    excluded_source_ids: list[str] = Field(default_factory=list, max_length=64)
    temporary: bool = False
    wait: bool = False


class ExternalSendResult(Record):
    conversation_id: UUID
    grant_id: UUID
    manifest_id: UUID
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    user_message: Message
    assistant_message: Message
    calls: list[ExternalCallRecord] = Field(default_factory=list)


# ----- M6 (B601-B605) persistent responsibilities, bounded runs, wakeups, steering & service -----
ResponsibilityState = Literal[
    "draft", "active", "waiting", "needs_input", "paused", "completed", "stopped", "failed"
]
AgentRunStatus = Literal[
    "queued", "leased", "running", "waiting_input", "checkpointed",
    "succeeded", "failed", "cancelled", "needs_reconciliation",
]
AgentTriggerKind = Literal[
    "manual_start", "manual_run", "one_time", "interval", "filesystem_change",
    "dependent_run", "agent_followup", "recovery", "child_delegation",
]
AgentWakeupKind = Literal[
    "one_time", "interval", "filesystem_change", "dependent_run", "agent_followup", "manual"
]
AgentWakeupState = Literal[
    "scheduled", "processing", "fired", "skipped_unchanged", "cancelled", "superseded"
]


class AgentLimits(Record):
    max_steps_per_run: int = Field(default=6, ge=1, le=32)
    max_seconds_per_run: int = Field(default=120, ge=2, le=1800)
    max_tokens_per_run: int = Field(default=4096, ge=64, le=65536)
    max_runs: int = Field(default=50, ge=1, le=1000)
    max_parallel_children: int = Field(default=2, ge=0, le=8)
    max_external_calls: int = Field(default=0, ge=0, le=100)
    max_external_spend_usd: float = Field(default=0.0, ge=0.0, le=1000.0)


class AgentTriggerConfig(Record):
    run_on_start: bool = True
    interval_seconds: int | None = Field(default=None, ge=1, le=604800)
    one_time_at: AwareDatetime | None = Field(default=None, strict=False)
    watch_filesystem: bool = False
    min_wakeup_seconds: int = Field(default=30, ge=1, le=86400)
    quiet_hours_start: int | None = Field(default=None, ge=0, le=23)
    quiet_hours_end: int | None = Field(default=None, ge=0, le=23)
    expires_at: AwareDatetime | None = Field(default=None, strict=False)


class AgentNotificationPolicy(Record):
    notify_on_result: bool = True
    notify_on_failure: bool = True
    notify_on_needs_input: bool = True
    notify_on_material_change: bool = True


class AgentSavedPermissions(Record):
    execution_target: Literal["local", "external_granted"] = "local"
    allowed_tools: list[str] = Field(default_factory=list, max_length=32)
    project_id: UUID | None = None
    folder_id: UUID | None = None
    external_provider_id: UUID | None = None
    external_model: str | None = Field(default=None, max_length=120)
    external_grant_id: UUID | None = None
    approved_by_command_id: UUID | None = None
    approved_at: AwareDatetime | None = None


class AgentCheckpoint(Record):
    step: int = Field(default=0, ge=0)
    last_summary: str = Field(default="", max_length=4000)
    unresolved_dependencies: list[str] = Field(default_factory=list, max_length=32)
    completed_tool_keys: list[str] = Field(default_factory=list, max_length=64)
    cursor_sha256: str | None = Field(default=None, max_length=64)
    updated_at: AwareDatetime | None = None


class CreateResponsibilityRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$")
    objective: str = Field(min_length=1, max_length=4000)
    completion_condition: str = Field(default="", max_length=1000)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    skill_id: str | None = Field(default=None, max_length=64)
    allowed_tools: list[str] = Field(default_factory=list, max_length=32)
    limits: AgentLimits | None = None
    trigger_config: AgentTriggerConfig | None = None
    notification_policy: AgentNotificationPolicy | None = None
    persistent_notes: str = Field(default="", max_length=4000)
    execution_target: Literal["local", "external_granted"] = "local"
    external_provider_id: UUID | None = Field(default=None, strict=False)
    external_model: str | None = Field(default=None, max_length=120)
    external_grant_id: UUID | None = Field(default=None, strict=False)


class UpdateResponsibilityRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$")
    objective: str | None = Field(default=None, min_length=1, max_length=4000)
    completion_condition: str | None = Field(default=None, max_length=1000)
    allowed_tools: list[str] | None = Field(default=None, max_length=32)
    limits: AgentLimits | None = None
    trigger_config: AgentTriggerConfig | None = None
    notification_policy: AgentNotificationPolicy | None = None
    persistent_notes: str | None = Field(default=None, max_length=4000)
    execution_target: Literal["local", "external_granted"] | None = None
    external_provider_id: UUID | None = Field(default=None, strict=False)
    external_model: str | None = Field(default=None, max_length=120)
    external_grant_id: UUID | None = Field(default=None, strict=False)


class StartResponsibilityRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    run_immediately: bool | None = None
    wait: bool = False


class ResponsibilityLifecycleRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    reason: str = Field(default="", max_length=400)


class SteerResponsibilityRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    instruction: str = Field(min_length=1, max_length=2000)
    invalidate_grants: bool = False


class SpawnChildRunRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    parent_run_id: UUID = Field(strict=False)
    objective: str = Field(min_length=1, max_length=2000)
    allowed_tools: list[str] | None = Field(default=None, max_length=32)
    max_steps: int | None = Field(default=None, ge=1, le=32)
    max_tokens: int | None = Field(default=None, ge=64, le=65536)
    max_seconds: int | None = Field(default=None, ge=2, le=1800)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    use_external: bool = False
    wait: bool = False


class ScheduleWakeupRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    kind: AgentWakeupKind = "one_time"
    reason: str = Field(min_length=1, max_length=400)
    next_action_reason: str = Field(default="", max_length=400)
    delay_seconds: int | None = Field(default=None, ge=0, le=604800)
    eligible_at: AwareDatetime | None = Field(default=None, strict=False)
    dedup_key: str | None = Field(default=None, min_length=1, max_length=160)
    dependent_run_id: UUID | None = Field(default=None, strict=False)


class AgentCommandRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    command: str = Field(min_length=1, max_length=4000)


class StopAllRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    reason: str = Field(default="Owner emergency stop-all", max_length=400)


class AgentWakeupRecord(Record):
    wakeup_id: UUID
    responsibility_id: UUID
    kind: AgentWakeupKind
    reason: str = Field(max_length=400)
    next_action_reason: str = Field(max_length=400)
    dedup_key: str = Field(max_length=160)
    dependent_run_id: UUID | None = None
    eligible_at: AwareDatetime
    coalesced_count: int = Field(ge=1)
    backoff_attempt: int = Field(ge=0)
    cursor_sha256: str | None = Field(default=None, max_length=64)
    state: AgentWakeupState
    resulting_run_id: UUID | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class AgentSteeringRecord(Record):
    steering_id: UUID
    seq: int = Field(ge=1)
    responsibility_id: UUID
    instruction: str = Field(max_length=2000)
    invalidate_grants: bool
    state: Literal["pending", "applied", "superseded", "cancelled"]
    applied_run_id: UUID | None = None
    created_at: AwareDatetime
    applied_at: AwareDatetime | None = None


class AgentNotificationRecord(Record):
    notification_id: UUID
    responsibility_id: UUID
    run_id: UUID | None = None
    session_id: UUID
    kind: Literal["result", "failure", "needs_input", "material_change"]
    title: str = Field(max_length=200)
    summary: str = Field(max_length=2000)
    read_at: AwareDatetime | None = None
    created_at: AwareDatetime


class AgentRunRecord(Record):
    run_id: UUID
    responsibility_id: UUID
    parent_run_id: UUID | None = None
    session_id: UUID
    wakeup_id: UUID | None = None
    attempt_number: int = Field(ge=1)
    logical_task_id: str = Field(max_length=128)
    trigger_kind: AgentTriggerKind
    trigger_reason: str = Field(max_length=400)
    objective: str = Field(max_length=4000)
    status: AgentRunStatus
    allowed_tools: list[str]
    project_id: UUID | None = None
    folder_id: UUID | None = None
    max_steps: int = Field(ge=1)
    steps_completed: int = Field(ge=0)
    max_tokens: int = Field(ge=64)
    tokens_used: int = Field(ge=0)
    max_seconds: int = Field(ge=1)
    checkpoint: AgentCheckpoint
    steering_applied_seq: int = Field(ge=0)
    output_summary: str = Field(max_length=4000)
    reasoning_text: str | None = None
    state_changed: bool
    error_kind: str | None = None
    error: str | None = None
    model_used: str | None = None
    location_used: str = Field(max_length=64)
    external_grant_id: UUID | None = None
    customization_revision: int | None = None
    customization_sha256: str | None = None
    configuration_sha256: str | None = None
    created_at: AwareDatetime
    started_at: AwareDatetime | None = None
    updated_at: AwareDatetime
    ended_at: AwareDatetime | None = None


class ResponsibilityRecord(Record):
    responsibility_id: UUID
    session_id: UUID
    name: str = Field(max_length=120)
    objective: str = Field(max_length=4000)
    completion_condition: str = Field(max_length=1000)
    project_id: UUID | None = None
    folder_id: UUID | None = None
    skill_id: str | None = None
    state: ResponsibilityState
    execution_target: Literal["local", "external_granted", "remote_worker"]
    external_provider_id: UUID | None = None
    external_model: str | None = None
    external_grant_id: UUID | None = None
    suggested_external_model: str | None = None
    remote_worker_id: UUID | None = None
    remote_grant_id: UUID | None = None
    remote_dispatch_id: UUID | None = None
    allowed_tools: list[str]
    limits: AgentLimits
    trigger_config: AgentTriggerConfig
    notification_policy: AgentNotificationPolicy
    saved_permissions: AgentSavedPermissions
    persistent_notes: str = Field(max_length=4000)
    checkpoint: AgentCheckpoint
    unresolved_dependencies: list[str]
    last_observation: str = Field(max_length=2000)
    last_obs_sha256: str | None = None
    unchanged_streak: int = Field(ge=0)
    next_action: str = Field(max_length=400)
    next_action_reason: str = Field(max_length=400)
    next_wakeup_at: AwareDatetime | None = None
    runs_completed: int = Field(ge=0)
    tokens_used: int = Field(ge=0)
    external_calls_used: int = Field(ge=0)
    external_spend_used_usd: float = Field(ge=0.0)
    customization_revision: int | None = None
    customization_sha256: str | None = None
    created_at: AwareDatetime
    started_at: AwareDatetime | None = None
    updated_at: AwareDatetime
    stopped_at: AwareDatetime | None = None
    last_error: str | None = None


class ResponsibilityDetail(Record):
    responsibility: ResponsibilityRecord
    runs: list[AgentRunRecord]
    wakeups: list[AgentWakeupRecord]
    steerings: list[AgentSteeringRecord]
    notifications: list[AgentNotificationRecord]


class BackgroundServiceStatus(Record):
    enabled: bool
    detached: bool
    supervisor_pid: int = Field(ge=1)
    active_responsibilities: int = Field(ge=0)
    waiting_responsibilities: int = Field(ge=0)
    scheduled_wakeups: int = Field(ge=0)
    window_close_behavior: str = Field(max_length=400)
    responsibility_stop_behavior: str = Field(max_length=400)
    service_quit_behavior: str = Field(max_length=400)
    host_poweroff_notice: str = Field(max_length=400)
    consumer_cursors: dict[str, int] = Field(default_factory=dict)


class BackgroundServiceControlRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    action: Literal["enable", "disable", "quit_service"]


class StopAllResult(Record):
    stopped_responsibilities: int = Field(ge=0)
    cancelled_agent_runs: int = Field(ge=0)
    cancelled_wakeups: int = Field(ge=0)
    cancelled_jobs: int = Field(ge=0)
    cancelled_harness_runs: int = Field(ge=0)
    cancelled_tool_calls: int = Field(ge=0)
    cancelled_external_calls: int = Field(ge=0)
    cancelled_messages: int = Field(ge=0)
    cancelled_remote_dispatches: int = Field(default=0, ge=0)
    pending_remote_cancellations: int = Field(default=0, ge=0)
    summary: str = Field(max_length=500)


class AgentCommandResult(Record):
    action: Literal["created", "started", "status", "paused", "resumed", "stopped", "steered", "moved", "stop_all"]
    summary: str = Field(max_length=500)
    responsibility: ResponsibilityRecord | None = None
    responsibilities: list[ResponsibilityRecord] = Field(default_factory=list)
    stop_all: StopAllResult | None = None


class ResponsibilitiesOverview(Record):
    responsibilities: list[ResponsibilityRecord]
    recent_runs: list[AgentRunRecord]
    upcoming_wakeups: list[AgentWakeupRecord]
    notifications: list[AgentNotificationRecord]
    unread_notifications: int = Field(ge=0)
    service: BackgroundServiceStatus


# ----- Milestone 7 & Milestone 8 (B701–B803): Remote execution on user-owned VPS & cloud VM profiles -----
WorkerProfileKind = Literal["vps", "gcp_vm", "azure_vm"]
WorkerTransportKind = Literal["ssh", "https_worker"]
WorkerSshAuthMode = Literal["password", "private_key", "agent", "none"]
WorkerStatus = Literal["draft", "enrolled", "unreachable", "incompatible", "impostor_detected", "revoked"]
WorkerQualification = Literal["verified_m7", "pending_m8_verification"]
WorkerDetectedPlatform = Literal["generic_linux", "gcp_compute_engine", "azure_vm", "unknown"]
WorkerLiveVerificationStatus = Literal["verified_live_vps", "verified_live_cloud_vm", "pending_live_vm"]
WorkerDiagnosticOverallStatus = Literal[
    "healthy",
    "degraded",
    "blocked",
    "unreachable",
    "impostor_detected",
    "incompatible",
]
WorkerDiagnosticCheckStatus = Literal["pass", "warn", "fail", "skipped"]
CloudIngressMode = Literal[
    "ssh_direct",
    "gcp_iap_tunnel",
    "azure_nsg_ssh",
    "azure_bastion_tunnel",
    "vpn_or_tailscale",
    "pinned_https",
]
RemoteSubmissionState = Literal["intent_committed", "ack_uncertain", "acknowledged", "rejected"]
RemoteOwnerLocation = Literal["local_pending_ack", "remote_worker", "reclaimed_local", "settled"]
RemoteDispatchStatus = Literal[
    "queued",
    "leased",
    "running",
    "waiting_input",
    "checkpointed",
    "succeeded",
    "failed",
    "cancelled",
    "lease_expired",
    "needs_reconciliation",
]
RemoteCancelState = Literal["none", "cancel_requested_pending_ack", "confirmed_cancelled", "lease_expired"]


class CloudVmProfileConfig(Record):
    gcp_project_ref: str | None = Field(default=None, max_length=64)
    gcp_zone: str | None = Field(default=None, max_length=64)
    gcp_instance_name: str | None = Field(default=None, max_length=64)
    azure_resource_group_ref: str | None = Field(default=None, max_length=90)
    azure_region: str | None = Field(default=None, max_length=64)
    azure_vm_name: str | None = Field(default=None, max_length=64)
    ingress_mode: CloudIngressMode = "ssh_direct"
    service_unit_name: str = Field(default="fyp-worker.service", max_length=120)
    vm_lifecycle_policy: str = Field(default="preserve_existing_vm", max_length=64)
    hosted_inference_coupled: bool = False
    budget_alert_acknowledged: bool = True


class WorkerCleanupSummary(Record):
    active_owned_tasks: int = Field(default=0, ge=0)
    pending_transfers: int = Field(default=0, ge=0)
    failed_dispatches: int = Field(default=0, ge=0)
    unmerged_changesets: int = Field(default=0, ge=0)
    conflict_changesets: int = Field(default=0, ge=0)
    pending_cancellations: int = Field(default=0, ge=0)
    pending_deletion_purges: int = Field(default=0, ge=0)
    acked_deletion_purges: int = Field(default=0, ge=0)


class WorkerCapabilities(Record):
    os_name: str = Field(default="", max_length=120)
    arch: str = Field(default="", max_length=64)
    libc_version: str = Field(default="", max_length=64)
    python_version: str = Field(default="", max_length=64)
    cpu_count: int = Field(default=0, ge=0)
    ram_total_mb: int = Field(default=0, ge=0)
    disk_free_mb: int = Field(default=0, ge=0)
    bwrap_available: bool = False
    systemd_user_or_transient: bool = False
    local_runtime_available: bool = False
    supported_tools: list[str] = Field(default_factory=list)
    service_mode: str = Field(default="on_demand", max_length=64)
    detected_platform: WorkerDetectedPlatform = "unknown"
    dmi_vendor: str = Field(default="", max_length=120)
    dmi_product: str = Field(default="", max_length=120)
    systemd_service_active: bool = False
    state_dir_mode_octal: str = Field(default="", max_length=16)
    active_jobs_count: int = Field(default=0, ge=0)
    scheduled_wakeups_count: int = Field(default=0, ge=0)
    stored_snapshots_count: int = Field(default=0, ge=0)
    deleted_tombstones_count: int = Field(default=0, ge=0)


class CloudOnboardingGuideStep(Record):
    step_number: int = Field(ge=1, le=20)
    title: str = Field(max_length=120)
    detail: str = Field(max_length=600)


class CloudProfileGuide(Record):
    profile_kind: WorkerProfileKind
    label: str = Field(max_length=120)
    qualification: WorkerQualification
    qualification_summary: str = Field(max_length=400)
    cost_ownership_summary: str = Field(max_length=400)
    recommended_transport: WorkerTransportKind
    profile_implemented: bool = True
    live_verification_status: WorkerLiveVerificationStatus = "pending_live_vm"
    separate_inference_boundary: str = Field(default="", max_length=400)
    vm_lifecycle_rule: str = Field(default="preserve_existing_vm", max_length=200)
    host_bootstrap_script: str = Field(default="", max_length=200)
    systemd_unit_path: str = Field(default="", max_length=200)
    required_profile_fields: list[str] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    steps: list[CloudOnboardingGuideStep] = Field(default_factory=list)


class RemoteWorkerRecord(Record):
    worker_id: UUID
    name: str = Field(max_length=120)
    profile_kind: WorkerProfileKind
    qualification: WorkerQualification
    profile_configured: bool = True
    live_verification_status: WorkerLiveVerificationStatus = "pending_live_vm"
    cloud_profile: CloudVmProfileConfig | None = None
    transport_kind: WorkerTransportKind
    host: str = Field(max_length=255)
    port: int = Field(ge=1, le=65535)
    ssh_user: str | None = Field(default=None, max_length=120)
    ssh_auth_mode: WorkerSshAuthMode = "none"
    endpoint_url: str | None = Field(default=None, max_length=512)
    remote_state_dir: str = Field(max_length=512)
    has_auth_credential: bool
    auth_credential_backend: str | None = None
    pinned_host_key_fingerprint: str | None = None
    pinned_tls_cert_sha256: str | None = None
    enrollment_id: str | None = None
    worker_instance_id: str | None = None
    worker_identity_fingerprint: str | None = None
    protocol_version: str | None = None
    capabilities: WorkerCapabilities = Field(default_factory=WorkerCapabilities)
    cleanup: WorkerCleanupSummary = Field(default_factory=WorkerCleanupSummary)
    allow_remote_inference: bool
    allow_remote_tools: bool
    cost_owner: Literal["user_owned"] = "user_owned"
    cost_note: str = Field(default="", max_length=400)
    status: WorkerStatus
    last_verified_at: AwareDatetime | None = None
    last_seen_at: AwareDatetime | None = None
    last_diagnosed_at: AwareDatetime | None = None
    last_diagnostic_status: WorkerDiagnosticOverallStatus | None = None
    last_error_kind: str | None = None
    last_error: str | None = None
    revoked_at: AwareDatetime | None = None
    revoke_reason: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class WorkerSaveRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    worker_id: UUID | None = Field(default=None, strict=False)
    name: str = Field(min_length=1, max_length=120)
    profile_kind: WorkerProfileKind = "vps"
    cloud_profile: CloudVmProfileConfig | None = None
    transport_kind: WorkerTransportKind = "ssh"
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    ssh_user: str | None = Field(default=None, max_length=120)
    ssh_auth_mode: WorkerSshAuthMode = "none"
    ssh_secret: str | None = Field(default=None, max_length=16384)
    ssh_private_key_path: str | None = Field(default=None, max_length=4096)
    endpoint_url: str | None = Field(default=None, max_length=512)
    remote_state_dir: str = Field(default="~/.local/share/fyp-worker", min_length=1, max_length=512)
    pinned_host_key: str | None = Field(default=None, max_length=4096)
    pinned_tls_cert_sha256: str | None = Field(default=None, max_length=128)
    allow_remote_inference: bool = False
    allow_remote_tools: bool = False
    cost_note: str = Field(default="User-owned host; billed directly by your VPS/cloud provider.", max_length=400)


class WorkerActionRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    start_daemon: bool = False
    systemd_transient: bool = False
    memory_max_mb: int = Field(default=512, ge=128, le=16384)
    cpu_quota_pct: int = Field(default=50, ge=10, le=400)
    runtime_max_sec: int = Field(default=900, ge=30, le=86400)


class WorkerRevokeRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    reason: str = Field(default="owner_revoked", min_length=1, max_length=300)


class WorkerProbeResult(Record):
    ok: bool
    status: WorkerStatus
    summary: str = Field(max_length=500)
    latency_ms: int = Field(ge=0)
    error_kind: str | None = None
    worker: RemoteWorkerRecord


class WorkerDiagnosticCheck(Record):
    check_id: str = Field(max_length=80)
    label: str = Field(max_length=160)
    status: WorkerDiagnosticCheckStatus
    summary: str = Field(max_length=500)
    remediation: str | None = Field(default=None, max_length=500)


class WorkerDiagnosticReport(Record):
    diagnostic_id: UUID
    worker_id: UUID
    worker_name: str = Field(max_length=120)
    profile_kind: WorkerProfileKind
    transport_kind: WorkerTransportKind
    overall_status: WorkerDiagnosticOverallStatus
    summary: str = Field(max_length=500)
    latency_ms: int | None = Field(default=None, ge=0)
    checks: list[WorkerDiagnosticCheck] = Field(default_factory=list)
    remediation_steps: list[str] = Field(default_factory=list)
    cleanup: WorkerCleanupSummary = Field(default_factory=WorkerCleanupSummary)
    worker: RemoteWorkerRecord
    created_at: AwareDatetime


class RemoteGrantCreateRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    worker_id: UUID = Field(strict=False)
    scope_type: Literal["job", "responsibility"] = "job"
    scope_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    session_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    allow_remote_inference: bool = False
    allow_remote_tools: bool = False
    allowed_tools: list[str] = Field(default_factory=list, max_length=32)
    allowed_sensitivities: list[str] = Field(
        default_factory=lambda: ["shareable", "project_private", "user_private"],
        max_length=8,
    )
    allow_local_only: bool = False
    approved_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    minutes: int = Field(default=60, ge=1, le=10080)
    max_runs: int = Field(default=4, ge=1, le=200)
    max_steps: int = Field(default=8, ge=1, le=64)
    max_seconds: int = Field(default=300, ge=5, le=86400)
    lease_seconds: int = Field(default=300, ge=10, le=86400)


class RemoteGrantRecord(Record):
    grant_id: UUID
    worker_id: UUID
    scope_type: Literal["job", "responsibility"]
    scope_id: str
    session_id: UUID | None = None
    project_id: UUID | None = None
    folder_id: UUID | None = None
    allow_remote_inference: bool
    allow_remote_tools: bool
    allowed_tools: list[str] = Field(default_factory=list)
    allowed_sensitivities: list[str] = Field(default_factory=list)
    allow_local_only: bool
    approved_manifest_sha256: str | None = None
    max_runs: int = Field(ge=1)
    runs_used: int = Field(ge=0)
    max_steps: int = Field(ge=1)
    max_seconds: int = Field(ge=1)
    lease_seconds: int = Field(ge=1)
    created_at: AwareDatetime
    expires_at: AwareDatetime
    revoked_at: AwareDatetime | None = None
    revoke_reason: str | None = None


class RemoteSnapshotFileEntry(Record):
    source_id: str = Field(max_length=200)
    relative_path: str = Field(max_length=1024)
    byte_size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RemoteSnapshotMemoryEntry(Record):
    source_id: str = Field(max_length=200)
    fact_id: str = Field(max_length=128)
    sensitivity: str = Field(max_length=64)
    summary: str = Field(max_length=500)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RemoteSnapshotExcludedEntry(Record):
    source_id: str = Field(max_length=200)
    label: str = Field(max_length=300)
    reason: str = Field(max_length=200)


class RemoteSnapshotPreviewRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    worker_id: UUID = Field(strict=False)
    objective: str = Field(min_length=1, max_length=4000)
    session_id: UUID | None = Field(default=None, strict=False)
    conversation_id: UUID | None = Field(default=None, strict=False)
    responsibility_id: UUID | None = Field(default=None, strict=False)
    project_id: UUID | None = Field(default=None, strict=False)
    folder_id: UUID | None = Field(default=None, strict=False)
    allow_local_only: bool = False
    excluded_source_ids: list[str] = Field(default_factory=list, max_length=128)


class RemoteSnapshotRecord(Record):
    snapshot_id: UUID
    worker_id: UUID
    session_id: UUID
    project_id: UUID | None = None
    folder_id: UUID | None = None
    manifest_id: UUID
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    files: list[RemoteSnapshotFileEntry] = Field(default_factory=list)
    selected_memory: list[RemoteSnapshotMemoryEntry] = Field(default_factory=list)
    excluded_items: list[RemoteSnapshotExcludedEntry] = Field(default_factory=list)
    byte_size: int = Field(ge=0)
    created_at: AwareDatetime


class RemoteDispatchCreateRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    worker_id: UUID = Field(strict=False)
    snapshot_id: UUID = Field(strict=False)
    expected_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    grant_id: UUID | None = Field(default=None, strict=False)
    logical_task_id: str | None = Field(default=None, max_length=128)
    session_id: UUID | None = Field(default=None, strict=False)
    responsibility_id: UUID | None = Field(default=None, strict=False)
    kind: Literal["one_off_job", "agent_handoff"] = "one_off_job"
    objective: str = Field(min_length=1, max_length=4000)
    allowed_tools: list[str] = Field(default_factory=list, max_length=32)
    allow_remote_inference: bool = False
    allow_remote_tools: bool = False
    max_steps: int = Field(default=6, ge=1, le=64)
    max_seconds: int = Field(default=300, ge=5, le=86400)
    lease_seconds: int = Field(default=300, ge=10, le=86400)
    wakeup_interval_seconds: int | None = Field(default=None, ge=1, le=86400)
    required_laptop_paths: list[str] = Field(default_factory=list, max_length=32)
    remote_actions: list[dict[str, str]] = Field(default_factory=list, max_length=32)


class RemoteAgentMoveRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    responsibility_id: UUID = Field(strict=False)
    worker_id: UUID = Field(strict=False)
    snapshot_id: UUID | None = Field(default=None, strict=False)
    expected_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    allow_remote_inference: bool = False
    allow_remote_tools: bool = True
    lease_seconds: int = Field(default=600, ge=10, le=86400)


class RemoteDispatchActionRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    reason: str = Field(default="owner_action", min_length=1, max_length=300)


class RemoteDispatchRecord(Record):
    dispatch_id: UUID
    logical_task_id: str = Field(max_length=128)
    worker_id: UUID
    session_id: UUID
    responsibility_id: UUID | None = None
    project_id: UUID | None = None
    folder_id: UUID | None = None
    grant_id: UUID
    snapshot_id: UUID
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    kind: Literal["one_off_job", "agent_handoff"]
    objective: str = Field(max_length=4000)
    allowed_tools: list[str] = Field(default_factory=list)
    fencing_token: int = Field(ge=1)
    owner_location: RemoteOwnerLocation
    submission_state: RemoteSubmissionState
    remote_status: RemoteDispatchStatus
    cancel_state: RemoteCancelState
    lease_seconds: int = Field(ge=1)
    lease_expires_at: AwareDatetime | None = None
    ack_worker_instance_id: str | None = None
    ack_at: AwareDatetime | None = None
    remote_event_cursor: int = Field(default=0, ge=0)
    output_summary: str = Field(default="", max_length=4000)
    missing_dependency: str | None = None
    error_kind: str | None = None
    error: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    ended_at: AwareDatetime | None = None


class RemoteArtifactRecord(Record):
    artifact_id: UUID
    dispatch_id: UUID
    worker_id: UUID
    session_id: UUID
    relative_name: str = Field(max_length=512)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_size: int = Field(ge=0)
    media_type: str = Field(max_length=120)
    created_at: AwareDatetime


class RemoteChangesetRecord(Record):
    changeset_id: UUID
    dispatch_id: UUID
    worker_id: UUID
    session_id: UUID
    project_id: UUID | None = None
    folder_id: UUID | None = None
    relative_path: str = Field(max_length=1024)
    base_sha256: str | None = None
    remote_after_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    local_current_sha256: str | None = None
    diff: str = Field(max_length=32768)
    conflict_status: Literal["clean", "conflict_local_modified"]
    resolution_state: Literal["pending_review", "applied", "kept_local", "dismissed"]
    created_at: AwareDatetime
    resolved_at: AwareDatetime | None = None


class RemoteChangesetResolveRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    resolution: Literal["apply_remote", "keep_local", "dismiss"]


class RemoteSyncResult(Record):
    worker_id: UUID
    events_imported: int = Field(ge=0)
    events_deduplicated: int = Field(ge=0)
    artifacts_imported: int = Field(ge=0)
    changesets_imported: int = Field(ge=0)
    conflicts_detected: int = Field(ge=0)
    deletions_acknowledged: int = Field(ge=0)
    cancellations_confirmed: int = Field(ge=0)
    summary: str = Field(max_length=500)


class WorkerCommandRequest(Record):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    command_text: str = Field(min_length=1, max_length=2000)
    session_id: UUID | None = Field(default=None, strict=False)
    conversation_id: UUID | None = Field(default=None, strict=False)


class WorkerCommandResult(Record):
    action: Literal[
        "list",
        "status",
        "probed",
        "added",
        "diagnosed",
        "updated",
        "revoked",
        "grant_issued",
        "dispatched",
        "synced",
        "cancelled",
    ]
    summary: str = Field(max_length=500)
    worker: RemoteWorkerRecord | None = None
    workers: list[RemoteWorkerRecord] = Field(default_factory=list)
    grant: RemoteGrantRecord | None = None
    dispatch: RemoteDispatchRecord | None = None
    sync: RemoteSyncResult | None = None
    diagnostic: WorkerDiagnosticReport | None = None


class WorkersOverview(Record):
    strict_local: bool
    workers: list[RemoteWorkerRecord] = Field(default_factory=list)
    active_grants: list[RemoteGrantRecord] = Field(default_factory=list)
    recent_snapshots: list[RemoteSnapshotRecord] = Field(default_factory=list)
    dispatches: list[RemoteDispatchRecord] = Field(default_factory=list)
    changesets: list[RemoteChangesetRecord] = Field(default_factory=list)
    artifacts: list[RemoteArtifactRecord] = Field(default_factory=list)
    recent_diagnostics: list[WorkerDiagnosticReport] = Field(default_factory=list)
    onboarding_guides: list[CloudProfileGuide] = Field(default_factory=list)


# Context manifests are declared after the detailed history/chat contracts.
ConversationDetail.model_rebuild()
ResolvedSessionView.model_rebuild()
MessageTrace.model_rebuild()
HarnessTrace.model_rebuild()





