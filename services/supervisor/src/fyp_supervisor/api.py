"""Authenticated loopback API. Renderer receives no supervisor credential."""
from contextlib import asynccontextmanager
import asyncio
import hmac
import re
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fyp_supervisor.store import Store
from fyp_supervisor.jobs import Jobs
from fyp_supervisor.policy import Caller, PolicyDenied, require_owner
from fyp_contracts.models import StartCheck, ProbeRequest, SendMessage, EventAck, Settings, InstallRequest, InstallStatus, ModelRequest, ModelName, ComputeSettings, OfficialVariant, PinVariant, SourceMonitor
from fyp_supervisor.downloads import InstallError
from fyp_supervisor.models import Models, ModelError
from fyp_supervisor.conversations import Conversations, Busy, NotReady
from uuid import UUID
from typing import Literal
from fastapi import Query
from fyp_contracts.models import (HistoryProjectRequest, HistoryFolderRequest, HistorySessionRequest,
                                 HistoryOutcomeRequest, SessionActionRequest, WorkspaceRegisterRequest,
                                 WorkspaceExclusionsRequest, WorkspaceControl, MemoryQueryRequest, CreateMemoryFactRequest,
                                 CorrectMemoryFactRequest, MemoryMutationRequest, MemoryExtractionRequest, MemoryRetryRequest,
                                 RenameConversation, ReconcileFolderRequest, RelocateWorkspaceRequest, SessionResolverRequest,
                                 DeleteHistoryRequest, DeleteBackupRequest, ExportRequest, ImportInspectRequest, ImportRequest, DataOverview,
                                 ToolCallRequest, ToolReconcileRequest, ToolOwnerAction, SiteRequest, BrowserSignInRequest,
                                 CustomizationUpdateRequest, CustomizationRollbackRequest, HarnessRunRequest,
                                 ProviderSaveRequest, ProviderTestRequest, ProviderRemoveRequest,
                                 ExternalGrantCreateRequest, ExternalGrantRevokeRequest, ExternalCommandRequest,
                                 ExternalPreviewRequest, ExternalSendRequest,
                                 CreateResponsibilityRequest, UpdateResponsibilityRequest, StartResponsibilityRequest,
                                 ResponsibilityLifecycleRequest, SteerResponsibilityRequest, SpawnChildRunRequest,
                                 ScheduleWakeupRequest, AgentCommandRequest, StopAllRequest, BackgroundServiceControlRequest,
                                 WorkerSaveRequest, WorkerActionRequest, WorkerRevokeRequest, RemoteGrantCreateRequest,
                                 WorkerCommandRequest, RemoteSnapshotPreviewRequest, RemoteDispatchCreateRequest,
                                 RemoteAgentMoveRequest, RemoteDispatchActionRequest, RemoteChangesetResolveRequest)
from fyp_supervisor.agents import Responsibilities
from fyp_supervisor.credentials import CredentialError, redact_secrets
from fyp_supervisor.tools import ToolBusy
from fyp_supervisor.workspaces import Workspaces

ORIGINS = {"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"}


def authorized(headers, token):
    supplied = headers.get("authorization", "")
    origin = headers.get("origin")
    host = headers.get("host", "").split(":", 1)[0]
    return (hmac.compare_digest(supplied.encode(), ("Bearer " + token).encode()) and (origin is None or origin in ORIGINS)
            and host == "127.0.0.1")


def create_app(store, token, *, stop=None, runtime=None, autostart_runtime=False, installer=None, providers=None, workers=None, detached_mode: bool = False, parent_pid: int | None = None):
    if installer is None and runtime is not None:
        installer = runtime.make_installer()
    conversations = Conversations(store, runtime, providers=providers)
    if workers is not None:
        conversations.workers = workers
        conversations.external_grants.workers = workers
        conversations.deletion.workers = workers
    worker_mgr = conversations.workers
    jobs = Jobs(store, customizations=conversations.customizations, arbitrator=conversations.arbitrator)
    history = conversations.history
    models = Models(store, runtime) if runtime is not None else None
    caller = Caller(store.identity["user_id"], "direct_ui")
    workspaces = Workspaces(store)
    agents = Responsibilities(
        store,
        runtime=runtime,
        arbitrator=conversations.arbitrator,
        conversations=conversations,
        jobs=jobs,
        external_providers=conversations.providers,
        external_grants=conversations.external_grants,
        external_dispatcher=conversations.external_dispatcher,
        workers=worker_mgr,
        detached_mode=detached_mode,
        parent_pid=parent_pid,
    )
    worker_mgr.agents = agents
    @asynccontextmanager
    async def lifespan(app):
        agents.bind_main_loop(asyncio.get_running_loop())
        jobs.start()
        workspaces.start()
        conversations.memory.start()
        if models is not None:models.start()
        if runtime is not None and autostart_runtime:
            runtime.request_start(probe=True)
        agents.start_scheduler()
        try:
            yield
        finally:
            try:
                agents.close()
                if installer is not None:
                    installer.close()
                if models is not None:
                    models.close()
                conversations.close()
                jobs.close()
            finally:
                try:
                    workspaces.close()
                finally:
                    if runtime is not None:
                        runtime.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.agents = agents
    app.state.workers = worker_mgr

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if not authorized(request.headers, token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method in {"POST", "PUT", "PATCH"}:
            try:
                length = int(request.headers.get("content-length", "-1"))
            except ValueError:
                length = -1
            limit = 65536 if (request.url.path in {"/v1/customizations", "/v1/external/preview", "/v1/external/messages", "/v1/agents", "/v1/workers"} or request.url.path.startswith("/v1/agents/") or request.url.path.startswith("/v1/workers/")) else 16384
            if length < 0 or length > limit:
                return JSONResponse({"error": "invalid_body_size"}, status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/v1/health")
    def health():
        return {"version": 1, "status": "ready", "identity": store.public_identity(),
                "mode": "local_only", "capabilities": ["synthetic.run", "history.inspect", "workspace.manage", "memory.query", "context.inspect", "memory.manage", "memory.extract", "history.resolve", "workspace.reconcile", "history.delete", "data.export", "data.import", "data.retention", "tools.inspect", "tool.observe", "tool.files", "tool.commands", "tool.approvals", "trace.inspect", "connector.web_read", "connector.browser", "customization.manage", "harness.delegate", "routing.inspect", "providers.manage", "external.grants", "external.outbound_manifest", "agents.manage", "service.manage", "workers.manage", "workers.dispatch"] + (["runtime.manage", "model.generate"] if runtime is not None else []),
                "model_ready": bool(runtime is not None and runtime.ready)}

    def runtime_or_error():
        if runtime is None:
            return None, JSONResponse({"error": "runtime_unavailable"}, status_code=503)
        return runtime, None

    @app.get("/v1/runtime")
    def runtime_overview():
        manager, error = runtime_or_error()
        return error or manager.overview()

    # Runtime control is a direct authenticated owner action. It starts/stops
    # only the product-owned instance; detected external runtimes are read-only.
    @app.post("/v1/runtime/start", status_code=202)
    def runtime_start():
        manager, error = runtime_or_error()
        return error or manager.request_start(probe=True)

    @app.post("/v1/runtime/probe", status_code=202)
    def runtime_probe(request: ProbeRequest):
        manager, error = runtime_or_error()
        return error or manager.request_probe(request.model)

    @app.post("/v1/runtime/stop")
    def runtime_stop():
        manager, error = runtime_or_error()
        return error or manager.stop()

    @app.post("/v1/runtime/compute")
    def runtime_compute(request: ComputeSettings):
        manager,error=runtime_or_error()
        if error:return error
        try:return manager.configure(request)
        except ValueError as exc:return JSONResponse({'error':'compute_refused','detail':str(exc)},status_code=409)

    @app.get("/v1/events")
    def events(after: int = 0):
        if after < 0 or after > 2**63-1:
            return JSONResponse({"error": "invalid_cursor"}, status_code=400)
        return {"version": 1, "events": store.events(after)}

    @app.get("/v1/events/pending")
    def pending_events(consumer: str = Query(default="desktop_ui", min_length=1, max_length=64)):
        try:
            return {"version": 1, "consumer": consumer, "cursor": store.consumer_cursor(consumer), "events": store.pending_events_for(consumer)}
        except ValueError as exc:
            return JSONResponse({"error": "invalid_consumer", "detail": str(exc)}, status_code=400)

    @app.get("/v1/jobs")
    def list_jobs():
        return {"version": 1, "jobs": jobs.list()}

    @app.post("/v1/events/ack")
    def acknowledge(request: EventAck):
        try:
            store.acknowledge(request.through, consumer=request.consumer)
            return request.model_dump()
        except ValueError as exc:
            msg = str(exc)
            if "consumer" in msg.lower():
                return JSONResponse({"error": "invalid_consumer", "detail": msg}, status_code=400)
            return JSONResponse({"error": "unknown_cursor"}, status_code=409)

    @app.post("/v1/commands/check", status_code=202)
    def start_check(request: StartCheck):
        try:return jobs.create(caller, request)
        except ValueError as exc:return JSONResponse({"error": str(exc)}, status_code=409)
        except PolicyDenied as exc:return JSONResponse({"error": str(exc)}, status_code=403)

    @app.post("/v1/jobs/{job_id}/cancel")
    def cancel_job(job_id: UUID):
        try:return jobs.control(caller, str(job_id))
        except KeyError:return JSONResponse({"error": "job_not_found"},status_code=404)

    @app.post("/v1/jobs/{job_id}/revoke")
    def revoke_job(job_id: UUID):
        try:return jobs.control(caller, str(job_id),revoke=True)
        except KeyError:return JSONResponse({"error": "job_not_found"},status_code=404)

    def current_settings():
        return {"version": 1, "source_access": store.setting("source_access"),
                "assistant_name": store.setting("assistant_name"),
                "onboarding_completed": store.setting("onboarding_completed") == "true",
                "personal_fact_extraction":store.setting("personal_fact_extraction"),"local_embeddings":"off",
                "assistant_tools":store.setting("assistant_tools"),"assistant_browser":store.setting("assistant_browser"),
                "tool_routing":store.setting("tool_routing"),"reasoning_mode":store.setting("reasoning_mode"),
                "background_service":store.setting("background_service"),
                "retention_days_messages":int(store.setting("retention_days_messages")),"retention_days_events":int(store.setting("retention_days_events"))}

    @app.get("/v1/settings")
    def get_settings():
        return current_settings()

    @app.post("/v1/settings")
    def put_settings(request: Settings):
        if "local_embeddings" in request.model_fields_set:
            return JSONResponse({"error": "memory_setting_not_implemented"}, status_code=409)
        pairs = []
        if request.source_access is not None:
            pairs.append(("source_access", request.source_access))
        if request.assistant_name is not None:
            pairs.append(("assistant_name", request.assistant_name.strip()))
        if request.onboarding_completed is not None:
            pairs.append(("onboarding_completed", "true" if request.onboarding_completed else "false"))
        if request.personal_fact_extraction is not None:
            pairs.append(("personal_fact_extraction",request.personal_fact_extraction))
        if request.assistant_tools is not None:
            pairs.append(("assistant_tools", request.assistant_tools))
        if request.assistant_browser is not None:
            pairs.append(("assistant_browser", request.assistant_browser))
        if request.tool_routing is not None:
            pairs.append(("tool_routing", request.tool_routing))
        if request.reasoning_mode is not None:
            pairs.append(("reasoning_mode", request.reasoning_mode))
        if request.background_service is not None:
            pairs.append(("background_service", request.background_service))
        for name in ("retention_days_messages", "retention_days_events"):
            if getattr(request, name) is not None:
                pairs.append((name, str(getattr(request, name))))
        if not pairs:
            return JSONResponse({"error": "invalid_settings"}, status_code=422)
        if request.personal_fact_extraction is not None:
            try:conversations.memory.configure(request.personal_fact_extraction,pairs=pairs)
            except RuntimeError as exc:return JSONResponse({'error':'memory_busy','detail':str(exc)},status_code=409)
        else:store.set_settings(pairs)
        if request.background_service is not None:
            agents.sync_background_setting(request.background_service)
        if request.assistant_tools == "read_only" and runtime is not None and runtime.ready:
            runtime.request_tool_probe()  # Offer tools only after this model passes the structured check.
        if request.retention_days_messages or request.retention_days_events:
            conversations.deletion.apply_retention(force=True)  # A shorter limit applies now, not at the next pass.
        if request.source_access == "strict_local" and installer is not None and installer.status()["source"] == "download" \
                and installer.status()["state"] == "running":
            installer.request_cancel()  # Strict local takes effect immediately, including running downloads.
        if request.source_access == "strict_local" and models is not None and models.overview()["task"]["kind"] == "download" \
                and models.overview()["task"]["state"] == "running":
            models.request_cancel()
        if request.source_access=='strict_local' and models is not None:models._interrupt_network()
        if request.source_access == "strict_local":
            with store.transaction() as db:
                conversations.external_grants.revoke_matching(db, caller, session_id=None, reason="strict_local")
            conversations.providers.cancel_all(reason="revoked")
            agents.enforce_strict_local()
        return current_settings()

    # ----- B401 tool gateway: describe / execute / cancel / inspect_effects -----
    def tool_call(operation):
        try:
            return operation()
        except KeyError:
            return JSONResponse({"error": "tool_call_not_found"}, status_code=404)
        except ToolBusy as exc:
            return JSONResponse({"error": "tool_busy", "detail": str(exc)}, status_code=409)
        except PolicyDenied as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        except ValueError as exc:
            return JSONResponse({"error": "tool_refused", "detail": str(exc)}, status_code=409)

    @app.get("/v1/tools")
    def tools_catalog():
        status = runtime.status() if runtime is not None else {}
        return {"version": 1, "tools": conversations.tools.describe(), "assistant_tools": store.setting("assistant_tools"),
                "model_support": status.get("tool_probe"), "model": (status.get("probe") or {}).get("model")}

    @app.post("/v1/tools/calls", status_code=202)
    def tools_call(request: ToolCallRequest):
        return tool_call(lambda: conversations.tools.call(caller, request))

    @app.get("/v1/tools/calls")
    def tools_calls(session_id: UUID | None = None, limit: int = Query(default=50, ge=1, le=200)):
        return tool_call(lambda: conversations.tools.list(caller, session_id=str(session_id) if session_id else None, limit=limit))

    @app.get("/v1/tools/calls/{call_id}")
    def tools_get(call_id: UUID):
        return tool_call(lambda: conversations.tools.get(caller, str(call_id)))

    @app.post("/v1/tools/calls/{call_id}/cancel")
    def tools_cancel(call_id: UUID):
        return tool_call(lambda: conversations.tools.cancel(caller, str(call_id)))

    @app.get("/v1/tools/calls/{call_id}/effects")
    def tools_effects(call_id: UUID):
        return tool_call(lambda: conversations.tools.inspect_effects(caller, str(call_id)))

    # ----- B404 sites the dedicated web reader may read without asking -----
    @app.get("/v1/tools/sites")
    def tools_sites():
        return tool_call(lambda: conversations.tools.sites(caller))

    @app.post("/v1/tools/sites")
    def tools_site_add(request: SiteRequest):
        return tool_call(lambda: conversations.tools.change_site(caller, request, add=True))

    @app.post("/v1/tools/sites/remove")
    def tools_site_remove(request: SiteRequest):
        return tool_call(lambda: conversations.tools.change_site(caller, request, add=False))

    # ----- F404-1 dedicated browser: owner controls and screenshots -----
    @app.get("/v1/tools/browser")
    def browser_status():
        return tool_call(lambda: conversations.tools.browser_status(caller))

    @app.post("/v1/tools/browser/stop")
    def browser_stop(request: ToolOwnerAction):
        return tool_call(lambda: conversations.tools.browser_control(caller, request, 'stop'))

    @app.post("/v1/tools/browser/clear")
    def browser_clear(request: ToolOwnerAction):
        return tool_call(lambda: conversations.tools.browser_control(caller, request, 'clear'))

    @app.post("/v1/tools/browser/sign-in")
    def browser_sign_in(request: BrowserSignInRequest):
        return tool_call(lambda: conversations.tools.browser_control(caller, request, 'sign_in'))

    @app.get("/v1/tools/calls/{call_id}/image")
    def tools_image(call_id: UUID):
        return tool_call(lambda: conversations.tools.artifact(caller, str(call_id)))

    # ----- B403 traces: read-only views tying outputs to their configuration -----
    from fyp_supervisor.traces import Traces
    traces = Traces(store, conversations)

    @app.get("/v1/traces/messages/{message_id}")
    def trace_message(message_id: UUID):
        return tool_call(lambda: traces.message(caller, str(message_id)))

    @app.get("/v1/traces/sessions/{session_id}")
    def trace_session(session_id: UUID):
        return tool_call(lambda: traces.session(caller, str(session_id)))

    @app.get("/v1/traces/configurations/{sha256}")
    def trace_configuration(sha256: str):
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            return JSONResponse({"error": "invalid_configuration"}, status_code=400)
        return tool_call(lambda: traces.configuration(caller, sha256))

    @app.get("/v1/traces/harness/{run_id}")
    def trace_harness(run_id: UUID):
        return tool_call(lambda: traces.harness(caller, str(run_id)))

    # ----- B405 versioned prompts, tool settings, skills & confined ACP harness -----
    def customization_call(operation):
        try:
            return operation()
        except KeyError:
            return JSONResponse({"error": "customization_not_found"}, status_code=404)
        except PolicyDenied as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        except (ValueError, TypeError, RuntimeError) as exc:
            return JSONResponse({"error": "customization_refused", "detail": str(exc)}, status_code=409)

    @app.get("/v1/customizations")
    def customizations_get():
        return customization_call(lambda: conversations.customizations.state(caller))

    @app.post("/v1/customizations")
    def customizations_update(request: CustomizationUpdateRequest):
        return customization_call(lambda: conversations.customizations.update(caller, request))

    @app.post("/v1/customizations/rollback")
    def customizations_rollback(request: CustomizationRollbackRequest):
        return customization_call(lambda: conversations.customizations.rollback(caller, request))

    def harness_call(operation):
        try:
            return operation()
        except KeyError:
            return JSONResponse({"error": "harness_not_found"}, status_code=404)
        except PolicyDenied as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        except NotReady as exc:
            return JSONResponse({"error": "engine_not_ready", "detail": str(exc)}, status_code=409)
        except (ValueError, TypeError, RuntimeError) as exc:
            return JSONResponse({"error": "harness_refused", "detail": str(exc)}, status_code=409)

    @app.get("/v1/harness")
    def harness_overview(limit: int = Query(default=25, ge=1, le=100)):
        return harness_call(lambda: {
            "version": 1,
            "status": conversations.harness.status(),
            "runs": conversations.harness.list_runs(caller, limit=limit),
        })

    @app.post("/v1/harness/runs", status_code=202)
    def harness_start(request: HarnessRunRequest):
        return harness_call(lambda: conversations.harness.start(caller, request))

    @app.get("/v1/harness/runs/{run_id}")
    def harness_get(run_id: UUID):
        return harness_call(lambda: conversations.harness.get_run(caller, str(run_id)))

    @app.post("/v1/harness/runs/{run_id}/cancel")
    def harness_cancel(run_id: UUID):
        return harness_call(lambda: conversations.harness.cancel(caller, str(run_id)))

    @app.post("/v1/harness/runs/{run_id}/revoke")
    def harness_revoke(run_id: UUID):
        return harness_call(lambda: conversations.harness.cancel(caller, str(run_id), revoke=True))

    # ----- B406 capability-aware routing & arbitration overview -----
    @app.get("/v1/routing")
    def routing_status():
        from fyp_supervisor.routing import routing_overview
        return routing_overview(store, runtime, conversations.tools, arbitrator=conversations.arbitrator)

    # ----- B501 external model provider connections, credentials & usage -----
    def provider_call(operation):
        try:
            return operation()
        except KeyError:
            return JSONResponse({"error": "provider_not_found"}, status_code=404)
        except PolicyDenied as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "policy_denied", "detail": safe[:300]}, status_code=403)
        except (ValueError, TypeError, RuntimeError, CredentialError) as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "provider_refused", "detail": safe[:300]}, status_code=409)

    @app.get("/v1/providers")
    def providers_overview():
        return provider_call(lambda: conversations.providers.overview(caller.user_id))

    @app.post("/v1/providers")
    def providers_save(request: ProviderSaveRequest):
        known = [request.api_key] if request.api_key else []
        try:
            return conversations.providers.save_provider(caller, request)
        except KeyError:
            return JSONResponse({"error": "provider_not_found"}, status_code=404)
        except PolicyDenied as exc:
            safe = redact_secrets(str(exc), [*known, *conversations.providers.credentials.known_secrets()])
            return JSONResponse({"error": "policy_denied", "detail": safe[:300]}, status_code=403)
        except (ValueError, TypeError, RuntimeError, CredentialError) as exc:
            safe = redact_secrets(str(exc), [*known, *conversations.providers.credentials.known_secrets()])
            return JSONResponse({"error": "provider_refused", "detail": safe[:300]}, status_code=409)

    @app.post("/v1/providers/{provider_id}/test")
    def providers_test(provider_id: UUID, request: ProviderTestRequest):
        return provider_call(lambda: conversations.providers.test_connection(caller, str(provider_id), request))

    @app.post("/v1/providers/{provider_id}/remove")
    def providers_remove(provider_id: UUID, request: ProviderRemoveRequest):
        return provider_call(lambda: conversations.providers.remove_provider(caller, str(provider_id), request))

    @app.post("/v1/providers/calls/{call_id}/cancel")
    def providers_cancel_call(call_id: UUID):
        return provider_call(lambda: {"version": 1, "cancelled": conversations.providers.cancel_call(str(call_id), reason="cancelled")})

    # ----- B502 manual external commands & scoped turn/job/responsibility grants -----
    def external_call(operation):
        try:
            return operation()
        except Busy as exc:
            return JSONResponse({"error": "reply_in_progress", "detail": str(exc)}, status_code=409)
        except KeyError as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "external_not_found", "detail": safe[:300]}, status_code=404)
        except PolicyDenied as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "policy_denied", "detail": safe[:300]}, status_code=403)
        except (ValueError, TypeError, RuntimeError, CredentialError) as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "external_refused", "detail": safe[:300]}, status_code=409)

    @app.get("/v1/external/grants")
    def external_grants_overview(session_id: UUID | None = None):
        return external_call(
            lambda: conversations.external_grants.overview(
                caller.user_id,
                session_id=str(session_id) if session_id else None,
            )
        )

    @app.post("/v1/external/grants")
    def external_grant_create(request: ExternalGrantCreateRequest):
        return external_call(lambda: conversations.external_grants.create_grant(caller, request))

    @app.post("/v1/external/grants/{grant_id}/revoke")
    def external_grant_revoke(grant_id: UUID, request: ExternalGrantRevokeRequest):
        def _revoke():
            res = conversations.external_grants.revoke_grant(caller, str(grant_id), request)
            agents.on_external_grant_revoked(str(grant_id))
            return res

        return external_call(_revoke)

    @app.post("/v1/external/commands")
    def external_command_execute(request: ExternalCommandRequest):
        def _run():
            res = conversations.external_grants.execute_command(caller, request)
            if res.get("strict_local") and res.get("action") == "mode_local":
                if installer is not None and installer.status()["source"] == "download" and installer.status()["state"] == "running":
                    installer.request_cancel()
                if models is not None:
                    mtask = models.task_snapshot()
                    if mtask["kind"] == "download" and mtask["state"] == "running":
                        models.request_cancel()
                    models._interrupt_network()
                agents.enforce_strict_local()
            return res

        return external_call(_run)

    @app.post("/v1/external/preview")
    def external_preview(request: ExternalPreviewRequest):
        return external_call(lambda: conversations.external_dispatcher.preview(caller, request))

    @app.post("/v1/external/messages", status_code=202)
    def external_send_message(request: ExternalSendRequest):
        return external_call(lambda: conversations.external_dispatcher.send(caller, request))

    # An assistant request runs only after the owner approves that exact request.
    @app.post("/v1/tools/calls/{call_id}/approve", status_code=202)
    def tools_approve(call_id: UUID, request: ToolOwnerAction):
        return tool_call(lambda: conversations.tools.approve(caller, str(call_id), request))

    @app.post("/v1/tools/calls/{call_id}/decline")
    def tools_decline(call_id: UUID, request: ToolOwnerAction):
        return tool_call(lambda: conversations.tools.decline(caller, str(call_id), request))

    @app.post("/v1/tools/changesets/{changeset_id}/revert")
    def tools_revert(changeset_id: UUID, request: ToolOwnerAction):
        return tool_call(lambda: conversations.tools.revert(caller, str(changeset_id), request))

    @app.post("/v1/tools/calls/{call_id}/reconcile")
    def tools_reconcile(call_id: UUID, request: ToolReconcileRequest):
        return tool_call(lambda: conversations.tools.reconcile(caller, str(call_id), request))

    def installer_or_error():
        if installer is None:
            return JSONResponse({"error": "runtime_unavailable"}, status_code=503)
        return None

    @app.get("/v1/runtime/install")
    def install_status():
        return installer_or_error() or InstallStatus.model_validate(installer.status(), strict=False).model_dump(mode="json")

    # Direct authenticated user action. Downloads also require source_access=on_request.
    @app.post("/v1/runtime/install", status_code=202)
    def install_start(request: InstallRequest):
        error = installer_or_error()
        if error:
            return error
        try:return installer.start(request.source)
        except InstallError as exc:return JSONResponse({"error": "install_refused", "detail": str(exc)}, status_code=409)

    @app.post("/v1/runtime/install/cancel")
    def install_cancel():
        return installer_or_error() or installer.request_cancel()

    @app.post("/v1/runtime/verify", status_code=202)
    def runtime_verify():
        error = installer_or_error()
        if error:
            return error
        try:return installer.start_verify()
        except InstallError as exc:return JSONResponse({"error": "verify_refused", "detail": str(exc)}, status_code=409)

    def model_call(action):
        if models is None:
            return JSONResponse({"error": "runtime_unavailable"}, status_code=503)
        try:return action()
        except (ModelError, ValueError, KeyError, TypeError, OSError) as exc:return JSONResponse({"error": "model_refused", "detail": str(exc)}, status_code=409)

    @app.get("/v1/models")
    def models_overview():
        return model_call(models.overview)

    # Each is a direct authenticated user action; source traffic also needs source_access=on_request.
    @app.post("/v1/models/download", status_code=202)
    def models_download(request: ModelRequest):
        return model_call(lambda: models.download(request.id))

    @app.post("/v1/models/cancel")
    def models_cancel():
        return model_call(models.request_cancel)

    @app.post("/v1/models/delete")
    def models_delete(request: ModelName):
        return model_call(lambda: models.delete(request.name))

    @app.post('/v1/models/unload')
    def models_unload(request: ModelName):
        def action():
            runtime.unload(request.name)
            return runtime.status()
        return model_call(action)

    @app.post("/v1/models/use", status_code=202)
    def models_use(request: ModelName):
        return model_call(lambda: runtime.request_switch(request.name))

    @app.post("/v1/models/check-updates")
    def models_updates():
        return model_call(models.check_updates)

    @app.post("/v1/models/discover")
    def models_discover():
        return model_call(models.discover)

    @app.post('/v1/models/review')
    def models_review(request: OfficialVariant):
        return model_call(lambda: models.review_variant(request))

    @app.post('/v1/models/pin')
    def models_pin(request: PinVariant):
        return model_call(lambda: models.pin_variant(request))

    @app.post('/v1/models/monitor')
    def models_monitor(request: SourceMonitor):
        return model_call(lambda: models.set_monitor(request))

    @app.post("/v1/models/import", status_code=202)
    def models_import():
        return model_call(models.scan_imports)

    # History is local data. These authenticated owner reports do not grant or
    # execute tools and are never represented as gateway-verified executions.
    def history_call(operation):
        try:
            return operation()
        except KeyError:
            return JSONResponse({"error": "history_not_found"}, status_code=404)
        except (ValueError, TypeError, RuntimeError) as exc:
            return JSONResponse({"error": "history_refused", "detail": str(exc)}, status_code=409)
        except PolicyDenied as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)

    @app.get("/v1/memory/facts")
    def memory_facts(project_id: UUID | None = None,folder_id: UUID | None = None,
                     status: Literal['proposed','active','superseded','expired','deleted'] | None = None,
                     offset: int = Query(default=0,ge=0,le=2**31-1),limit: int = Query(default=100,ge=1,le=200),all_scopes: bool = False):
        return history_call(lambda:conversations.memory.page(caller,project=str(project_id) if project_id else None,
            folder=str(folder_id) if folder_id else None,status=status,offset=offset,limit=limit,all_scopes=all_scopes))

    @app.post("/v1/memory/facts",status_code=201)
    def memory_create(request: CreateMemoryFactRequest):
        return history_call(lambda:conversations.memory.create(caller,request))

    @app.get("/v1/memory/facts/{fact_id}")
    def memory_fact(fact_id: UUID):
        return history_call(lambda:conversations.memory.get(caller,str(fact_id)))

    @app.post("/v1/memory/facts/{fact_id}/confirm")
    def memory_confirm(fact_id: UUID,request: MemoryMutationRequest):
        return history_call(lambda:conversations.memory.change(caller,str(fact_id),request,'confirm'))

    @app.post("/v1/memory/facts/{fact_id}/correct")
    def memory_correct(fact_id: UUID,request: CorrectMemoryFactRequest):
        return history_call(lambda:conversations.memory.change(caller,str(fact_id),request,'correct'))

    @app.post("/v1/memory/facts/{fact_id}/forget")
    def memory_forget(fact_id: UUID,request: MemoryMutationRequest):
        return history_call(lambda:conversations.memory.change(caller,str(fact_id),request,'forget'))

    @app.post("/v1/memory/facts/{fact_id}/reject")
    def memory_reject(fact_id: UUID,request: MemoryMutationRequest):
        return history_call(lambda:conversations.memory.change(caller,str(fact_id),request,'reject'))

    @app.get("/v1/memory/extractions")
    def memory_extractions(offset: int = Query(default=0,ge=0,le=2**31-1),limit: int = Query(default=100,ge=1,le=200)):
        return history_call(lambda:conversations.memory.extractions(caller,offset=offset,limit=limit))

    @app.post("/v1/memory/extractions",status_code=202)
    def memory_extract(request: MemoryExtractionRequest):
        return history_call(lambda:conversations.memory.request_extraction(caller,str(request.message_id)))

    @app.post("/v1/memory/extractions/{extraction_id}/retry",status_code=202)
    def memory_retry(extraction_id: UUID,request: MemoryRetryRequest):
        return history_call(lambda:conversations.memory.retry(caller,str(extraction_id),request))

    @app.get("/v1/messages/{message_id}/context")
    def message_context(message_id: UUID):
        return history_call(lambda: conversations.context.for_message(caller,str(message_id)))

    @app.post("/v1/memory/query")
    def memory_query(request: MemoryQueryRequest):
        return history_call(lambda: conversations.context.query(caller, request))

    @app.post("/v1/history/projects", status_code=201)
    def history_project(request: HistoryProjectRequest):
        return history_call(lambda: history.project(caller, request.name))

    @app.post("/v1/history/folders", status_code=201)
    def history_folder(request: HistoryFolderRequest):
        return history_call(lambda: history.folder(caller, request.project_id, request.relative_path))

    @app.post("/v1/history/sessions", status_code=201)
    def history_session(request: HistorySessionRequest):
        return history_call(lambda: history.create(caller, request))

    @app.get("/v1/history/sessions")
    def history_sessions(project_id: UUID | None = None):
        return history_call(lambda: history.list(caller, project_id=str(project_id) if project_id is not None else None))

    @app.get("/v1/history/sessions/{session_id}")
    def history_detail(session_id: UUID, after: int = Query(default=0, ge=0, le=2**63-1),
                       limit: int = Query(default=256, ge=1, le=256)):
        return history_call(lambda: history.detail(caller, str(session_id), after=after, limit=limit))

    @app.post("/v1/history/actions", status_code=201)
    def history_action(request: SessionActionRequest):
        return history_call(lambda: history.record(caller, request))

    @app.post("/v1/history/sessions/{session_id}/finish")
    def history_finish(session_id: UUID, request: HistoryOutcomeRequest):
        return history_call(lambda: history.finish(caller, str(session_id), request))

    # Resolves a session/folder reference or a registered .session file to the
    # canonical record. It reads only `.session` metadata under registered roots.
    @app.post("/v1/history/resolve")
    def history_resolve(request: SessionResolverRequest):
        return workspace_call(lambda: workspaces.resolve(caller, request))

    @app.get("/v1/history/artifacts/{artifact_id}")
    def history_artifact(artifact_id: UUID):
        return history_call(lambda: history.artifact(caller, str(artifact_id)))

    def workspace_call(operation):
        try: return operation()
        except KeyError: return JSONResponse({"error":"workspace_not_found"},status_code=404)
        except PolicyDenied as exc: return JSONResponse({"error":str(exc)},status_code=403)
        except (ValueError,OSError) as exc: return JSONResponse({"error":"workspace_refused","detail":str(exc)},status_code=409)

    @app.get("/v1/workspaces")
    def workspace_list():
        return workspace_call(lambda: workspaces.list(caller))

    @app.post("/v1/workspaces",status_code=202)
    def workspace_register(request: WorkspaceRegisterRequest):
        return workspace_call(lambda: workspaces.register(caller,request))

    @app.get("/v1/workspaces/{project_id}")
    def workspace_coverage(project_id: UUID, offset: int = Query(default=0,ge=0,le=2**31-1), limit: int = Query(default=200,ge=1,le=500)):
        return workspace_call(lambda: workspaces.coverage(caller,str(project_id),offset=offset,limit=limit))

    @app.post("/v1/workspaces/{project_id}/rescan",status_code=202)
    def workspace_rescan(project_id: UUID):
        return workspace_call(lambda: workspaces.rescan(caller,str(project_id)))

    @app.post("/v1/workspaces/{project_id}/exclusions",status_code=202)
    def workspace_exclusions(project_id: UUID,request: WorkspaceExclusionsRequest):
        return workspace_call(lambda: workspaces.exclusions(caller,str(project_id),request))

    @app.post("/v1/workspaces/{project_id}/control")
    def workspace_control(project_id: UUID,request: WorkspaceControl):
        return workspace_call(lambda: workspaces.pause(caller,str(project_id),request.paused))

    @app.post("/v1/workspaces/{project_id}/reconcile")
    def workspace_reconcile(project_id: UUID,request: ReconcileFolderRequest):
        return workspace_call(lambda: workspaces.reconcile(caller,str(project_id),request))

    @app.post("/v1/workspaces/{project_id}/relocate",status_code=202)
    def workspace_relocate(project_id: UUID,request: RelocateWorkspaceRequest):
        return workspace_call(lambda: workspaces.relocate(caller,str(project_id),request))

    @app.get("/v1/folders/{folder_id}/projection")
    def workspace_projection(folder_id: UUID):
        return workspace_call(lambda: workspaces.projection(caller,str(folder_id)))

    @app.get("/v1/conversations")
    def list_conversations():
        return conversations.list(caller.user_id)

    @app.post("/v1/conversations/{conversation_id}/rename")
    def conversation_rename(conversation_id: UUID, request: RenameConversation):
        try:return conversations.rename(caller, str(conversation_id), request.title)
        except KeyError:return JSONResponse({"error": "conversation_not_found"}, status_code=404)
        except ValueError as exc:return JSONResponse({"error": "invalid_title", "detail": str(exc)}, status_code=409)
        except PolicyDenied as exc:return JSONResponse({"error": str(exc)}, status_code=403)

    # B306: erasure, retention, backups and portability. All are direct owner
    # actions; imports never carry command or grant authority from the file.
    def data_call(operation):
        try: return operation()
        except KeyError: return JSONResponse({"error": "not_found"}, status_code=404)
        except PolicyDenied as exc: return JSONResponse({"error": str(exc)}, status_code=403)
        except RuntimeError as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "busy", "detail": safe[:300]}, status_code=409)
        except (ValueError, TypeError) as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "data_refused", "detail": safe[:300]}, status_code=409)
        except OSError as exc: return JSONResponse({"error": "data_refused", "detail": exc.strerror or "The file system refused this request"}, status_code=409)

    @app.post("/v1/conversations/{conversation_id}/delete")
    def conversation_delete(conversation_id: UUID, request: DeleteHistoryRequest):
        return data_call(lambda: conversations.deletion.delete_conversation(caller, str(conversation_id), request))

    @app.post("/v1/history/sessions/{session_id}/delete")
    def history_delete(session_id: UUID, request: DeleteHistoryRequest):
        return data_call(lambda: conversations.deletion.delete_session(caller, str(session_id), request))

    @app.get("/v1/data")
    def data_overview():
        def overview():
            require_owner(caller, store.identity["user_id"])
            with store.lock:
                rem_copies = worker_mgr.remote_copies_state(store.db, caller.user_id)
            return DataOverview.model_validate({"version": 1, "retention_days_messages": int(store.setting("retention_days_messages")),
                "retention_days_events": int(store.setting("retention_days_events")), "suggested_export_directory": conversations.portability.suggested_directory(),
                "database_bytes": conversations.deletion.database_bytes(), "retention_error": conversations.deletion.retention_error, "backups": conversations.deletion.backups(),
                "deletions": conversations.deletion.records(), "imports": conversations.portability.imports(), "remote_copies": rem_copies}, strict=False).model_dump(mode="json")
        return data_call(overview)

    @app.post("/v1/data/backups/delete")
    def backup_delete(request: DeleteBackupRequest):
        return data_call(lambda: conversations.deletion.delete_backup(caller, request))

    @app.post("/v1/data/export", status_code=201)
    def data_export(request: ExportRequest):
        return data_call(lambda: conversations.portability.export(caller, request))

    @app.post("/v1/data/import/inspect")
    def data_inspect(request: ImportInspectRequest):
        return data_call(lambda: conversations.portability.inspect(caller, request))

    @app.post("/v1/data/import", status_code=201)
    def data_import(request: ImportRequest):
        return data_call(lambda: conversations.portability.apply(caller, request))

    @app.get("/v1/conversations/{conversation_id}")
    def conversation_detail(conversation_id: UUID):
        try:return conversations.detail(caller.user_id, str(conversation_id))
        except KeyError:return JSONResponse({"error": "conversation_not_found"}, status_code=404)

    # Direct authenticated user message: the route, not the body, supplies the
    # caller. The reply streams from the owned local runtime only.
    @app.post("/v1/messages", status_code=202)
    def send_message(request: SendMessage):
        try:return conversations.send(caller, request)
        except NotReady as exc:return JSONResponse({"error": "engine_not_ready", "detail": str(exc)}, status_code=409)
        except Busy as exc:return JSONResponse({"error": "reply_in_progress", "detail": str(exc)}, status_code=409)
        except KeyError:return JSONResponse({"error": "conversation_not_found"}, status_code=404)
        except ValueError as exc:return JSONResponse({"error": "invalid_message", "detail": str(exc)}, status_code=409)
        except PolicyDenied as exc:return JSONResponse({"error": str(exc)}, status_code=403)

    @app.post("/v1/messages/{message_id}/cancel")
    def cancel_message(message_id: UUID):
        try:return conversations.cancel(caller, str(message_id))
        except KeyError:return JSONResponse({"error": "message_not_found"}, status_code=404)

    # ----- M6 (B601+): persistent local responsibilities, bounded runs, checkpoints, and controls -----
    def agent_call(operation):
        try:
            return operation()
        except KeyError as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "agent_not_found", "detail": safe[:300]}, status_code=404)
        except PolicyDenied as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "policy_denied", "detail": safe[:300]}, status_code=403)
        except NotReady as exc:
            return JSONResponse({"error": "engine_not_ready", "detail": str(exc)[:300]}, status_code=409)
        except (ValueError, TypeError, RuntimeError, CredentialError) as exc:
            safe = redact_secrets(str(exc), conversations.providers.credentials.known_secrets())
            return JSONResponse({"error": "agent_refused", "detail": safe[:300]}, status_code=409)

    @app.get("/v1/agents")
    def agents_overview():
        return agent_call(lambda: agents.overview(caller))

    @app.post("/v1/agents", status_code=201)
    def agents_create(request: CreateResponsibilityRequest):
        return agent_call(lambda: agents.create(caller, request))

    @app.post("/v1/agents/commands")
    def agents_command(request: AgentCommandRequest):
        return agent_call(lambda: agents.execute_command(caller, request))

    @app.post("/v1/agents/stop-all")
    def agents_stop_all(request: StopAllRequest):
        return agent_call(lambda: agents.stop_all(caller, request))

    @app.get("/v1/agents/runs/{run_id}")
    def agents_get_run(run_id: UUID):
        return agent_call(lambda: agents.get_run(caller, str(run_id)))

    @app.get("/v1/agents/{responsibility_id}")
    def agents_detail(responsibility_id: UUID):
        return agent_call(lambda: agents.detail(caller, str(responsibility_id)))

    @app.post("/v1/agents/{responsibility_id}/update")
    def agents_update(responsibility_id: UUID, request: UpdateResponsibilityRequest):
        return agent_call(lambda: agents.update(caller, str(responsibility_id), request))

    @app.post("/v1/agents/{responsibility_id}/start")
    def agents_start(responsibility_id: UUID, request: StartResponsibilityRequest):
        return agent_call(lambda: agents.start(caller, str(responsibility_id), request))

    @app.post("/v1/agents/{responsibility_id}/pause")
    def agents_pause(responsibility_id: UUID, request: ResponsibilityLifecycleRequest):
        return agent_call(lambda: agents.pause(caller, str(responsibility_id), request))

    @app.post("/v1/agents/{responsibility_id}/resume")
    def agents_resume(responsibility_id: UUID, request: ResponsibilityLifecycleRequest):
        return agent_call(lambda: agents.resume(caller, str(responsibility_id), request))

    @app.post("/v1/agents/{responsibility_id}/stop")
    def agents_stop(responsibility_id: UUID, request: ResponsibilityLifecycleRequest):
        return agent_call(lambda: agents.stop(caller, str(responsibility_id), request))

    @app.post("/v1/agents/{responsibility_id}/steer")
    def agents_steer(responsibility_id: UUID, request: SteerResponsibilityRequest):
        return agent_call(lambda: agents.steer(caller, str(responsibility_id), request))

    @app.post("/v1/agents/{responsibility_id}/children", status_code=201)
    def agents_spawn_child(responsibility_id: UUID, request: SpawnChildRunRequest):
        return agent_call(lambda: agents.spawn_child_run(caller, str(responsibility_id), request))

    @app.post("/v1/agents/{responsibility_id}/wakeups", status_code=201)
    def agents_schedule_wakeup(responsibility_id: UUID, request: ScheduleWakeupRequest):
        return agent_call(lambda: agents.schedule_wakeup(caller, str(responsibility_id), request))

    @app.post("/v1/agents/notifications/{notification_id}/read")
    def agents_notification_read(notification_id: UUID, request: ToolOwnerAction):
        return agent_call(lambda: agents.mark_notification_read(caller, str(notification_id), request))

    @app.post("/v1/agents/scheduler/tick")
    def agents_scheduler_tick():
        def _tick():
            require_owner(caller, store.identity["user_id"])
            return agents.tick_scheduler(wait=False)
        return agent_call(_tick)

    @app.get("/v1/service/status")
    def service_status():
        return agent_call(lambda: agents.service_status(caller))

    @app.post("/v1/service/control")
    def service_control(request: BackgroundServiceControlRequest):
        return agent_call(lambda: agents.control_service(caller, request, stop_cb=stop))

    # ----- M7 (B701+): user-owned remote workers, guided cloud onboarding, mutual auth & remote grants -----
    def worker_call(operation):
        try:
            return operation()
        except KeyError as exc:
            safe = redact_secrets(str(exc), worker_mgr.credentials.known_secrets())
            return JSONResponse({"error": "worker_not_found", "detail": safe[:300]}, status_code=404)
        except PolicyDenied as exc:
            safe = redact_secrets(str(exc), worker_mgr.credentials.known_secrets())
            return JSONResponse({"error": "policy_denied", "detail": safe[:300]}, status_code=403)
        except (ValueError, TypeError, RuntimeError, CredentialError) as exc:
            safe = redact_secrets(str(exc), worker_mgr.credentials.known_secrets())
            return JSONResponse({"error": "worker_refused", "detail": safe[:300]}, status_code=409)

    @app.get("/v1/workers")
    def workers_overview():
        return worker_call(lambda: worker_mgr.overview(caller))

    @app.post("/v1/workers", status_code=201)
    def workers_save(request: WorkerSaveRequest):
        return worker_call(lambda: worker_mgr.save_worker(caller, request))

    @app.post("/v1/workers/commands")
    def workers_command(request: WorkerCommandRequest):
        return worker_call(lambda: worker_mgr.execute_command(caller, request))

    @app.post("/v1/workers/grants", status_code=201)
    def workers_create_grant(request: RemoteGrantCreateRequest):
        return worker_call(lambda: worker_mgr.create_grant(caller, request))

    @app.post("/v1/workers/snapshots/preview", status_code=201)
    def workers_preview_snapshot(request: RemoteSnapshotPreviewRequest):
        return worker_call(lambda: worker_mgr.preview_snapshot(caller, request))

    @app.post("/v1/workers/dispatches", status_code=201)
    def workers_dispatch(request: RemoteDispatchCreateRequest):
        return worker_call(lambda: worker_mgr.dispatch_job(caller, request))

    @app.post("/v1/workers/dispatches/{dispatch_id}/reconcile")
    def workers_reconcile_dispatch(dispatch_id: UUID, request: RemoteDispatchActionRequest | None = None):
        return worker_call(lambda: worker_mgr.reconcile_dispatch(caller, str(dispatch_id)))

    @app.post("/v1/workers/dispatches/{dispatch_id}/cancel")
    def workers_cancel_dispatch(dispatch_id: UUID, request: RemoteDispatchActionRequest):
        return worker_call(lambda: worker_mgr.cancel_dispatch(caller, str(dispatch_id), request))

    @app.post("/v1/workers/changesets/{changeset_id}/resolve")
    def workers_resolve_changeset(changeset_id: UUID, request: RemoteChangesetResolveRequest):
        return worker_call(lambda: worker_mgr.resolve_changeset(caller, str(changeset_id), request))

    @app.post("/v1/workers/agents/move")
    def workers_move_agent(request: RemoteAgentMoveRequest):
        return worker_call(lambda: worker_mgr.move_responsibility(caller, request))

    @app.post("/v1/workers/{worker_id}/sync")
    def workers_sync(worker_id: UUID, request: WorkerActionRequest):
        return worker_call(lambda: worker_mgr.sync_worker(caller, str(worker_id), request))

    @app.post("/v1/workers/{worker_id}/enroll")
    def workers_enroll(worker_id: UUID, request: WorkerActionRequest):
        return worker_call(lambda: worker_mgr.enroll_worker(caller, str(worker_id), request))

    @app.post("/v1/workers/{worker_id}/probe")
    def workers_probe(worker_id: UUID, request: WorkerActionRequest):
        return worker_call(lambda: worker_mgr.probe_worker(caller, str(worker_id), request))

    @app.post("/v1/workers/{worker_id}/diagnose")
    def workers_diagnose(worker_id: UUID, request: WorkerActionRequest):
        return worker_call(lambda: worker_mgr.diagnose_worker(caller, str(worker_id), request))

    @app.post("/v1/workers/{worker_id}/revoke")
    def workers_revoke(worker_id: UUID, request: WorkerRevokeRequest):
        return worker_call(lambda: worker_mgr.revoke_worker(caller, str(worker_id), request))

    @app.websocket("/v1/events/ws")
    async def event_socket(socket: WebSocket):
        if not authorized(socket.headers, token):
            await socket.close(code=1008)
            return
        try:
            if "after" in socket.query_params:
                cursor = int(socket.query_params["after"])
            elif "consumer" in socket.query_params:
                cursor = store.consumer_cursor(socket.query_params["consumer"])
            else:
                cursor = 0
            if cursor < 0 or cursor > 2**63-1:
                raise ValueError()
        except ValueError:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            while True:
                events = store.events(cursor)
                await socket.send_json({"version": 1, "events": events})
                if events:
                    cursor = events[-1]["seq"]
                await asyncio.sleep(0.25)
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.post("/v1/shutdown")
    async def shutdown():
        if stop is not None:
            stop()
        return {"stopping": True}

    return app
