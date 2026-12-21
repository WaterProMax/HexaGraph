from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import time
import traceback
import uuid
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select

from app.agents.runtime import RoleRegistry, call_agent, run_tool_agent, tool_agent_failure_summary
from app.change.classify import classify_cr, evaluation_pass
from app.discussion import planning as discussion_planning
from app.discussion.driver import BotFailed
from app.discussion.engine import run_discussion
from app.discussion.models import DiscussionSession
from app.discussion.requirement_scope import (
    adopted_scope,
    scope_digest,
    scope_prompt_payload,
)
from app.discussion.session_store import DiscussionSessionStore
from app.docs.acceptance import acceptance_pass
from app.docs.checks import (
    check_design,
    check_proposal,
    check_spec,
    check_task_graph,
    design_diagnostics,
    review_pass,
    route_design_review,
    route_review,
)
from app.errors import (
    AgentOutputError,
    CommandDenied,
    DeepSeekRetired,
    GrantRejected,
    IllegalTransition,
    ImportInProgress,
    IsolationUnavailable,
    RevisionConflict,
    ValidationFailed,
    classify_llm_error,
    user_message_for_category,
    user_message_for_error,
)
from app.events.bus import BUS, rebuild_task_states
from app.execution.acceptance import (
    DefectCreate,
    DefectRecord,
    ModuleAcceptance,
    ModuleAcceptanceCreate,
    create_defect,
    record_acceptance,
)
from app.execution.baseline import hash_artifact, write_approved_baseline_hash
from app.execution.dag import dag_blocked_tasks, edges_from_tasks
from app.execution.generation import GenerationGuard
from app.execution.grant_policy import grant_stale_reason
from app.execution.grant_refresh import refresh_grant_status
from app.execution.grant_repo import GrantRepo, read_grants_for_run
from app.execution.isolated import WriteSpec, execute_task_granted
from app.execution.isolation import preflight_isolation
from app.execution.run_lock import RunLockRegistry
from app.execution.run_profile import (
    PROFILE_CONFLICT,
    PROFILE_GRANTED,
    PROFILE_LEGACY,
    PROFILE_UNSPECIFIED,
    run_approved_baseline_hashes,
    run_execution_profile,
    set_approved_baseline_hashes,
    store_approved_baseline_hash,
)
from app.execution.run_profile import (
    set_run_execution_profile as _apply_run_execution_profile,
)
from app.execution.run_state_store import (
    RunExecutionState,
    RunExecutionStateRepo,
    read_run_execution_state,
)
from app.execution.tool_policy import authorize_granted_command
from app.execution.trace_log import (
    EXECUTION_PATH_GRANTED,
    EXECUTION_PATH_LEGACY,
    EXECUTION_PATH_SIMULATED,
    ExecutionTraceRecorder,
)
from app.ids import IdAllocator
from app.listening.cluster import cluster
from app.listening.distill import validate_distill
from app.listening.known import match_known
from app.listening.mask import hash_author, mask_text
from app.listening.route import route as route_feedback
from app.llm.gateway import USAGE_ACCUMULATOR, Gateway
from app.orchestrator.budget import check_budget, tokens_budget
from app.orchestrator.classify import classify, failure_signature
from app.orchestrator.control import require_control
from app.orchestrator.recovery import recover_tasks
from app.orchestrator.replan import propose_replan
from app.orchestrator.scheduler import select_tasks
from app.orchestrator.states import can_transition
from app.orchestrator.transition import apply_transition, restore_task_state
from app.orchestrator.validator import judge_command
from app.schemas.bot import BotInstance
from app.schemas.common import IdeaCheck, IdeaDraft
from app.schemas.design_input import DesignSource
from app.schemas.docs import (
    AcceptanceItem,
    AcceptanceReport,
    DesignDoc,
    IdeaCard,
    Issue,
    ProposalDoc,
    ReviewSheet,
    SpecDoc,
    TaskCard,
    TaskGraph,
)
from app.schemas.execution_grant import ExecutionGrant, ExecutionProfile
from app.services import design_input as design_input_service
from app.services.monitor import build_monitor_snapshot
from app.settings import CONFIG_DIR, get_settings, load_limits, load_models, load_profile, load_roles
from app.stage.engine import StageEngine
from app.storage.db import make_engine, session_factory, sqlite_url
from app.storage.migrate import upgrade_database
from app.storage.models import BotRow, EventRow, ProjectMembershipRow
from app.tools.sandbox import in_write_set, run_command
from app.tools.taskset import TaskToolset
from app.trace.service import TraceGraph
from app.workflow.rework.policy import stale_to_ready_guard
from app.workspace.atomic import write_text_atomic
from app.workspace.environment_plan import (
    ANALYSIS_FILE,
    cached_config,
    config_digest,
    project_secrets,
    public_plan,
    safe_text,
    source_evidence,
)
from app.workspace.gitops import (
    _git_sync,
    commit,
    create_worktree,
    merge,
    remove_worktree,
    rollback_merge,
    tag_build,
)
from app.workspace.local_run import ACTIVE, CONFIG_FILE, LocalRunError, LocalRunManager, RunConfig, inside, validate_paths
from app.workspace.managed import (
    ensure_managed_project,
    export_run_records,
    migrate_run,
    prepare_environment,
    publish_project,
    record_project_progress,
)
from app.workspace.projects import (
    checked_git,
    create_run_worktree,
    ensure_project_repository,
    import_legacy_history,
    repository_history,
)
from app.workspace.storage import storage_parent

logger = logging.getLogger(__name__)
SHARED_SKILLS_PATH = CONFIG_DIR / "shared-skills.md"

# A1 assignment overlay: like role memory, a short write must not queue behind
# a whole execution batch holding the per-run lock; answer run_busy instead.
ASSIGNMENT_WRITE_BUSY_SECONDS = 0.5


class AssignmentBotNotFound(Exception):
    """The declaring actor bot does not exist in the local bot directory."""


class AssignmentForbidden(Exception):
    """The actor is not the current project Leader (membership.is_leader)."""


class AssigneeNotMember(Exception):
    """The target bot is not an active (non-archived) member of the project."""


class AssignmentRunReadOnly(Exception):
    """The run is done/terminated; the assignment overlay is read-only."""


@dataclass
class RunState:
    id: str
    project_id: str
    idea: str
    status: str = "active"
    revision: int = 1
    paused: bool = False
    pending_human: bool = False
    engine: StageEngine = field(default_factory=StageEngine)
    ids: IdAllocator = field(default_factory=IdAllocator)
    artifacts: dict[str, Any] = field(default_factory=dict)
    gates: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    crs: list[dict[str, Any]] = field(default_factory=list)
    feedback: list[dict[str, Any]] = field(default_factory=list)
    raw_feedback: list[dict[str, Any]] = field(default_factory=list)
    tokens_used: int = 0
    trace: TraceGraph = field(default_factory=TraceGraph)
    limits: dict[str, Any] = field(default_factory=dict)
    skip_continue: set[str] = field(default_factory=set)
    # Unknown top-level snapshot keys are kept verbatim so a read-only restore does
    # not silently drop fields written by an older build.
    extra: dict[str, Any] = field(default_factory=dict)
    # SQLite is the authority for these two; artifacts is only a compatibility copy.
    execution_profile: str = ""
    approved_baseline_hashes: dict[str, str] = field(default_factory=dict)


_SNAPSHOT_KINDS = {
    "task.state_changed",
    "gate.created",
    "gate.resolved",
    "baseline.frozen",
    "baseline.hash",
    "execution_profile.changed",
    "stage.started",
    "stage.changed",
    "budget.exceeded",
    "runtime.recovery_failed",
    "design_input.received",
    "design_input.rejected",
    "design_input.needs_input",
    "design_input.accepted",
    "model.stage_started",
    "model.stage_failed",
    "design.started",
    "design.progress",
    "design.reviewed",
    "design.failed",
}

DEFAULT_IMPORT_TIMEOUT_S = 600.0
_CANDIDATE_IMMUTABLE_KEYS = (
    "candidate_id",
    "candidate_revision",
    "created_at",
    "source_kind",
    "source_gate_id",
    "project_id",
    "run_id",
    "session_id",
    "parent_approved_baseline_hashes",
    "documents",
    "hashes",
    "changed_keys",
    "mode",
    "affected",
    "approval_binding",
)

PLAN_APPROVAL_INITIAL = "initial_development_plan"
PLAN_APPROVAL_LOCAL_REWORK = "local_rework_plan"
PLAN_APPROVAL_BASELINE = "baseline_reapproval"
_GRANT_COMPLETED_STATES = {"done", "skipped", "cancelled"}
UNEXPECTED_IMPORT_FAILURE = "设计规格整理失败（本地异常，详见运行目录 import-error.txt）"


def candidate_digest(candidate: dict[str, Any]) -> str:
    values = {key: candidate.get(key) for key in _CANDIDATE_IMMUTABLE_KEYS}
    if "prepared_tests" in candidate:
        values["prepared_tests"] = candidate["prepared_tests"]
    return hash_artifact(values)


def _run_planning_version(run: RunState) -> int:
    raw = run.artifacts.get("planning_version")
    if isinstance(raw, int) and raw in {1, 2}:
        return raw
    state = run.artifacts.get("planning_v2")
    if isinstance(state, dict) and state.get("version") == 2:
        return 2
    return 1


def _current_plan_approval_version(run: RunState) -> int:
    raw = run.artifacts.get("plan_approval_version")
    if isinstance(raw, int) and raw > 0:
        return raw
    state = run.artifacts.get("planning_v2")
    if isinstance(state, dict):
        for key in ("final_plan_version", "current_plan_version", "plan_version"):
            value = state.get(key)
            if isinstance(value, int) and value > 0:
                return value
    return 1


def _classify_candidate_approval(
    changed_keys: list[str] | set[str], source_kind: str, mode: str
) -> str:
    keys = {str(key).upper() for key in changed_keys}
    if str(mode) in {"drift", "replan"} or keys & {"SPEC", "DESIGN"}:
        return PLAN_APPROVAL_BASELINE
    return PLAN_APPROVAL_LOCAL_REWORK


def _candidate_approval_binding(
    run: RunState, changed_keys: list[str], source_kind: str, mode: str
) -> dict[str, Any]:
    from app.execution.baseline import hash_artifact

    category = _classify_candidate_approval(changed_keys, source_kind, mode)
    approved_hashes = dict(run_approved_baseline_hashes(run))
    base_plan_hash = str(approved_hashes.get("PLAN") or "")
    if not base_plan_hash:
        base_plan_hash = hash_artifact(run.artifacts.get("plan") or {})
    base_version = _current_plan_approval_version(run)
    requirements = {
        PLAN_APPROVAL_INITIAL: ["frozen_manifest", "product_review", "technical_review"],
        PLAN_APPROVAL_LOCAL_REWORK: ["candidate_binding", "local_plan_validation"],
        PLAN_APPROVAL_BASELINE: ["candidate_binding", "baseline_reapproval"],
    }[category]
    return {
        "category": category,
        "approval_category": category,
        "planning_version": _run_planning_version(run),
        "base_plan_version": base_version,
        "candidate_plan_version": base_version + 1,
        "base_plan_hash": base_plan_hash,
        "base_doc_version": str(run.artifacts.get("baseline_PLAN") or "1.0"),
        "review_requirements": list(requirements),
    }


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def key_map_letter(key: str) -> str:
    return {"SPEC": "spec", "DESIGN": "design", "PLAN": "plan"}.get(key, "")


def _doc_item_code(item: dict[str, Any]) -> str:
    return str(item.get("code") or item.get("id") or item.get("name") or "")


def _git_head(repo: Path) -> str:
    from app.workspace.gitops import _git_sync

    code, sha = _git_sync(repo, "rev-parse", "HEAD")
    return sha.strip() if code == 0 else ""


def _atomic_write(path: Path, text: str) -> None:
    write_text_atomic(path, text)


class Workbench:
    def __init__(
        self,
        gateway: Gateway,
        registry: RoleRegistry,
        data_dir: Path,
        *,
        execution_policy: Any | None = None,
        projects_root: Path | None = None,
        project_auto_push: bool = False,
    ) -> None:
        from app.execution.simulation import DEFAULT_POLICY, SimulatedExecutor

        self.execution_policy = execution_policy or DEFAULT_POLICY
        self.simulated_executor = (
            SimulatedExecutor() if getattr(self.execution_policy, "simulated", False) else None
        )
        self.gateway = gateway
        self.registry = registry
        self.data_dir = data_dir
        # Isolated embedders retain their data-dir layout. The application passes
        # frontend/projects explicitly, so production never uses the legacy layout.
        self.projects_root = projects_root.resolve() if projects_root is not None else None
        self.project_auto_push = project_auto_push
        self._project_sync_task: asyncio.Task[None] | None = None
        self._project_sync_locks: dict[str, asyncio.Lock] = {}
        self._environment_locks: dict[str, asyncio.Lock] = {}
        self.local_runner = LocalRunManager()
        self._project_sync_revisions: dict[str, int] = {}
        self.projects: dict[str, dict[str, Any]] = {}
        self.runs: dict[str, RunState] = {}
        # Rework blockers are a hard dispatch guard.  The DB is the authority;
        # this cache is rebuilt in ``_ensure_db`` and updated after committed
        # rework commands.
        self.rework_blockers: dict[str, dict[str, dict[str, str]]] = {}
        self.limits = load_limits()
        self.models = load_models()
        self.roles = load_roles()
        self.profile = load_profile()
        self._loop_task: asyncio.Task[None] | None = None
        self._loop_stop: asyncio.Event | None = None
        self.schedule_interval = 5.0
        self._merge_locks: dict[str, asyncio.Lock] = {}
        self._gate_locks: dict[str, asyncio.Lock] = {}
        self._discussion_plan_locks: dict[str, asyncio.Lock] = {}
        self._loop_rejections: dict[str, str] = {}
        self._run_locks = RunLockRegistry()
        self._generations = GenerationGuard()
        self._import_tasks: dict[str, asyncio.Task[None]] = {}
        self._discussion_design_tasks: dict[str, asyncio.Task[None]] = {}
        self.import_timeout_s = DEFAULT_IMPORT_TIMEOUT_S
        self.clock = time.time
        self.schedule_mode = "manual"
        self.db_path = self.data_dir / "test3.db"
        self._db_engine = None
        self._db_factory = None
        self._db_ready = False
        self._db_lock: asyncio.Lock | None = None
        self._grant_write_lock: asyncio.Lock | None = None
        self._grant_cache: dict[str, list[ExecutionGrant]] = {}
        # Gate adoption/rejection stages audit events until the authoritative
        # snapshot commit succeeds.  A failed commit must not leave events that
        # a restart would replay into a half-adopted task graph.
        self._deferred_audit: dict[str, list[dict[str, Any]]] = {}
        # Server-owned readiness flag.  It stays false until the isolation
        # backend (F-06) and the unified grant boundary (F-05) are in place; no
        # client input may set it.
        self.execution_safety_ready = False
        self.restore_runs()
        from app.workflow.automation import ProjectAutomation

        self._automation_environment_cache: dict[str, str] = {}
        self.automation = ProjectAutomation(self)

    def start_loop(self) -> None:
        if self._loop_task and not self._loop_task.done():
            return
        self._loop_stop = asyncio.Event()
        self._loop_task = asyncio.create_task(self._schedule_loop())
        if self.project_auto_push and self.projects_root:
            self._project_sync_task = asyncio.create_task(self._project_sync_loop())
        self.schedule_mode = "auto"
        from app.workflow.rework.decision_queue import queue_for

        queue_for(self).recover()

    async def stop_loop(self) -> None:
        self.schedule_mode = "manual"
        if self._loop_stop:
            self._loop_stop.set()
        if self._project_sync_task:
            self._project_sync_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._project_sync_task
            self._project_sync_task = None
        for import_task in list(self._import_tasks.values()):
            import_task.cancel()
        for design_task in list(self._discussion_design_tasks.values()):
            design_task.cancel()
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except (asyncio.CancelledError, RuntimeError):
                pass
            self._loop_task = None

    async def _project_sync_loop(self) -> None:
        while self._loop_stop and not self._loop_stop.is_set():
            for project_id, project in list(self.projects.items()):
                if project.get("sync", {}).get("status") == "pending":
                    await self.sync_project_repository(project_id)
            await asyncio.sleep(self.schedule_interval)

    async def _schedule_loop(self) -> None:
        stop = self._loop_stop
        while stop and not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.schedule_interval)
                break
            except TimeoutError:
                pass
            for run in list(self.runs.values()):
                if run.artifacts.get("automation"):
                    # Explicit automation owns scheduling and recovery for this run.
                    continue
                if run.paused or run.status in {"done", "terminated"}:
                    continue
                # Retired DeepSeek-only runs stay readable but must never re-enter a model call
                # after a restart, including the first tick after start_loop().
                if self._is_retired_run(run):
                    continue
                if run.artifacts.get("plan") and run.tasks:
                    try:
                        await self.schedule_once(run)
                        self._loop_rejections.pop(run.id, None)
                    except GrantRejected as exc:
                        if self._loop_rejections.get(run.id) != exc.category:
                            self._loop_rejections[run.id] = exc.category
                            self.emit(
                                run,
                                "schedule.rejected",
                                run.id,
                                {"category": exc.category, "detail": exc.message},
                            )
                        continue
                    except Exception:  # noqa: BLE001
                        if self._loop_rejections.get(run.id) != "unexpected_error":
                            self._loop_rejections[run.id] = "unexpected_error"
                            self.emit(run, "schedule.rejected", run.id, {"category": "unexpected_error"})
                        continue

    def emit(self, run: RunState, kind: str, subject: str = "", payload: dict[str, Any] | None = None, actor: str = "system") -> None:
        pending = self._deferred_audit.get(run.id)
        event = {
            "seq": len(run.events) + (len(pending) if pending is not None else 0) + 1,
            "ts": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "subject": subject,
            "payload": payload or {},
            "actor": actor,
        }
        if pending is not None:
            pending.append(event)
            return
        self._emit_now(run, event)

    def _emit_now(self, run: RunState, event: dict[str, Any]) -> None:
        run.events.append(event)
        BUS.emit_sync(run.id, event["kind"], event["subject"], event["payload"], event["actor"], seq=event["seq"])
        self._persist_event(run, event)

    @contextmanager
    def _stage_audit(self, run: RunState):
        """Collect events for this run without touching disk until commit."""
        run_id = run.id
        previous = self._deferred_audit.get(run_id)
        staged: list[dict[str, Any]] = []
        self._deferred_audit[run_id] = staged
        try:
            yield staged
        finally:
            if previous is None:
                self._deferred_audit.pop(run_id, None)
            else:
                self._deferred_audit[run_id] = previous

    def _flush_audit(self, run: RunState, staged: list[dict[str, Any]]) -> None:
        for event in staged:
            self._emit_now(run, event)

    def _persist_event(self, run: RunState, event: dict[str, Any]) -> None:
        folder = self.run_directory(run)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        if event["kind"] in _SNAPSHOT_KINDS or int(event["seq"]) % 20 == 0:
            self._persist_snapshot(run)

    def _persist_snapshot(self, run: RunState, *, tasks_override: dict[str, Any] | None = None) -> None:
        folder = self.run_directory(run)
        payload = self._serialize_run(run)
        if tasks_override is not None:
            # Stage only the task map in the serialized payload: every other
            # field still comes from the live run and the live run itself is
            # never mutated, so a failed write cannot leave a half-committed
            # in-memory state behind.
            payload["tasks"] = tasks_override
        payload["events"] = []
        payload["event_seq"] = len(run.events)
        _atomic_write(folder / "snapshot.json", json.dumps(payload, ensure_ascii=False))
        _atomic_write(self.data_dir / "projects.json", json.dumps(self.projects, ensure_ascii=False))
        if self.projects_root and run.project_id in self.projects:
            export_run_records(self._project_repo(run.project_id), run)
            self._queue_project_sync(run.project_id)

    def _mutation_backup(self, run: RunState) -> dict[str, Any]:
        return {
            "artifacts": copy.deepcopy(run.artifacts),
            "gates": copy.deepcopy(run.gates),
            "tasks": copy.deepcopy(run.tasks),
            "revision": run.revision,
            "paused": run.paused,
            "pending_human": run.pending_human,
            "status": run.status,
            "approved_baseline_hashes": dict(run.approved_baseline_hashes),
            "trace": copy.deepcopy(run.trace.links),
        }

    def _restore_mutation_backup(self, run: RunState, backup: dict[str, Any]) -> None:
        """Restore identity-preserving in-memory state after a failed commit.

        Tests and callers may hold references to a gate/candidate/task dict.
        Clearing and updating the existing dicts keeps those references valid.
        """
        current_candidates = run.artifacts.get("workflow_candidates")
        run.artifacts.clear()
        run.artifacts.update(copy.deepcopy(backup["artifacts"]))
        saved_candidates = run.artifacts.get("workflow_candidates")
        if isinstance(current_candidates, dict) and isinstance(saved_candidates, dict):
            merged: dict[str, Any] = {}
            for candidate_id, saved in saved_candidates.items():
                current = current_candidates.get(candidate_id)
                if isinstance(current, dict) and isinstance(saved, dict):
                    current.clear()
                    current.update(copy.deepcopy(saved))
                    merged[candidate_id] = current
                else:
                    merged[candidate_id] = saved
            run.artifacts["workflow_candidates"] = merged
        saved_gates = backup["gates"]
        if len(run.gates) != len(saved_gates):
            run.gates[:] = copy.deepcopy(saved_gates)
        else:
            for current, saved in zip(run.gates, saved_gates):
                current.clear()
                current.update(copy.deepcopy(saved))
        saved_tasks = backup["tasks"]
        for code in list(run.tasks):
            if code not in saved_tasks:
                run.tasks.pop(code, None)
        for code, saved in saved_tasks.items():
            current = run.tasks.get(code)
            if isinstance(current, dict):
                current.clear()
                current.update(copy.deepcopy(saved))
            else:
                run.tasks[code] = copy.deepcopy(saved)
        run.revision = int(backup["revision"])
        run.paused = bool(backup["paused"])
        run.pending_human = bool(backup["pending_human"])
        run.status = str(backup["status"])
        run.approved_baseline_hashes.clear()
        run.approved_baseline_hashes.update(backup["approved_baseline_hashes"])
        run.trace.links = copy.deepcopy(backup["trace"])

    def _serialize_run(self, run: RunState) -> dict[str, Any]:
        payload = {
            "id": run.id,
            "project_id": run.project_id,
            "idea": run.idea,
            "status": run.status,
            "revision": run.revision,
            "paused": run.paused,
            "pending_human": run.pending_human,
            "tokens_used": run.tokens_used,
            "engine": {
                "current": run.engine.current,
                "returns": run.engine.returns,
                "supplements": run.engine.supplements,
                "fix_cycles": run.engine.fix_cycles,
                "history": run.engine.history,
            },
            "ids": run.ids.snapshot(),
            "artifacts": run.artifacts,
            "gates": run.gates,
            "events": run.events,
            "tasks": run.tasks,
            "crs": run.crs,
            "feedback": run.feedback,
            "raw_feedback": run.raw_feedback,
            "trace": run.trace.links,
            "limits": run.limits,
            "skip_continue": sorted(run.skip_continue),
            "execution_profile": run.execution_profile,
            "approved_baseline_hashes": run.approved_baseline_hashes,
        }
        payload.update(run.extra)
        return payload

    def _deserialize_run(self, data: dict[str, Any]) -> RunState:
        known = {
            "id",
            "project_id",
            "idea",
            "status",
            "revision",
            "paused",
            "pending_human",
            "tokens_used",
            "engine",
            "ids",
            "artifacts",
            "gates",
            "events",
            "tasks",
            "crs",
            "feedback",
            "raw_feedback",
            "trace",
            "limits",
            "skip_continue",
            "execution_profile",
            "approved_baseline_hashes",
        }
        run = RunState(
            id=data["id"],
            project_id=data["project_id"],
            idea=data.get("idea") or "",
            status=data.get("status") or "active",
            revision=int(data.get("revision") or 1),
            paused=bool(data.get("paused")),
            pending_human=bool(data.get("pending_human")),
            tokens_used=int(data.get("tokens_used") or 0),
            artifacts=data.get("artifacts") or {},
            gates=data.get("gates") or [],
            events=data.get("events") or [],
            tasks=data.get("tasks") or {},
            crs=data.get("crs") or [],
            feedback=data.get("feedback") or [],
            raw_feedback=data.get("raw_feedback") or [],
            limits=data.get("limits") or copy.deepcopy(self.limits),
            skip_continue=set(data.get("skip_continue") or []),
            extra={key: value for key, value in data.items() if key not in known},
            execution_profile=str(data.get("execution_profile") or ""),
            approved_baseline_hashes={
                str(key): str(value)
                for key, value in (data.get("approved_baseline_hashes") or {}).items()
            }
            if isinstance(data.get("approved_baseline_hashes"), dict)
            else {},
        )
        engine = data.get("engine") or {}
        run.engine.current = engine.get("current") or "0"
        run.engine.returns = int(engine.get("returns") or 0)
        run.engine.supplements = int(engine.get("supplements") or 0)
        run.engine.fix_cycles = int(engine.get("fix_cycles") or 0)
        run.engine.history = list(engine.get("history") or [])
        run.ids = IdAllocator(data.get("ids") or {})
        run.trace.links = list(data.get("trace") or [])
        if not run.execution_profile:
            raw_profile = run.artifacts.get("execution_profile")
            if raw_profile in (PROFILE_LEGACY, PROFILE_GRANTED):
                run.execution_profile = str(raw_profile)
        if not run.approved_baseline_hashes:
            raw_hashes = run.artifacts.get("approved_baseline_hashes")
            if isinstance(raw_hashes, dict):
                run.approved_baseline_hashes = {str(key): str(value) for key, value in raw_hashes.items()}
        return run

    def restore_runs(self) -> None:
        projects_path = self.data_dir / "projects.json"
        loaded_projects = self._read_json_file(projects_path)
        if isinstance(loaded_projects, dict):
            self.projects.update(loaded_projects)
        elif projects_path.exists():
            self._record_recovery_failure("", "projects_corrupt")
        for project in self.projects.values():
            self._ensure_project(project)
        if self.projects:
            _atomic_write(projects_path, json.dumps(self.projects, ensure_ascii=False))
        root = self.data_dir / "runs"
        run_dirs: dict[str, Path] = {}
        if self.projects_root:
            for project_id in self.projects:
                owned = self._project_repo(project_id) / "runs"
                for path in owned.iterdir():
                    if path.is_dir() and not path.name.startswith("."):
                        run_dirs[path.name] = path
        if root.exists():
            for path in root.iterdir():
                if path.is_dir():
                    run_dirs.setdefault(path.name, path)
        for run_dir in sorted(run_dirs.values(), key=lambda path: path.name):
            snap = run_dir / "snapshot.json"
            events = self._read_jsonl(run_dir / "events.jsonl")
            data = self._read_json_file(snap)
            if data is None:
                self._record_recovery_failure(run_dir.name, "snapshot_corrupt_or_missing")
                if not events and not snap.exists():
                    continue
                data = self._run_skeleton_from_events(run_dir.name, events)
            if (data.get("artifacts") or {}).get("design_recovery_orphan"):
                # No project/session binding means it is not safe to resurrect an
                # empty active run under a deterministic discussion run id. The
                # original events stay on disk and are adopted if that session retries.
                logger.warning("skip orphaned discussion design events for %s", run_dir.name)
                continue
            run = self._deserialize_run(data)
            if self.projects_root and run.project_id in self.projects:
                destination = self.run_directory(run)
                if destination != run_dir:
                    migrate_run(run_dir, destination)
                    run_dir = destination
            if events:
                run.events = events
            self._restore_execution_profile(run, data)
            self._migrate_legacy_candidate(run)
            self._ensure_tasks_from_events(run)
            self._rebuild_task_states(run)
            release = run_dir / "release"
            if (
                run.engine.current == "done"
                and run.status == "waiting"
                and any(g.get("kind") == "验收确认" and g.get("status") == "approved" for g in run.gates)
                and (release / "acceptance.json").is_file()
            ):
                run.status = "done"
                run.pending_human = False
                run.artifacts["release_dir"] = str(release)
            repo = run_dir / "repo"
            if run.project_id in self.projects and (repo / ".git").is_dir():
                project_repo = self._project_repo(run.project_id)
                import_legacy_history(project_repo, repo, run.id)
            pending = {
                code: task["state"]
                for code, task in run.tasks.items()
                if task.get("state") in {"running", "verifying"}
            }
            if (repo / ".git").exists() and run.tasks:
                recover_tasks(run.tasks, repo, lambda code: self._task_branch(run, code))
            self._mark_unknown_executions(run, pending)
            # A completed/interrupted attempt whose output was later invalidated
            # or superseded is a known result, not an interrupted execution.
            # Older restore passes over-flagged these tasks; clear the flag only
            # when every recorded attempt is closed or a trusted terminal result.
            for code, task in run.tasks.items():
                if (
                    code not in pending
                    and task.get("state") not in {"running", "verifying"}
                    and task.get("needs_reconciliation")
                    and self._attempt_entries(task)
                    and not self._unresolved_attempts(run, code, task)
                ):
                    task["needs_reconciliation"] = False
                    task["paused"] = False
            if not any(task.get("needs_reconciliation") for task in run.tasks.values()):
                run.artifacts.pop("workflow_needs_reconciliation", None)
                run.artifacts.pop("workflow_needs_reconciliation_tasks", None)
            if (run.artifacts.get("automation") or {}).get("status") in {"blocked", "interrupted"}:
                # A branch being an ancestor of integration cannot prove an
                # interrupted attempt finished. Keep it for owner reconciliation.
                for code, previous_state in pending.items():
                    if run.tasks[code].get("needs_reconciliation"):
                        restore_task_state(run.tasks[code], previous_state)
            self.runs[run.id] = run
            # SQLite is the authority for grants: a fresh process must not keep
            # an empty cache and later re-bind specs with an empty grant_id.
            self._grant_cache[run.id] = read_grants_for_run(self.db_path, run.id)
            self._interrupt_stale_import(run)
            self._interrupt_stale_discussion_design(run)
            self._interrupt_stale_planning_v2(run)
            if (run.artifacts.get("model_stage") or {}).get("status") == "running":
                message = "服务重启中断了模型任务分解，未自动生成或执行计划；请人工重试"
                if self._is_retired_run(run):
                    message = "服务重启中断了模型任务分解；该运行使用已下线的 DeepSeek 专用模式，仅支持只读查看，不支持继续调用。"
                run.artifacts["model_stage"]["status"] = "interrupted"
                run.artifacts["model_stage"]["error"] = message
                self._doc_check_failed(run, retry="plan", errors=[message], extra={"error_category": "interrupted"})
            self._persist_snapshot(run)

    def _migrate_legacy_candidate(self, run: RunState) -> None:
        """Old dict-shaped candidates/gates must not adopt live artifacts."""
        pointer = (run.artifacts or {}).get("workflow_candidate")
        if not isinstance(pointer, dict):
            return
        run.artifacts.pop("workflow_candidate", None)
        for gate in run.gates:
            payload = gate.get("payload") or {}
            if gate.get("status") == "pending" and payload.get("candidate") and not payload.get("candidate_id"):
                gate["status"] = "rejected"
                gate["decision"] = {"reason": "legacy_candidate_requires_regeneration"}

    def _migrate_attempt_history(self, run: RunState) -> None:
        for task in run.tasks.values():
            current = task.get("attempt")
            if not isinstance(current, dict):
                continue
            history = task.setdefault("attempt_history", [])
            if current.get("attempt_id") not in {item.get("attempt_id") for item in history}:
                history.append(copy.deepcopy(current))

    def _attempt_entries(self, task: dict[str, Any]) -> list[dict[str, Any]]:
        entries = [item for item in (task.get("attempt_history") or []) if isinstance(item, dict)]
        current = task.get("attempt")
        if isinstance(current, dict) and current.get("attempt_id") not in {
            item.get("attempt_id") for item in entries
        }:
            entries.append(current)
        return entries

    def _closed_attempt_ids(self, run: RunState, code: str, task: dict[str, Any]) -> set[str]:
        closed: set[str] = set()
        for record in task.get("reconciliation_resolutions") or []:
            if not isinstance(record, dict):
                continue
            decision = record.get("decision")
            if decision not in {"accept_evidence", "mark_failed_safe_retry", "mark_obsolete_safe_retry"}:
                continue
            if decision == "accept_evidence" and not (
                isinstance(record.get("completion_report"), dict)
                and record["completion_report"].get("ok") is True
            ):
                continue
            if decision in {"mark_failed_safe_retry", "mark_obsolete_safe_retry"} and not (
                record.get("risk_accepted") is True
                and str(record.get("verified_safe_scope") or "").strip()
                and str(record.get("reason") or "").strip()
            ):
                continue
            if str(record.get("run_id") or "") != run.id:
                continue
            if str(record.get("task_code") or "") != code:
                continue
            attempt_id = str(record.get("attempt_id") or "")
            if attempt_id:
                closed.add(attempt_id)
        return closed

    @staticmethod
    def _attempt_is_trusted_terminal(task: dict[str, Any], attempt: dict[str, Any]) -> bool:
        status = str(attempt.get("status") or "")
        if status == "finished_failed":
            return True
        if status != "finished_ok":
            return False
        state = str(task.get("state") or "")
        if state in {"done", "stale"}:
            return True
        # A later rework/plan invalidation can move a task out of done while
        # its earlier merged, committed attempt remains a known terminal
        # result.  Keep it out of interrupted-execution reconciliation.
        return state not in {"running", "verifying"} and bool(attempt.get("commit"))

    def _unresolved_attempts(self, run: RunState, code: str, task: dict[str, Any]) -> list[dict[str, Any]]:
        closed = self._closed_attempt_ids(run, code, task)
        unresolved: list[dict[str, Any]] = []
        for attempt in self._attempt_entries(task):
            attempt_id = str(attempt.get("attempt_id") or "")
            if attempt_id and attempt_id in closed:
                continue
            if self._attempt_is_trusted_terminal(task, attempt):
                continue
            unresolved.append(attempt)
        return unresolved

    def _tasks_requiring_reconciliation(self, run: RunState, pending: dict[str, str]) -> list[str]:
        codes = set(pending)
        for code, task in run.tasks.items():
            attempts = self._attempt_entries(task)
            if attempts:
                if self._unresolved_attempts(run, code, task):
                    codes.add(code)
                continue
            # A legacy flag with no attempt record stays conservative: there is
            # nothing an attempt-bound resolution could close.
            if task.get("needs_reconciliation"):
                codes.add(code)
        return sorted(code for code in codes if code in run.tasks)

    def _mark_unknown_executions(self, run: RunState, pending: dict[str, str]) -> None:
        """Any unproven attempt (even before repo/worktree work) blocks replay.

        The scan uses attempt history plus the current attempt, not the restored
        task state alone.  A human reconciliation is required.
        """
        self._migrate_attempt_history(run)
        flagged: list[str] = []
        for code in self._tasks_requiring_reconciliation(run, pending):
            task = run.tasks.get(code)
            if task is None or task.get("needs_reconciliation"):
                continue
            task["needs_reconciliation"] = True
            task["paused"] = True
            flagged.append(code)
        if flagged:
            run.artifacts["workflow_needs_reconciliation"] = True
            run.artifacts["workflow_needs_reconciliation_tasks"] = flagged
            self.emit(
                run,
                "workflow.needs_reconciliation",
                run.id,
                {"tasks": flagged, "note": "manual review required; no automatic replay"},
            )

    def reconcile_run(self, run: RunState) -> dict[str, Any]:
        """Read-only report for tasks interrupted without complete evidence."""
        items = []
        for code, task in sorted(run.tasks.items()):
            if not task.get("needs_reconciliation"):
                continue
            evidence = task.get("evidence") or []
            items.append(
                {
                    "task_code": code,
                    "state": task.get("state") or "",
                    "evidence_count": len(evidence) if isinstance(evidence, list) else 0,
                    "status": "unknown",
                }
            )
        return {
            "run_id": run.id,
            "needs_reconciliation": bool(items),
            "tasks": items,
            "note": "manual review required; automatic replay is disabled",
        }

    async def resolve_reconciliation(
        self,
        run: RunState,
        code: str,
        decision: str,
        expected_revision: int,
        *,
        actor: str,
        reason: str = "",
        verified_safe_scope: str = "",
        risk_accepted: bool = False,
        attempt_id: str = "",
    ) -> dict[str, Any]:
        """Serialize the resolution with task writes for this run."""
        async with self._run_locks.write_scope(run.id):
            return await self._resolve_reconciliation_locked(
                run,
                code,
                decision,
                expected_revision,
                actor=actor,
                reason=reason,
                verified_safe_scope=verified_safe_scope,
                risk_accepted=risk_accepted,
                attempt_id=attempt_id,
            )

    async def _resolve_reconciliation_locked(
        self,
        run: RunState,
        code: str,
        decision: str,
        expected_revision: int,
        *,
        actor: str,
        reason: str = "",
        verified_safe_scope: str = "",
        risk_accepted: bool = False,
        attempt_id: str = "",
    ) -> dict[str, Any]:
        """Attempt-bound resolution; never a generic ``force_success``."""
        task = run.tasks.get(code)
        if task is None:
            raise ValidationFailed(f"task not found: {code}")
        attempts = self._attempt_entries(task)
        selected: dict[str, Any] | None = None
        if attempt_id:
            selected = next(
                (item for item in attempts if str(item.get("attempt_id") or "") == attempt_id),
                None,
            )
            if selected is None:
                raise ValidationFailed("attempt_not_found")
        else:
            unresolved = self._unresolved_attempts(run, code, task)
            if unresolved:
                selected = unresolved[-1]
            elif attempts:
                selected = attempts[-1]
            else:
                raise ValidationFailed("attempt_missing")
        selected_id = str(selected.get("attempt_id") or "")
        if not selected_id:
            raise ValidationFailed("attempt_missing")
        resolutions = task.get("reconciliation_resolutions") or []
        existing = next(
            (
                item
                for item in resolutions
                if isinstance(item, dict) and str(item.get("attempt_id") or "") == selected_id
            ),
            None,
        )
        if existing is not None:
            if existing.get("decision") == decision:
                return self.reconcile_run(run)
            raise RevisionConflict("attempt_already_resolved")
        if task["revision"] != expected_revision:
            raise RevisionConflict("revision mismatch")
        if not task.get("needs_reconciliation"):
            raise ValidationFailed("task is not awaiting reconciliation")
        approved_chain = []
        if decision == "mark_obsolete_safe_retry":
            from app.workflow.plan_lineage import approved_plan_path

            approved_chain = approved_plan_path(run, dict(selected.get("baseline_hashes") or {}), code=code)
            if not approved_chain:
                raise ValidationFailed(f"{code} 的旧执行记录未能关联到连续的已批准计划，请核实修订历史（obsolete_attempt_requires_adopted_dependency_candidate）")
        elif dict(selected.get("baseline_hashes") or {}) != dict(run_approved_baseline_hashes(run)):
            raise ValidationFailed("attempt_baseline_mismatch")
        if decision == "continue_reconcile":
            return self.reconcile_run(run)
        from app.workflow.completion import verify_task_completion

        report: dict[str, Any] | None = None
        event = ""
        if decision == "accept_evidence":
            verification = verify_task_completion(
                run,
                task,
                selected,
                expected_repo=self.run_directory(run) / "repo",
            )
            if not verification.ok:
                task.setdefault("reconciliation_history", []).append(
                    {
                        "decision": "accept_evidence_rejected",
                        "actor": actor,
                        "reason": verification.reason,
                        "at": datetime.now(timezone.utc).isoformat(),
                        "attempt_id": selected_id,
                        "provenance": verification.provenance,
                    }
                )
                raise ValidationFailed(f"completion_not_proven:{verification.reason}")
            report = verification.as_dict()
            event = "reconcile_accepted"
        elif decision in {"mark_failed_safe_retry", "mark_obsolete_safe_retry"}:
            if not reason.strip():
                raise ValidationFailed("mark_failed_safe_retry requires a reason")
            if not verified_safe_scope.strip():
                raise ValidationFailed("verified_safe_scope is required")
            if risk_accepted is not True:
                raise ValidationFailed("risk_accepted must be true")
            event = "reconcile_failed"
        else:
            raise ValidationFailed(f"unknown reconciliation decision: {decision}")
        remaining = [
            item
            for item in self._unresolved_attempts(run, code, task)
            if str(item.get("attempt_id") or "") != selected_id
        ]
        state = str(task.get("state") or "")
        retain_verified_result = False
        current_attempt = task.get("attempt") or {}
        if (decision in {"mark_failed_safe_retry", "mark_obsolete_safe_retry"} and state == "done"
                and selected_id != current_attempt.get("attempt_id") and current_attempt.get("status") == "finished_ok"):
            from app.workflow.plan_lineage import verify_preserved_completion

            current_proof = verify_preserved_completion(run, task, expected_repo=self.run_directory(run) / "repo")
            if not current_proof.ok:
                raise ValidationFailed(f"current_completion_not_proven:{current_proof.reason}")
            retain_verified_result = True
        if not remaining:
            if decision == "accept_evidence" and state != "done" and not can_transition(
                state, "reconcile_accepted"
            ):
                raise ValidationFailed(f"{code} 当前为 {state}，不能直接采用完成证据；请先处理任务阻塞（task_state_not_acceptable）")
            if decision in {"mark_failed_safe_retry", "mark_obsolete_safe_retry"}:
                from app.workflow.reconciliation import retry_state_issue

                issue = retry_state_issue(code, state)
                if issue:
                    raise ValidationFailed(issue)
        at = datetime.now(timezone.utc).isoformat()
        report_hash = ""
        if report is not None:
            report_hash = hashlib.sha256(
                json.dumps(report, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()
        record = {
            "resolution_id": str(uuid.uuid4()),
            "decision": decision,
            "attempt_id": selected_id,
            "run_id": run.id,
            "project_id": run.project_id,
            "task_code": code,
            "task_revision": task["revision"],
            "run_revision": run.revision,
            "baseline_hashes": dict(run_approved_baseline_hashes(run)),
            "actor": actor,
            "attempt_baseline_hashes": dict(selected.get("baseline_hashes") or {}),
            "approved_plan_chain": [item["candidate_id"] for item in approved_chain],
            "reason": reason,
            "verified_safe_scope": verified_safe_scope,
            "risk_accepted": risk_accepted,
            "at": at,
            "completion_report": report,
            "completion_report_hash": report_hash,
            "retained_verified_attempt_id": current_attempt.get("attempt_id") if retain_verified_result else "",
        }
        backup = self._mutation_backup(run)
        try:
            with self._stage_audit(run) as staged:
                task.setdefault("reconciliation_resolutions", []).append(record)
                task.setdefault("reconciliation_history", []).append(
                    {
                        "decision": decision,
                        "actor": actor,
                        "reason": reason,
                        "at": at,
                        "attempt_id": selected_id,
                        "verified_safe_scope": verified_safe_scope,
                        "risk_accepted": risk_accepted,
                        "completion_report_hash": report_hash,
                    }
                )
                if not remaining:
                    if not retain_verified_result and can_transition(state, event) and (state != "done" or decision == "mark_failed_safe_retry"):
                        self._set_state(run, task, event, reason=reason or decision, actor=actor)
                    if decision == "accept_evidence" and report is not None:
                        task["completion_proof"] = report
                    task["needs_reconciliation"] = False
                    task["paused"] = False
                else:
                    # Resolve only the selected attempt; the task stays blocked
                    # until every unresolved attempt is closed.
                    task["needs_reconciliation"] = True
                    task["paused"] = True
                task["revision"] = int(task.get("revision") or 1) + 1
                run.revision += 1
                self.emit(
                    run, "task.reconciliation", code, {"decision": decision, "actor": actor}, actor
                )
                if not any(item.get("needs_reconciliation") for item in run.tasks.values()):
                    run.artifacts.pop("workflow_needs_reconciliation", None)
                    run.artifacts.pop("workflow_needs_reconciliation_tasks", None)
                self._persist_snapshot(run)
        except Exception:
            self._restore_mutation_backup(run, backup)
            raise
        self._flush_audit(run, staged)
        return self.reconcile_run(run)

    def _restore_execution_profile(self, run: RunState, data: dict[str, Any]) -> None:
        """Apply SQLite authority after a snapshot/events restore.

        A corrupt or missing snapshot must never downgrade a granted run to
        legacy.  A missing profile is ``unspecified``; contradictory evidence is
        ``conflict``; both fail closed in scheduling and execution.
        """
        db_state = read_run_execution_state(self.db_path, run.id)
        artifacts = data.get("artifacts") if isinstance(data.get("artifacts"), dict) else {}
        snapshot_profile = str(data.get("execution_profile") or artifacts.get("execution_profile") or "")
        snapshot_hashes = data.get("approved_baseline_hashes") or artifacts.get("approved_baseline_hashes") or {}
        normalized_snapshot_hashes = {
            str(key): str(value) for key, value in snapshot_hashes.items()
        } if isinstance(snapshot_hashes, dict) else {}
        recovered_from_snapshot = False
        if db_state is not None:
            profile = db_state.execution_profile
            hashes = dict(db_state.approved_baseline_hashes)
            if profile == PROFILE_CONFLICT or snapshot_profile == PROFILE_CONFLICT:
                resolved = PROFILE_CONFLICT
            elif snapshot_profile in (PROFILE_LEGACY, PROFILE_GRANTED) and snapshot_profile != profile:
                resolved = PROFILE_CONFLICT
            elif (
                profile == PROFILE_GRANTED
                and normalized_snapshot_hashes
                and normalized_snapshot_hashes != hashes
            ):
                # Crash recovery for the adoption ordering: grants are marked
                # stale before the snapshot commit.  If no active grant can
                # authorize anything, the snapshot is the safe baseline (old on
                # a failed commit, new on a crash after commit).  With an active
                # grant present this remains a hard conflict.
                try:
                    grants = read_grants_for_run(self.db_path, run.id)
                    active = any(item.status == "active" for item in grants)
                except Exception:  # noqa: BLE001
                    active = True
                if active:
                    resolved = PROFILE_CONFLICT
                else:
                    resolved = PROFILE_GRANTED
                    hashes = dict(normalized_snapshot_hashes)
                    recovered_from_snapshot = True
            else:
                resolved = profile
        elif snapshot_profile == PROFILE_GRANTED:
            # Residual JSON cannot make a run granted without the SQLite authority.
            resolved = PROFILE_CONFLICT
            hashes = {}
        elif snapshot_profile == PROFILE_LEGACY:
            resolved = PROFILE_LEGACY
            hashes = {}
        else:
            resolved = PROFILE_UNSPECIFIED
            hashes = {}
        run.execution_profile = resolved
        if resolved == PROFILE_GRANTED:
            run.approved_baseline_hashes = hashes
        elif resolved == PROFILE_LEGACY:
            # Legacy 运行没有 SQLite 授权权威，快照中的批准哈希就是唯一权威。
            # 之前每次重启都把 legacy 的批准哈希清空，导致 DESIGN/PLAN 基线
            # 在重启后"丢失"（prepare_run 因此拒绝重新生成计划）。
            run.approved_baseline_hashes = dict(normalized_snapshot_hashes)
        else:
            run.approved_baseline_hashes = {}
        if resolved in (PROFILE_LEGACY, PROFILE_GRANTED):
            run.artifacts["execution_profile"] = resolved
            if resolved == PROFILE_GRANTED:
                run.artifacts["approved_baseline_hashes"] = dict(hashes)
        else:
            run.artifacts.pop("execution_profile", None)
            run.artifacts.pop("approved_baseline_hashes", None)
        if recovered_from_snapshot:
            run.artifacts["execution_state_recovered"] = {
                "source": "snapshot",
                "reason": "no_active_grant_after_adoption_crash",
                "hashes": dict(hashes),
            }

    def _read_json_file(self, path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def _read_jsonl(self, path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
        return rows

    def _record_recovery_failure(self, run_id: str, reason: str) -> None:
        event = {"kind": "runtime.recovery_failed", "run_id": run_id, "reason": reason, "actor": "system"}
        with (self.data_dir / "recovery.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        if run_id:
            folder = self.data_dir / "runs" / run_id
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "events.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {"seq": 0, "kind": "runtime.recovery_failed", "subject": run_id, "payload": {"reason": reason}, "actor": "system"},
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    def _run_skeleton_from_events(self, run_id: str, events: list[dict[str, Any]]) -> dict[str, Any]:
        idea = ""
        for event in events:
            if event.get("kind") == "stage.started":
                idea = str((event.get("payload") or {}).get("idea") or "")
                break
        design_started = next(
            (event for event in reversed(events) if event.get("kind") == "design.started"),
            None,
        )
        if design_started is not None:
            payload = design_started.get("payload") or {}
            project_id = str(payload.get("project_id") or "")
            session_id = str(payload.get("session_id") or "")
            attempt = int(payload.get("attempt") or 1)
            if not project_id or not session_id:
                return {
                    "id": run_id,
                    "project_id": "",
                    "idea": idea,
                    "events": events,
                    "tasks": {},
                    "artifacts": {"design_recovery_orphan": True},
                    "gates": [],
                }
            return {
                "id": run_id,
                "project_id": project_id,
                "idea": str(payload.get("idea") or idea),
                "events": events,
                "tasks": {},
                "engine": {
                    "current": "5",
                    "history": [{"from": "4", "event": "spec_confirmed", "to": "5"}],
                },
                "execution_profile": PROFILE_LEGACY,
                "artifacts": {
                    "discussion_session_id": session_id,
                    "design_attempt": attempt,
                    "design_progress": {
                        "status": "running",
                        "step": "spec",
                        "attempt": attempt,
                        "reviews": [],
                    },
                },
                "gates": [],
            }
        return {
            "id": run_id,
            "project_id": "",
            "idea": idea,
            "events": events,
            "tasks": {},
            "artifacts": {},
            "gates": [],
        }

    def _ensure_tasks_from_events(self, run: RunState) -> None:
        # 有计划时，事件只能恢复计划内任务：旧计划里已不存在的任务编号
        # （重排/重生成后）不能被历史事件复活成孤儿任务。
        plan = (run.artifacts or {}).get("plan") or {}
        plan_codes = (
            {str(t.get("code")) for t in plan.get("tasks") or []}
            if isinstance(plan, dict) and plan.get("tasks")
            else None
        )
        for event in run.events:
            if event.get("kind") != "task.state_changed":
                continue
            payload = event.get("payload") or {}
            code = str(payload.get("code") or event.get("subject") or "")
            if not code or code in run.tasks:
                continue
            if plan_codes is not None and code not in plan_codes:
                continue
            run.tasks[code] = {
                "id": f"{run.id}:{code}",
                "code": code,
                "state": "pending",
                "revision": 1,
                "card": {"code": code, "depends_on": [], "write_set": [], "outputs": [], "acceptance": [], "sources": [], "role": "coder", "points": 1, "kind": "impl", "title": code, "description": "", "module": "M1", "priority": "P1"},
                "repair_rounds": 0,
                "signatures": [],
                "evidence": [],
                "paused": False,
                "locked_by": "",
                "tokens_used": 0,
                "prev_output": "",
                "review_issues": [],
            }

    def _rebuild_task_states(self, run: RunState) -> None:
        if not run.tasks:
            return
        rows = [
            EventRow(
                run_id=run.id,
                seq=int(event.get("seq") or index + 1),
                kind=str(event.get("kind") or ""),
                subject=str(event.get("subject") or ""),
                actor=str(event.get("actor") or "system"),
                payload_json=json.dumps(event.get("payload") or {}, ensure_ascii=False),
            )
            for index, event in enumerate(run.events)
        ]
        rebuilt = rebuild_task_states(rows, {code: "pending" for code in run.tasks})
        for code, state in rebuilt.items():
            if code in run.tasks:
                restore_task_state(run.tasks[code], state)

    def _set_state(
        self,
        run: RunState,
        task: dict[str, Any],
        event: str,
        *,
        reason: str = "",
        extra: dict[str, Any] | None = None,
        actor: str = "system",
    ) -> str:
        prev = task["state"]
        try:
            nxt = apply_transition(task, event, reason=reason, extra=extra)
        except IllegalTransition:
            self.emit(
                run,
                "orchestrator.illegal_transition",
                str(task.get("code") or ""),
                {"from": prev, "event": event, "reason": reason},
                actor,
            )
            raise
        payload = {"code": task["code"], "from": prev, "to": nxt, "event": event, "reason": reason, **(extra or {})}
        self.emit(run, "task.state_changed", task["code"], payload, actor)
        return nxt

    def _merge_lock_for(self, run: RunState) -> asyncio.Lock:
        lock = self._merge_locks.get(run.id)
        if lock is None:
            lock = asyncio.Lock()
            self._merge_locks[run.id] = lock
        return lock

    def _gate_lock_for(self, run: RunState) -> asyncio.Lock:
        lock = self._gate_locks.get(run.id)
        if lock is None:
            lock = asyncio.Lock()
            self._gate_locks[run.id] = lock
        return lock

    def _schedule_lock_for(self, run: RunState) -> asyncio.Lock:
        # P5: scheduling and task writes share one per-run lock.
        return self._run_locks.lock_for(run.id)

    @contextmanager
    def _usage_scope(self, run: RunState, task: dict[str, Any] | None = None):
        acc = {"tokens_in": 0, "tokens_out": 0}
        stats = getattr(getattr(self, "gateway", None), "stats", None) or {}
        calls_before = int(stats.get("calls") or 0)
        token = USAGE_ACCUMULATOR.set(acc)
        try:
            yield acc
        finally:
            USAGE_ACCUMULATOR.reset(token)
            self._apply_usage(run, task, acc)
            calls_after = int(stats.get("calls") or 0)
            if calls_after > calls_before:
                run.artifacts["model_calls"] = int(run.artifacts.get("model_calls") or 0) + (
                    calls_after - calls_before
                )

    def _apply_usage(self, run: RunState, task: dict[str, Any] | None, acc: dict[str, int]) -> None:
        delta = int(acc.get("tokens_in") or 0) + int(acc.get("tokens_out") or 0)
        if delta:
            run.tokens_used += delta
            if task is not None:
                task["tokens_used"] = int(task.get("tokens_used") or 0) + delta
        self._drain_gateway(run)
        self._emit_budget(run, task)

    def create_project(
        self, name: str, profile: str = "python-pytest", abbreviation: str = "",
        storage_directory: str = "",
    ) -> dict[str, Any]:
        pid = str(uuid.uuid4())
        project = {"id": pid, "name": name, "profile": profile}
        if abbreviation:
            project["abbreviation"] = abbreviation
        if self.projects_root:
            project["storage_parent"] = str(storage_parent(storage_directory.strip() or self.projects_root))
        elif storage_directory:
            raise ValueError("当前工作区未启用独立项目存储")
        self._ensure_project(project)
        # Projects without runs (e.g. discussion-only) never reach a run snapshot,
        # so persist the registry here or they vanish on restart.
        _atomic_write(self.data_dir / "projects.json", json.dumps({**self.projects, pid: project}, ensure_ascii=False))
        self.projects[pid] = project
        return self.projects[pid]

    def _ensure_project(self, project: dict[str, Any]) -> Path:
        files = load_profile(project.get("profile") or "python-pytest").get("initial_files") or {}
        if self.projects_root:
            return ensure_managed_project(self.data_dir, self.projects_root, project, files)
        return ensure_project_repository(self.data_dir, project, files)

    def _project_repo(self, project_id: str) -> Path:
        return Path(self.projects[project_id]["repo_path"])

    def run_directory(self, run: RunState) -> Path:
        if self.projects_root and run.project_id in self.projects:
            return self._project_repo(run.project_id) / "runs" / run.id
        return self.data_dir / "runs" / run.id

    def _queue_project_sync(self, project_id: str) -> None:
        if not self.projects_root or not self.project_auto_push:
            return
        project = self.projects[project_id]
        self._project_sync_revisions[project_id] = self._project_sync_revisions.get(project_id, 0) + 1
        # Failed operations require an explicit retry, not a network request on
        # every scheduler tick or snapshot.
        if project.get("sync", {}).get("status") not in {"failed", "syncing"}:
            project["sync"] = {**project.get("sync", {}), "status": "pending"}

    async def prepare_project_environment(self, project_id: str, dependency_root: Path | None = None) -> dict[str, Any]:
        project = self.projects[project_id]
        if not self.projects_root:
            raise ValidationFailed("managed project workspace is not configured")
        lock = self._environment_locks.setdefault(project_id, asyncio.Lock())
        async with lock:
            return await asyncio.to_thread(prepare_environment, project, dependency_root)

    def _local_project(self, project_id: str, *, allow_archived: bool = False) -> dict[str, Any]:
        project = self.projects[project_id]
        if not self.projects_root or getattr(self, "simulated_executor", None) is not None:
            raise LocalRunError("当前工作区不支持真实本地运行")
        if project.get("archived") and not allow_archived:
            raise LocalRunError("请先恢复项目，再启动本地应用")
        root = Path(project["repo_path"]).resolve()
        registered_parent = Path(project.get("storage_parent") or self.projects_root).resolve()
        if root.parent != registered_parent or root.name != project.get("slug") or not (root / ".hexagraph/project.json").is_file():
            raise LocalRunError("项目目录不属于当前工作区")
        marker = inside(root, ".hexagraph/project.json")
        if (self._read_json_file(marker) or {}).get("id") != project_id:
            raise LocalRunError("项目身份信息不匹配")
        return project

    async def project_local_status(self, project_id: str) -> dict[str, Any]:
        from app.workflow.delivery import inspect_delivery

        project = self._local_project(project_id, allow_archived=True)
        root = Path(project["repo_path"]).resolve()
        snapshot = self.local_runner.snapshot(project_id, root)
        delivery = await asyncio.to_thread(inspect_delivery, root)
        if delivery["kind"] in {"wechat", "electron"}:
            if delivery["kind"] == "wechat":
                from app.workspace.wechat_preview import devtools_cli
                delivery["tool_available"] = devtools_cli() is not None
            return {**snapshot, "delivery": delivery, "available": False, "config": None, "source": "native",
                    "source_hash": "", "config_hash": "", "missing_env": [],
                    "reason": "；".join(delivery["issues"]) or "请使用对应开发工具打开项目"}
        current = await asyncio.to_thread(public_plan, root)
        return {**current, **snapshot}

    def _record_environment_plan(self, project_id: str, config: RunConfig | None, record: dict[str, Any]) -> None:
        root = Path(self.projects[project_id]["repo_path"]).resolve()
        paths = [ANALYSIS_FILE]
        if config is not None:
            _atomic_write(inside(root, CONFIG_FILE), config.model_dump_json(indent=2) + "\n")
            paths.append(CONFIG_FILE)
        _atomic_write(inside(root, ANALYSIS_FILE), json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        # Commit only these owned files; never sweep user-staged files into the record.
        checked_git(root, "add", "--", *paths)
        if checked_git(root, "diff", "--cached", "--name-only", "--", *paths):
            checked_git(root, "commit", "--only", "-m", "chore: record project environment plan", "--", *paths)
            self._queue_project_sync(project_id)

    async def save_project_run_config(self, project_id: str, config: RunConfig) -> dict[str, Any]:
        project = self._local_project(project_id)
        async with self.local_runner.locks.setdefault(project_id, asyncio.Lock()):
            if self.local_runner.snapshot(project_id)["status"] in ACTIVE:
                raise LocalRunError("请先停止应用，再修改运行配置")
            root = Path(project["repo_path"]).resolve()
            validate_paths(root, config)
            evidence = await asyncio.to_thread(source_evidence, root)
            record = {
                "source": "manual", "languages": sorted({s.runtime for s in config.services}),
                "summary": "使用手动运行配置", "blockers": [],
                "fingerprint": evidence["fingerprint"], "config_digest": config_digest(config),
            }
            async with self._project_sync_locks.setdefault(project_id, asyncio.Lock()):
                self._record_environment_plan(project_id, config, record)
        return await self.project_local_status(project_id)

    async def start_project_local(self, project_id: str, config_hash: str, source_hash: str, prepare_only: bool = False, reanalyze: bool = False) -> dict[str, Any]:
        from app.schemas.project_run import EnvironmentPlan
        from app.workflow.delivery import inspect_delivery

        project = self._local_project(project_id)
        root = Path(project["repo_path"]).resolve()
        delivery = await asyncio.to_thread(inspect_delivery, root)
        if delivery["kind"] in {"wechat", "electron"}:
            raise LocalRunError("；".join(delivery["issues"]) or "请使用微信开发者工具或桌面开发环境打开此项目")

        async def prepare(cwd, session, service):
            async with self._environment_locks.setdefault(project_id, asyncio.Lock()):
                await self.local_runner.prepare_python(project, cwd, session, service)

        async def analyze(session):
            from app.workspace.local_run import plan as read_run_plan

            session.secrets.update(await asyncio.to_thread(project_secrets, root))
            evidence = await asyncio.to_thread(source_evidence, root)
            if evidence["fingerprint"] != source_hash:
                raise LocalRunError("项目源码已改变，请刷新并重新确认")
            cached = await asyncio.to_thread(cached_config, root, evidence, reanalyze=reanalyze)
            if cached:
                config, record = cached
                session.log("system", "使用已核验的环境方案：" + record.get("summary", ""))
                return config
            try:
                result = await asyncio.wait_for(call_agent(
                    "environment_planner", {"project_environment": evidence},
                    registry=self.registry, gateway=self.gateway,
                ), timeout=120)
                result = EnvironmentPlan.model_validate(result.model_dump())
                result.summary = safe_text(result.summary, session.secrets)
                result.languages = [safe_text(value, session.secrets) for value in result.languages]
                result.blockers = [safe_text(value, session.secrets) for value in result.blockers]
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise LocalRunError("模型环境规划失败，请检查模型配置后重试；未执行安装或启动命令") from exc
            after = await asyncio.to_thread(source_evidence, root)
            if after["fingerprint"] != evidence["fingerprint"]:
                raise LocalRunError("分析期间项目源码已改变，请重新分析")
            if read_run_plan(root)["config_hash"] != config_hash:
                raise LocalRunError("分析期间运行配置已改变，已保留现有配置，请重新确认")
            config = result.config
            if config is not None:
                validate_paths(root, config)
            record = {
                "source": "model", "languages": result.languages, "summary": result.summary,
                "blockers": result.blockers, "fingerprint": evidence["fingerprint"],
                "config_digest": config_digest(config) if config is not None else None,
                "analyzed_at": datetime.now(timezone.utc).isoformat(),
                "model_slot": self.registry.get("environment_planner").slot,
            }
            async with self._project_sync_locks.setdefault(project_id, asyncio.Lock()):
                self._record_environment_plan(project_id, config, record)
            session.log("system", result.summary)
            if result.blockers or config is None:
                raise LocalRunError("；".join(result.blockers) or "项目暂无可运行入口")
            return config

        await self.local_runner.start(
            project_id, root, config_hash, prepare, analyze=analyze,
            prepare_only=prepare_only, source_hash=source_hash,
        )
        return await self.project_local_status(project_id)

    async def stop_project_local(self, project_id: str) -> dict[str, Any]:
        if project_id not in self.projects:
            raise KeyError(project_id)
        await self.local_runner.stop(project_id)
        return await self.project_local_status(project_id)

    async def sync_project_repository(self, project_id: str, reviewed: str | None = None) -> dict[str, Any]:
        project = self.projects[project_id]
        if not self.projects_root or getattr(self, "simulated_executor", None) is not None:
            raise ValidationFailed("project publication is unavailable in this workspace")
        lock = self._project_sync_locks.setdefault(project_id, asyncio.Lock())
        async with lock:
            if reviewed is not None:
                from app.workspace.project_review import review_changes
                if self._project_development_environment(project_id)["automation_active"]:
                    raise ValidationFailed("自动执行尚未结束，请待执行结束后重新审查。")
                try:
                    await asyncio.to_thread(review_changes, self._local_project(project_id), reviewed)
                except (ValueError, OSError) as exc:
                    raise ValidationFailed(str(exc)) from exc
            project["sync"] = {**project.get("sync", {}), "status": "syncing"}
            revision = self._project_sync_revisions.get(project_id, 0)
            pending = dict(project.get("pending_publish_runs") or {})
            integrations = [
                (self.run_directory(self.runs[run_id]) / "repo", sha)
                for run_id, sha in pending.items() if run_id in self.runs
            ]
            try:
                project["sync"] = await asyncio.to_thread(publish_project, project, integrations=integrations)
                remaining = project.get("pending_publish_runs") or {}
                for run_id, sha in pending.items():
                    if remaining.get(run_id) == sha:
                        remaining.pop(run_id)
                if remaining or revision != self._project_sync_revisions.get(project_id, 0):
                    project["sync"]["status"] = "pending"
            except Exception as exc:  # noqa: BLE001 - publishing must not lose local work
                # Only expose controlled messages. Git/credential helper output
                # is never returned, persisted or logged.
                message = str(exc) if isinstance(exc, (ValueError, RuntimeError)) and not str(exc).startswith("git ") else "Project synchronization failed; local files were preserved."
                project["sync"] = {
                    **project.get("sync", {}), "status": "failed", "error": message,
                    "failed_at": datetime.now(timezone.utc).isoformat(),
                }
            _atomic_write(self._project_repo(project_id) / ".hexagraph/sync.json", json.dumps(project["sync"], ensure_ascii=False))
            _atomic_write(self.data_dir / "projects.json", json.dumps(self.projects, ensure_ascii=False))
            return project["sync"]

    def _project_development_environment(self, project_id: str) -> dict[str, Any]:
        runs = [
            run for run in self.runs.values()
            if run.project_id == project_id and run.artifacts.get("automation")
        ]
        if not runs:
            return {"status": "not_configured", "languages": [], "automation_active": False}
        run = max(runs, key=lambda item: item.artifacts["automation"].get("approved_at", 0))
        automation = run.artifacts["automation"]
        workspace = f"runs/{run.id}/repo"
        configuration = run.artifacts.get("environment_configurations", {}).get(workspace) or {}
        # A selected plan is not evidence of installation; only real ready events are.
        event = next((
            event for event in reversed(run.events)
            if (
                event["kind"] == "automation.environment_ready"
                and (event["payload"].get("workspace") == workspace or (
                    not event["payload"].get("workspace") and event["payload"].get("initial")
                ))
            ) or (
                event["kind"] == "automation.environment_agent"
                and event["payload"].get("workspace") == workspace
            )
        ), None)
        active = automation.get("status") in {"preparing", "executing", "accepting", "starting", "paused"}
        status = "not_configured"
        if event:
            status = (
                "verified" if event["kind"] == "automation.environment_ready"
                else "preparing" if active else "incomplete"
            )
        return {
            "status": status, "languages": configuration.get("languages", []),
            "run_id": run.id, "workspace": workspace, "automation_active": active,
            "verified_at": event["ts"] if status == "verified" else None,
        }

    def project_repository(self, project_id: str, limit: int = 50) -> dict[str, Any]:
        if project_id not in self.projects:
            raise KeyError(project_id)
        project = self.projects[project_id]
        from app.workflow.delivery import inspect_delivery
        from app.workspace.project_review import changes_summary
        root = self._project_repo(project_id)
        environment = self._read_json_file(root / ".hexagraph/environment-local.json") or {
            "status": "created" if self.projects_root else "legacy"
        }
        delivery = inspect_delivery(root)
        if delivery["kind"] in {"wechat", "electron"}:
            environment = {"status": "needs_repair" if delivery["issues"] else "external_preview",
                           "kind": delivery["kind"]}
        changes = changes_summary(root) if self.projects_root else None
        sync = dict(project.get("sync") or {})
        if changes and sync.get("status") == "synced" and (
            changes["count"] or changes["head"] != sync.get("sha")
        ):
            sync["status"] = "pending"
        latest = max((r for r in self.runs.values() if r.project_id == project_id and r.tasks),
                     key=lambda r: r.events[-1]["ts"] if r.events else "", default=None)
        progress = None
        if latest:
            report = latest.artifacts.get("acceptance") or {}
            items = [*report.get("features", []), *report.get("nonfunc", [])]
            progress = {"done": sum(t["state"] == "done" for t in latest.tasks.values()),
                        "total": len(latest.tasks), "accepted": latest.status == "done" and bool(items),
                        "passed": sum(i.get("result") == "通过" for i in items), "checks": len(items)}
        return {
            "project_id": project_id, **repository_history(root, limit),
            **{key: project.get(key) for key in ("directory", "abbreviation", "slug", "git_branch", "remote_url", "branch_url")},
            "environment": environment, "changes": changes, "sync": sync or None, "progress": progress,
            "development_environment": self._project_development_environment(project_id),
        }

    def _ensure_run_repo(self, run: RunState) -> Path:
        repo = self.run_directory(run) / "repo"
        if not (repo / ".git").exists():
            if run.project_id not in self.projects:
                raise ValidationFailed("project not found")
            project_repo = self._project_repo(run.project_id)
            create_run_worktree(project_repo, repo, run.id, self.projects[run.project_id]["git_branch"])
        return repo

    def _task_branch(self, run: RunState, code: str, prefix: str = "task") -> str:
        repo = self.run_directory(run) / "repo"
        if (repo / ".git").is_file():
            if prefix == "task":
                return f"run/{run.id}/task/{code}"
            return f"{prefix}/{run.id}/{code}"
        return f"{prefix}/{code}"

    def _sync_project_history(self, run: RunState, *, accepted: bool = False) -> None:
        if run.project_id in self.projects:
            import_legacy_history(
                self._project_repo(run.project_id),
                self.run_directory(run) / "repo",
                run.id,
            )
            if self.projects_root and accepted:
                project = self.projects[run.project_id]
                repo = self.run_directory(run) / "repo"
                sha = _git_head(repo)
                project.setdefault("pending_publish_runs", {})[run.id] = sha
                try:
                    record_project_progress(project, [(repo, sha)])
                except RuntimeError:
                    project["sync"] = {"status": "failed", "error": "Project integration needs attention; run history was preserved."}
                self._queue_project_sync(run.project_id)

    def set_project_archived(self, project_id: str, archived: bool) -> dict[str, Any]:
        project = self.projects.get(project_id)
        if project is None:
            raise KeyError(project_id)
        if archived:
            project["archived"] = True
            project["archived_at"] = datetime.now(timezone.utc).isoformat()
        else:
            project.pop("archived", None)
            project.pop("archived_at", None)
        _atomic_write(self.data_dir / "projects.json", json.dumps(self.projects, ensure_ascii=False))
        return project

    def create_run(self, project_id: str, idea: str) -> RunState:
        self._prepare_scripted()
        rid = str(uuid.uuid4())
        run = RunState(id=rid, project_id=project_id, idea=idea, limits=copy.deepcopy(self.limits))
        # New runs are explicitly legacy server-side.  A missing profile is not a
        # legacy default: restored runs without any evidence resolve unspecified.
        run.execution_profile = PROFILE_LEGACY
        self.runs[rid] = run
        run.artifacts["idea_raw"] = idea
        self.emit(run, "stage.started", "0", {"idea": idea})
        return run

    def create_discussion_design_run(
        self, record: DiscussionSession, spec: Any | None, run_id: str
    ) -> RunState:
        """Create the stage-5 shell before any model call; SPEC is attached only after validation."""
        package = record.decision_package
        assert package is not None
        run = RunState(
            id=run_id, project_id=record.project_id, idea=record.requirement_text,
            limits=copy.deepcopy(self.limits), execution_profile=PROFILE_LEGACY,
        )
        run.engine.current = "5"
        run.engine.history.append({"from": "4", "event": "spec_confirmed", "to": "5"})
        scope = adopted_scope(record)
        run.artifacts.update(
            idea_raw=record.requirement_text,
            discussion_session_id=record.session_id,
            decision_package=package.model_dump(),
            approved_specification=package.body_md,
            approved_specification_sha256=hashlib.sha256(
                package.body_md.encode("utf-8")
            ).hexdigest(),
            approved_decision_sha256=package.sha256,
            approved_scope_version=(
                scope.version if scope is not None else record.adopted_scope_version
            ),
            approved_scope=(
                scope_prompt_payload(record) if scope is not None else {}
            ),
            approved_scope_digest=(
                scope_digest(scope) if scope is not None else ""
            ),
            issues=[],
            provenance=self._provenance(),
        )
        store_approved_baseline_hash(run, "DecisionPackage", package.sha256)
        # A previous events-only recovery may have deliberately left this run out
        # of the registry. Preserve its append-only history when the same session retries.
        events_path = self.run_directory(run) / "events.jsonl"
        if events_path.exists():
            run.events = self._read_jsonl(events_path)
        self.runs[run.id] = run
        if spec is not None:
            self.complete_discussion_spec(run, spec, attempt=0)
        return run

    def complete_discussion_spec(self, run: RunState, spec: Any, *, attempt: int) -> bool:
        """Commit structured SPEC only if the calling design attempt is still current."""
        if attempt and attempt != int(run.artifacts.get("design_attempt") or 0):
            return False
        run.artifacts["spec"] = spec.model_dump()
        store_approved_baseline_hash(run, "SPEC", hash_artifact(run.artifacts["spec"]))
        run.artifacts["baseline_SPEC"] = "1.0"
        self._persist_snapshot(run)
        return True

    def begin_discussion_design(self, run: RunState, record: DiscussionSession | None = None) -> int:
        """Register a retryable attempt synchronously; no model call runs under the API lock."""
        if run.status in {"terminated", "done"}:
            raise ValidationFailed("运行已结束，不能重新生成设计规格")
        if record is not None:
            package = record.decision_package
            assert package is not None
            scope = adopted_scope(record)
            run.project_id = record.project_id
            run.idea = record.requirement_text
            run.artifacts["idea_raw"] = record.requirement_text
            run.artifacts["discussion_session_id"] = record.session_id
            run.artifacts["decision_package"] = package.model_dump()
            run.artifacts["approved_specification"] = package.body_md
            run.artifacts["approved_specification_sha256"] = hashlib.sha256(
                package.body_md.encode("utf-8")
            ).hexdigest()
            run.artifacts["approved_decision_sha256"] = package.sha256
            run.artifacts["approved_scope_version"] = (
                scope.version if scope is not None else record.adopted_scope_version
            )
            run.artifacts["approved_scope"] = (
                scope_prompt_payload(record) if scope is not None else {}
            )
            run.artifacts["approved_scope_digest"] = (
                scope_digest(scope) if scope is not None else ""
            )
            run.artifacts.setdefault("issues", [])
            run.artifacts.setdefault("provenance", self._provenance())
            store_approved_baseline_hash(run, "DecisionPackage", package.sha256)
        if not run.artifacts.get("plan"):
            run.engine.current = "5"
            if not run.engine.history:
                run.engine.history.append({"from": "4", "event": "spec_confirmed", "to": "5"})
        if run.execution_profile not in {PROFILE_LEGACY, PROFILE_GRANTED}:
            run.execution_profile = PROFILE_LEGACY
        for gate in run.gates:
            payload = gate.get("payload") or {}
            if (
                gate.get("status") == "pending"
                and gate.get("kind") == "文档检查失败"
                and payload.get("retry") == "design"
            ):
                gate["status"] = "superseded"
                gate["decision"] = {"reason": "已开始新的设计生成尝试"}
                gate["resolved_at"] = datetime.now(timezone.utc).isoformat()
        run.status = "active"
        run.pending_human = False
        attempt = int(run.artifacts.get("design_attempt") or 0) + 1
        run.artifacts["design_attempt"] = attempt
        for key in (
            "design",
            "design_errors",
            "design_diagnostics",
            "design_reviews",
            "design_review_pass",
        ):
            run.artifacts.pop(key, None)
        now = datetime.now(timezone.utc).isoformat()
        step = "architect" if run.artifacts.get("spec") else "spec"
        run.artifacts["design_progress"] = {
            "status": "running",
            "step": step,
            "attempt": attempt,
            "started_at": now,
            "updated_at": now,
            "message": "正在整理结构化需求规格" if step == "spec" else "架构师正在生成设计规格",
            "error_category": None,
            "errors": [],
            "diagnostics": [],
            "reviews": [],
            "rework_used": 0,
            "max_rewrites": int(
                (run.limits.get("design") or {}).get("max_rewrites") or 2
            ),
        }
        self.emit(
            run,
            "design.started",
            run.id,
            {
                "attempt": attempt,
                "project_id": run.project_id,
                "session_id": run.artifacts.get("discussion_session_id"),
                "idea": run.idea,
            },
        )
        self._persist_snapshot(run)
        return attempt

    def _design_attempt_current(self, run: RunState, attempt: int) -> bool:
        progress = run.artifacts.get("design_progress") or {}
        return (
            run.status not in {"terminated", "done"}
            and attempt == int(run.artifacts.get("design_attempt") or 0)
            and not (progress.get("attempt") == attempt and progress.get("status") == "failed")
        )

    def _set_design_progress(
        self,
        run: RunState,
        *,
        attempt: int,
        step: str,
        status: str = "running",
        message: str = "",
        reviews: list[dict[str, Any]] | None = None,
        errors: list[str] | None = None,
        error_category: str | None = None,
        diagnostics: list[dict[str, Any]] | None = None,
        rework_used: int | None = None,
        max_rewrites: int | None = None,
    ) -> bool:
        if not self._design_attempt_current(run, attempt):
            return False
        previous = run.artifacts.get("design_progress") or {}
        progress = {
            **previous,
            "status": status,
            "step": step,
            "attempt": attempt,
            "started_at": previous.get("started_at") or datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "message": message or previous.get("message") or "",
            "error_category": error_category,
            "errors": list(errors or []),
            "diagnostics": copy.deepcopy(
                diagnostics
                if diagnostics is not None
                else previous.get("diagnostics") or []
            ),
            "reviews": copy.deepcopy(reviews if reviews is not None else previous.get("reviews") or []),
        }
        if rework_used is not None:
            progress["rework_used"] = rework_used
        if max_rewrites is not None:
            progress["max_rewrites"] = max_rewrites
        run.artifacts["design_progress"] = progress
        self.emit(
            run,
            "design.progress",
            step,
            {
                "attempt": attempt,
                "status": status,
                "step": step,
                "message": progress["message"],
                "error_category": error_category,
            },
        )
        return True

    def _record_design_review(
        self, run: RunState, attempt: int, role: str, sheet: ReviewSheet
    ) -> bool:
        if not self._design_attempt_current(run, attempt):
            return False
        progress = run.artifacts.get("design_progress") or {}
        reviews = [dict(item) for item in (progress.get("reviews") or [])]
        reviews.append({**sheet.model_dump(), "role": role})
        run.artifacts["design_reviews"] = copy.deepcopy(reviews)
        self._set_design_progress(
            run,
            attempt=attempt,
            step=role,
            message=("架构评审已完成" if role == "review_arch" else "质量评审已完成"),
            reviews=reviews,
        )
        self.emit(run, "design.reviewed", role, {"attempt": attempt, "score": sheet.score})
        return True

    def _finish_design_result(self, run: RunState, attempt: int, result: dict[str, Any]) -> None:
        progress = run.artifacts.get("design_progress") or {}
        if progress.get("status") != "running" or not self._design_attempt_current(run, attempt):
            return
        gate = result.get("gate") or {}
        kind = gate.get("kind")
        payload = gate.get("payload") or {}
        if kind == "DESIGN基线确认":
            self._set_design_progress(
                run,
                attempt=attempt,
                step="",
                status="awaiting_confirmation",
                message="设计规格与双评审已完成，等待你确认",
                reviews=progress.get("reviews") or [],
                diagnostics=[],
                rework_used=payload.get("rework_used", progress.get("rework_used")),
                max_rewrites=payload.get("max_rewrites", progress.get("max_rewrites")),
            )
            return
        errors = [str(item) for item in (payload.get("errors") or [])]
        diagnostics = payload.get("diagnostics")
        if isinstance(diagnostics, list):
            run.artifacts["design_diagnostics"] = copy.deepcopy(diagnostics)
        elif kind == "文档检查失败":
            diagnostics = run.artifacts.get("design_diagnostics") or []
        else:
            diagnostics = progress.get("diagnostics") or []
        self._set_design_progress(
            run,
            attempt=attempt,
            step=str(progress.get("step") or ""),
            status="failed" if kind == "文档检查失败" else "blocked",
            message="；".join(errors[:3]) or "设计评审需要人工处理",
            errors=errors,
            error_category="design_validation_failed" if kind == "文档检查失败" else "design_review_blocked",
            reviews=progress.get("reviews") or [],
            diagnostics=diagnostics,
            rework_used=payload.get("rework_used", progress.get("rework_used")),
            max_rewrites=payload.get("max_rewrites", progress.get("max_rewrites")),
        )

    def _fail_discussion_design(
        self, run: RunState, exc: BaseException, *, attempt: int | None = None
    ) -> None:
        """Persist a safe terminal error; late failures from old attempts are ignored."""
        current_attempt = int(run.artifacts.get("design_attempt") or 0)
        if attempt is not None and attempt != current_attempt:
            return
        if not run.artifacts.get("discussion_session_id"):
            return
        category = getattr(exc, "category", None) or classify_llm_error(exc)
        message = user_message_for_error(exc)
        if isinstance(exc, AgentOutputError) and exc.category == "invalid_structure" and exc.validation_details:
            message = f"{message}：{exc.validation_details}"
        if not message:
            message = str(exc) if isinstance(exc, (AgentOutputError, BotFailed, ValidationFailed)) else "设计规格生成失败"
        previous = run.artifacts.get("design_progress") or {}
        if previous.get("status") == "failed" and previous.get("attempt") == current_attempt:
            return
        if previous.get("status") == "failed" and previous.get("message") == message:
            return
        run.status = "stopped" if run.status not in {"terminated", "done"} else run.status
        run.pending_human = False
        run.artifacts["design_progress"] = {
            **previous,
            "status": "failed",
            "attempt": current_attempt,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "message": message,
            "error_category": category or "design_failed",
            "errors": [message],
        }
        self.emit(
            run,
            "design.failed",
            str(previous.get("step") or ""),
            {"attempt": current_attempt, "error_category": category or "design_failed", "message": message},
        )
        self._persist_snapshot(run)

    def _interrupt_stale_planning_v2(self, run: RunState) -> None:
        """Recover an in-flight v2 planning attempt without losing completed stages."""
        if not run.artifacts.get("discussion_session_id") or run.artifacts.get("plan"):
            return
        from app.discussion import planning_v2

        state = planning_v2.recover_interrupted_planning(run)
        if state is None:
            return
        message = planning_v2.interrupted_planning_message()
        self.emit(
            run,
            "planning.interrupted",
            run.id,
            {"plan_version": state.get("current_plan_version"), "message": message},
        )
        planning_v2._persist_version_file(
            self, run, state, int(state.get("current_plan_version") or 1)
        )
        self._doc_check_failed(
            run,
            retry="plan",
            errors=[message],
            extra={
                "error_category": "interrupted",
                "planning_version": 2,
                "planning_v2": planning_v2.planning_summary(state),
            },
        )
        self._persist_snapshot(run)

    def _mark_design_retryable_after_cr_reject(self, run: RunState) -> None:
        """Turn a stale design-review block into a retryable failure after the CR is rejected."""
        if not run.artifacts.get("discussion_session_id") or run.artifacts.get("plan"):
            return
        progress = run.artifacts.get("design_progress") or {}
        if progress.get("status") != "blocked":
            return
        attempt = int(run.artifacts.get("design_attempt") or progress.get("attempt") or 0)
        message = "设计评审变更单已驳回，可以重新生成设计"
        if run.status not in {"terminated", "done"}:
            run.status = "stopped"
        run.pending_human = False
        updated = self._set_design_progress(
            run,
            attempt=attempt,
            step=str(progress.get("step") or "review_arch"),
            status="failed",
            message=message,
            errors=[message],
            error_category="design_review_cr_rejected",
        )
        if not updated:
            run.artifacts["design_progress"] = {
                **progress,
                "status": "failed",
                "attempt": attempt,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "message": message,
                "error_category": "design_review_cr_rejected",
                "errors": [message],
            }
        self._persist_snapshot(run)

    def _mark_design_failed_after_cr_rewrite(
        self, run: RunState, cr: dict[str, Any], *, interrupted: bool = False
    ) -> None:
        """Keep approval of a review CR distinct from successful document rewriting."""
        if not run.artifacts.get("discussion_session_id") or run.artifacts.get("plan"):
            return
        progress = run.artifacts.get("design_progress") or {}
        attempt = int(run.artifacts.get("design_attempt") or progress.get("attempt") or 0)
        if (
            progress.get("status") != "blocked"
            or cr.get("status") not in ({"analyzed", "decided"} if interrupted else {"rewrite_failed"})
            or cr.get("design_attempt", attempt) != attempt
        ):
            return
        message = (
            "变更已批准，但上次文档重写未完成或结果未保存，请重试设计生成"
            if interrupted else "变更已批准，但文档重写未通过检查，请重试设计生成"
        )
        errors = [message] if interrupted else [str(item) for item in cr.get("errors") or []]
        if run.status not in {"terminated", "done"}:
            run.status = "stopped"
        run.pending_human = False
        self._set_design_progress(
            run,
            attempt=attempt,
            step=str(progress.get("step") or "review_arch"),
            status="failed",
            message=message,
            errors=errors,
            error_category="design_review_cr_interrupted" if interrupted else "design_review_cr_rewrite_failed",
        )
        self._persist_snapshot(run)

    def _interrupt_stale_discussion_design(self, run: RunState) -> None:
        if not run.artifacts.get("discussion_session_id") or run.artifacts.get("plan"):
            return
        design_gate = next(
            (gate for gate in reversed(run.gates) if gate.get("kind") == "DESIGN基线确认"),
            None,
        )
        if design_gate and design_gate.get("status") in {"pending", "approved"}:
            return
        # Older snapshots recorded CR approval but left a failed rewrite blocked
        # forever. Reconcile only the latest resolved review gate, without LLM calls.
        review_gate = next(
            (gate for gate in reversed(run.gates) if gate.get("kind") == "变更决定"),
            None,
        )
        if (
            review_gate and review_gate.get("status") == "approved"
            and not any(gate.get("status") == "pending" for gate in run.gates)
        ):
            saved_cr = (review_gate.get("payload") or {}).get("cr") or {}
            cr = next((item for item in run.crs if item.get("code") == saved_cr.get("code")), saved_cr)
            self._mark_design_failed_after_cr_rewrite(
                run, cr, interrupted=cr.get("status") in {"analyzed", "decided"},
            )
        progress = run.artifacts.get("design_progress") or {}
        if progress.get("status") in {"failed", "blocked"}:
            return
        self._fail_discussion_design(
            run,
            ValidationFailed("上次设计生成未完成，服务重启后未自动续跑；可以直接重试"),
        )

    # --- ExecutionGrant domain (P1) ---------------------------------------------
    async def _ensure_db(self) -> None:
        if self._db_ready:
            return
        if self._db_lock is None:
            self._db_lock = asyncio.Lock()
        async with self._db_lock:
            if self._db_ready:
                return
            # Alembic is the single schema authority.  ``create_all`` is no longer
            # allowed on the production path: it desynchronises alembic_version.
            url = sqlite_url(self.db_path)
            await asyncio.to_thread(upgrade_database, self.db_path)
            engine = make_engine(url)
            self._db_engine = engine
            self._db_factory = session_factory(engine)
            self._db_ready = True
            # Same authority rule for runs restored before the engine existed:
            # re-read every run's grants from SQLite rather than trusting the
            # process-local cache.
            if self.runs:
                async with self._db_factory() as session:
                    repo = GrantRepo(session)
                    for run_id in self.runs:
                        self._grant_cache[run_id] = await repo.list_for_run(run_id)
                from app.workflow.rework.service import recover_rework_state

                await recover_rework_state(self)

    @asynccontextmanager
    async def db_session(self):
        await self._ensure_db()
        assert self._db_factory is not None
        async with self._db_factory() as session:
            yield session

    async def close(self) -> None:
        if getattr(self, "_rework_decision_queue", None):
            await self._rework_decision_queue.close()
        await self.automation.close()
        await self.local_runner.close()
        if self._db_engine is not None:
            await self._db_engine.dispose()
            self._db_engine = None
            self._db_factory = None
            self._db_ready = False

    def set_run_execution_profile(self, run_id: str, profile: ExecutionProfile) -> None:
        """Internal/test fixture only; no HTTP route exposes this setter."""
        run = self.runs.get(run_id)
        if run is None:
            raise ValidationFailed("run not found")
        _apply_run_execution_profile(run, profile)

    def set_run_approved_baseline_hashes(self, run_id: str, hashes: dict[str, str]) -> None:
        """Internal/test fixture: mirror a human-approved artifact baseline."""
        run = self.runs.get(run_id)
        if run is None:
            raise ValidationFailed("run not found")
        set_approved_baseline_hashes(run, hashes)
        run.artifacts["baseline_provenance"] = "fixture"

    async def persist_run_execution_state(
        self,
        run_id: str,
        profile: str,
        approved_baseline_hashes: dict[str, str],
        *,
        approved_plan_hash: str = "",
        allowed_tool_refs: list[str] | None = None,
    ) -> None:
        """Persist the authoritative profile/hashes; server-side callers only."""
        run = self.runs.get(run_id)
        if run is None:
            raise ValidationFailed("run not found")
        if profile not in (PROFILE_LEGACY, PROFILE_GRANTED):
            raise ValidationFailed(f"unknown execution profile: {profile}")
        state = RunExecutionState(
            run_id=run_id,
            execution_profile=profile,
            approved_baseline_hashes={str(key): str(value) for key, value in approved_baseline_hashes.items()},
            approved_plan_hash=str(approved_plan_hash or ""),
            allowed_tool_refs=tuple(str(item) for item in (allowed_tool_refs or [])),
        )
        async with self._grant_lock():
            async with self.db_session() as session:
                await RunExecutionStateRepo(session).upsert(state)
                await session.commit()
        run.execution_profile = profile
        provenance = run.artifacts.get("baseline_provenance")
        set_approved_baseline_hashes(run, state.approved_baseline_hashes)
        if provenance:
            run.artifacts["baseline_provenance"] = provenance
        run.artifacts["execution_profile"] = profile
        self.emit(
            run,
            "execution_profile.changed",
            run_id,
            {"profile": profile, "hashes": state.approved_baseline_hashes, "plan_hash": state.approved_plan_hash},
        )
        self._attach_granted_specs(run)

    @staticmethod
    def _plan_fingerprint(run: RunState) -> str:
        """Same digest the PLAN gate records as the human-approved baseline.

        Reusing ``hash_artifact`` keeps ``approved_plan_hash`` comparable with
        ``approved_baseline_hashes["PLAN"]``; a separately formatted digest
        would never match.
        """
        plan = run.artifacts.get("plan")
        if not isinstance(plan, dict):
            return ""
        return hash_artifact(plan)

    def _active_grant_for(self, run: RunState, code: str) -> ExecutionGrant | None:
        for grant in reversed(self._grant_cache.get(run.id, [])):
            if grant.status == "active" and code in grant.task_codes:
                return grant
        return None

    async def _authoritative_execution_state(self, run_id: str) -> RunExecutionState | None:
        async with self.db_session() as session:
            return await RunExecutionStateRepo(session).get(run_id)

    def _validated_granted_spec(
        self,
        run: RunState,
        code: str,
        task: dict[str, Any],
        grant: ExecutionGrant,
    ) -> dict[str, Any]:
        """The server-produced spec must belong to this run/task/grant.

        A missing or corrupt spec is an explicit rejection: granted_v1 never
        falls back to the legacy agent, commit or merge path.
        """
        spec = task.get("granted_execution")
        if spec is None:
            raise GrantRejected(
                "granted_spec_missing",
                f"granted_v1 task {code} has no server execution spec",
                status_code=409,
            )
        if not isinstance(spec, dict) or not spec:
            raise GrantRejected(
                "granted_spec_invalid",
                f"granted_v1 task {code} has an invalid execution spec",
                status_code=409,
            )
        if str(spec.get("execution_profile") or "") != PROFILE_GRANTED:
            raise GrantRejected(
                "granted_spec_invalid",
                f"granted_v1 task {code} has an invalid execution spec",
                status_code=409,
            )
        if str(spec.get("task_code") or "") != code:
            raise GrantRejected(
                "grant_binding_mismatch",
                f"execution spec is bound to another task, not {code}",
                status_code=409,
            )
        spec_codes = spec.get("task_codes")
        if not isinstance(spec_codes, list) or code not in {str(item) for item in spec_codes}:
            raise GrantRejected(
                "grant_binding_mismatch",
                f"execution spec does not include task {code}",
                status_code=409,
            )
        if str(spec.get("grant_id") or "") not in {"", grant.grant_id} or grant.run_id != run.id:
            raise GrantRejected(
                "grant_binding_mismatch",
                f"execution spec is not bound to the active grant for {code}",
                status_code=409,
            )
        return spec

    async def _assert_plan_authority(self, run: RunState, spec: dict[str, Any]) -> None:
        """PLAN artifact, approved baselines, spec and SQLite must all agree."""
        plan = run.artifacts.get("plan")
        if not isinstance(plan, dict) or not plan:
            raise GrantRejected(
                "baseline_stale",
                "granted_v1 run has no PLAN artifact",
                status_code=409,
            )
        current = hash_artifact(plan)
        approved = run_approved_baseline_hashes(run)
        if str(approved.get("PLAN") or "") != current:
            raise GrantRejected(
                "baseline_stale",
                "PLAN artifact no longer matches the approved baseline",
                status_code=409,
            )
        materialized = str(run.artifacts.get("plan_materialized") or "")
        if materialized and materialized != current:
            raise GrantRejected(
                "baseline_stale",
                "materialized plan does not match the current PLAN artifact",
                status_code=409,
            )
        if str(spec.get("approved_plan_hash") or "") != current:
            raise GrantRejected(
                "baseline_stale",
                "materialized task spec has a different approved_plan_hash",
                status_code=409,
            )
        spec_hashes = spec.get("approved_baseline_hashes")
        if not isinstance(spec_hashes, dict) or str(spec_hashes.get("PLAN") or "") != current:
            raise GrantRejected(
                "baseline_stale",
                "materialized task spec has a stale PLAN baseline",
                status_code=409,
            )
        state = await self._authoritative_execution_state(run.id)
        if state is None or state.execution_profile != PROFILE_GRANTED:
            raise GrantRejected(
                "profile_unspecified",
                "run has no authoritative granted execution state",
                status_code=409,
            )
        if str(state.approved_plan_hash or "") != current:
            raise GrantRejected(
                "baseline_stale",
                "persisted approved_plan_hash does not match the current PLAN",
                status_code=409,
            )
        if str(state.approved_baseline_hashes.get("PLAN") or "") != current:
            raise GrantRejected(
                "baseline_stale",
                "persisted PLAN baseline does not match the current PLAN",
                status_code=409,
            )

    def _block_unless_isolated(self, run: RunState, task: dict[str, Any], code: str) -> dict[str, Any] | None:
        """F-06: granted execution needs a preflighted isolation backend.

        Returns a BLOCKED result (no state change, no worktree, no process) when
        the probe failed.  Production never reaches this while the safety flag
        is false; tests flip the flag in-process only.
        """
        preflight = preflight_isolation()
        if preflight.available:
            return None
        task["last_error"] = "isolation_preflight_failed"
        self.emit(
            run,
            "task.isolation_blocked",
            code,
            {"reason": preflight.reason, "backend": preflight.backend, "details": preflight.details},
        )
        return {
            "state": task["state"],
            "kind": "BLOCKED",
            "isolation_backend": preflight.backend,
            "reason": preflight.reason,
        }

    async def _authorize_granted_execution(
        self, run: RunState, code: str
    ) -> tuple[ExecutionGrant, dict[str, Any]]:
        """The single gate every real granted execution entry must pass.

        It runs before revision bumps, state transitions, worktrees and
        commands.  There is no fallback to "the latest grant regardless of
        status": revoked/consumed/stale grants and out-of-scope tasks fail
        closed.
        """
        profile = run_execution_profile(run)
        if profile != PROFILE_GRANTED:
            category = "profile_conflict" if profile == PROFILE_CONFLICT else "profile_unspecified"
            raise GrantRejected(category, "run execution profile is not usable", status_code=409)
        task = run.tasks.get(code)
        if task is None:
            raise GrantRejected(
                "grant_binding_mismatch",
                f"task {code} does not belong to run {run.id}",
                status_code=409,
            )
        grants = await self.grants_for_run(run.id)
        if not grants:
            raise GrantRejected(
                "grant_required",
                "granted_v1 run has no execution grant",
                status_code=403,
            )
        active = [
            grant
            for grant in grants
            if grant.status == "active" and grant.run_id == run.id and code in grant.task_codes
        ]
        if not active:
            covering = [
                grant for grant in grants if grant.run_id == run.id and code in grant.task_codes
            ]
            if not covering:
                raise GrantRejected(
                    "scope_mismatch",
                    f"task {code} is outside the approved grant scope",
                    status_code=409,
                )
            latest = covering[-1]
            if latest.status == "stale":
                raise GrantRejected("baseline_stale", "execution grant is stale", status_code=409)
            if latest.status in {"revoked", "consumed"}:
                raise GrantRejected(
                    f"grant_{latest.status}",
                    f"execution grant is {latest.status}",
                    status_code=409,
                )
            raise GrantRejected(
                "grant_not_active",
                f"execution grant is not active (status={latest.status})",
                status_code=409,
            )
        grant = active[-1]
        reason = grant_stale_reason(
            grant,
            approved_baseline_hashes=run_approved_baseline_hashes(run),
            requested_task_codes={code},
        )
        if reason is not None:
            category = "baseline_stale" if reason.startswith("baseline_changed:") else reason
            status_code = 403 if reason == "grant_required" else 409
            raise GrantRejected(category, reason, status_code=status_code)
        spec = self._validated_granted_spec(run, code, task, grant)
        await self._assert_plan_authority(run, spec)
        return grant, spec

    def _granted_spec_for(self, run: RunState, task: dict[str, Any], fingerprint: str) -> dict[str, Any]:
        card = TaskCard.model_validate(task["card"])
        grant = self._active_grant_for(run, str(task["code"]))
        command: list[str] = []
        for check in card.acceptance:
            command = [str(part) for part in check.cmd]
            break
        if not command:
            command = [str(part) for part in (self.profile.get("test_command") or ["python", "-m", "pytest", "-q"])]
        existing = task.get("granted_execution")
        spec: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
        spec.update(
            {
                "execution_profile": PROFILE_GRANTED,
                "approved_plan_hash": fingerprint,
                "approved_baseline_hashes": run_approved_baseline_hashes(run),
                "grant_id": grant.grant_id if grant is not None else "",
                "task_codes": list(grant.task_codes) if grant is not None else [str(task["code"])],
                "task_code": str(task["code"]),
                "write_set": list(card.write_set),
                "command": command,
                "tool_refs": list(grant.allowed_tool_refs) if grant is not None else [],
                "feature_branch": grant.feature_branch if grant is not None else "",
                "source": "server_materialize_tasks",
            }
        )
        spec.setdefault("writes", [])
        return spec

    def _attach_granted_specs(self, run: RunState) -> None:
        """Give every materialized task a server-produced execution spec.

        Legacy / unspecified runs never get one.  Existing writes/commands are
        preserved only as a compatibility detail; hash, scope and tool refs are
        always rebound from the current authoritative state.
        """
        if run_execution_profile(run) != PROFILE_GRANTED:
            for task in run.tasks.values():
                task.pop("granted_execution", None)
            return
        fingerprint = self._plan_fingerprint(run)
        for task in run.tasks.values():
            task["granted_execution"] = self._granted_spec_for(run, task, fingerprint)

    def _bind_grant_to_tasks(self, run: RunState, grant: ExecutionGrant) -> None:
        if run_execution_profile(run) != PROFILE_GRANTED:
            return
        fingerprint = self._plan_fingerprint(run)
        for code in grant.task_codes:
            task = run.tasks.get(code)
            if task is None:
                continue
            spec = self._granted_spec_for(run, task, fingerprint)
            spec.update(
                {
                    "grant_id": grant.grant_id,
                    "task_codes": list(grant.task_codes),
                    "tool_refs": list(grant.allowed_tool_refs),
                    "feature_branch": grant.feature_branch,
                    "approved_baseline_hashes": dict(grant.approved_baseline_hashes),
                }
            )
            task["granted_execution"] = spec

    async def enable_granted_execution(
        self,
        run_id: str,
        approved_baseline_hashes: dict[str, str],
        *,
        approved_plan_hash: str = "",
        allowed_tool_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Server-side enable path used by the HTTP endpoint only.

        A client cannot set ``legacy`` here; the route schema is
        ``Literal["granted_v1"]``.  Enabling does not make execution ready: the
        safety flag remains server-owned and false until F-05/F-06 land.

        The baseline must already exist as a human-approved record: this path
        never lets a caller invent hashes for a run that has none, and the plan
        hash always resolves to the recorded PLAN digest.
        """
        run = self.runs.get(run_id)
        if run is None:
            raise ValidationFailed("run not found")
        hashes = {str(key): str(value) for key, value in (approved_baseline_hashes or {}).items()}
        if not hashes:
            raise ValidationFailed("approved_baseline_hashes is required")
        current = run_approved_baseline_hashes(run)
        if not current:
            raise GrantRejected(
                "baseline_stale",
                "run has no human-approved baseline hashes yet",
                status_code=409,
            )
        if hashes != current:
            raise GrantRejected(
                "baseline_stale",
                "approved_baseline_hashes do not match the run baseline",
                status_code=409,
            )
        approved_plan = str(current.get("PLAN") or "")
        if not approved_plan:
            raise GrantRejected(
                "baseline_stale",
                "run has no human-approved PLAN baseline",
                status_code=409,
            )
        if approved_plan_hash and approved_plan_hash != approved_plan:
            raise ValidationFailed("approved_plan_hash does not match the approved plan")
        resolved_plan_hash = approved_plan
        await self.persist_run_execution_state(
            run_id,
            PROFILE_GRANTED,
            hashes,
            approved_plan_hash=resolved_plan_hash,
            allowed_tool_refs=allowed_tool_refs,
        )
        self._attach_granted_specs(run)
        return {
            "run_id": run_id,
            "execution_profile": PROFILE_GRANTED,
            "approved_baseline_hashes": hashes,
            "approved_plan_hash": resolved_plan_hash,
            "execution_safety_ready": self.execution_safety_ready,
        }

    async def _require_execution_authorization(self, run: RunState, action: str) -> None:
        """Unified decision shared by schedule/execute/task control/accept."""
        from app.execution.authorization import decide_execution

        discussion = None
        session_id = (run.artifacts or {}).get("discussion_session_id")
        if session_id:
            async with self.db_session() as session:
                try:
                    discussion = await DiscussionSessionStore(session).get(str(session_id))
                except Exception:  # noqa: BLE001
                    raise GrantRejected(
                        "cross_project_mismatch",
                        "run is linked to a discussion session that does not exist",
                        status_code=409,
                    ) from None
        decision = decide_execution(self, run, action, discussion=discussion)
        if not decision.allowed:
            raise GrantRejected(
                decision.error_category or "execution_not_authorized",
                decision.detail or "execution is not authorized",
                status_code=decision.status_code,
            )

    def _require_execution_safety(self, run: RunState, code: str = "") -> None:
        profile = run_execution_profile(run)
        if profile in (PROFILE_UNSPECIFIED, PROFILE_CONFLICT):
            category = "profile_conflict" if profile == PROFILE_CONFLICT else "profile_unspecified"
            raise GrantRejected(category, "run execution profile is not usable", status_code=409)
        if profile == PROFILE_GRANTED and not self.execution_safety_ready:
            if getattr(self, "simulated_executor", None) is not None:
                return
            # F-04 stops here on purpose: the legacy worker/auto-merge chain is
            # never reachable until F-05/F-06 install the real boundary.
            raise GrantRejected(
                "execution_safety_not_ready",
                "granted execution isolation and authorization are not ready",
                status_code=409,
            )

    def _grant_lock(self) -> asyncio.Lock:
        if self._grant_write_lock is None:
            self._grant_write_lock = asyncio.Lock()
        return self._grant_write_lock

    async def add_grant(self, grant: ExecutionGrant) -> None:
        async with self._grant_lock():
            async with self.db_session() as session:
                await GrantRepo(session).add(grant)
                run = self.runs.get(grant.run_id)
                if run is not None and run_execution_profile(run) == PROFILE_GRANTED:
                    # A grant is always created against the run's current
                    # baseline.  Keep the SERVER state row in step so a crash
                    # during a previous adoption cannot cause a false conflict
                    # after the new grant is active.
                    state_repo = RunExecutionStateRepo(session)
                    state = await state_repo.get(run.id)
                    hashes = run_approved_baseline_hashes(run)
                    if (
                        state is not None
                        and state.execution_profile == PROFILE_GRANTED
                        and state.approved_baseline_hashes != hashes
                    ):
                        await state_repo.upsert(
                            RunExecutionState(
                                run_id=run.id,
                                execution_profile=PROFILE_GRANTED,
                                approved_baseline_hashes=hashes,
                                approved_plan_hash=state.approved_plan_hash,
                                allowed_tool_refs=state.allowed_tool_refs,
                            )
                        )
                await session.commit()
        self._grant_cache.setdefault(grant.run_id, []).append(grant)
        run = self.runs.get(grant.run_id)
        if run is not None:
            self._bind_grant_to_tasks(run, grant)

    def _add_baseline_block(self, run: RunState) -> None:
        blocks = list(run.artifacts.get("workflow_blocks") or [])
        if "baseline_reapproval_required" not in blocks:
            blocks.append("baseline_reapproval_required")
            run.artifacts["workflow_blocks"] = blocks
            if not run.paused:
                run.paused = True
                run.artifacts["baseline_pause_owned"] = True

    def _clear_baseline_block(self, run: RunState) -> None:
        blocks = [
            item
            for item in (run.artifacts.get("workflow_blocks") or [])
            if item != "baseline_reapproval_required"
        ]
        run.artifacts["workflow_blocks"] = blocks
        if not blocks and run.artifacts.pop("baseline_pause_owned", False):
            run.paused = False

    def _create_candidate(
        self,
        run: RunState,
        documents: dict[str, Any],
        changed_keys: list[str],
        *,
        source_kind: str,
        source_gate_id: str = "",
        mode: str = "cr",
        affected: set[str] | None = None,
        rework_problem_id: str = "",
        prepared_tests: dict | None = None,
    ) -> dict[str, Any]:
        """Freeze an immutable candidate and supersede older pending ones."""
        from app.execution.baseline import hash_artifact

        seq = int(run.artifacts.get("candidate_seq") or 0) + 1
        run.artifacts["candidate_seq"] = seq
        key_map = {"spec": "SPEC", "design": "DESIGN", "plan": "PLAN"}
        docs = {
            key: copy.deepcopy(value)
            for key, value in documents.items()
            if key in key_map and value is not None
        }
        hashes = {key_map[key]: hash_artifact(value) for key, value in docs.items()}
        immutable = {
            "candidate_id": str(uuid.uuid4()),
            "candidate_revision": seq,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_kind": source_kind,
            "source_gate_id": source_gate_id,
            "project_id": run.project_id,
            "run_id": run.id,
            "session_id": run.artifacts.get("discussion_session_id"),
            "parent_approved_baseline_hashes": dict(run_approved_baseline_hashes(run)),
            "documents": docs,
            "hashes": hashes,
            "changed_keys": list(changed_keys),
            "mode": mode,
            "affected": sorted(affected or []),
            "approval_binding": _candidate_approval_binding(
                run, list(changed_keys), source_kind, mode
            ),
        }
        if prepared_tests:
            immutable["prepared_tests"] = copy.deepcopy(prepared_tests)
        candidate = {**immutable, "candidate_hash": hash_artifact(immutable), "status": "pending"}
        if rework_problem_id:
            # Non-hashed linkage metadata: it lets the rework problem find the
            # adopted candidate without changing the frozen candidate contract.
            candidate["rework_problem_id"] = str(rework_problem_id)
            run.artifacts.setdefault("rework_candidate_links", {})[str(rework_problem_id)] = candidate[
                "candidate_id"
            ]
        candidates = run.artifacts.setdefault("workflow_candidates", {})
        for old in candidates.values():
            if old.get("status") != "pending":
                continue
            old["status"] = "superseded"
            old["superseded_by"] = candidate["candidate_id"]
            for gate in run.gates:
                if gate.get("status") != "pending":
                    continue
                if (gate.get("payload") or {}).get("candidate_id") == old["candidate_id"]:
                    gate["status"] = "superseded"
                    gate["decision"] = {"superseded_by": candidate["candidate_id"]}
        candidates[candidate["candidate_id"]] = candidate
        run.artifacts["workflow_candidate"] = candidate["candidate_id"]
        self._add_baseline_block(run)
        self._gate(
            run,
            "PLAN基线确认",
            {
                "candidate": True,
                "candidate_id": candidate["candidate_id"],
                "candidate_hash": candidate["candidate_hash"],
                "changed_keys": list(changed_keys),
                "source_gate_id": source_gate_id,
                "approval_category": candidate["approval_binding"]["category"],
                "planning_version": candidate["approval_binding"]["planning_version"],
                "base_plan_version": candidate["approval_binding"]["base_plan_version"],
                "plan_version": candidate["approval_binding"]["candidate_plan_version"],
                "base_plan_hash": candidate["approval_binding"]["base_plan_hash"],
                "spec": docs.get("spec"),
                "design": docs.get("design"),
                "plan": docs.get("plan"),
            },
        )
        self._persist_snapshot(run)
        return candidate

    def _open_reapproval_gate(self, run: RunState, source_gate_id: str = "") -> dict[str, Any]:
        """Create an immutable candidate from current active artifacts + a gate."""
        from app.workflow.invalidation import baseline_drift

        keys = baseline_drift(run) or ["SPEC", "DESIGN", "PLAN"]
        documents = {
            "spec": run.artifacts.get("spec"),
            "design": run.artifacts.get("design"),
            "plan": run.artifacts.get("plan"),
        }
        docs = {key: value for key, value in documents.items() if value is not None}
        changed = [key for key in keys if key_map_letter(key) in docs]
        candidate = self._create_candidate(
            run, docs, changed or sorted(docs), source_kind="drift", source_gate_id=source_gate_id, mode="drift"
        )
        for gate in reversed(run.gates):
            if (gate.get("payload") or {}).get("candidate_id") == candidate["candidate_id"]:
                return gate
        raise ValidationFailed("candidate gate creation failed")

    def _record_gate_approval(self, run: RunState, gate: dict[str, Any], actor: str) -> None:
        """Append an immutable approval record bound to project/run/session."""
        record = {
            "kind": str(gate.get("kind") or ""),
            "gate_id": str(gate.get("id") or ""),
            "actor": actor,
            "at": str(gate.get("resolved_at") or ""),
            "project_id": run.project_id,
            "run_id": run.id,
            "session_id": run.artifacts.get("discussion_session_id"),
            "approved_baseline_hashes": dict(run_approved_baseline_hashes(run)),
        }
        run.artifacts.setdefault("approvals", []).append(record)

    def _record_approved_baseline(self, run: RunState, key: str, value: Any) -> str:
        run.artifacts["baseline_provenance"] = "approved"
        digest = write_approved_baseline_hash(run, key, value)
        self.emit(run, "baseline.hash", key, {"key": key, "sha256": digest})
        return digest

    async def _mark_grants_stale(self, run: RunState, reason: str) -> None:
        """Append-only: active grants become stale; rows are never deleted."""
        async with self._grant_lock():
            async with self.db_session() as session:
                repo = GrantRepo(session)
                changed = False
                for grant in await repo.list_for_run(run.id):
                    if grant.status == "active":
                        await repo.update_status(grant.grant_id, "stale")
                        changed = True
                if changed:
                    await session.commit()
        self._grant_cache[run.id] = await self.grants_for_run(run.id)

    async def _invalidate_if_drifted(self, run: RunState, reason: str = "approved baseline changed") -> list[str]:
        """Pause and archive when SPEC/DESIGN/PLAN no longer match approval."""
        from app.workflow.invalidation import baseline_drift, invalidation_record

        keys = baseline_drift(run)
        if not keys:
            return []
        records = run.artifacts.setdefault("workflow_invalidations", [])
        if records and records[-1].get("keys") == keys and run.paused:
            return keys
        records.append(invalidation_record(keys, reason))
        self._add_baseline_block(run)
        self.emit(run, "baseline.invalidated", run.id, {"keys": keys, "reason": reason})
        if not any(
            gate.get("kind") == "PLAN基线确认" and gate.get("status") == "pending" for gate in run.gates
        ):
            self._open_reapproval_gate(run)
        await self._mark_grants_stale(run, reason)
        self._persist_snapshot(run)
        return keys

    async def _sync_execution_state_hashes(self, run: RunState) -> None:
        """Persist the adopted baseline hashes after old grants were stale.

        Ordering is deliberate: snapshot is still the commit point.  Updating
        this row before the snapshot is safe because every active grant has
        already been marked stale; a failed snapshot leaves "old snapshot +
        stale grants" and restore can retry the adoption.
        """
        if run_execution_profile(run) != PROFILE_GRANTED:
            return
        hashes = run_approved_baseline_hashes(run)
        async with self._grant_lock():
            async with self.db_session() as session:
                state_repo = RunExecutionStateRepo(session)
                state = await state_repo.get(run.id)
                if (
                    state is not None
                    and state.execution_profile == PROFILE_GRANTED
                    and state.approved_baseline_hashes != hashes
                ):
                    await state_repo.upsert(
                        RunExecutionState(
                            run_id=run.id,
                            execution_profile=PROFILE_GRANTED,
                            approved_baseline_hashes=hashes,
                            approved_plan_hash=state.approved_plan_hash,
                            allowed_tool_refs=state.allowed_tool_refs,
                        )
                    )
                    await session.commit()

    async def _refresh_grant_statuses(self, run: RunState) -> None:
        """Mark only active grants whose baseline hashes actually changed."""
        if run_execution_profile(run) != "granted_v1":
            return
        hashes = run_approved_baseline_hashes(run)
        async with self._grant_lock():
            async with self.db_session() as session:
                repo = GrantRepo(session)
                changed = False
                for grant in await repo.list_for_run(run.id):
                    if grant.status != "active":
                        continue
                    updated = refresh_grant_status(grant, approved_baseline_hashes=hashes)
                    if updated.status != grant.status:
                        await repo.update_status(grant.grant_id, updated.status)
                        changed = True
                # Keep SQLite hashes current: a later restart must not see a false
                # SQLite/snapshot conflict after a human-approved baseline update.
                state_repo = RunExecutionStateRepo(session)
                state = await state_repo.get(run.id)
                if state is not None and state.execution_profile == PROFILE_GRANTED and state.approved_baseline_hashes != hashes:
                    await state_repo.upsert(
                        RunExecutionState(
                            run_id=run.id,
                            execution_profile=PROFILE_GRANTED,
                            approved_baseline_hashes=hashes,
                            approved_plan_hash=state.approved_plan_hash,
                            allowed_tool_refs=state.allowed_tool_refs,
                        )
                    )
                    changed = True
                if changed:
                    await session.commit()
        # A status refresh must keep the in-memory cache identical to SQLite.
        self._grant_cache[run.id] = await self.grants_for_run(run.id)

    async def grants_for_run(self, run_id: str) -> list[ExecutionGrant]:
        async with self.db_session() as session:
            return await GrantRepo(session).list_for_run(run_id)

    # --- Module acceptance / defects (P5) ---------------------------------------
    async def record_module_acceptance(
        self, run: RunState, payload: dict[str, Any], *, actor: str
    ) -> ModuleAcceptance:
        """Persist a human module acceptance; a rejection opens defects.

        This is deliberately a new path: the legacy whole-run ``accept()``,
        force-pass and takeover stay untouched and unavailable for granted runs.
        """
        data = ModuleAcceptanceCreate.model_validate(payload)
        async with self._run_locks.write_scope(run.id):
            async with self.db_session() as session:
                acceptance, defects = await record_acceptance(session, run, data, actor=actor)
                await session.commit()
            if acceptance.status == "rejected":
                for defect in defects:
                    self._mark_task_defect(run, defect.task_code, actor=actor, reason=defect.detail)
        return acceptance

    async def record_defect(self, run: RunState, payload: dict[str, Any], *, actor: str) -> DefectRecord:
        data = DefectCreate.model_validate(payload)
        async with self._run_locks.write_scope(run.id):
            async with self.db_session() as session:
                defect = await create_defect(session, run, data, actor=actor)
                await session.commit()
            self._mark_task_defect(run, defect.task_code, actor=actor, reason=defect.detail)
        return defect

    def _mark_task_defect(self, run: RunState, code: str, *, actor: str, reason: str) -> None:
        task = run.tasks.get(code)
        if task is None:
            return
        if can_transition(task["state"], "defect_found"):
            self._set_state(run, task, "defect_found", reason=reason, actor=actor)
        self._refresh_ready(run)

    @staticmethod
    def _is_retired_run(run: RunState) -> bool:
        """Historical DeepSeek-only runs remain readable but must not call a model again.

        The snapshot mode is left untouched; nothing is rewritten into DashScope/scripted.
        """
        return (run.artifacts.get("provenance") or {}).get("mode") == "deepseek"

    def _reject_retired(self, run: RunState) -> None:
        if self._is_retired_run(run):
            raise DeepSeekRetired()

    def _provenance(self) -> dict[str, Any]:
        """区分“计划/文档由谁生成”和“任务如何执行”，供页面与验收记录使用。"""
        provider = type(self.gateway.provider).__name__
        model = str(self.models.slots["flagship"].model)
        if provider == "ScriptedProvider":
            return {
                "generation": "preset",
                "generation_label": "预置测试输出（scripted）",
                "execution": "simulated",
                "execution_label": "模拟执行（预置工具调用）",
                "provider": provider,
            }
        if provider == "ReplayProvider":
            return {
                "generation": "replay",
                "generation_label": "回放输出（replay）",
                "execution": "simulated",
                "execution_label": "模拟执行（回放工具调用）",
                "provider": provider,
            }
        return {
            "generation": "model",
            "generation_label": f"真实模型生成（{model}）",
            "execution": "real_tool",
            "execution_label": "真实工具执行（模型驱动）",
            "provider": provider,
            "model": model,
        }

    def _gateway_for(self, run: RunState) -> Gateway:
        # Historical ``mode=deepseek`` snapshots are read-only. Never fall back to
        # DashScope or scripted here: the caller asked for a model this build no
        # longer ships, so reject before constructing any client or reading keys.
        self._reject_retired(run)
        return self.gateway

    def _active_import_run(self, project_id: str) -> RunState | None:
        for run in self.runs.values():
            if run.project_id == project_id and run.artifacts.get("design_input_status") == "importing":
                return run
        return None

    def _design_run_result(self, run: RunState, *, meta: Any | None = None, message: str = "") -> dict[str, Any]:
        raw = run.artifacts.get("design_input") or {}
        source = raw.get("source") or {}
        if meta is None:
            input_meta = {
                "kind": source.get("kind") or "text",
                "name": source.get("name") or "",
                "note": source.get("note") or "",
                "bytes": raw.get("bytes") or 0,
                "chars": raw.get("chars") or 0,
                "sha256": raw.get("sha256") or "",
            }
        else:
            input_meta = meta.model_dump() if hasattr(meta, "model_dump") else meta
        pending = next((g for g in run.gates if g.get("status") == "pending"), None)
        return {
            "run_id": run.id,
            "project_id": run.project_id,
            "status": run.artifacts.get("design_input_status") or "importing",
            "input": input_meta,
            "spec": run.artifacts.get("spec"),
            "design": run.artifacts.get("design"),
            "missing": list(run.artifacts.get("design_input_missing") or []),
            "errors": list(run.artifacts.get("design_input_errors") or []),
            "error_category": run.artifacts.get("design_input_error_category") or None,
            "checks": run.artifacts.get("design_input_checks") or {},
            "gate": pending,
            "provenance": run.artifacts.get("provenance") or {},
            "message": message or run.artifacts.get("design_input_message") or "",
        }

    def _import_writable(self, run: RunState, generation: int) -> bool:
        if run.status in {"terminated", "done"}:
            return False
        if run.artifacts.get("design_input_status") != "importing":
            return False
        return int(run.artifacts.get("design_input_generation") or 0) == generation

    def _fail_import(self, run: RunState, generation: int, message: str, *, category: str | None = None) -> None:
        if run.artifacts.get("design_input_status") != "importing":
            return
        if int(run.artifacts.get("design_input_generation") or 0) != generation:
            return
        run.artifacts["design_input_generation"] = generation + 1
        run.artifacts["design_input_status"] = "failed"
        run.artifacts["design_input_step"] = ""
        run.artifacts["design_input_message"] = message
        run.artifacts["design_input_errors"] = [message]
        if category:
            run.artifacts["design_input_error_category"] = category
        else:
            run.artifacts.pop("design_input_error_category", None)
        if run.status not in {"terminated", "done"}:
            run.status = "stopped"
        self.emit(run, "design_input.rejected", "", {"reason": message, "error_category": category}, "system")
        self._persist_snapshot(run)

    def _record_import_exception(self, run: RunState, exc: BaseException) -> None:
        """把未预期的整理异常写进运行目录，便于事后定位；不写回界面，避免泄露密钥。"""
        try:
            text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            settings = get_settings()
            for key in (settings.dashscope_api_key, settings.feedback_hash_key):
                if key:
                    text = text.replace(key, "[REDACTED]")
            folder = self.run_directory(run)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "import-error.txt").write_text(text, encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def _interrupt_stale_import(self, run: RunState) -> None:
        if run.artifacts.get("design_input_status") != "importing":
            return
        message = "整理在服务中断后停止，未自动续跑。可以修改后重新提交。"
        run.artifacts["design_input_status"] = "failed"
        run.artifacts["design_input_step"] = ""
        run.artifacts["design_input_message"] = message
        run.artifacts["design_input_errors"] = [message]
        run.artifacts["design_input_generation"] = int(run.artifacts.get("design_input_generation") or 0) + 1
        if run.status not in {"terminated", "done"}:
            run.status = "stopped"

    def _cancel_import_task(self, run_id: str) -> None:
        import_task = self._import_tasks.get(run_id)
        if import_task and not import_task.done():
            import_task.cancel()

    async def wait_design_import(self, run_id: str, timeout: float = 10.0) -> dict[str, Any]:
        import_task = self._import_tasks.get(run_id)
        if import_task is not None:
            await asyncio.wait_for(import_task, timeout=timeout)
        return self._design_run_result(self.runs[run_id])

    async def create_design_run(
        self,
        project_id: str,
        text: str,
        source: DesignSource,
        title: str = "",
        provider: str = "existing",
    ) -> dict[str, Any]:
        """从设计规格原文创建一次运行：尽快返回 run_id，后台整理 SPEC/DESIGN。

        不生成任务、不调度。校验失败时不写“已确认”的 SPEC/DESIGN，也不建关卡。
        """
        # Retired dedicated entry: reject before touching settings, disk, or network.
        if provider == "deepseek":
            raise DeepSeekRetired()
        errors = design_input_service.validate_input(text)
        if errors:
            raise ValidationFailed("；".join(errors))
        active = self._active_import_run(project_id)
        if active:
            raise ImportInProgress("该项目已有正在整理的设计规格，未启动新的导入", run_id=active.id)
        meta = design_input_service.measure_input(text, source)
        budget_error = design_input_service.model_budget_error(meta)
        rid = str(uuid.uuid4())
        run = RunState(
            id=rid,
            project_id=project_id,
            idea=title or source.name or "设计规格导入",
            limits=copy.deepcopy(self.limits),
        )
        # Design-spec runs are ordinary legacy runs until a server-side enable.
        run.execution_profile = PROFILE_LEGACY
        self.runs[rid] = run
        # 整理期间只标记当前阶段；SPEC 的历史推进必须等导入和检查成功。
        run.engine.current = "5"
        started = float(self.clock())
        timeout_s = float(getattr(self, "import_timeout_s", DEFAULT_IMPORT_TIMEOUT_S) or DEFAULT_IMPORT_TIMEOUT_S)
        run.artifacts["design_input"] = {
            "title": title,
            "source": source.model_dump(),
            "bytes": meta.bytes,
            "chars": meta.chars,
            "sha256": meta.sha256,
            "text": text,
        }
        run.artifacts["provenance"] = self._provenance()
        run.artifacts["design_input_status"] = "importing"
        run.artifacts["design_input_step"] = ""
        run.artifacts["design_input_started_at"] = _iso_utc(started)
        run.artifacts["design_input_deadline_at"] = _iso_utc(started + timeout_s)
        run.artifacts["design_input_generation"] = int(run.artifacts.get("design_input_generation") or 0) + 1
        run.artifacts["design_input_message"] = "正在整理设计规格"
        folder = self.run_directory(run)
        _atomic_write(folder / "design-input.txt", text)
        _atomic_write(
            folder / "design-input.json",
            json.dumps(
                {
                    "title": title,
                    "source": source.model_dump(),
                    "bytes": meta.bytes,
                    "chars": meta.chars,
                    "sha256": meta.sha256,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        self.emit(
            run,
            "design_input.received",
            "",
            {"source": source.model_dump(), "chars": meta.chars, "bytes": meta.bytes, "sha256": meta.sha256},
            "owner",
        )
        self._persist_snapshot(run)

        if budget_error:
            run.status = "stopped"
            run.artifacts["design_input_errors"] = [budget_error]
            run.artifacts["design_input_status"] = "needs_split"
            run.artifacts["design_input_message"] = budget_error
            self.emit(run, "design_input.rejected", "", {"reason": budget_error}, "system")
            self._persist_snapshot(run)
            return self._design_run_result(run, meta=meta, message=budget_error)

        generation = int(run.artifacts["design_input_generation"])
        import_task = asyncio.create_task(
            self._run_design_import(run, generation, text, title, source, meta, timeout_s),
            name=f"design-import-{run.id}",
        )
        self._import_tasks[run.id] = import_task
        import_task.add_done_callback(lambda _t, rid=run.id: self._import_tasks.pop(rid, None))
        return self._design_run_result(run, meta=meta, message="正在整理设计规格")

    async def _run_design_import(
        self,
        run: RunState,
        generation: int,
        text: str,
        title: str,
        source: DesignSource,
        meta: Any,
        timeout_s: float,
    ) -> None:
        watchdog = asyncio.create_task(self._import_watchdog(run, generation, timeout_s))
        try:
            await self._import_intakes(run, generation, text, title, source, meta)
        except asyncio.CancelledError:
            self._fail_import(run, generation, "整理已取消。供应商可能仍会计费。")
            raise
        except Exception as exc:  # noqa: BLE001
            category = classify_llm_error(exc)
            message = user_message_for_error(exc) or UNEXPECTED_IMPORT_FAILURE
            if category is None:
                self._record_import_exception(run, exc)
            self._fail_import(run, generation, message, category=category)
        finally:
            if self._import_writable(run, generation):
                self._fail_import(run, generation, "设计规格整理失败")
            watchdog.cancel()
            with suppress(asyncio.CancelledError):
                await watchdog

    async def _import_watchdog(self, run: RunState, generation: int, timeout_s: float) -> None:
        try:
            await asyncio.sleep(max(0.0, timeout_s))
        except asyncio.CancelledError:
            raise
        # Mark terminal first, then cancel the local import task. Provider may still bill.
        self._fail_import(
            run,
            generation,
            "设计规格整理超时。供应商可能仍会计费。",
            category="timeout",
        )
        self._cancel_import_task(run.id)

    async def _import_intakes(
        self,
        run: RunState,
        generation: int,
        text: str,
        title: str,
        source: DesignSource,
        meta: Any,
    ) -> None:
        if not self._import_writable(run, generation):
            return
        run.artifacts["design_input_step"] = "spec"
        self._persist_snapshot(run)
        try:
            with self._usage_scope(run):
                spec_intake = await design_input_service.intake_spec(
                    text, title, source, meta, gateway=self._gateway_for(run), registry=self.registry
                )
                if not self._import_writable(run, generation):
                    return
                run.artifacts["design_input_step"] = "design"
                self._persist_snapshot(run)
                design_intake = await design_input_service.intake_design(
                    text, title, source, meta, spec_intake, gateway=self._gateway_for(run), registry=self.registry
                )
            if not self._import_writable(run, generation):
                return
            self._commit_design_import(run, generation, spec_intake, design_intake, title, meta)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            category = classify_llm_error(exc)
            message = user_message_for_error(exc) or UNEXPECTED_IMPORT_FAILURE
            if category is None:
                self._record_import_exception(run, exc)
            self._fail_import(run, generation, message, category=category)
            return

    def _commit_design_import(
        self,
        run: RunState,
        generation: int,
        spec_intake: Any,
        design_intake: Any,
        title: str,
        meta: Any,
    ) -> None:
        if not self._import_writable(run, generation):
            return
        run.artifacts["spec"] = spec_intake.spec.model_dump()
        run.artifacts["design"] = design_intake.design.model_dump()
        run.artifacts.setdefault("issues", [])
        missing = design_input_service.merge_missing(spec_intake.missing, design_intake.missing)
        checks = design_input_service.cross_checks(
            spec_intake,
            design_intake,
            max_modules=int((run.limits.get("design") or {}).get("max_modules") or 10),
        )
        run.artifacts["design_input_missing"] = missing
        run.artifacts["design_input_checks"] = checks
        run.artifacts["design_input_notes"] = {
            "spec": spec_intake.notes,
            "design": design_intake.notes,
            "section_map": spec_intake.section_map + design_intake.section_map,
        }
        flat_errors = [f"SPEC: {e}" for e in checks["spec"]] + [f"DESIGN: {e}" for e in checks["design"]]
        run.artifacts["design_input_errors"] = flat_errors
        run.artifacts["design_input_step"] = ""
        run.artifacts["design_input_generation"] = generation + 1

        if missing or flat_errors:
            run.status = "stopped"
            category = "missing_fields" if missing else "invalid_structure"
            message = user_message_for_category(category) or (
                "设计规格缺少必要内容，未进入任务分解" if missing else "设计规格未通过结构检查，未进入任务分解"
            )
            run.artifacts["design_input_status"] = "needs_input"
            run.artifacts["design_input_message"] = message
            run.artifacts["design_input_error_category"] = category
            self.emit(
                run,
                "design_input.needs_input",
                "",
                {"missing": missing, "errors": flat_errors, "error_category": category},
                "system",
            )
            self._persist_snapshot(run)
            return

        # 外部文档整理成功后直接进入设计阶段，不走讨论/评审。
        run.engine.history.append({"from": "4", "event": "spec_confirmed", "to": "5"})
        run.artifacts["design_input_status"] = "awaiting_confirmation"
        run.artifacts["design_input_message"] = "设计规格已整理，等待确认"
        run.artifacts.pop("design_input_error_category", None)
        self._gate(
            run,
            "DESIGN基线确认",
            {
                "design": run.artifacts["design"],
                "spec": run.artifacts["spec"],
                "reviews": [],
                "imported": True,
                "source": run.artifacts["design_input"].get("source"),
                "title": title,
                "missing": [],
                "provenance": run.artifacts["provenance"],
            },
        )
        self.emit(run, "design_input.accepted", "", {"sha256": getattr(meta, "sha256", "")}, "system")
        self._persist_snapshot(run)

    def patch_limits(self, run: RunState, body: dict[str, Any], actor: str = "owner") -> dict[str, Any]:
        before = copy.deepcopy(run.limits)
        _deep_merge_limits(run.limits, body)
        self.emit(run, "system.limit_changed", "", {"before": before, "after": copy.deepcopy(run.limits)}, actor)
        self._persist_snapshot(run)
        return run.limits

    def _prepare_scripted(self) -> None:
        from app.llm.providers import ScriptedProvider
        from app.settings import get_settings

        provider = self.gateway.provider
        if not isinstance(provider, ScriptedProvider):
            return
        if get_settings().test3_scripted_fixture != "study-room":
            return
        if provider.queue:
            return
        from app.fixtures.study_room import scripted_full_queue

        provider.queue = list(scripted_full_queue())

    def _drain_gateway(self, run: RunState) -> None:
        gateway = self._gateway_for(run)
        while gateway.events:
            ev = gateway.events.pop(0)
            self.emit(run, ev.get("kind") or "llm.fallback", str(ev.get("slot") or ""), ev)

    def _emit_budget(self, run: RunState, task: dict[str, Any] | None = None) -> None:
        orch = run.limits.get("orchestrator") or {}
        info = check_budget(
            run.tokens_used,
            int(orch.get("run_token_budget") or 0),
            warn_ratio=float(orch.get("warn_ratio") or 0.8),
        )
        if info["warn"] and not run.artifacts.get("_budget_warned"):
            run.artifacts["_budget_warned"] = True
            self.emit(run, "budget.warn", "", info)
        if info["exceeded"]:
            run.paused = True
            self.emit(run, "budget.exceeded", "", info)
        if task is None:
            return
        limit = self.task_token_limit(run, task)
        tinfo = check_budget(int(task.get("tokens_used") or 0), limit, warn_ratio=float(orch.get("warn_ratio") or 0.8))
        if tinfo["exceeded"]:
            task["last_error"] = "token_budget"
            if can_transition(task["state"], "budget_or_stuck"):
                self._set_state(run, task, "budget_or_stuck", extra=tinfo)
            self.emit(run, "budget.exceeded", task["code"], tinfo)

    def _judge_patterns(self) -> dict[str, list[str]]:
        return {
            "empty": list(self.profile.get("empty_test_patterns") or []),
            "skip": list(self.profile.get("skip_all_patterns") or []),
        }

    def _whitelist(self) -> list[str]:
        return list(self.profile.get("whitelist_prefixes") or ["pytest", "python -m pytest", "python -m ruff", "ruff check"])

    def _forbidden(self) -> list[str]:
        return list(self.profile.get("forbidden_prefixes") or [])

    def _require_model(self, value: Any, expected: type, role: str) -> Any:
        if not isinstance(value, expected):
            raise AgentOutputError(f"{role} output type {type(value).__name__}, expected {expected.__name__}")
        return value

    async def _write_checked(
        self,
        run: RunState,
        role: str,
        inputs: dict[str, Any],
        check: Callable[[Any], list[str]],
        expected: type,
        *,
        max_rewrites: int = 2,
        design_attempt: int | None = None,
    ) -> tuple[Any, list[str]]:
        payload = dict(inputs)
        last_doc: Any = None
        errors: list[str] = []
        for attempt in range(max_rewrites + 1):
            if design_attempt is not None and not self._design_attempt_current(run, design_attempt):
                raise asyncio.CancelledError()
            doc = await call_agent(role, payload, registry=self.registry, gateway=self._gateway_for(run))
            if design_attempt is not None and not self._design_attempt_current(run, design_attempt):
                raise asyncio.CancelledError()
            self._require_model(doc, expected, role)
            last_doc = doc
            errors = check(doc)
            if not errors:
                return doc, []
            payload = {**inputs, "rewrite": {**(inputs.get("rewrite") or {}), "errors": errors, "attempt": attempt + 1}}
        return last_doc, errors

    def _max_rewrites(self, run: RunState, section: str) -> int:
        return int((run.limits.get(section) or {}).get("max_rewrites") or 2)

    async def start_idea(self, run: RunState) -> dict[str, Any]:
        with self._usage_scope(run):
            card = IdeaCard(raw=run.idea)
            check = await call_agent("idea_checker", {"idea_card": card.model_dump()}, registry=self.registry, gateway=self._gateway_for(run))
            self._require_model(check, IdeaCheck, "idea_checker")
            card.user, card.problem, card.needs_payer, card.payer = check.user, check.problem, check.needs_payer, check.payer
            if check.missing and not check.ok:
                return self._gate(run, "想法补充", {"missing": check.missing, "card": card.model_dump()})
            draft = await call_agent("pm_draft", {"idea_card": card.model_dump()}, registry=self.registry, gateway=self._gateway_for(run))
            self._require_model(draft, IdeaDraft, "pm_draft")
            card.approach = draft.approach
            card.features = draft.features
            run.artifacts["idea_card"] = card.model_dump()
            return self._gate(run, "初步做法确认", {"card": card.model_dump()})

    async def resolve_gate(
        self,
        run: RunState,
        gate_id: str,
        decision: str,
        payload: dict[str, Any],
        actor: str = "owner",
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        # A human decision can advance into PLAN / rewrite docs / spawn defects.
        # Reject retired DeepSeek-only runs before mutating any gate state.
        self._reject_retired(run)
        # 同一运行的关卡裁决串行化：并发重复点击只会有一条进入分支，
        # 后到者看到 gate 已裁决而返回 400，不会重复生成计划/任务。
        async with self._gate_lock_for(run):
            return await self._resolve_gate_locked(run, gate_id, decision, payload, actor, expected_revision)

    def _candidate_gate_binding(self, run: RunState, gate: dict[str, Any]) -> dict[str, Any] | None:
        """Return the frozen candidate bound to this gate, ``{}`` when invalid.

        Detection is intentionally fail-closed: a normal PLAN gate must not
        approve live artifacts while any candidate pointer/gate payload exists.
        """
        if gate.get("kind") != "PLAN基线确认":
            return None
        gate_payload = gate.get("payload") or {}
        pointer = run.artifacts.get("workflow_candidate")
        if not (gate_payload.get("candidate") or gate_payload.get("candidate_id") or pointer):
            return None
        candidate_id = str(gate_payload.get("candidate_id") or "")
        if not candidate_id:
            return {}
        candidate = (run.artifacts.get("workflow_candidates") or {}).get(candidate_id)
        return candidate if isinstance(candidate, dict) else {}

    def _validate_candidate_gate(
        self,
        run: RunState,
        gate: dict[str, Any],
        candidate: dict[str, Any],
        payload: dict[str, Any],
        expected_revision: int | None,
        *,
        approving: bool,
    ) -> None:
        """Validate bindings before any gate, revision or artifact mutation."""
        if expected_revision is None:
            raise ValidationFailed("expected_revision_required")
        if expected_revision != run.revision:
            raise RevisionConflict("revision mismatch")
        if not candidate:
            raise ValidationFailed("candidate_missing_regenerate")
        gate_payload = gate.get("payload") or {}
        if str(gate_payload.get("candidate_id") or "") != str(candidate.get("candidate_id") or ""):
            raise ValidationFailed("candidate_binding_mismatch")
        if candidate.get("status") != "pending":
            raise RevisionConflict("candidate_superseded")
        recomputed = candidate_digest(candidate)
        if recomputed != candidate.get("candidate_hash") or gate_payload.get(
            "candidate_hash"
        ) != candidate.get("candidate_hash"):
            raise ValidationFailed("candidate_hash_mismatch")
        if str(candidate.get("project_id")) != run.project_id or str(candidate.get("run_id")) != run.id:
            raise ValidationFailed("candidate_binding_mismatch")
        if candidate.get("session_id") and str(candidate.get("session_id")) != str(
            run.artifacts.get("discussion_session_id")
        ):
            raise ValidationFailed("candidate_binding_mismatch")
        frozen_parent = {
            str(key): str(value)
            for key, value in (candidate.get("parent_approved_baseline_hashes") or {}).items()
        }
        if frozen_parent != dict(run_approved_baseline_hashes(run)):
            raise RevisionConflict("candidate_baseline_mismatch")
        binding = candidate.get("approval_binding")
        if not isinstance(binding, dict):
            raise ValidationFailed("审批绑定缺失：计划审批缺少有效绑定")
        changed_keys = list(candidate.get("changed_keys") or [])
        expected_category = _classify_candidate_approval(
            changed_keys,
            str(candidate.get("source_kind") or ""),
            str(candidate.get("mode") or ""),
        )
        if binding.get("category") != expected_category:
            raise ValidationFailed("计划审批类别绑定不一致")
        gate_payload = gate.get("payload") or {}
        if gate_payload.get("approval_category") != binding.get("category"):
            raise ValidationFailed("计划关卡审批类别绑定不一致")
        planning_version = _run_planning_version(run)
        if (
            binding.get("planning_version") != planning_version
            or gate_payload.get("planning_version") != planning_version
        ):
            raise ValidationFailed("计划审批规划版本绑定不一致")
        current_version = _current_plan_approval_version(run)
        if (
            binding.get("base_plan_version") != current_version
            or gate_payload.get("base_plan_version") != current_version
        ):
            raise ValidationFailed("计划审批基础版本绑定不一致")
        candidate_plan_version = binding.get("candidate_plan_version")
        if candidate_plan_version != current_version + 1:
            raise ValidationFailed("计划审批候选版本绑定不一致")
        if gate_payload.get("plan_version") != candidate_plan_version:
            raise ValidationFailed("计划关卡计划版本绑定不一致")
        from app.execution.baseline import hash_artifact

        expected_base_hash = dict(run_approved_baseline_hashes(run)).get("PLAN")
        if not expected_base_hash:
            expected_base_hash = hash_artifact(run.artifacts.get("plan") or {})
        if (
            binding.get("base_plan_hash") != expected_base_hash
            or gate_payload.get("base_plan_hash") != expected_base_hash
        ):
            raise ValidationFailed("计划审批基础计划哈希绑定不一致")
        expected_doc_version = str(run.artifacts.get("baseline_PLAN") or "1.0")
        if str(binding.get("base_doc_version") or "") != expected_doc_version:
            raise ValidationFailed("计划审批基线文档版本绑定不一致")
        documents = candidate.get("documents") or {}
        hashes = candidate.get("hashes") or {}
        if expected_category == PLAN_APPROVAL_LOCAL_REWORK:
            if "plan" not in documents or not changed_keys or set(changed_keys) != {"PLAN"}:
                raise ValidationFailed("局部返修审批类别绑定缺少有效计划文档")
            if hashes.get("PLAN") != hash_artifact(documents.get("plan")):
                raise ValidationFailed("局部返修审批计划哈希绑定不一致")
        elif expected_category == PLAN_APPROVAL_BASELINE:
            if not changed_keys:
                raise ValidationFailed("基线重新审批类别绑定缺少变更文档")
            for key in changed_keys:
                doc_key = str(key).lower()
                if doc_key not in documents or doc_key not in {"spec", "design", "plan"}:
                    raise ValidationFailed(f"基线重新审批绑定缺少文档 {key}")
                if hashes.get(key) != hash_artifact(documents.get(doc_key)):
                    raise ValidationFailed(f"基线重新审批文档哈希绑定不一致 {key}")
        if "SPEC" in (candidate.get("changed_keys") or []):
            if approving and not (
                payload.get("acknowledge_spec_change") is True and str(payload.get("reason") or "").strip()
            ):
                raise ValidationFailed("spec_reapproval_required")

    def _candidate_decisions(self, run: RunState) -> list[dict[str, Any]]:
        return run.artifacts.setdefault("workflow_candidate_decisions", [])

    async def _resolve_candidate_gate(
        self,
        run: RunState,
        gate: dict[str, Any],
        candidate: dict[str, Any],
        decision: str,
        payload: dict[str, Any],
        actor: str,
        expected_revision: int | None,
    ) -> dict[str, Any]:
        approving = decision == "approve"
        # Adoption stages this run's audit events until the snapshot commits.
        # Serialize with task execution so unrelated events are not swallowed
        # into that buffer.
        async with self._run_locks.write_scope(run.id):
            self._validate_candidate_gate(
                run, gate, candidate, payload, expected_revision, approving=approving
            )
            if not approving:
                return await self._reject_candidate_gate(run, gate, candidate, payload, actor)
            recovery = run.artifacts.get("recovery_session") or {}
            if candidate.get("mode") == "task_revision" and recovery.get("baseline_hashes") == dict(run_approved_baseline_hashes(run)):
                from app.workflow.rework.failures import verify_recovered_run

                await verify_recovered_run(self, run, partial=True)
            return await self._adopt_candidate_gate(run, gate, candidate, payload, actor)

    async def _reject_candidate_gate(
        self,
        run: RunState,
        gate: dict[str, Any],
        candidate: dict[str, Any],
        payload: dict[str, Any],
        actor: str,
    ) -> dict[str, Any]:
        backup = self._mutation_backup(run)
        candidate_id = str(candidate.get("candidate_id") or "")
        at = datetime.now(timezone.utc).isoformat()
        reason = str(payload.get("reason") or "候选再确认驳回")
        try:
            with self._stage_audit(run) as staged:
                gate["status"] = "rejected"
                gate["decision"] = payload
                gate["resolved_by"] = actor
                gate["resolved_at"] = at
                run.pending_human = any(
                    item.get("status") == "pending" for item in run.gates
                )
                run.revision += 1
                candidate["status"] = "rejected"
                candidate["rejected_at"] = at
                candidate["rejected_by"] = actor
                candidate["rejected_gate_id"] = gate["id"]
                candidate["rejection_reason"] = reason
                candidate.setdefault("decisions", []).append(
                    {
                        "decision": "reject",
                        "gate_id": gate["id"],
                        "candidate_id": candidate_id,
                        "candidate_hash": candidate.get("candidate_hash"),
                        "actor": actor,
                        "reason": reason,
                        "at": at,
                    }
                )
                self._candidate_decisions(run).append(
                    {
                        "decision": "reject",
                        "candidate_id": candidate_id,
                        "candidate_hash": candidate.get("candidate_hash"),
                        "gate_id": gate["id"],
                        "actor": actor,
                        "reason": reason,
                        "at": at,
                    }
                )
                if run.artifacts.get("workflow_candidate") == candidate_id:
                    run.artifacts.pop("workflow_candidate", None)
                remaining = any(
                    item.get("status") == "pending"
                    for item in (run.artifacts.get("workflow_candidates") or {}).values()
                    if isinstance(item, dict)
                )
                if not remaining:
                    # Active artifacts never changed; only release the pause
                    # that this baseline reapproval owned.
                    self._clear_baseline_block(run)
                self.emit(run, "gate.resolved", gate["id"], {"decision": "reject", **payload}, actor)
                self._persist_snapshot(run)
        except Exception:
            self._restore_mutation_backup(run, backup)
            raise
        self._flush_audit(run, staged)
        return {"status": "rejected", "candidate_id": candidate_id, "stage": run.engine.current}

    async def _adopt_candidate_gate(
        self,
        run: RunState,
        gate: dict[str, Any],
        candidate: dict[str, Any],
        payload: dict[str, Any],
        actor: str,
    ) -> dict[str, Any]:
        """Validate/prepare, mark grants stale, then one authoritative snapshot."""
        candidate_id = str(candidate.get("candidate_id") or "")
        documents = copy.deepcopy(candidate.get("documents") or {})
        if not isinstance(documents, dict) or not documents:
            raise ValidationFailed("candidate_documents_missing")
        version = self._next_doc_version(run)
        kind_for = {"spec": "SPEC", "design": "DESIGN", "plan": "PLAN"}
        if any(key not in kind_for for key in documents):
            raise ValidationFailed("candidate_documents_invalid")
        hashes = {
            "SPEC": str((candidate.get("hashes") or {}).get("SPEC") or ""),
            "DESIGN": str((candidate.get("hashes") or {}).get("DESIGN") or ""),
            "PLAN": str((candidate.get("hashes") or {}).get("PLAN") or ""),
        }
        hashes = {key: value for key, value in hashes.items() if value}
        if set(hashes) != {kind_for[key] for key in documents}:
            raise ValidationFailed("candidate_hashes_incomplete")
        backup = self._mutation_backup(run)
        at = datetime.now(timezone.utc).isoformat()
        try:
            with self._stage_audit(run) as staged:
                gate["status"] = "approved"
                gate["decision"] = payload
                gate["resolved_by"] = actor
                gate["resolved_at"] = at
                run.pending_human = any(
                    item.get("status") == "pending" for item in run.gates
                )
                run.revision += 1
                for key, doc in documents.items():
                    kind = kind_for[key]
                    run.artifacts[key] = copy.deepcopy(doc)
                    run.artifacts[f"{key}_{version}"] = copy.deepcopy(doc)
                    run.artifacts[f"baseline_{kind}"] = version
                run.artifacts["baseline_provenance"] = "approved"
                for key, digest in hashes.items():
                    store_approved_baseline_hash(run, key, digest)
                    self.emit(run, "baseline.hash", key, {"key": key, "sha256": digest})
                self._freeze(run, "PLAN")
                self._record_gate_approval(run, gate, actor)
                candidate["status"] = "adopted"
                candidate["adopted_at"] = at
                candidate["adopted_gate_id"] = gate["id"]
                candidate.setdefault("decisions", []).append(
                    {
                        "decision": "approve",
                        "gate_id": gate["id"],
                        "candidate_id": candidate_id,
                        "candidate_hash": candidate.get("candidate_hash"),
                        "actor": actor,
                        "at": at,
                    }
                )
                self._candidate_decisions(run).append(
                    {
                        "decision": "approve",
                        "candidate_id": candidate_id,
                        "candidate_hash": candidate.get("candidate_hash"),
                        "gate_id": gate["id"],
                        "actor": actor,
                        "at": at,
                    }
                )
                run.artifacts.setdefault("workflow_adopted_candidates", []).append(
                    copy.deepcopy(candidate)
                )
                if run.artifacts.get("workflow_candidate") == candidate_id:
                    run.artifacts.pop("workflow_candidate", None)
                self._clear_baseline_block(run)
                if candidate.get("mode") == "replan":
                    for task in run.tasks.values():
                        if task["state"] not in {"done", "skipped", "cancelled"} and can_transition(
                            task["state"], "cancel"
                        ):
                            self._set_state(run, task, "cancel")
                    if "plan" in documents:
                        run.artifacts["plan"] = copy.deepcopy(documents["plan"])
                    self._materialize_tasks(run)
                else:
                    self._sync_affected_task_cards(run, set(candidate.get("affected") or []))
                    if candidate.get("mode") == "task_revision":
                        from app.workflow.rework.task_revision import carry_unchanged_credits

                        carry_unchanged_credits(run, backup["artifacts"]["plan"], run.artifacts["plan"],
                                                confirmed=payload.get("carry_task_credits") is True)
                        run.artifacts["plan_materialized"] = hashes["PLAN"]
                        for code in set(run.tasks) - set(backup["tasks"]):
                            for source in run.tasks[code]["card"]["sources"]:
                                run.trace.link(source, code, "spec_item → task")
                        for code in candidate.get("affected") or []:
                            task = run.tasks.get(code) or {}
                            request = task.pop("revision_request", None)
                            if request:
                                task.setdefault("revision_request_history", []).append({**request, "candidate_id": candidate["candidate_id"]})
                    if candidate.get("mode") in {"dependency_repair", "task_revision"}:
                        # Keep attempts, tokens, assignments and unchanged done
                        # outputs. Only the approved cards are replaced.
                        for code in candidate.get("affected") or []:
                            task = run.tasks.get(code)
                            if task and task["state"] == "done":
                                self._set_state(run, task, "change_impact", reason="批准的任务计划改变，需重新验证")
                        self._refresh_ready(run)
                # Old grants are permanently stale once a new baseline is
                # adopted.  This SQLite write precedes the snapshot commit so a
                # crash can only leave "old baseline + stale grant", never
                # "new baseline + active old grant".
                await self._mark_grants_stale(run, "baseline_candidate_adopted")
                await self._sync_execution_state_hashes(run)
                candidate_binding = candidate.get("approval_binding") or {}
                approved_plan_version = candidate_binding.get("candidate_plan_version")
                if (
                    isinstance(approved_plan_version, int)
                    and not isinstance(approved_plan_version, bool)
                    and approved_plan_version > 0
                ):
                    run.artifacts["plan_approval_version"] = approved_plan_version
                self._persist_snapshot(run)
        except Exception:
            self._restore_mutation_backup(run, backup)
            raise
        self._flush_audit(run, staged)
        return {"status": "adopted", "candidate_id": candidate_id, "stage": run.engine.current}

    async def _validate_design_gate_approval(
        self, run: RunState, gate: dict[str, Any]
    ) -> None:
        gate_payload = gate.get("payload") or {}
        design = run.artifacts.get("design")
        if not isinstance(design, dict) or not design:
            raise ValidationFailed("设计规格尚未生成，不能确认")
        try:
            design_doc = DesignDoc.model_validate(design)
            spec_doc = SpecDoc.model_validate(run.artifacts.get("spec") or {})
            issues = [
                Issue.model_validate(item)
                for item in (run.artifacts.get("issues") or [])
            ]
        except Exception as exc:  # noqa: BLE001
            raise ValidationFailed(f"设计规格结构无效，不能确认: {exc}") from exc
        errors, diagnostics = self._design_validate(
            run, spec_doc, issues, design_doc
        )
        if errors:
            run.artifacts["design_diagnostics"] = copy.deepcopy(diagnostics)
            run.artifacts["design_errors"] = errors
            raise ValidationFailed(
                "设计规格未通过程序检查，不能确认: " + "；".join(errors[:3])
            )
        if (
            isinstance(gate_payload.get("design"), dict)
            and gate_payload.get("design") != design
        ):
            raise ValidationFailed("设计关卡对象与当前设计版本不一致")
        if gate_payload.get("design_sha256") and gate_payload[
            "design_sha256"
        ] != hash_artifact(design):
            raise ValidationFailed("设计版本摘要不一致")
        if gate_payload.get("attempt") is not None and int(
            gate_payload.get("attempt") or 0
        ) != int(run.artifacts.get("design_attempt") or 0):
            raise ValidationFailed("设计尝试代次已变化，请使用最新设计版本")
        discussion_id = run.artifacts.get("discussion_session_id")
        approved_decision = run.artifacts.get("approved_decision_sha256")
        approved_scope = run.artifacts.get("approved_scope_version")
        if discussion_id and (approved_decision or approved_scope is not None):
            async with self.db_session() as session:
                try:
                    record = await DiscussionSessionStore(session).get(
                        discussion_id
                    )
                except Exception as exc:  # noqa: BLE001
                    raise ValidationFailed(
                        "运行绑定的讨论会话不存在，不能确认设计"
                    ) from exc
            if record.status != "approved" or record.decision_package is None:
                raise ValidationFailed("需求规格尚未批准，不能确认设计")
            if approved_decision and record.decision_package.sha256 != approved_decision:
                raise ValidationFailed("已批准需求已变化，请重新生成设计")
            if (
                approved_scope is not None
                and record.adopted_scope_version != approved_scope
            ):
                raise ValidationFailed("需求边界版本已变化，请重新生成设计")
        imported = bool(
            run.artifacts.get("design_input") or gate_payload.get("imported")
        )
        if not imported:
            reviews = run.artifacts.get("design_reviews") or []
            gate_reviews = gate_payload.get("reviews")
            if not isinstance(gate_reviews, list) or gate_reviews != reviews:
                raise ValidationFailed("设计评审对象与当前设计版本不一致")
            if len(reviews) < 2:
                raise ValidationFailed("设计双评审缺少有效评审票，不能确认")
            try:
                sheets = [ReviewSheet.model_validate(item) for item in reviews]
            except Exception as exc:  # noqa: BLE001
                raise ValidationFailed(f"设计评审结果格式无效: {exc}") from exc
            roles = {
                str(item.get("role") or "")
                for item in reviews
                if isinstance(item, dict) and item.get("role")
            }
            if roles and roles != {"review_arch", "review_quality"}:
                raise ValidationFailed(
                    "必须包含架构评审与质量评审两张独立评审票"
                )
            if len({sheet.reviewer for sheet in sheets}) < 2 and not roles:
                raise ValidationFailed("两位独立评委必须分别记录")
            if not review_pass(sheets) or run.artifacts.get(
                "design_review_pass"
            ) is not True:
                raise ValidationFailed("设计双评审未通过，不能确认")
        if (
            run.artifacts.get("approved_specification_sha256")
            and run.artifacts.get("approved_specification")
            and hashlib.sha256(
                str(run.artifacts["approved_specification"]).encode("utf-8")
            ).hexdigest()
            != run.artifacts["approved_specification_sha256"]
        ):
            raise ValidationFailed("批准需求正文摘要不一致，请重新生成设计")

    async def _resolve_gate_locked(
        self,
        run: RunState,
        gate_id: str,
        decision: str,
        payload: dict[str, Any],
        actor: str = "owner",
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        gate = next(g for g in run.gates if g["id"] == gate_id)
        if gate.get("status") == "superseded":
            raise RevisionConflict("candidate_superseded")
        if gate["status"] != "pending":
            raise ValidationFailed("关卡已裁决，不能重复推进")
        if expected_revision is not None and expected_revision != run.revision:
            raise RevisionConflict("revision mismatch")
        freeze_action = str((payload or {}).get("freeze_action") or "")
        if (
            decision == "approve"
            and gate.get("kind") in {"PLAN基线确认", "文档检查失败"}
            and freeze_action in {"restore_environment", "replan_current_config", "pause_project"}
        ):
            from app.discussion import planning_v2

            if freeze_action == "pause_project":
                run.paused = True
                self._generations.bump(run.id)
                state = (run.artifacts or {}).get("planning_v2")
                if isinstance(state, dict):
                    planning_v2._save_progress(self, run, state)
                else:
                    self._persist_snapshot(run)
                self.emit(run, "control.pause", "", {"status": run.status, "paused": True}, actor)
                return {
                    "status": "paused",
                    "kind": gate.get("kind"),
                    "gate_id": gate_id,
                    "stage": run.engine.current,
                }
            if freeze_action == "restore_environment":
                await planning_v2.restore_freeze_environment(self, run, gate)
                run.paused = False
            elif freeze_action == "replan_current_config":
                gate["status"] = "superseded"
                gate["decision"] = {
                    "freeze_action": freeze_action,
                    "reason": "冻结输入变化，按当前配置重新规划",
                }
                gate["resolved_by"] = actor
                gate["resolved_at"] = datetime.now(timezone.utc).isoformat()
                run.pending_human = False
                run.revision += 1
                self.emit(
                    run,
                    "gate.resolved",
                    gate_id,
                    {"decision": "superseded", "freeze_action": freeze_action},
                    actor,
                )
                run.artifacts["plan_rewrite"] = {
                    "reason": "冻结输入变化，按当前配置重新规划",
                    "errors": [],
                    "replan_current_config": True,
                }
                self._persist_snapshot(run)
                return await self.run_plan(run)
        if gate.get("kind") == "DESIGN基线确认" and decision == "approve":
            await self._validate_design_gate_approval(run, gate)
        candidate = self._candidate_gate_binding(run, gate)
        if (gate.get("kind") == "重排提案" and decision == "approve"
                and (gate.get("payload") or {}).get("local_revision_required")):
            raise ValidationFailed("请在“执行→退回与返工”审查局部修订候选，再批准新计划；不能直接全量重排")
        if candidate is None and gate.get("kind") == "PLAN基线确认" and decision == "approve":
            from app.discussion import planning_v2

            await planning_v2.validate_plan_gate_context(self, run, gate)
            planning_v2.validate_plan_gate_for_approval(run, gate)
        if candidate is not None:
            # Candidate gates have their own approve/reject dispatch.  In
            # particular, a rejection must never fall through to run_plan().
            return await self._resolve_candidate_gate(
                run, gate, candidate, decision, payload, actor, expected_revision
            )
        gate["status"] = "approved" if decision == "approve" else "rejected"
        gate["decision"] = payload
        gate["resolved_by"] = actor
        gate["resolved_at"] = datetime.now(timezone.utc).isoformat()
        run.pending_human = False
        run.revision += 1
        self.emit(run, "gate.resolved", gate_id, {"decision": decision, **payload}, actor)
        kind = gate["kind"]
        if kind == "想法补充":
            run.engine.supplements += 1
            extra = payload.get("text") or ""
            run.idea = run.idea + " " + extra
            return await self.start_idea(run)
        if kind == "初步做法确认":
            if decision != "approve":
                return await self.start_idea(run)
            self._record_approved_baseline(
                run, "REQUIREMENT", {"idea": run.idea, "idea_card": run.artifacts.get("idea_card") or {}}
            )
            await self._refresh_grant_statuses(run)
            run.engine.apply("idea_confirmed")
            return await self.run_discussion_step(run)
        if kind == "争议清单查看与裁决":
            if decision != "approve":
                return self._gate(
                    run,
                    "争议清单查看与裁决",
                    {
                        "issues": run.artifacts.get("issues") or [],
                        "reopen": True,
                        "reason": payload.get("reason") or "驳回",
                    },
                )
            self._apply_verdicts(run, payload.get("verdicts") or [])
            run.engine.apply("discussion_viewed")
            return await self.run_proposal(run)
        if kind == "评审确认":
            return await self.after_review_gate(run, decision, payload)
        if kind == "SPEC基线确认":
            if decision != "approve":
                run.artifacts["spec_rewrite"] = {"reason": payload.get("reason") or "驳回", "errors": ["人工驳回"]}
                return await self.run_spec(run)
            self._record_approved_baseline(run, "SPEC", run.artifacts.get("spec") or {})
            await self._refresh_grant_statuses(run)
            self._freeze(run, "SPEC")
            self._record_gate_approval(run, gate, actor)
            run.engine.apply("spec_confirmed")
            return await self.run_design(run)
        if kind == "DESIGN基线确认":
            if decision != "approve":
                if run.artifacts.get("design_input"):
                    run.status = "stopped"
                    run.pending_human = False
                    self.emit(run, "design_input.rejected", gate_id, {"reason": payload.get("reason") or "人工驳回"})
                    return {
                        "status": "rejected",
                        "stage": run.engine.current,
                        "hint": "请修改设计规格原文后重新创建运行；导入运行不做原地改写。",
                    }
                rewrite_payload = {
                    "reason": payload.get("reason") or "驳回",
                    "errors": ["人工驳回"],
                }
                if isinstance(run.artifacts.get("design"), dict):
                    rewrite_payload["previous_design"] = copy.deepcopy(
                        run.artifacts["design"]
                    )
                run.artifacts["design_rewrite"] = rewrite_payload
                discussion_id = run.artifacts.get("discussion_session_id")
                if discussion_id:
                    async with self.db_session() as session:
                        record = await DiscussionSessionStore(session).get(discussion_id)
                    run_id, _ = await discussion_planning.prepare_design_run(bench=self, record=record, retry=True)
                    return {
                        "status": "running",
                        "stage": "5",
                        "run_id": run_id,
                        "attempt": int(run.artifacts.get("design_attempt") or 0),
                    }
                return await self.run_design(run)
            self._record_approved_baseline(run, "DESIGN", run.artifacts.get("design") or {})
            await self._refresh_grant_statuses(run)
            self._freeze(run, "DESIGN")
            self._record_gate_approval(run, gate, actor)
            if run.artifacts.get("design_input"):
                run.artifacts["design_input_status"] = "design_confirmed"
            run.engine.apply("design_confirmed")
            return await self.run_plan(run)
        if kind == "PLAN基线确认":
            if decision != "approve":
                run.artifacts["plan_rewrite"] = {"reason": payload.get("reason") or "驳回", "errors": ["人工驳回"]}
                if (run.artifacts.get("planning_v2") or {}).get("planning_version") == 2:
                    run.artifacts.pop("plan", None)
                return await self.run_plan(run)
            if run.artifacts.get("discussion_session_id") and not any(
                g.get("kind") == "DESIGN基线确认" for g in run.gates
            ):
                # 兼容旧讨论运行：它们没有 DESIGN 关卡，DESIGN 随 PLAN 一并定版。
                # 新讨论运行必须先批准 DESIGN 基线，这里不再搭车冻结。
                self._record_approved_baseline(run, "DESIGN", run.artifacts["design"])
                self._freeze(run, "DESIGN")
            self._record_approved_baseline(run, "PLAN", run.artifacts.get("plan") or {})
            payload_plan_version = (gate.get("payload") or {}).get("plan_version")
            existing_plan_version = run.artifacts.get("plan_approval_version")
            if (
                isinstance(payload_plan_version, int)
                and not isinstance(payload_plan_version, bool)
                and payload_plan_version > 0
            ):
                run.artifacts["plan_approval_version"] = payload_plan_version
            elif not (
                isinstance(existing_plan_version, int)
                and not isinstance(existing_plan_version, bool)
                and existing_plan_version > 0
            ):
                run.artifacts["plan_approval_version"] = 1
            await self._refresh_grant_statuses(run)
            self._freeze(run, "PLAN")
            self._record_gate_approval(run, gate, actor)
            if run.artifacts.get("design_input"):
                run.artifacts["design_input_status"] = "plan_confirmed"
            run.engine.apply("plan_confirmed")
            self._materialize_tasks(run)
            return {"status": "executing", "stage": run.engine.current}
        if kind == "验收确认":
            return self._resolve_acceptance(run, decision, payload, gate)
        if kind == "文档检查失败":
            if decision != "approve":
                return {"status": "rejected", "kind": kind}
            retry = str((gate.get("payload") or {}).get("retry") or "")
            errors = list((gate.get("payload") or {}).get("errors") or [])
            if retry == "proposal":
                return await self.run_proposal(run)
            if retry == "spec":
                run.artifacts["spec_rewrite"] = {"reason": payload.get("reason") or "文档检查失败", "errors": errors}
                return await self.run_spec(run)
            if retry == "design":
                run.artifacts["design_rewrite"] = {"reason": payload.get("reason") or "文档检查失败", "errors": errors}
                return await self.run_design(run)
            if retry == "plan":
                run.artifacts["plan_rewrite"] = {
                    "reason": payload.get("reason") or "文档检查失败",
                    "errors": errors,
                    "retry_after_failure": True,
                }
                return await self.run_plan(run)
            return {"status": "rejected", "kind": kind}
        if kind == "重排提案":
            if decision != "approve":
                return {"status": "rejected", "kind": kind}
            return await self._apply_replan(run, payload)
        if kind == "反馈分流确认":
            return {"status": "routed"}
        if kind == "变更决定":
            body = dict(payload)
            cr_payload = (gate.get("payload") or {}).get("cr") or {}
            if not body.get("code"):
                body["code"] = cr_payload.get("code")
            if decision != "approve":
                body["decision"] = "驳回"
            elif not body.get("decision"):
                body["decision"] = "批准"
            return await self.decide_cr(run, body)
        return {"status": gate["status"]}

    def _resolve_acceptance(self, run: RunState, decision: str, payload: dict[str, Any], gate: dict[str, Any]) -> dict[str, Any]:
        passed = bool((gate.get("payload") or {}).get("pass"))
        reason = str(payload.get("reason") or "").strip()
        if decision != "approve":
            return {"status": "rejected", "pass": passed}
        if not passed and not reason:
            gate["status"] = "pending"
            run.pending_human = True
            raise ValidationFailed("验收未通过，人工确认必须写理由")
        run.engine.apply("acceptance_confirmed")
        self._freeze(run, "BUILD")
        self._export_release(run)
        run.status = "done"
        self._persist_snapshot(run)
        return {
            "status": "done",
            "pass": passed,
            "manual": (not passed),
            "reason": reason,
            "release": run.artifacts.get("release_dir"),
            "tag": run.artifacts.get("build_tag"),
        }

    def _export_release(self, run: RunState) -> Path:
        repo = self.run_directory(run) / "repo"
        dest = self.run_directory(run) / "release"
        dest.mkdir(parents=True, exist_ok=True)
        version = str(run.artifacts.get("baseline_BUILD") or "1.0")
        simulated = getattr(self, "simulated_executor", None) is not None
        if simulated:
            run.artifacts["build_tag"] = f"simulated-build-{version}"
        elif (repo / ".git").exists():
            try:
                run.artifacts["build_tag"] = tag_build(repo, version)
            except RuntimeError:
                run.artifacts["build_tag"] = f"build-{version}"
            code_dir = dest / "code"
            if code_dir.exists():
                shutil.rmtree(code_dir)
            shutil.copytree(repo, code_dir, ignore=shutil.ignore_patterns(".git"))
        for name, key in (("SPEC.json", "spec"), ("DESIGN.json", "design"), ("PLAN.json", "plan"), ("acceptance.json", "acceptance")):
            (dest / name).write_text(json.dumps(run.artifacts.get(key) or {}, ensure_ascii=False, indent=2), encoding="utf-8")
        (dest / "trace.json").write_text(json.dumps(run.trace.matrix(), ensure_ascii=False, indent=2), encoding="utf-8")
        (dest / "RUN_SOURCE.json").write_text(
            json.dumps(run.artifacts.get("provenance") or {}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        run.artifacts["release_dir"] = str(dest)
        return dest

    async def run_discussion_step(
        self,
        run: RunState,
        *,
        reopen: bool = False,
        review_opinions: list[Any] | None = None,
        prev_issues: list[Issue] | None = None,
    ) -> dict[str, Any]:
        card = IdeaCard.model_validate(run.artifacts["idea_card"])
        with self._usage_scope(run):
            result = await run_discussion(
                card,
                registry=self.registry,
                gateway=self._gateway_for(run),
                ids=run.ids,
                reopen=reopen,
                review_opinions=review_opinions,
                prev_issues=prev_issues,
                max_utterances=int((run.limits.get("discussion") or self.limits["discussion"])["max_utterances"]),
            )
        run.artifacts["questions"] = [q.model_dump() for q in result["questions"]]
        run.artifacts["merge_rows"] = [r.model_dump() for r in result["merge_rows"]]
        run.artifacts["utterances"] = [u.model_dump() for u in result["utterances"]]
        run.artifacts["issues"] = [i.model_dump() for i in result["issues"]]
        for u in result["utterances"]:
            self.emit(run, "discussion.message", str(u.seq), {"role": u.role, "rule": u.rule})
        if result["status_overrides"]:
            self.emit(run, "discussion.status_overridden", "", {"items": result["status_overrides"]})
        return self._gate(run, "争议清单查看与裁决", {"issues": run.artifacts["issues"], "reopen": reopen})

    async def run_proposal(self, run: RunState) -> dict[str, Any]:
        with self._usage_scope(run):
            issues = [Issue.model_validate(i) for i in run.artifacts["issues"]]
            idea = run.artifacts["idea_card"]
            doc, errors = await self._write_checked(
                run,
                "proposal_writer",
                {"idea_card": idea, "issue_list": [i.model_dump() for i in issues]},
                lambda item: check_proposal(item, issues, capacity=int((run.limits.get("plan") or {})["capacity_points"])),
                ProposalDoc,
                max_rewrites=self._max_rewrites(run, "spec"),
            )
            run.artifacts["proposal"] = doc.model_dump()
            run.artifacts["proposal_errors"] = errors
            if errors:
                return self._doc_check_failed(run, retry="proposal", errors=errors)
            run.engine.apply("proposal_checked")
            return await self.run_review(run)

    async def run_review(self, run: RunState) -> dict[str, Any]:
        with self._usage_scope(run):
            sheets: list[ReviewSheet] = []
            for role in ("review_user", "review_dev", "review_qa", "review_expert"):
                sheet = await call_agent(
                    role,
                    {"idea_card": run.artifacts["idea_card"], "proposal": run.artifacts["proposal"]},
                    registry=self.registry,
                    gateway=self._gateway_for(run),
                )
                self._require_model(sheet, ReviewSheet, role)
                for op in sheet.opinions:
                    if not op.code:
                        op.code = run.ids.next("R")
                sheets.append(sheet)
            run.artifacts["reviews"] = [s.model_dump() for s in sheets]
            run.artifacts["review_pass"] = review_pass(sheets)
            return self._gate(run, "评审确认", {"pass": run.artifacts["review_pass"], "reviews": run.artifacts["reviews"]})

    async def after_review_gate(self, run: RunState, decision: str, payload: dict[str, Any]) -> dict[str, Any]:
        sheets = [ReviewSheet.model_validate(s) for s in run.artifacts["reviews"]]
        opinions = [op for s in sheets for op in s.opinions]
        passed = bool(run.artifacts["review_pass"])
        if decision == "override":
            passed = payload.get("pass", passed)
            self.emit(run, "review.overridden", "", {"reason": payload.get("reason", "")}, "owner")
        if passed and decision in {"approve", "override"}:
            run.engine.apply("review_confirmed")
            return await self.run_spec(run)
        route = payload.get("route") or route_review(opinions, returns=run.engine.returns, max_returns=int((run.limits.get("rework") or {})["max_returns"]))
        if route == "步骤1":
            run.engine.apply("review_to_discussion")
            if run.engine.current == "stopped":
                return {"status": "stopped", "reason": "退回超过 2 次"}
            prev = [Issue.model_validate(i) for i in run.artifacts["issues"]]
            disputed = [op for op in opinions if op.kind == "争议类"] or opinions
            return await self.run_discussion_step(run, reopen=True, review_opinions=disputed, prev_issues=prev)
        if route == "步骤2":
            run.engine.apply("review_to_proposal")
            if run.engine.current == "stopped":
                return {"status": "stopped", "reason": "退回超过 2 次"}
            return await self.run_proposal(run)
        if route == "我决定" and payload.get("accept_risk"):
            run.engine.apply("review_accept_risk")
            return await self.run_spec(run)
        run.engine.apply("review_stop")
        return {"status": "stopped", "reason": "只有验证类意见，先做真人验证"}

    async def run_spec(self, run: RunState) -> dict[str, Any]:
        with self._usage_scope(run):
            issues = [Issue.model_validate(i) for i in run.artifacts["issues"]]
            inputs: dict[str, Any] = {
                "idea_card": run.artifacts["idea_card"],
                "proposal": run.artifacts["proposal"],
                "issue_list": [i.model_dump() for i in issues],
                "review_sheet": run.artifacts["reviews"],
            }
            if run.artifacts.get("spec_rewrite"):
                inputs["rewrite"] = run.artifacts.pop("spec_rewrite")
            spec, errors = await self._write_checked(
                run,
                "spec_writer",
                inputs,
                lambda item: check_spec(item, issues, [ReviewSheet.model_validate(s) for s in run.artifacts["reviews"]]),
                SpecDoc,
                max_rewrites=self._max_rewrites(run, "spec"),
            )
            run.artifacts["spec"] = spec.model_dump()
            run.artifacts["spec_errors"] = errors
            if errors:
                return self._doc_check_failed(run, retry="spec", errors=errors)
            for item in spec.features + spec.nonfunc:
                for src in item.sources:
                    run.trace.link(src, item.code, "issue → spec_item")
            return self._gate(run, "SPEC基线确认", {"spec": spec.model_dump()})

    def _design_baseline_inputs(self, run: RunState) -> dict[str, Any]:
        inputs: dict[str, Any] = {}
        if run.artifacts.get("approved_specification"):
            inputs["approved_specification"] = run.artifacts["approved_specification"]
        if run.artifacts.get("approved_scope"):
            inputs["approved_scope"] = run.artifacts["approved_scope"]
        baseline = {
            "decision_package_sha256": run.artifacts.get("approved_decision_sha256"),
            "approved_specification_sha256": run.artifacts.get(
                "approved_specification_sha256"
            ),
            "approved_scope_version": run.artifacts.get("approved_scope_version"),
            "approved_scope_digest": run.artifacts.get("approved_scope_digest"),
            "design_attempt": int(run.artifacts.get("design_attempt") or 0),
        }
        if any(value not in (None, "") for value in baseline.values()):
            inputs["baseline"] = baseline
        return inputs

    def _design_scope_source_ids(self, run: RunState) -> set[str]:
        payload = run.artifacts.get("approved_scope") or {}
        ids: set[str] = set()
        if isinstance(payload, dict):
            for item in payload.get("items") or []:
                if isinstance(item, dict):
                    item_id = str(item.get("item_id") or "").strip()
                    if item_id:
                        ids.add(item_id)
        return ids

    def _design_validate(
        self,
        run: RunState,
        spec: SpecDoc,
        issues: list[Issue],
        doc: DesignDoc,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        max_modules = int((run.limits.get("design") or {})["max_modules"])
        diagnostics = design_diagnostics(
            doc,
            spec,
            issues,
            max_modules=max_modules,
            extra_sources=self._design_scope_source_ids(run),
        )
        return [str(item["message"]) for item in diagnostics], diagnostics

    def _design_related_scope(
        self, diagnostics: list[dict[str, Any]]
    ) -> tuple[set[str], set[str]]:
        modules: set[str] = set()
        interfaces: set[str] = set()
        for item in diagnostics:
            modules.update(str(code) for code in item.get("related_modules") or [])
            interfaces.update(
                str(code) for code in item.get("related_interfaces") or []
            )
        return modules, interfaces

    def _design_review_rework_scope(
        self, design: DesignDoc, opinions: list[Any]
    ) -> tuple[set[str], set[str]]:
        modules: set[str] = set()
        interfaces: set[str] = set()
        text = "\n".join(str(getattr(item, "text", "") or "") for item in opinions)
        code_tokens = set(
            re.findall(r"(?<![A-Za-z0-9-])([MC]\d+)(?![A-Za-z0-9-])", text)
        )
        for module in design.modules:
            code = str(module.code or "").strip()
            if not code:
                continue
            if code in code_tokens or (
                module.name and str(module.name).strip() in text
            ):
                modules.add(code)
        for iface in design.interfaces:
            code = str(iface.code or "").strip()
            if code and code in code_tokens:
                interfaces.add(code)
                if iface.provider:
                    modules.add(str(iface.provider))
                modules.update(str(item) for item in iface.consumers)
        if not modules and not interfaces:
            # A global review opinion without module/interface ids must still be
            # actionable; target all modules but keep the full re-validation.
            modules = {
                str(module.code or "").strip()
                for module in design.modules
                if str(module.code or "").strip()
            }
            interfaces = {
                str(iface.code or "").strip()
                for iface in design.interfaces
                if str(iface.code or "").strip()
            }
        return modules, interfaces

    def _design_rework_diff_diagnostics(
        self,
        baseline: DesignDoc,
        candidate: DesignDoc,
        allowed_modules: set[str],
        allowed_interfaces: set[str],
        *,
        allow_new_modules: bool = False,
    ) -> list[dict[str, Any]]:
        diagnostics: list[dict[str, Any]] = []
        base_modules = {
            str(module.code or "").strip(): module
            for module in baseline.modules
            if str(module.code or "").strip()
        }
        cand_modules = {
            str(module.code or "").strip(): module
            for module in candidate.modules
            if str(module.code or "").strip()
        }
        for code in sorted(set(base_modules) - allowed_modules):
            previous = base_modules[code]
            current = cand_modules.get(code)
            if current is None:
                diagnostics.append(
                    {
                        "code": "rework_removed_unrelated_module",
                        "category": "rework",
                        "message": f"返修删除了无关模块: {code}",
                        "object": code,
                        "field_path": "modules",
                        "evidence": [
                            f"基线模块 {code} 必须保留",
                            json.dumps(previous.model_dump(), ensure_ascii=False),
                        ],
                        "constraint": "定向返修必须保留无关模块及职责",
                        "related_modules": [],
                        "related_interfaces": [],
                        "suggested_scope": sorted(allowed_modules),
                    }
                )
            elif previous.model_dump() != current.model_dump():
                diagnostics.append(
                    {
                        "code": "rework_changed_unrelated_module",
                        "category": "rework",
                        "message": f"返修改动了无关模块: {code}",
                        "object": code,
                        "field_path": "modules",
                        "evidence": [
                            f"基线模块 {code}: "
                            + json.dumps(previous.model_dump(), ensure_ascii=False),
                            f"候选模块 {code}: "
                            + json.dumps(current.model_dump(), ensure_ascii=False),
                        ],
                        "constraint": "只允许修改相关模块，其余模块必须保持基线内容",
                        "related_modules": [],
                        "related_interfaces": [],
                        "suggested_scope": sorted(allowed_modules),
                    }
                )
        if not allow_new_modules:
            for code in sorted(set(cand_modules) - set(base_modules)):
                diagnostics.append(
                    {
                        "code": "rework_added_unrelated_module",
                        "category": "rework",
                        "message": f"返修新增了范围外模块: {code}",
                        "object": code,
                        "field_path": "modules",
                        "evidence": [f"当前错误不需要新增模块 {code}"],
                        "constraint": "新增模块必须由缺失覆盖等明确诊断触发",
                        "related_modules": [],
                        "related_interfaces": [],
                        "suggested_scope": sorted(allowed_modules),
                    }
                )

        def touches_allowed(iface: Any) -> bool:
            code = str(iface.code or "").strip()
            provider = str(iface.provider or "").strip()
            consumers = {str(item or "").strip() for item in iface.consumers}
            return (
                code in allowed_interfaces
                or provider in allowed_modules
                or bool(consumers & allowed_modules)
            )

        base_interfaces = {
            str(iface.code or "").strip(): iface
            for iface in baseline.interfaces
            if str(iface.code or "").strip()
        }
        cand_interfaces = {
            str(iface.code or "").strip(): iface
            for iface in candidate.interfaces
            if str(iface.code or "").strip()
        }
        for code, previous in base_interfaces.items():
            if touches_allowed(previous):
                continue
            current = cand_interfaces.get(code)
            if current is None or previous.model_dump() != current.model_dump():
                diagnostics.append(
                    {
                        "code": "rework_changed_unrelated_interface",
                        "category": "rework",
                        "message": f"返修改动了无关接口: {code}",
                        "object": code,
                        "field_path": "interfaces",
                        "evidence": [
                            f"基线接口 {code}: "
                            + json.dumps(previous.model_dump(), ensure_ascii=False),
                            *(
                                [
                                    f"候选接口 {code}: "
                                    + json.dumps(current.model_dump(), ensure_ascii=False)
                                ]
                                if current is not None
                                else [f"候选缺少接口 {code}"]
                            ),
                        ],
                        "constraint": "只允许修改相关接口，其余接口必须保持基线内容",
                        "related_modules": [],
                        "related_interfaces": [],
                        "suggested_scope": sorted(allowed_modules),
                    }
                )
        if not allow_new_modules:
            for code in sorted(set(cand_interfaces) - set(base_interfaces)):
                if touches_allowed(cand_interfaces[code]):
                    continue
                diagnostics.append(
                    {
                        "code": "rework_added_unrelated_interface",
                        "category": "rework",
                        "message": f"返修新增了范围外接口: {code}",
                        "object": code,
                        "field_path": "interfaces",
                        "evidence": [f"当前错误不需要新增接口 {code}"],
                        "constraint": "新增接口必须与可修改模块相关",
                        "related_modules": [],
                        "related_interfaces": [],
                        "suggested_scope": sorted(allowed_modules),
                    }
                )
        return diagnostics

    def _design_rewrite_payload(
        self,
        *,
        reason: str,
        attempt_index: int,
        previous: DesignDoc,
        baseline: DesignDoc,
        errors: list[str],
        diagnostics: list[dict[str, Any]],
        allowed_modules: set[str],
        allowed_interfaces: set[str],
        allow_new_modules: bool = False,
        review_opinions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        protected_modules = [
            module.model_dump()
            for module in baseline.modules
            if str(module.code or "").strip() not in allowed_modules
        ]
        protected_interfaces = [
            iface.model_dump()
            for iface in baseline.interfaces
            if not (
                str(iface.code or "").strip() in allowed_interfaces
                or str(iface.provider or "").strip() in allowed_modules
                or bool(
                    {str(item or "").strip() for item in iface.consumers}
                    & allowed_modules
                )
            )
        ]
        cycle_fixes = [
            {
                "modules": item.get("related_modules") or [],
                "edges": item.get("edges") or [],
                "message": item.get("message") or "",
                "required_change": item.get("required_change") or "",
            }
            for item in diagnostics
            if item.get("code") == "module_cycle"
        ]
        instruction = (
            "只修改 related_modules / related_interfaces 指出的范围；"
            "must_preserve 中的模块与接口必须保持基线内容；"
            "保留全部业务能力并同步接口。"
        )
        if cycle_fixes:
            instruction += (
                " 本次存在模块依赖环：必须实际编辑 cycle_fixes 所列模块的 depends_on 数组，"
                "对照 edges 移除/改向至少一条成环依赖；仅修改 responsibility 文字不会通过检查；"
                "不要清空不构成环的依赖，也不要删除模块或业务功能。系统不会自动删边。"
            )
        return {
            "reason": reason,
            "attempt": attempt_index,
            "old": previous.model_dump(),
            "previous_design": previous.model_dump(),
            "errors": list(errors),
            "diagnostics": diagnostics,
            "cycle_fixes": cycle_fixes,
            "related_modules": sorted(allowed_modules),
            "related_interfaces": sorted(allowed_interfaces),
            "allowed_changes": {
                "modules": sorted(allowed_modules),
                "interfaces": sorted(allowed_interfaces),
                "new_modules": bool(allow_new_modules),
            },
            "must_preserve": {
                "modules": protected_modules,
                "interfaces": protected_interfaces,
            },
            "review_opinions": review_opinions or [],
            "instruction": instruction,
        }

    async def _design_generate_candidate(
        self,
        run: RunState,
        spec: SpecDoc,
        base_inputs: dict[str, Any],
        attempt: int,
        rewrite: dict[str, Any] | None,
        *,
        message: str,
        reviews: list[dict[str, Any]] | None = None,
        diagnostics: list[dict[str, Any]] | None = None,
        rework_used: int | None = None,
        max_rewrites: int | None = None,
    ) -> DesignDoc:
        if not self._design_attempt_current(run, attempt):
            raise asyncio.CancelledError()
        self._set_design_progress(
            run,
            attempt=attempt,
            step="architect",
            message=message,
            reviews=reviews or [],
            diagnostics=diagnostics,
            rework_used=rework_used,
            max_rewrites=max_rewrites,
        )
        payload = {**base_inputs, "spec": spec.model_dump()}
        if rewrite is not None:
            payload["rewrite"] = rewrite
        doc = await call_agent(
            "architect",
            payload,
            registry=self.registry,
            gateway=self._gateway_for(run),
        )
        if not self._design_attempt_current(run, attempt):
            raise asyncio.CancelledError()
        self._require_model(doc, DesignDoc, "architect")
        return doc

    async def run_design(self, run: RunState) -> dict[str, Any]:
        progress = run.artifacts.get("design_progress") or {}
        if run.artifacts.get("discussion_session_id") and progress.get("status") != "running":
            attempt = self.begin_discussion_design(run)
        else:
            attempt = int(run.artifacts.get("design_attempt") or 0)
        max_rewrites = self._max_rewrites(run, "design")
        rework_used = 0
        self._set_design_progress(
            run,
            attempt=attempt,
            step="architect",
            message="架构师正在生成设计规格",
            reviews=[],
            diagnostics=[],
            rework_used=0,
            max_rewrites=max_rewrites,
        )
        try:
            with self._usage_scope(run):
                spec = SpecDoc.model_validate(run.artifacts["spec"])
                issues = [Issue.model_validate(i) for i in run.artifacts["issues"]]
                base_inputs = self._design_baseline_inputs(run)
                pending_rewrite = run.artifacts.pop("design_rewrite", None)
                initial_rewrite = (
                    pending_rewrite if isinstance(pending_rewrite, dict) else None
                )
                design = await self._design_generate_candidate(
                    run,
                    spec,
                    base_inputs,
                    attempt,
                    initial_rewrite,
                    message="架构师正在生成设计规格",
                    rework_used=rework_used,
                    max_rewrites=max_rewrites,
                )
                errors, diagnostics = self._design_validate(
                    run, spec, issues, design
                )
                run.artifacts["design"] = design.model_dump()
                run.artifacts["design_errors"] = errors
                run.artifacts["design_diagnostics"] = diagnostics
                program_baseline = design
                allowed_modules: set[str] = set()
                allowed_interfaces: set[str] = set()
                allow_new_modules = False

                def absorb_scope(diags: list[dict[str, Any]]) -> None:
                    nonlocal allow_new_modules
                    modules, interfaces = self._design_related_scope(diags)
                    allowed_modules.update(modules)
                    allowed_interfaces.update(interfaces)
                    if any(
                        item.get("code")
                        in {"missing_feature_coverage", "missing_contingency"}
                        for item in diags
                    ):
                        allow_new_modules = True

                while errors and rework_used < max_rewrites:
                    absorb_scope(diagnostics)
                    rework_used += 1
                    rewrite = self._design_rewrite_payload(
                        reason="程序检查未通过，进行定向返修并重新完整校验",
                        attempt_index=rework_used,
                        previous=design,
                        baseline=program_baseline,
                        errors=errors,
                        diagnostics=diagnostics,
                        allowed_modules=allowed_modules,
                        allowed_interfaces=allowed_interfaces,
                        allow_new_modules=allow_new_modules,
                    )
                    candidate = await self._design_generate_candidate(
                        run,
                        spec,
                        base_inputs,
                        attempt,
                        rewrite,
                        message=f"架构师正在定向修复程序检查问题（第 {rework_used} 次）",
                        diagnostics=diagnostics,
                        rework_used=rework_used,
                        max_rewrites=max_rewrites,
                    )
                    errors, diagnostics = self._design_validate(
                        run, spec, issues, candidate
                    )
                    diff_diagnostics = self._design_rework_diff_diagnostics(
                        program_baseline,
                        candidate,
                        allowed_modules,
                        allowed_interfaces,
                        allow_new_modules=allow_new_modules,
                    )
                    if diff_diagnostics:
                        diagnostics = [*diagnostics, *diff_diagnostics]
                        errors = [str(item["message"]) for item in diagnostics]
                    design = candidate
                    run.artifacts["design"] = design.model_dump()
                    run.artifacts["design_errors"] = errors
                    run.artifacts["design_diagnostics"] = diagnostics
                if errors:
                    result = self._doc_check_failed(
                        run,
                        retry="design",
                        errors=errors,
                        extra={
                            "diagnostics": diagnostics,
                            "rework_used": rework_used,
                            "max_rewrites": max_rewrites,
                        },
                    )
                    self._finish_design_result(run, attempt, result)
                    return result
                run.artifacts["design_diagnostics"] = []
                self._set_design_progress(
                    run,
                    attempt=attempt,
                    step="check",
                    message="设计已生成，程序检查通过",
                    diagnostics=[],
                    rework_used=rework_used,
                    max_rewrites=max_rewrites,
                )
                review_baseline = design
                review_modules: set[str] = set()
                review_interfaces: set[str] = set()
                sheets = await self._call_design_reviewers(
                    run, spec, design, attempt
                )
                while not review_pass(sheets):
                    if not self._design_attempt_current(run, attempt):
                        raise asyncio.CancelledError()
                    opinions = [
                        opinion for sheet in sheets for opinion in sheet.opinions
                    ]
                    route = route_design_review(
                        opinions,
                        rewrites=rework_used,
                        max_rewrites=max_rewrites,
                    )
                    if route == "重写" and rework_used < max_rewrites:
                        modules, interfaces = self._design_review_rework_scope(
                            design, opinions
                        )
                        review_modules.update(modules)
                        review_interfaces.update(interfaces)
                        rework_used += 1
                        run.artifacts["design_reviews"] = []
                        rewrite = self._design_rewrite_payload(
                            reason="设计双评审要求修改，进行定向返修",
                            attempt_index=rework_used,
                            previous=design,
                            baseline=review_baseline,
                            errors=[str(op.text) for op in opinions],
                            diagnostics=[],
                            allowed_modules=review_modules,
                            allowed_interfaces=review_interfaces,
                            allow_new_modules=False,
                            review_opinions=[
                                {
                                    "code": op.code,
                                    "kind": op.kind,
                                    "text": op.text,
                                    "blocking": op.blocking,
                                }
                                for op in opinions
                            ],
                        )
                        candidate = await self._design_generate_candidate(
                            run,
                            spec,
                            base_inputs,
                            attempt,
                            rewrite,
                            message=(
                                "架构师正在根据评审意见定向返修"
                                f"（第 {rework_used} 次）"
                            ),
                            reviews=[],
                            diagnostics=[],
                            rework_used=rework_used,
                            max_rewrites=max_rewrites,
                        )
                        prog_errors, prog_diagnostics = self._design_validate(
                            run, spec, issues, candidate
                        )
                        diff_diagnostics = self._design_rework_diff_diagnostics(
                            review_baseline,
                            candidate,
                            review_modules,
                            review_interfaces,
                            allow_new_modules=False,
                        )
                        if diff_diagnostics:
                            prog_diagnostics = [
                                *prog_diagnostics,
                                *diff_diagnostics,
                            ]
                            prog_errors = [
                                str(item["message"])
                                for item in prog_diagnostics
                            ]
                        design = candidate
                        run.artifacts["design"] = design.model_dump()
                        run.artifacts["design_errors"] = prog_errors
                        run.artifacts["design_diagnostics"] = prog_diagnostics
                        while prog_errors and rework_used < max_rewrites:
                            modules2, interfaces2 = self._design_related_scope(
                                prog_diagnostics
                            )
                            review_modules.update(modules2)
                            review_interfaces.update(interfaces2)
                            continue_allow_new = any(
                                item.get("code")
                                in {
                                    "missing_feature_coverage",
                                    "missing_contingency",
                                }
                                for item in prog_diagnostics
                            )
                            rework_used += 1
                            rewrite2 = self._design_rewrite_payload(
                                reason="评审返修后完整校验未通过，继续定向修复",
                                attempt_index=rework_used,
                                previous=design,
                                baseline=review_baseline,
                                errors=prog_errors,
                                diagnostics=prog_diagnostics,
                                allowed_modules=review_modules,
                                allowed_interfaces=review_interfaces,
                                allow_new_modules=continue_allow_new,
                            )
                            candidate2 = await self._design_generate_candidate(
                                run,
                                spec,
                                base_inputs,
                                attempt,
                                rewrite2,
                                message=(
                                    "架构师正在定向修复返修引入的问题"
                                    f"（第 {rework_used} 次）"
                                ),
                                diagnostics=prog_diagnostics,
                                rework_used=rework_used,
                                max_rewrites=max_rewrites,
                            )
                            prog_errors, prog_diagnostics = self._design_validate(
                                run, spec, issues, candidate2
                            )
                            diff2 = self._design_rework_diff_diagnostics(
                                review_baseline,
                                candidate2,
                                review_modules,
                                review_interfaces,
                                allow_new_modules=continue_allow_new,
                            )
                            if diff2:
                                prog_diagnostics = [*prog_diagnostics, *diff2]
                                prog_errors = [
                                    str(item["message"])
                                    for item in prog_diagnostics
                                ]
                            design = candidate2
                            run.artifacts["design"] = design.model_dump()
                            run.artifacts["design_errors"] = prog_errors
                            run.artifacts["design_diagnostics"] = prog_diagnostics
                        if prog_errors:
                            result = self._doc_check_failed(
                                run,
                                retry="design",
                                errors=prog_errors,
                                extra={
                                    "route": route,
                                    "diagnostics": prog_diagnostics,
                                    "rework_used": rework_used,
                                    "max_rewrites": max_rewrites,
                                },
                            )
                            self._finish_design_result(run, attempt, result)
                            return result
                        run.artifacts["design_diagnostics"] = []
                        self._set_design_progress(
                            run,
                            attempt=attempt,
                            step="check",
                            message="返修设计已通过完整程序检查",
                            reviews=[],
                            diagnostics=[],
                            rework_used=rework_used,
                            max_rewrites=max_rewrites,
                        )
                        sheets = await self._call_design_reviewers(
                            run, spec, design, attempt
                        )
                        continue
                    if route == "停止":
                        result = self._doc_check_failed(
                            run,
                            retry="design",
                            errors=["设计评审未通过"],
                            extra={
                                "route": route,
                                "reason": "设计评审未通过",
                                "rework_used": rework_used,
                                "max_rewrites": max_rewrites,
                            },
                        )
                        self._finish_design_result(run, attempt, result)
                        return result
                    if route == "变更单":
                        run.artifacts["design"] = design.model_dump()
                        run.artifacts["design_reviews"] = self._design_review_payload(
                            sheets
                        )
                        result = await self.submit_cr(
                            run,
                            "设计评审：需求类意见",
                            [item.code for item in spec.features[:1]],
                            kind="小变更",
                            design_attempt=attempt,
                        )
                        self._finish_design_result(run, attempt, result)
                        return result
                    if route == "探索任务":
                        result = self._doc_check_failed(
                            run,
                            retry="design",
                            errors=["设计评审要求探索任务"],
                            extra={"route": route, "reason": "设计评审要求探索任务"},
                        )
                        self._finish_design_result(run, attempt, result)
                        return result
                    # No rewrite route and still not passing (for example score
                    # below the review threshold with no blocking opinion).
                    if not review_pass(sheets):
                        result = self._doc_check_failed(
                            run,
                            retry="design",
                            errors=["设计双评审未通过（评分或有效评审不足）"],
                            extra={
                                "route": route,
                                "reviews": [sheet.model_dump() for sheet in sheets],
                                "rework_used": rework_used,
                                "max_rewrites": max_rewrites,
                            },
                        )
                        self._finish_design_result(run, attempt, result)
                        return result
                    break
                if not self._design_attempt_current(run, attempt):
                    raise asyncio.CancelledError()
                if not review_pass(sheets):
                    result = self._doc_check_failed(
                        run,
                        retry="design",
                        errors=["设计双评审未通过"],
                    )
                    self._finish_design_result(run, attempt, result)
                    return result
                run.artifacts["design"] = design.model_dump()
                run.artifacts["design_reviews"] = self._design_review_payload(
                    sheets
                )
                run.artifacts["design_review_pass"] = review_pass(sheets)
                for module in design.modules:
                    for src in module.sources:
                        run.trace.link(src, module.code, "spec_item → module")
                result = self._gate(
                    run,
                    "DESIGN基线确认",
                    {
                        "design": design.model_dump(),
                        "reviews": run.artifacts["design_reviews"],
                        "design_sha256": hash_artifact(design.model_dump()),
                        "attempt": attempt,
                        "rework_used": rework_used,
                        "max_rewrites": max_rewrites,
                        "approved_decision_sha256": run.artifacts.get(
                            "approved_decision_sha256"
                        ),
                        "approved_specification_sha256": run.artifacts.get(
                            "approved_specification_sha256"
                        ),
                        "approved_scope_version": run.artifacts.get(
                            "approved_scope_version"
                        ),
                    },
                )
                self._finish_design_result(run, attempt, result)
                return result
        except asyncio.CancelledError:
            self._fail_discussion_design(
                run,
                ValidationFailed("设计生成已中断；可以重新生成。已发出的上游请求可能仍会计费"),
                attempt=attempt,
            )
            raise
        except Exception as exc:
            self._fail_discussion_design(run, exc, attempt=attempt)
            raise

    def _design_review_payload(self, sheets: list[ReviewSheet]) -> list[dict[str, Any]]:
        roles = ("review_arch", "review_quality")
        return [
            {
                **sheet.model_dump(),
                **({"role": roles[index]} if index < len(roles) else {}),
            }
            for index, sheet in enumerate(sheets)
        ]

    async def _call_design_reviewers(
        self, run: RunState, spec: SpecDoc, design: DesignDoc, design_attempt: int
    ) -> list[ReviewSheet]:
        sheets: list[ReviewSheet] = []
        for role in ("review_arch", "review_quality"):
            label = "架构评审" if role == "review_arch" else "质量评审"
            self._set_design_progress(
                run,
                attempt=design_attempt,
                step=role,
                message=f"{label}正在进行",
                reviews=(run.artifacts.get("design_progress") or {}).get("reviews") or [],
            )
            sheet = await call_agent(
                role,
                {
                    **self._design_baseline_inputs(run),
                    "spec": spec.model_dump(),
                    "design": design.model_dump(),
                },
                registry=self.registry,
                gateway=self._gateway_for(run),
            )
            if not self._design_attempt_current(run, design_attempt):
                raise asyncio.CancelledError()
            self._require_model(sheet, ReviewSheet, role)
            for op in sheet.opinions:
                if not op.code:
                    op.code = run.ids.next("R")
            sheets.append(sheet)
            self._record_design_review(run, design_attempt, role, sheet)
        return sheets

    async def run_plan(self, run: RunState) -> dict[str, Any]:
        # Retired DeepSeek-only runs must not regenerate PLAN (the former model_stage
        # path). Reject before any gateway, timeout task, or event is created.
        self._reject_retired(run)
        return await self._generate_plan(run)

    def _compile_plan(self, run: RunState, graph: TaskGraph, spec: SpecDoc, design: DesignDoc):
        from app.services.design_task_planner import compile_plan

        catalog = run.artifacts.get("command_catalog")
        if not isinstance(catalog, list) or not catalog:
            catalog = []
            for task in graph.tasks:
                for check in task.acceptance:
                    if check.cmd and check.cmd not in catalog:
                        catalog.append(list(check.cmd))
        whitelist = [entry.split()[0] for entry in self._whitelist() if entry.split()]
        return compile_plan(
            graph,
            spec,
            design,
            capacity_points=int((run.limits.get("plan") or {})["capacity_points"]),
            command_catalog=catalog,
            whitelist=whitelist,
        )

    def _compile_plan_errors(self, run: RunState, graph: TaskGraph, spec: SpecDoc, design: DesignDoc) -> list[str]:
        return self._compile_plan(run, graph, spec, design).errors

    async def _generate_plan(self, run: RunState) -> dict[str, Any]:
        with self._usage_scope(run):
            spec = SpecDoc.model_validate(run.artifacts["spec"])
            design = DesignDoc.model_validate(run.artifacts["design"])
            discussion_id = run.artifacts.get("discussion_session_id")
            if discussion_id:
                rewrite = run.artifacts.pop("plan_rewrite", None)
                async with self.db_session() as session:
                    record = await DiscussionSessionStore(session).get(discussion_id)
                from app.discussion import planning_v2

                try:
                    planning_version = planning_v2.effective_planning_version(record, run)
                except ValidationFailed as exc:
                    return self._doc_check_failed(run, retry="plan", errors=[str(exc)])
                if planning_version >= 2:
                    run.artifacts["planning_version"] = 2
                    protocol = str(getattr(record, "planning_protocol", "") or "")
                    if protocol:
                        run.artifacts["planning_protocol"] = protocol
                    if rewrite:
                        # A rejected/blocked v2 plan must never silently fall back
                        # to an old prompt or old plan artifact.
                        run.artifacts.pop("plan", None)
                    try:
                        result = await planning_v2.run_planning_v2(
                            self,
                            run,
                            record,
                            spec=spec,
                            design=design,
                            rewrite=rewrite,
                        )
                    except planning_v2.PlanningSetupError as exc:
                        message = str(exc)
                        summary = {
                            "planning_version": 2,
                            "status": "blocked",
                            "message": message,
                            "errors": [message],
                            "blockers": [
                                {
                                    "code": "planning_setup",
                                    "evidence": [message],
                                    "impact": "缺少规划 v2 必需的角色或配置，未生成可确认计划",
                                    "needed": "请为项目添加独立的产品评审与技术评审 Bot 或修正配置后重试",
                                    "owner": "项目负责人",
                                }
                            ],
                        }
                        run.artifacts["plan_errors"] = [message]
                        return self._doc_check_failed(
                            run,
                            retry="plan",
                            errors=[message],
                            extra={"planning_version": 2, "planning_v2": summary},
                        )
                    except (BotFailed, ValidationFailed) as exc:
                        message = user_message_for_category(exc.category) if isinstance(exc, BotFailed) else str(exc)
                        run.artifacts["plan_errors"] = [message]
                        return self._doc_check_failed(
                            run, retry="plan", errors=[message], extra={"planning_version": 2}
                        )
                    if result.get("status") == "passed":
                        graph = result["graph"]
                        run.artifacts["plan"] = graph.model_dump()
                        run.artifacts["plan_errors"] = []
                        self._supersede_plan_failures(run)
                        gate_result = self._gate(
                            run,
                            "PLAN基线确认",
                            {
                                "plan": graph.model_dump(),
                                "design": run.artifacts["design"],
                                "planning_version": 2,
                                **(
                                    {"planning_protocol": (result.get("summary") or {}).get("planning_protocol")}
                                    if (result.get("summary") or {}).get("planning_protocol")
                                    else {}
                                ),
                                "approval_category": PLAN_APPROVAL_INITIAL,
                                "plan_version": result.get("plan_version"),
                                "planning_v2": result.get("summary") or {},
                                "manifest_digest": result.get("manifest_digest") or "",
                            },
                        )
                        self._persist_snapshot(run)
                        return gate_result
                    summary = result.get("summary") or {}
                    errors = list(result.get("errors") or [summary.get("message") or "任务计划未通过校验"])
                    run.artifacts["plan_errors"] = errors
                    gate_result = self._doc_check_failed(
                        run,
                        retry="plan",
                        errors=errors,
                        extra={
                            "planning_version": 2,
                            "planning_v2": summary,
                            "blocked_stage": result.get("stage") or summary.get("blocked_stage") or "",
                            "blockers": result.get("blockers") or summary.get("blockers") or [],
                            "user_decisions": summary.get("user_decisions") or [],
                            "freeze_conflict": summary.get("freeze_conflict") or {},
                        },
                    )
                    self._persist_snapshot(run)
                    return gate_result
                existing_packages = (run.artifacts.get("plan") or {}).get("work_packages") or []
                run.artifacts.pop("planning_version", None)
                try:
                    graph = await discussion_planning.generate(
                        self, record, spec=spec, design=design, rewrite=rewrite,
                        work_packages=existing_packages,
                    )
                except (BotFailed, ValidationFailed) as exc:
                    message = user_message_for_category(exc.category) if isinstance(exc, BotFailed) else str(exc)
                    return self._doc_check_failed(run, retry="plan", errors=[message])
                compiled = self._compile_plan(run, graph, spec, design)
                if compiled.errors:
                    run.artifacts["plan_errors"] = compiled.errors
                    return self._doc_check_failed(
                        run, retry="plan", errors=compiled.errors,
                        extra={"localized_tasks": compiled.localized_tasks},
                    )
                graph = compiled.graph or graph
                run.artifacts["plan"] = graph.model_dump()
                run.artifacts["plan_compilation"] = {
                    "batches": compiled.batches,
                    "coverage": compiled.coverage,
                    "localized_tasks": compiled.localized_tasks,
                }
                run.artifacts["plan_errors"] = []
                self._supersede_plan_failures(run)
                return self._gate(
                    run, "PLAN基线确认", {"plan": graph.model_dump(), "design": run.artifacts["design"]},
                )
            inputs: dict[str, Any] = {"spec": spec.model_dump(), "design": design.model_dump()}
            if run.artifacts.get("plan_rewrite"):
                inputs["rewrite"] = run.artifacts.pop("plan_rewrite")
            graph, errors = await self._write_checked(
                run,
                "decomposer",
                inputs,
                lambda item: self._compile_plan_errors(run, item, spec, design),
                TaskGraph,
                max_rewrites=self._max_rewrites(run, "spec"),
            )
            if not errors:
                compiled = self._compile_plan(run, graph, spec, design)
                if compiled.graph is not None:
                    graph = compiled.graph
                    run.artifacts["plan_compilation"] = {
                        "batches": compiled.batches,
                        "coverage": compiled.coverage,
                        "localized_tasks": compiled.localized_tasks,
                    }
            run.artifacts["plan"] = graph.model_dump()
            run.artifacts["plan_errors"] = errors
            if errors:
                return self._doc_check_failed(run, retry="plan", errors=errors)
            return self._gate(run, "PLAN基线确认", {"plan": graph.model_dump()})

    def _materialize_tasks(self, run: RunState) -> None:
        graph = TaskGraph.model_validate(run.artifacts["plan"])
        fingerprint = hash_artifact(graph.model_dump())
        if run.artifacts.get("plan_materialized") == fingerprint and run.tasks:
            # 同一版本计划重复确认时只刷新就绪状态，不重建任务、不重置进度。
            self._attach_granted_specs(run)
            self._refresh_ready(run)
            return
        run.artifacts["plan_materialized"] = fingerprint
        # 重排/重生成计划后，旧计划里有而新计划没有的任务必须移除，
        # 否则孤儿任务残留在任务板与状态统计里（也不属于任何工作包）。
        graph_codes = {task.code for task in graph.tasks}
        for stale_code in [code for code in run.tasks if code not in graph_codes]:
            run.tasks.pop(stale_code, None)
        for task in graph.tasks:
            existing = run.tasks.get(task.code)
            if existing and existing["state"] == "done":
                continue
            rebuilt = {
                "id": f"{run.id}:{task.code}",
                "code": task.code,
                "state": "pending",
                "revision": int((existing or {}).get("revision") or 1),
                "card": task.model_dump(),
                "repair_rounds": 0,
                "signatures": [],
                "evidence": [],
                "paused": False,
                "locked_by": "",
                "tokens_used": 0,
                "prev_output": "",
                "review_issues": [],
            }
            # Task/role memory is a leader-authored artifact, not derived state.
            # Rebuilding tasks on replan must not silently erase it.
            memory = (existing or {}).get("role_memory")
            if isinstance(memory, dict) and memory:
                rebuilt["role_memory"] = copy.deepcopy(memory)
            # The A1 dispatch overlay is leader-authored too: replan keeps it.
            assignment = (existing or {}).get("assignment")
            if isinstance(assignment, dict) and assignment:
                rebuilt["assignment"] = copy.deepcopy(assignment)
            run.tasks[task.code] = rebuilt
            for src in task.sources:
                run.trace.link(src, task.code, "spec_item → task")
        self._sync_task_ids(run)
        self._attach_granted_specs(run)
        self._refresh_ready(run)

    def _refresh_ready(self, run: RunState) -> None:
        states = {code: "needs_human" if t.get("needs_reconciliation") else t["state"] for code, t in run.tasks.items()}
        failed_deps = {"failed", "cancelled", "needs_human"}
        rework = (getattr(self, "rework_blockers", {}) or {}).get(run.id, {}) or {}
        projection_pending = bool(((run.artifacts.get("rework") or {}).get("projection_pending")))
        for code, task in run.tasks.items():
            active_rework = dict(rework.get(code) or {})
            active_rework.update(rework.get("") or {})
            if projection_pending and not active_rework:
                active_rework = {"projection": "projection_pending"}
            if active_rework:
                task["rework_blocked_by"] = sorted(active_rework)
                if task["state"] in {"pending", "ready"}:
                    self._set_state(run, task, "problem_blocked", reason="; ".join(active_rework.values()), actor="system")
                continue
            was_rework_blocked = bool(task.get("rework_blocked_by"))
            task["rework_blocked_by"] = []
            was_dependency_blocked = bool(task.get("blocked_by"))
            if task["state"] == "blocked" and was_rework_blocked and not was_dependency_blocked:
                self._set_state(run, task, "problem_unblocked", reason="rework blocker released", actor="system")
            if task["state"] not in {"pending", "ready"} and not (task["state"] == "blocked" and was_dependency_blocked):
                continue
            deps = list((task.get("card") or {}).get("depends_on") or [])
            blocked_by = [d for d in deps if states.get(d) in failed_deps]
            waiting_on = [
                d
                for d in deps
                if d not in blocked_by
                and not (states.get(d) == "done" or (states.get(d) == "skipped" and d in run.skip_continue))
            ]
            task["blocked_by"] = blocked_by
            task["waiting_on"] = waiting_on
            if blocked_by:
                if task["state"] in {"pending", "ready"}:
                    self._set_state(run, task, "upstream_bad")
                continue
            if task["state"] == "blocked":
                self._set_state(run, task, "upstream_ok")
            if not waiting_on and task["state"] == "pending":
                self._set_state(run, task, "deps_met")

    def _task_over_budget(self, run: RunState, task: dict[str, Any]) -> bool:
        return int(task.get("tokens_used") or 0) >= self.task_token_limit(run, task)

    def task_token_limit(self, run: RunState, task: dict[str, Any]) -> int:
        card = TaskCard.model_validate(task["card"])
        limit = tokens_budget(int(card.points), int((run.limits.get("orchestrator") or {}).get("tokens_per_point") or 1_500_000))
        current_plan = hash_artifact(run.artifacts.get("plan") or {})
        for approval in run.artifacts.get("task_budget_extensions", []):
            if approval.get("plan_hash") == current_plan and approval.get("task_code") == task.get("code"):
                limit += int(approval.get("additional_tokens") or 0)
        return limit

    async def _granted_scope(self, run: RunState, task_codes: set[str] | None) -> set[str] | None:
        """Validate the active grant before a granted_v1 run may execute.

        ``legacy`` returns ``None`` immediately: legacy schedule behavior must
        stay byte-for-byte compatible and must never ask for a grant.
        """
        profile = run_execution_profile(run)
        if profile == PROFILE_LEGACY:
            return None
        if profile != PROFILE_GRANTED:
            category = "profile_conflict" if profile == PROFILE_CONFLICT else "profile_unspecified"
            raise GrantRejected(category, "run execution profile is not usable", status_code=409)
        grants = await self.grants_for_run(run.id)
        if not grants:
            raise GrantRejected("grant_required", "granted_v1 run has no execution grant", status_code=403)
        active = [
            grant for grant in grants if grant.status == "active" and grant.run_id == run.id
        ]
        if not active:
            relevant = [grant for grant in grants if grant.run_id == run.id] or grants
            latest = relevant[-1]
            if latest.status == "stale":
                raise GrantRejected("baseline_stale", "execution grant is stale", status_code=409)
            if latest.status in {"revoked", "consumed"}:
                raise GrantRejected(
                    f"grant_{latest.status}",
                    f"execution grant is {latest.status}",
                    status_code=409,
                )
            raise GrantRejected(
                "grant_not_active",
                f"execution grant is not active (status={latest.status})",
                status_code=409,
            )
        if task_codes is None:
            grant = active[-1]
            requested = {
                code
                for code in grant.task_codes
                if (run.tasks.get(code) or {}).get("state") not in _GRANT_COMPLETED_STATES
            }
        else:
            requested = set(task_codes)
            covering = [grant for grant in active if requested.issubset(set(grant.task_codes))]
            if not covering:
                raise GrantRejected(
                    "scope_mismatch",
                    "requested tasks are outside the approved grant scope",
                    status_code=409,
                )
            grant = covering[-1]
        reason = grant_stale_reason(
            grant,
            approved_baseline_hashes=run_approved_baseline_hashes(run),
            requested_task_codes=requested,
        )
        if reason is None:
            return requested
        if reason.startswith("baseline_changed:"):
            raise GrantRejected("baseline_stale", reason, status_code=409)
        status_code = 403 if reason == "grant_required" else 409
        raise GrantRejected(reason, reason, status_code=status_code)

    async def schedule_once(self, run: RunState, *, task_codes: set[str] | None = None) -> list[str]:
        # Direct API callers get the same controlled rejection as the auto loop.
        self._reject_retired(run)
        await self._invalidate_if_drifted(run)
        if task_codes is not None:
            flagged = sorted(code for code in task_codes if (run.tasks.get(code) or {}).get("needs_reconciliation"))
            if flagged:
                raise GrantRejected(
                    "needs_reconciliation",
                    f"manual reconciliation required: {', '.join(flagged)}",
                    status_code=409,
                )
        await self._require_execution_authorization(run, "schedule")
        allowed = await self._granted_scope(run, task_codes)
        if task_codes is not None and run_execution_profile(run) == PROFILE_GRANTED:
            # P5: a successor may not start before its predecessors succeeded.
            # Only explicit requests are rejected; the auto loop keeps selecting
            # ready tasks by dependency and legacy behaviour is untouched.
            blocked = dag_blocked_tasks(
                edges_from_tasks(run.tasks),
                {code: task["state"] for code, task in run.tasks.items()},
                task_codes,
            )
            if blocked:
                raise GrantRejected(
                    "dag_blocked",
                    f"predecessors are not done: {', '.join(blocked)}",
                    status_code=409,
                )
        # 同一运行的调度串行化，避免并发请求把同一任务派发两次。
        # P5: 调度与任务写路径共用同一把 per-run 锁。
        async with self._run_locks.write_scope(run.id):
            return await self._schedule_once_locked(run, allowed=allowed)

    def _rework_blocker_views(self, run_id: str, code: str) -> list[dict[str, object]]:
        cache = (getattr(self, "rework_blockers", {}) or {}).get(run_id, {}) or {}
        views: list[dict[str, object]] = [
            {"task_code": code, "owner_kind": "problem", "owner_id": problem_id, "active": True}
            for problem_id in (cache.get(code) or {})
        ]
        views.extend(
            {"task_code": "", "owner_kind": "human", "owner_id": owner_id, "active": True}
            for owner_id in (cache.get("") or {})
        )
        return views

    async def _schedule_once_locked(self, run: RunState, *, allowed: set[str] | None = None) -> list[str]:
        if run.paused:
            return []
        if run.status in {"done", "terminated"}:
            return []
        rework_blockers = (getattr(self, "rework_blockers", {}) or {}).get(run.id, {}) or {}
        projection_pending = bool(((run.artifacts.get("rework") or {}).get("projection_pending")))
        for code, task in run.tasks.items():
            if task["state"] != "stale" or task.get("paused"):
                continue
            card = task.get("card") or {}
            deps = list(card.get("depends_on") or [])
            deps_done = all(
                (run.tasks.get(dep) or {}).get("state") == "done"
                or ((run.tasks.get(dep) or {}).get("state") == "skipped" and dep in run.skip_continue)
                for dep in deps
            )
            guard_ok, _reasons = stale_to_ready_guard(
                dependencies_done=deps_done,
                blockers=self._rework_blocker_views(run.id, code),
                locked=bool(task.get("locked_by")),
                budget_exhausted=self._task_over_budget(run, task),
                authorization_valid=(allowed is None or code in allowed),
                manual_paused=run.paused or bool(rework_blockers.get("")),
                task_code=code,
            )
            if guard_ok and not projection_pending:
                self._set_state(run, task, "change_approved")
        self._refresh_ready(run)
        started: list[str] = []
        while not run.paused:
            if getattr(self, "_rework_decision_queue", None) and self._rework_decision_queue.has_pending(run.id):
                # Yield the shared write lock after the current gather, before
                # selecting another batch, so human requests cannot starve.
                break
            conflict_ready = [
                TaskCard.model_validate(t["card"])
                for t in run.tasks.values()
                if t.get("conflict_resolve")
                and t["state"] == "ready"
                and not t["paused"]
                and not t.get("needs_reconciliation")
                and not t["locked_by"]
                and not rework_blockers.get(t["code"])
                and not rework_blockers.get("")
                and not projection_pending
                and t["code"] not in started
                and (allowed is None or t["code"] in allowed)
            ]
            if conflict_ready:
                await asyncio.gather(*(self.execute_task(run, card.code) for card in conflict_ready))
                started.extend(card.code for card in conflict_ready)
                self._refresh_ready(run)
                continue
            graph = TaskGraph.model_validate(run.artifacts["plan"])
            rework_blockers = (getattr(self, "rework_blockers", {}) or {}).get(run.id, {}) or {}
            states = {c: "needs_human" if t.get("needs_reconciliation") else t["state"] for c, t in run.tasks.items()}
            running = [TaskCard.model_validate(t["card"]) for t in run.tasks.values() if t["state"] == "running"]
            picked = [
                card
                for card in select_tasks(
                    graph,
                    states,
                    run_paused=run.paused,
                    paused={
                        c
                        for c, t in run.tasks.items()
                        if t["paused"]
                        or t.get("needs_reconciliation")
                        or bool(rework_blockers.get(c))
                        or bool(rework_blockers.get(""))
                        or projection_pending
                    },
                    locked={c for c, t in run.tasks.items() if t["locked_by"]},
                    running=running,
                    concurrency=int((run.limits.get("orchestrator") or {})["concurrency"]),
                    budget_exhausted={c for c, t in run.tasks.items() if self._task_over_budget(run, t)},
                    skip_continue=run.skip_continue,
                )
                if card.code not in started and (allowed is None or card.code in allowed)
            ]
            if not picked:
                break
            await asyncio.gather(*(self.execute_task(run, card.code) for card in picked))
            started.extend(card.code for card in picked)
            self._refresh_ready(run)
        self._maybe_tasks_complete(run)
        return started

    async def execute_task(self, run: RunState, code: str) -> dict[str, Any]:
        # P5: all real task writes for a run go through one lock.  Nested calls
        # from the schedule loop re-enter instead of deadlocking.
        async with self._run_locks.write_scope(run.id):
            result = await self._execute_task_locked(run, code)
            self._finish_attempt(run, code)
            return result

    def _begin_attempt(
        self,
        run: RunState,
        task: dict[str, Any],
        code: str,
        *,
        repo: Path | None = None,
        branch: str = "",
        integration_hint: str = "",
        context_meta: dict[str, Any] | None = None,
    ) -> None:
        history = task.setdefault("attempt_history", [])
        current = task.get("attempt")
        if isinstance(current, dict) and current.get("attempt_id") not in {
            item.get("attempt_id") for item in history
        }:
            history.append(copy.deepcopy(current))
        card = task.get("card") or {}
        context_meta = context_meta or {}
        repo_path = repo or (self.run_directory(run) / "repo")
        integration_ref = ""
        integration_sha = ""
        proof_reason = ""
        if not (repo_path / ".git").exists():
            proof_reason = "repo_not_initialized"
        else:
            if integration_hint:
                hinted = integration_hint if integration_hint.startswith("refs/") else f"refs/heads/{integration_hint}"
                code_ref, _ = _git_sync(repo_path, "rev-parse", "--verify", hinted)
                if code_ref == 0:
                    integration_ref = hinted
                else:
                    proof_reason = "integration_hint_missing"
            if not integration_ref and not proof_reason:
                code_ref, out_ref = _git_sync(repo_path, "symbolic-ref", "-q", "HEAD")
                if code_ref == 0 and out_ref.strip().startswith("refs/"):
                    integration_ref = out_ref.strip()
            if not integration_ref:
                proof_reason = proof_reason or "detached_or_unresolvable_integration_ref"
            else:
                code_sha, out_sha = _git_sync(repo_path, "rev-parse", "--verify", integration_ref)
                if code_sha == 0:
                    integration_sha = out_sha.strip()
                else:
                    integration_ref = ""
                    proof_reason = "integration_ref_unresolved"
        task["attempt"] = {
            "attempt_id": str(uuid.uuid4()),
            "intent": "execute",
            "status": "started",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "baseline_hashes": dict(run_approved_baseline_hashes(run)),
            "repo": str(repo_path),
            "repo_identity": str(repo_path.resolve()),
            "worktree": str(self.run_directory(run) / "wt" / code),
            "branch": branch or self._task_branch(run, code),
            "write_set": list(card.get("write_set") or []),
            "base_commit": integration_sha,
            "integration_ref": integration_ref,
            "integration_ref_sha": integration_sha,
            "target_branch": integration_ref,
            "proof_ready": bool(integration_ref and integration_sha),
            "proof_unknown_reason": proof_reason,
            "commit": "",
            "task_code": code,
            "run_id": run.id,
            "project_id": run.project_id,
            "role": str(card.get("role") or context_meta.get("role") or ""),
            "role_hash": str(context_meta.get("role_hash") or ""),
            "manual_revision": int(context_meta.get("manual_revision") or 0),
            "skill_bundle_hash": str(context_meta.get("skill_bundle_hash") or ""),
            "memory_context_hash": str(context_meta.get("memory_context_hash") or ""),
            "context_hash": str(context_meta.get("context_hash") or ""),
            # I0 trace contract: filled by the execution path before steps are
            # recorded.  ``context_injected`` stays False for simulated/granted,
            # which freeze hashes without ever injecting a prompt block.
            "purpose": str(task.get("rework_purpose") or context_meta.get("purpose") or "execute"),
            "execution_path": "",
            "context_injected": False,
            "execution_steps": [],
        }
        self._persist_snapshot(run)

    def _finish_attempt(self, run: RunState, code: str, *, retrying: bool = False) -> None:
        task = run.tasks.get(code) or {}
        attempt = task.get("attempt")
        if not isinstance(attempt, dict):
            return
        attempt["ended_at"] = datetime.now(timezone.utc).isoformat()
        state = str(task.get("state") or "")
        attempt["status"] = (
            "finished_ok"
            if state == "done"
            else ("finished_failed" if retrying or state in {"failed", "needs_human", "skipped", "cancelled"} else "unknown")
        )
        repo = Path(attempt.get("repo") or "")
        commit = ""
        branch = str(attempt.get("branch") or "")
        if branch and (repo / ".git").exists():
            code_ref, out_ref = _git_sync(repo, "rev-parse", "--verify", f"refs/heads/{branch}")
            if code_ref == 0:
                commit = out_ref.strip()
        if not commit and attempt["status"] == "finished_ok" and (repo / ".git").exists():
            try:
                commit = _git_head(repo)
            except Exception:  # noqa: BLE001
                commit = ""
        attempt["commit"] = commit
        integration_ref = str(attempt.get("integration_ref") or "")
        if integration_ref and (repo / ".git").exists():
            code_ref, out_ref = _git_sync(repo, "rev-parse", "--verify", integration_ref)
            attempt["integration_head"] = out_ref.strip() if code_ref == 0 else ""
        history = task.get("attempt_history") or []
        for index, item in enumerate(history):
            if item.get("attempt_id") == attempt.get("attempt_id"):
                history[index] = copy.deepcopy(attempt)
                break
        else:
            history.append(copy.deepcopy(attempt))
        task["attempt_history"] = history
        self._persist_snapshot(run)

    async def _execute_simulated_task(
        self, run: RunState, task: dict[str, Any], code: str, card: TaskCard
    ) -> dict[str, Any]:
        """Side-effect-free result: no worktree, files, git, subprocess or network."""
        # Honest trace metadata only: the simulated executor never calls a model
        # or a tool, so it must not claim an injected prompt or any step.
        attempt = task.get("attempt")
        if isinstance(attempt, dict):
            attempt["execution_path"] = EXECUTION_PATH_SIMULATED
            attempt["context_injected"] = False
        task["revision"] = int(task.get("revision") or 1) + 1
        if task["state"] == "ready":
            self._set_state(run, task, "scheduled")
        evidence = self.simulated_executor.execute(run, task, card)
        task.setdefault("evidence", []).append(evidence)
        self.emit(run, "task.evidence", code, {"path": "", "ok": True, "simulated": True})
        if can_transition(task["state"], "code_finished"):
            self._set_state(run, task, "code_finished")
        if can_transition(task["state"], "accepted"):
            self._set_state(run, task, "accepted")
        return {"state": task["state"], "kind": "simulated", "evidence": evidence}

    def _build_task_context(
        self, run: RunState, code: str, card: TaskCard
    ) -> tuple[Any, dict[str, Any]]:
        """Assemble role/manual/shared sections and freeze metadata.

        Shared-skill bundle failures are fail-closed: the invalid bundle is not
        partially used, and the task still runs with role/manual context only.
        Manual memory is never silently truncated; a budget overflow drops the
        shared sections first (the assembler does that) and then fails closed
        without injecting an over-budget manual block.
        """

        from app.agents.task_context import (
            ContextBudgetExceeded,
            ContextSection,
            assemble_task_context,
        )
        from app.memory.task_context import build_task_role_sections
        from app.skills.shared_bundle import load_shared_bundle, select_shared_skills

        sections: list[ContextSection] = []
        meta: dict[str, Any] = {}
        memory_context_hash = ""
        try:
            sections, meta = build_task_role_sections(self, run, code)
            memory_context_hash = str(meta.get("memory_context_hash") or meta.get("context_hash") or "")
        except Exception:  # noqa: BLE001 - context must not break task execution
            logger.warning("task role memory unavailable for %s", code, exc_info=True)
            meta = {}
        bundle_hash = ""
        if SHARED_SKILLS_PATH.exists():
            try:
                bundle = load_shared_bundle(SHARED_SKILLS_PATH)
                if bundle is not None:
                    bundle_hash = bundle.sha256
                    sections.extend(
                        select_shared_skills(
                            bundle,
                            task_type=card.kind,
                            tags=(card.role,),
                            budget_chars=6000,
                        )
                    )
            except Exception:  # noqa: BLE001 - malformed local bundle is fail-closed
                # A broken/updated bundle never silently activates; keep the
                # previous context (empty here) and emit a visible warning.
                logger.warning("shared skill bundle rejected", exc_info=True)
                bundle_hash = ""
        try:
            snapshot = assemble_task_context(sections)
        except ContextBudgetExceeded:
            logger.warning("mandatory task context exceeds budget for %s", code, exc_info=True)
            snapshot = assemble_task_context([])
        meta = {
            **meta,
            "skill_bundle_hash": bundle_hash,
            "memory_context_hash": memory_context_hash,
            "context_hash": snapshot.context_hash,
        }
        return snapshot, meta

    async def _execute_task_locked(self, run: RunState, code: str) -> dict[str, Any]:
        await self._invalidate_if_drifted(run)
        await self._require_execution_authorization(run, "execute")
        self._require_execution_safety(run, code)
        automation_managed = self.automation.authorized(run)
        task = run.tasks[code]
        if task.get("needs_reconciliation"):
            raise GrantRejected(
                "needs_reconciliation",
                "task was interrupted without complete evidence; needs manual reconciliation",
                status_code=409,
            )
        card = TaskCard.model_validate(task["card"])
        unverified_deps = [dep for dep in card.depends_on if (run.tasks.get(dep) or {}).get("needs_reconciliation")]
        if unverified_deps:
            raise GrantRejected(
                "needs_reconciliation",
                f"predecessors need manual reconciliation: {', '.join(unverified_deps)}",
                status_code=409,
            )
        if run.status == "terminated":
            self.emit(run, "task.late_result_ignored", code, {"reason": "run terminated"}, "system")
            return {"state": task["state"], "kind": "已终止"}
        if task.get("locked_by") and not task.get("takeover_submit"):
            return {"state": task["state"], "kind": "locked"}
        context_snapshot, context_meta = self._build_task_context(run, code, card)
        if getattr(self, "simulated_executor", None) is not None:
            await self._auto_assign_task(run, code)
            self._begin_attempt(run, task, code, context_meta=context_meta)
            return await self._execute_simulated_task(run, task, code, card)
        # Real execution boundary: granted_v1 is validated before any revision
        # bump, state transition, worktree or command.  No Grant / missing spec
        # can never fall through to the legacy agent/commit/merge chain.
        grant: ExecutionGrant | None = None
        granted_spec: dict[str, Any] | None = None
        if run_execution_profile(run) == PROFILE_GRANTED:
            grant, granted_spec = await self._authorize_granted_execution(run, code)
            # F-08: platform policy ∩ Grant.allowed_tool_refs ∩ materialized
            # command/tool_refs.  Runs before preflight, worktree, writes and
            # any process, so a denial has no side effects.
            authorize_granted_command(
                granted_spec.get("command") or [],
                grant_tool_refs=grant.allowed_tool_refs,
                spec_tool_refs=granted_spec.get("tool_refs") or [],
                platform_whitelist=self._whitelist(),
                platform_forbidden=self._forbidden(),
            )
            # F-06: no isolation backend means no execution side effects at all.
            blocked = self._block_unless_isolated(run, task, code)
            if blocked is not None:
                return blocked
        await self._auto_assign_task(run, code)
        if self.projects_root and run_execution_profile(run) != PROFILE_GRANTED and not self.automation.authorized(run):
            dependency_root = self.run_directory(run) / "repo"
            await self.prepare_project_environment(run.project_id, dependency_root if dependency_root.exists() else None)
        task["revision"] = int(task.get("revision") or 1) + 1
        if task["state"] == "ready":
            self._set_state(run, task, "scheduled")
        if self._task_over_budget(run, task):
            task["last_error"] = "token_budget"
            if can_transition(task["state"], "budget_or_stuck"):
                self._set_state(run, task, "budget_or_stuck")
            self.emit(run, "budget.exceeded", code, {"used": task.get("tokens_used")})
            await self._record_execution_failure(run, task, "预算耗尽", "token_budget")
            return {"state": task["state"], "kind": "预算耗尽"}
        repo = self._ensure_run_repo(run)
        attempt_branch = self._task_branch(run, code)
        integration_hint = ""
        if granted_spec is not None and grant is not None:
            attempt_branch = self._task_branch(run, code, grant.feature_branch)
            integration_hint = grant.base_branch
        # Freeze the base commit / integration ref before any worktree, write
        # or process.  Verification later uses these exact snapshots.
        self._begin_attempt(
            run,
            task,
            code,
            repo=repo,
            branch=attempt_branch,
            integration_hint=integration_hint,
            context_meta=context_meta,
        )
        if granted_spec is not None and grant is not None:
            return await self._execute_granted_task(run, code, task, card, granted_spec, grant)
        wt = self.run_directory(run) / "wt" / code
        try:
            if not wt.exists():
                create_worktree(repo, wt, self._task_branch(run, code))
            from app.workspace.gitops import sync_worktree_with_integration

            integration_sha = checked_git(repo, "rev-parse", "HEAD")
            # Preserve the base of an explicitly prepared first manual attempt.
            # Only authorized automation or retries import newer upstream changes.
            if (self.automation.authorized(run) or task.get("attempt_history")) and sync_worktree_with_integration(wt, integration_sha):
                self.emit(run, "task.upstream_synced", code, {"integration_sha": integration_sha})
        except Exception as exc:  # noqa: BLE001
            kind = "合并冲突" if "integration_sync_conflict" in str(exc) else "环境故障"
            return await self._finish_failure(run, task, card, kind, str(exc), _exc_fields(exc))
        try:
            from app.workspace.gitops import remove_unscoped_added_files

            cleaned_unscoped = remove_unscoped_added_files(wt, integration_sha, list(card.write_set))
        except Exception as exc:  # noqa: BLE001
            cleaned_unscoped = []
            self.emit(run, "task.attempt_cleanup_failed", code, {"reason": str(exc)})
        if cleaned_unscoped:
            task["attempt"]["cleaned_unscoped"] = cleaned_unscoped
            self.emit(run, "task.unscoped_attempt_cleaned", code, {"paths": cleaned_unscoped})
        diff_baseline = wt.parent / f"{code}-baseline"
        try:
            if diff_baseline.exists():
                shutil.rmtree(diff_baseline)
            shutil.copytree(
                wt, diff_baseline, symlinks=True,
                ignore=shutil.ignore_patterns(
                    ".git", "node_modules", ".venv", "__pycache__", ".pytest_cache",
                    ".hexagraph", ".ruff_cache", ".mypy_cache", ".coverage", ".tox",
                    "htmlcov", "*.egg-info",
                ),
            )
            task["attempt"]["diff_baseline"] = str(diff_baseline)
        except OSError:
            diff_baseline = None
            self.emit(run, "task.diff_baseline_missing", code, {"reason": "baseline copy failed"})
        if self.automation.authorized(run):
            from app.workflow.rework.test_drafts import install_reviewed_test

            self.automation.check(run)
            try:
                prepared = install_reviewed_test(self, run, task, card)
            except (OSError, ValueError) as exc:
                return await self._finish_failure(run, task, card, "代码缺陷", str(exc), {"search_stalled": True})
            if prepared:
                with self._usage_scope(run, task):
                    return await self._accept_review_merge(
                        run, code, wt, [prepared], automation_managed=automation_managed
                    )
        visible: dict[str, Any] = {
            "task_card": card.model_dump(),
            "interfaces": task.get("interfaces") or [
                item for item in (run.artifacts.get("design") or {}).get("interfaces", [])
                if item.get("code") in card.sources
            ],
            "provider_outputs": [
                {"task": key, "module": item["card"]["module"], "outputs": item["card"].get("outputs", [])}
                for key, item in run.tasks.items() if item.get("state") == "done" and
                item.get("card", {}).get("kind") == "impl" and any(
                    ref.get("provider") == item["card"].get("module") and ref.get("code") in card.sources
                    for ref in (run.artifacts.get("design") or {}).get("interfaces", []))
            ],
            "dependency_outputs": self._dep_outputs(run, card),
            "execution_policy": {"allowed_commands": self._whitelist(), "forbidden_commands": self._forbidden(),
                                 "write_set": list(card.write_set), "revision_tool": "request_task_revision"},
        }
        rework_context = task.get("rework_context")
        if task.get("prev_output") or task.get("review_issues") or int(task.get("repair_rounds") or 0) > 0 or rework_context:
            from app.workflow.rework.retry import retry_context

            visible["prev_output"] = "\n".join(filter(None, [task.get("prev_output"), retry_context(task)]))
            visible["review_issues"] = list(task.get("review_issues") or [])
            if rework_context:
                context_lines = [
                    f"返工问题：{rework_context.get('title') or rework_context.get('problem_id') or ''}",
                    str(rework_context.get("detail") or ""),
                ]
                if rework_context.get("decision_reason"):
                    context_lines.append("决策理由：" + str(rework_context["decision_reason"]))
                if rework_context.get("evidence_refs"):
                    context_lines.append("证据：" + "、".join(str(item) for item in rework_context["evidence_refs"]))
                visible["review_issues"].append({
                    "text": "\n".join(line for line in context_lines if line).strip()[:6000],
                    "blocking": True,
                    "kind": "返工",
                })
        def request_local_revision(arguments: dict[str, Any]) -> None:
            from app.execution.baseline import hash_artifact
            from app.workflow.rework.task_revision import TaskRevisionPatch, build_revision, existing_repairs, test_command

            required = {"reason", "description", "test_file"}
            if not required <= set(arguments) or set(arguments) - required - {"input_file", "provider_repair", "contract_repair"} or not str(arguments.get("reason") or "").strip():
                raise ValueError("请提供修订理由、完整说明和测试文件")
            arguments = dict(arguments)
            waiting_for = None
            if card.role == "tester" and arguments.get("contract_repair") and not (arguments.get("provider_repair") or arguments.get("input_file")):
                matches = existing_repairs(run, card)
                request_spec = arguments["contract_repair"]
                requested_path = request_spec.get("path") if isinstance(request_spec, dict) else None
                if len(matches) == 1 and requested_path in run.tasks[matches[0]]["card"]["inputs"]:
                    waiting_for = matches[0]
                    arguments.pop("contract_repair")
            if card.role == "tester" and arguments.get("input_file") and not (arguments.get("contract_repair") or arguments.get("provider_repair")):
                # Older tester prompts used input_file. Never grant production writes to the tester.
                source = str(arguments.pop("input_file"))
                if source not in card.inputs:
                    raise ValueError("只能申请修复本任务已声明的直接输入")
                import re
                name = re.sub(r"[^a-zA-Z0-9_]", "_", card.code).lower()
                path = f"tests/test_{name}_contract.py" if source.endswith(".py") else f"tests/{name}.contract.test.js"
                arguments["contract_repair"] = {"path": source, "test_file": path, "description":
                    f"修复 {source} 与 {card.code} 的接口兼容性，保留原有行为，新增 {path} 验证以下问题：{arguments['reason']}"}
            test_file = str(arguments["test_file"])
            command = test_command(test_file)
            checks = [c.model_dump() for c in card.acceptance]
            if not any(c.cmd == command for c in card.acceptance):
                checks.append({"cmd": command, "pass_criteria": "真实业务模块行为断言全部通过",
                               "from_criterion": card.acceptance[0].from_criterion})
            elif not waiting_for and not arguments.get("input_file") and not arguments.get("provider_repair") and not arguments.get("contract_repair") and test_file in card.write_set:
                raise ValueError("该测试和写入权限已存在。请直接修复，或通过 contract_repair / provider_repair 明确缺失的上游产物，不能重复追加验收。")
            patch = TaskRevisionPatch(task_code=code, expected_card_hash=hash_artifact(card.model_dump()),
                                      description=str(arguments["description"]), write_set=list(dict.fromkeys([*card.write_set, test_file])),
                                      input_file=arguments.get("input_file"), provider_repair=arguments.get("provider_repair"),
                                      contract_repair=arguments.get("contract_repair"), wait_for_repair=waiting_for,
                                      acceptance=checks)
            build_revision(self, run, TaskGraph.model_validate(run.artifacts["plan"]), patch, str(arguments["reason"]))
            task["revision_request"] = {"patch": patch.model_dump(mode="json", exclude_none=True), "reason": str(arguments["reason"])}
            self.emit(run, "task.local_revision_requested", code, {"reason": str(arguments["reason"]), "test_file": test_file})

        tools = TaskToolset(
            wt,
            list(card.write_set),
            whitelist=self._whitelist(),
            timeout=int((run.limits.get("orchestrator") or {}).get("attempt_timeout_s") or 600),
            env_allow=list(self.profile.get("env_allowlist") or ["PATH"]),
            truncate=int(self.profile.get("output_truncate") or 8000),
            on_denied=lambda _kind, rel: self.emit(run, "task.write_denied", code, {"path": rel}),
            forbidden=self._forbidden(),
            authorize=(lambda: self.automation._wait_unpaused(run, "executing")) if self.automation.authorized(run) else None,
            before_command=(
                lambda: self.prepare_automation_environment(run, wt)
            ) if self.automation.authorized(run) else None,
            request_revision=request_local_revision,
        )
        bot_kwargs: dict[str, Any] = {}
        if self.automation.authorized(run):
            bot_kwargs = {
                "bot_id": task["assignment"]["assignee_bot_id"],
                "run_id": run.id, "project_id": run.project_id,
            }
        # Legacy tool-agent path: the only path that injects a task context block
        # into the prompt, so ``context_injected`` is true (even when the block
        # renders empty).  Configured only once the worktree exists, right before
        # the agent call it observes.  Steps live on the current attempt and are
        # pushed on the run event bus; recording never changes the tool policy.
        recorder = ExecutionTraceRecorder(
            execution_path=EXECUTION_PATH_LEGACY,
            context_injected=True,
            attempt=task["attempt"],
            emit=lambda kind, payload: self.emit(run, kind, code, payload),
        )
        task["attempt"]["execution_path"] = EXECUTION_PATH_LEGACY
        task["attempt"]["context_injected"] = True
        env_retries = 0
        max_env = int((run.limits.get("orchestrator") or {}).get("max_env_retries") or 3)
        result: Any = None
        with self._usage_scope(run, task):
            while True:
                try:
                    result = await run_tool_agent(
                        "coder" if card.role == "coder" else "tester",
                        visible,
                        tools,
                        registry=self.registry,
                        gateway=self._gateway_for(run),
                        max_steps=int(card.budget.max_tool_steps or (run.limits.get("orchestrator") or {}).get("max_tool_steps") or 30),
                        context_block=context_snapshot.render() if context_snapshot else "",
                        on_step=recorder.observe,
                        **bot_kwargs,
                    )
                    break
                except Exception as exc:  # noqa: BLE001
                    from app.tools.taskset import SearchStalled, TaskRevisionRequested

                    if isinstance(exc, SearchStalled):
                        return await self._finish_failure(run, task, card, "代码缺陷", str(exc), {"search_stalled": True})
                    if isinstance(exc, TaskRevisionRequested):
                        return await self._finish_failure(run, task, card, "任务描述问题", str(exc), {"revision_requested": True})
                    fields = _exc_fields(exc)
                    kind = classify(fields)
                    if kind == "环境故障" and env_retries < max_env:
                        env_retries += 1
                        await asyncio.sleep(0.01 * (2**env_retries))
                        continue
                    return await self._finish_failure(run, task, card, kind, str(exc), fields)
            if isinstance(result, dict) and result.get("done") is False:
                # summary 为空时不得兜底成 "max tool steps"：只有步数真正耗尽
                # （summary 本身就是该字符串）才允许它进入 last_error。
                return await self._finish_failure(run, task, card, "代码缺陷", tool_agent_failure_summary(result), {"exit_code": 1})
            if run.status == "terminated":
                self.emit(run, "task.late_result_ignored", code, {"reason": "run terminated"}, "system")
                return {"state": task["state"], "kind": "已终止"}
            return await self._accept_review_merge(
                run, code, wt, list(tools.written), automation_managed=automation_managed
            )

    async def _execute_granted_task(
        self,
        run: RunState,
        code: str,
        task: dict[str, Any],
        card: TaskCard,
        spec: dict[str, Any],
        grant: ExecutionGrant,
    ) -> dict[str, Any]:
        """granted_v1 branch: write only inside an isolated per-task worktree."""
        attempt = task.get("attempt")
        recorder: ExecutionTraceRecorder | None = None
        if isinstance(attempt, dict):
            # granted_v1 never injects a prompt block: its single recorded step
            # (when a command really runs) is the authorized command itself.
            recorder = ExecutionTraceRecorder(
                execution_path=EXECUTION_PATH_GRANTED,
                context_injected=False,
                attempt=attempt,
                emit=lambda kind, payload: self.emit(run, kind, code, payload),
            )
            attempt["execution_path"] = EXECUTION_PATH_GRANTED
            attempt["context_injected"] = False
        generation_id = self._generations.new_id(run.id)
        command = [str(part) for part in (spec.get("command") or [])]
        # F-08 re-check at the wrapper boundary, before any worktree or write.
        authorize_granted_command(
            command,
            grant_tool_refs=grant.allowed_tool_refs,
            spec_tool_refs=spec.get("tool_refs") or [],
            platform_whitelist=self._whitelist(),
            platform_forbidden=self._forbidden(),
        )
        blocked = self._block_unless_isolated(run, task, code)
        if blocked is not None:
            return blocked
        repo = self._ensure_run_repo(run)
        wt = self.run_directory(run) / "wt" / f"granted-{code}"
        branch = self._task_branch(run, code, grant.feature_branch)
        try:
            create_worktree(repo, wt, branch)
        except Exception as exc:  # noqa: BLE001
            return await self._finish_failure(run, task, card, "环境故障", str(exc), _exc_fields(exc))
        writes = [
            WriteSpec(path=str(item.get("path") or ""), content=str(item.get("content") or ""))
            for item in (spec.get("writes") or [])
            if isinstance(item, dict)
        ]
        command = [str(part) for part in (spec.get("command") or [])]
        command_started = time.perf_counter()
        try:
            result = await execute_task_granted(
                run.id,
                code,
                grant,
                isolation_root=wt,
                writes=writes,
                test_command=command,
                write_set=list(card.write_set),
                whitelist=self._whitelist(),
                env_allow=list(self.profile.get("env_allowlist") or ["PATH"]),
                timeout=int((run.limits.get("orchestrator") or {}).get("attempt_timeout_s") or 600),
                tool_refs=list(spec.get("tool_refs") or []),
                spec_command=command,
            )
        except CommandDenied as exc:
            return await self._finish_failure(run, task, card, "任务描述问题", str(exc), {"exit_code": 1})
        except IsolationUnavailable as exc:
            task["last_error"] = "isolation_preflight_failed"
            self.emit(run, "task.isolation_blocked", code, {"reason": exc.reason, "backend": exc.backend})
            return {"state": task["state"], "kind": "BLOCKED", "isolation_backend": exc.backend, "reason": exc.reason}
        # Exactly one command step, and only when the authorized command really
        # ran.  granted_v1 is never expanded into a fake multi-step tool loop.
        # A result object without command details (test double / no command)
        # records 0 steps instead of inventing one.
        ran_argv = getattr(result, "argv", None)
        if recorder is not None and ran_argv:
            exit_code = getattr(result, "exit_code", None)
            recorder.observe_granted_command(
                list(ran_argv),
                {"output": getattr(result, "output", ""), "exit_code": exit_code},
                duration_ms=max(int((time.perf_counter() - command_started) * 1000), 0),
                exit_code=exit_code,
            )
        if not self._generations.is_current(run.id, generation_id):
            # P5: pause/terminate/replan bumped the generation.  A late tool or
            # LLM reply must not write evidence, state or files.
            self.emit(run, "task.late_result_ignored", code, {"reason": "stale generation"})
            return {"state": task["state"], "kind": "ignored", "reason": "stale_generation"}
        task.setdefault("evidence", []).append(result.evidence)
        self.emit(run, "task.evidence", code, {"path": result.evidence_path, "ok": result.ok})
        if result.ok:
            if can_transition(task["state"], "code_finished"):
                self._set_state(run, task, "code_finished")
            if can_transition(task["state"], "accepted"):
                self._set_state(run, task, "accepted")
            self._refresh_ready(run)
            self._maybe_tasks_complete(run)
            return {"state": task["state"], "kind": "done", "evidence": result.evidence}
        if can_transition(task["state"], "env_fail"):
            self._set_state(run, task, "env_fail", reason="offline test failed")
        return {"state": task["state"], "kind": "代码缺陷", "evidence": result.evidence}

    async def _accept_review_merge(
        self,
        run: RunState,
        code: str,
        wt: Path,
        written: list[str] | None,
        *,
        automation_managed: bool | None = None,
    ) -> dict[str, Any]:
        task = run.tasks[code]
        card = TaskCard.model_validate(task["card"])
        self._require_execution_safety(run, code)
        if run_execution_profile(run) == PROFILE_GRANTED:
            raise GrantRejected(
                "granted_manual_merge_disabled",
                "granted_v1 runs never use the legacy review/merge path",
                status_code=409,
            )
        snapshot = str((task.get("attempt") or {}).get("diff_baseline") or "")
        if snapshot and Path(snapshot).is_dir():
            from app.execution.diff_gate import check_diff_gate

            gate = check_diff_gate(
                baseline=Path(snapshot),
                candidate=wt,
                write_set=list(card.write_set),
                artifact_patterns=[
                    ".git", "__pycache__", ".pytest_cache", ".hexagraph", "node_modules",
                    ".venv", "*.pyc", "dist/", "build/", ".ruff_cache", ".mypy_cache",
                    ".coverage", ".tox", "htmlcov", "*.egg-info/",
                ],
            )
            if not gate.ok:
                message = "diff gate 拒绝合并: " + "; ".join(
                    f"{item.path} ({item.reason})" for item in gate.violations
                )
                return await self._finish_failure(
                    run, task, card, "代码缺陷", message,
                    {
                        "diff_gate": [
                            {"path": item.path, "reason": item.reason, "detail": item.detail}
                            for item in gate.violations
                        ],
                        "changed_paths": gate.changed_paths,
                    },
                )
        if run.status == "terminated":
            self.emit(run, "task.late_result_ignored", code, {"reason": "run terminated"}, "system")
            return {"state": task["state"], "kind": "已终止"}
        repo = self.run_directory(run) / "repo"
        if not card.acceptance:
            return await self._finish_failure(run, task, card, "任务描述问题", "验收命令为空", {"exit_code": 1})

        from app.workflow.delivery import inspect_delivery

        delivery_fix = any(c.get("source_kind") == "delivery" and c.get("status") == "adopted"
                           and code in c["affected"] for c in run.artifacts.get("workflow_candidates", {}).values())
        if delivery_fix:
            prior = run.artifacts.get("delivery_check") or {}
            check = await asyncio.to_thread(inspect_delivery, wt, compile_assets=True, expected_mini=prior.get("kind") == "wechat")
            if check["issues"] and set(check["paths"]) & set(card.write_set):
                return await self._finish_failure(run, task, card, "代码缺陷", "交付复验：" + "；".join(check["issues"]), {})

        from app.execution.authorization import local_execution_test_authorized

        managed = self.automation.authorized(run) if automation_managed is None else automation_managed
        standalone_local = (
            run_execution_profile(run) == PROFILE_LEGACY
            and not managed
            and local_execution_test_authorized(self)
        )
        if run.artifacts.get("automation") and not standalone_local:
            self.automation.check(run)
        if managed:
            await self.prepare_automation_environment(run, wt)
        cmd_results: list[dict[str, Any]] = []
        denied = False
        timeout = False
        for check in card.acceptance:
            try:
                cmd_out = await run_command(
                    list(check.cmd),
                    cwd=wt,
                    whitelist=self._whitelist(),
                    timeout=int((run.limits.get("orchestrator") or {}).get("attempt_timeout_s") or 600),
                    env_allow=list(self.profile.get("env_allowlist") or ["PATH"]),
                    truncate=int(self.profile.get("output_truncate") or 8000),
                    forbidden=self._forbidden(),
                )
            except CommandDenied as exc:
                denied = True
                cmd_results.append({"cmd": list(check.cmd), "denied": True, "exit_code": 1, "output": str(exc)})
                break
            cmd_results.append({**cmd_out, "cmd": list(check.cmd)})
            if cmd_out.get("error_category") == "command_unavailable":
                return await self._finish_failure(
                    run, task, card, "任务描述问题", str(cmd_out["output"]),
                    {"command_unavailable": True, "cmd": list(check.cmd)},
                )
            if cmd_out.get("timeout"):
                timeout = True
        output = "\n".join(str(item.get("output") or "") for item in cmd_results)
        task["prev_output"] = output
        if denied:
            return await self._finish_failure(run, task, card, "任务描述问题", "验收命令被拒", {"exit_code": 1, "denied": True})
        if timeout:
            return await self._finish_failure(run, task, card, "环境故障", "验收超时", {"timeout": True, "exit_code": -1})

        verdicts = []
        for item in cmd_results:
            code_i = int(item.get("exit_code") if item.get("exit_code") is not None else 1)
            verdict = judge_command(item["cmd"], code_i, str(item.get("output") or ""), self._judge_patterns())
            verdicts.append({"cmd": item["cmd"], **verdict})
        # Manual takeover has no executor attempt.
        if isinstance(task.get("attempt"), dict):
            task["attempt"]["command_verdicts"] = verdicts
        else:
            task["command_verdicts"] = verdicts
        exit_code = next((v["exit_code"] for v in verdicts if v["exit_code"]), 0)
        judged = {"passed": bool(verdicts) and all(v["passed"] for v in verdicts),
                  "exit_code": exit_code, "commands": verdicts,
                  "zero_tests": any(v["zero_tests"] for v in verdicts),
                  "all_skipped": any(v["all_skipped"] for v in verdicts)}

        # Compare the complete task branch with its integration ancestor. HEAD~1
        # loses earlier repair commits; diffing the working tree after commit
        # loses every change. Pin the integration SHA before committing so a
        # parallel integration cannot change the review's baseline.
        integration_sha = (task.get("attempt") or {}).get("integration_ref_sha") or checked_git(repo, "rev-parse", "HEAD")
        review_base = checked_git(wt, "merge-base", "HEAD", integration_sha)
        sha = commit(wt, f"{code} attempt")
        names = [
            rel for rel in checked_git(wt, "diff", "--no-renames", "--name-only", "-z", review_base, sha, "--").split("\0")
            if rel and not _ignore_write_noise(rel)
        ]
        reused_artifacts = []
        if not names:
            from app.workflow.artifact_reuse import ReuseNotProven, collect_existing_outputs

            if not judged["passed"]:
                return await self._finish_failure(run, task, card, classify(judged), output, judged)
            try:
                reused_artifacts = collect_existing_outputs(repo, wt, card.model_dump(), task["attempt"]["base_commit"], sha, checked_git(repo, "rev-parse", "HEAD"))
            except ReuseNotProven as exc:
                kind = "代码缺陷" if card.outputs else "任务描述问题"
                return await self._finish_failure(run, task, card, kind, f"没有可证明的既有产物：{exc}", {"output_reuse_unproven": True})
        self._sync_project_history(run)
        extras = []
        for rel in names:
            try:
                if not in_write_set((wt / rel).resolve() if (wt / rel).exists() else wt / rel, wt, list(card.write_set)):
                    extras.append(rel)
            except Exception:  # noqa: BLE001
                extras.append(rel)
        if extras:
            self.emit(run, "task.write_denied", code, {"paths": extras})
            return await self._finish_failure(run, task, card, "任务描述问题", f"写集外: {extras}", {"exit_code": 1})

        if task["state"] == "running":
            self._set_state(run, task, "code_finished")
        review_diff = checked_git(
            wt, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
            review_base, sha, "--", *names,
        )
        try:
            review = await call_agent(
                "code_reviewer",
                {
                    "task_card": card.model_dump(),
                    "interfaces": [
                        item for item in (run.artifacts.get("design") or {}).get("interfaces", [])
                        if item.get("code") in set(card.inputs + card.sources)
                        or item.get("provider") == card.module or card.module in item.get("consumers", [])
                    ],
                    "diff": review_diff, "command_output": output,
                    "reused_artifacts": reused_artifacts,
                },
                registry=self.registry,
                gateway=self._gateway_for(run),
            )
        except AgentOutputError as exc:
            return await self._finish_failure(run, task, card, "代码缺陷", str(exc), {"exit_code": 1})
        issues = list(getattr(review, "issues", []) or [])
        task["review_issues"] = [i.model_dump() if hasattr(i, "model_dump") else i for i in issues]
        blocking = any(getattr(i, "blocking", False) for i in issues)
        verdict = getattr(review, "verdict", "fail")
        # Non-blocking observations are advisory. Only an explicit blocking
        # issue (or a fail verdict with no concrete issue at all) stops merge.
        review_passed = verdict == "pass" or (bool(issues) and not blocking)
        if judged["passed"] and review_passed:
            regression_fail = ""
            async with self._merge_lock_for(run):
                if run.artifacts.get("automation") and not standalone_local:
                    self.automation.check(run)
                merged = merge(repo, self._task_branch(run, code))
                if merged["ok"]:
                    regression = await self._run_regression(run, repo, code)
                    if not regression["ok"]:
                        rollback_merge(repo, str(merged["before"]))
                        regression_fail = str(regression["reason"] or "regression failed")
                    else:
                        if reused_artifacts:
                            from app.workflow.artifact_reuse import collect_existing_outputs, make_reuse_proof

                            # Recheck after parallel integrations and regression;
                            # a passing old check cannot bless changed outputs.
                            try:
                                collect_existing_outputs(repo, wt, card.model_dump(), task["attempt"]["base_commit"], sha, checked_git(repo, "rev-parse", "HEAD"))
                            except ValueError as exc:
                                return await self._finish_failure(run, task, card, "环境故障", f"集成期间产物发生变化，请重新验收：{exc}", {})
                            task["attempt"]["artifact_reuse"] = make_reuse_proof(task, task["attempt"]["base_commit"], sha, reused_artifacts, cmd_results)
                            self.emit(run, "task.artifacts_reused", code, {"paths": [a["path"] for a in reused_artifacts], "commit": sha})
                        self._sync_project_history(run, accepted=True)
                        task["last_error"] = ""
                        self._set_state(run, task, "accepted")
                        task["locked_by"] = ""
                        task["takeover_submit"] = False
                        task["evidence"].append({"kind": "command", "summary": output, "path": str(wt)})
                        task["evidence"].append({"kind": "review", "summary": "pass", "path": ""})
                        task["evidence"].append({"kind": "merge", "summary": sha, "path": ""})
                        self._unlock_origin_after_conflict(run, task)
                        self._refresh_ready(run)
                        self._maybe_tasks_complete(run)
                        return {"state": "done"}
            if regression_fail:
                if self.automation.authorized(run) and regression.get("failures"):
                    from app.workflow.rework.retry import regression_request

                    request = regression_request(self, run, task, regression["failures"])
                    if request:
                        task["revision_request"] = request
                        self.emit(run, "task.local_revision_requested", code, {
                            "reason": request["reason"], "tests": request["regression_tests"],
                        })
                        return await self._finish_failure(run, task, card, "任务描述问题", request["reason"],
                                                          {"revision_requested": True})
                return await self._finish_failure(run, task, card, "代码缺陷", regression_fail, {"exit_code": 1})
            return self._spawn_conflict_task(run, code, merged)
        fields = {
            "exit_code": judged["exit_code"],
            "review_blocking": blocking,
            "zero_tests": judged["zero_tests"],
            "all_skipped": judged["all_skipped"],
            "same_signature": bool(task["signatures"] and task["signatures"][-1] == failure_signature(output)),
        }
        kind = classify(fields)
        return await self._finish_failure(run, task, card, kind, output, fields)

    def _sync_task_ids(self, run: RunState) -> None:
        for code in run.tasks:
            try:
                kind, n = IdAllocator.parse(code)
            except ValueError:
                continue
            if kind == "T":
                run.ids.set_at_least("T", n)

    def _spawn_conflict_task(self, run: RunState, origin_code: str, merged: dict[str, Any]) -> dict[str, Any]:
        origin = run.tasks[origin_code]
        origin["last_error"] = "合并冲突"
        if can_transition(origin["state"], "merge_conflict"):
            self._set_state(run, origin, "merge_conflict", extra={"kind": "合并冲突"})
        conflicts = [str(item) for item in (merged.get("conflicts") or [])]
        write_set = [path for path in conflicts if path not in {"conflict", ""}]
        if not write_set:
            write_set = list(origin["card"].get("write_set") or [])
        self._sync_task_ids(run)
        code = run.ids.next("T")
        card = TaskCard(
            code=code,
            title=f"冲突解决 {origin_code}",
            kind="impl",
            module=str(origin["card"].get("module") or "M1"),
            sources=list(origin["card"].get("sources") or []),
            description=f"冲突解决\n冲突文件: {conflicts}\n{merged.get('output') or ''}",
            write_set=write_set,
            outputs=write_set,
            acceptance=list(origin["card"].get("acceptance") or []),
            depends_on=[],
            points=int(origin["card"].get("points") or 1),
            priority="P0",
            role=origin["card"].get("role") or "coder",
        )
        run.tasks[code] = {
            "id": f"{run.id}:{code}",
            "code": code,
            "state": "pending",
            "revision": 1,
            "card": card.model_dump(),
            "repair_rounds": 0,
            "signatures": [],
            "evidence": [],
            "paused": False,
            "locked_by": "",
            "tokens_used": 0,
            "prev_output": str(merged.get("output") or ""),
            "review_issues": [],
            "conflict_resolve": True,
            "conflict_of": origin_code,
        }
        spawned = run.tasks[code]
        if spawned["state"] == "pending":
            self._set_state(run, spawned, "deps_met", extra={"kind": "冲突解决"})
        self.emit(run, "task.spawned", code, {"kind": "冲突解决", "of": origin_code, "write_set": write_set})
        return {"state": "blocked", "kind": "合并冲突", "conflict_task": code}

    def _unlock_origin_after_conflict(self, run: RunState, task: dict[str, Any]) -> None:
        if not task.get("conflict_resolve"):
            return
        origin = run.tasks.get(str(task.get("conflict_of") or ""))
        if not origin:
            return
        repo = self.run_directory(run) / "repo"
        wt = self.run_directory(run) / "wt" / origin["code"]
        try:
            remove_worktree(repo, wt)
        except Exception:  # noqa: BLE001
            if wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
        origin["last_error"] = ""
        if can_transition(origin["state"], "conflict_resolved"):
            self._set_state(run, origin, "conflict_resolved")

    async def _finish_failure(
        self,
        run: RunState,
        task: dict[str, Any],
        card: TaskCard,
        kind: str,
        output: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        if run.status == "terminated":
            self.emit(run, "task.late_result_ignored", str(task.get("code") or ""), {"reason": "run terminated"}, "system")
            return {"state": task["state"], "kind": "已终止"}
        if run_execution_profile(run) == PROFILE_GRANTED:
            # Defect recursion re-enters execute_task(); validate the bound grant
            # before this failure handler mutates signatures/repair rounds/state.
            await self._authorize_granted_execution(run, str(task.get("code") or ""))
        output = str(output or "").strip() or "\n".join(str(issue.get("text") or "") for issue in task.get("review_issues", [])) or kind
        sig = failure_signature(output)
        # Repetition is evidence of a stuck repair, not evidence that the PLAN
        # is wrong. Preserve the diagnosed category and bounded repair limit.
        task["signatures"].append(sig)
        task["prev_output"] = output
        extra = {"kind": kind}
        task["last_error"] = output or kind
        extra["error"] = task["last_error"]
        if kind == "代码缺陷":
            task["repair_rounds"] = int(task.get("repair_rounds") or 0) + 1
            limit = int((run.limits.get("orchestrator") or {}).get("max_repair_rounds") or 6)
            from app.workflow.rework.retry import repeated_failure

            repeated = repeated_failure(task, output)
            exhausted = output == "max tool steps" or fields.get("search_stalled") or repeated
            if repeated:
                self.emit(run, "task.retry_stopped", card.code, {"reason": "同一基线连续发生相同失败，停止自动重试"})
                output = "同一基线连续发生相同失败，已停止自动重试。请核对失败证据和上游依赖。\n" + output
                task["last_error"] = task["prev_output"] = output
            if exhausted or task["repair_rounds"] >= limit:
                event = "repair_exceeded" if can_transition(task["state"], "repair_exceeded") else "budget_or_stuck"
                self._set_state(run, task, event, extra=extra)
            else:
                if task["state"] == "verifying":
                    self._set_state(run, task, "defect_repair", extra=extra)
                # Close this attempt before recursion replaces task["attempt"].
                self._finish_attempt(run, card.code, retrying=True)
                return await self.execute_task(run, card.code)
        elif kind == "任务描述问题":
            run.skip_continue.discard(str(task.get("code") or card.code))
            event = "task_issue" if can_transition(task["state"], "task_issue") else "budget_or_stuck"
            self._set_state(run, task, event, extra=extra)
            self._refresh_ready(run)
            problem = await self._record_execution_failure(run, task, kind, output)
            result = self._gate(run, "重排提案", {"task": card.code, "kind": kind, "local_revision_required": True,
                                                 "problem_id": (problem or {}).get("problem_id")})
            result["kind"] = kind
            return result
        elif kind == "环境故障":
            event = "env_fail" if can_transition(task["state"], "env_fail") else "env_or_conflict"
            self._set_state(run, task, event, extra=extra)
        else:
            event = "task_issue" if can_transition(task["state"], "task_issue") else "budget_or_stuck"
            self._set_state(run, task, event, extra=extra)
        if task.get("conflict_resolve"):
            origin = run.tasks.get(str(task.get("conflict_of") or ""))
            if origin:
                origin["last_error"] = "冲突解决失败"
                if can_transition(origin["state"], "conflict_failed"):
                    self._set_state(run, origin, "conflict_failed", extra={"kind": "合并冲突"})
        await self._record_execution_failure(run, task, kind, output)
        return {"state": task["state"], "kind": kind}

    async def _record_execution_failure(self, run: RunState, task: dict[str, Any], kind: str, output: str) -> dict | None:
        # Persist stopped failures, rather than duplicating each internal repair
        # iteration or turning every downstream dependency wait into a defect.
        from app.workflow.rework.failures import record_failure

        if task.get("state") in {"failed", "needs_human"}:
            return await record_failure(self, run, task, kind, output)
        return None

    def _dep_outputs(self, run: RunState, card: TaskCard) -> list[dict[str, Any]]:
        outs = []
        for dep in card.depends_on:
            other = run.tasks.get(dep)
            if other:
                outs.append({"code": dep, "state": other["state"], "evidence": other.get("evidence") or []})
        return outs

    async def _run_regression(self, run: RunState, repo: Path, code: str = "") -> dict[str, Any]:
        self._require_execution_safety(run, code)
        if run_execution_profile(run) == PROFILE_GRANTED:
            raise GrantRejected(
                "granted_force_pass_disabled",
                "granted_v1 runs never use the legacy regression/force-pass path",
                status_code=409,
            )
        automated = self.automation.authorized(run)
        if automated:
            await self.prepare_automation_environment(run, repo)
        patterns = self._judge_patterns()
        timeout = int((run.limits.get("orchestrator") or {}).get("attempt_timeout_s") or 600)
        env_allow = list(self.profile.get("env_allowlist") or ["PATH"])
        whitelist = self._whitelist()
        commands: list[list[str]] = []
        for task in run.tasks.values():
            if task["state"] != "done" and not (automated and task["code"] == code):
                continue
            card = TaskCard.model_validate(task["card"])
            for check in card.acceptance:
                commands.append(list(check.cmd))
        test_cmd = self.profile.get("test_command")
        if test_cmd and not automated:
            commands.append(list(test_cmd))
        if not commands:
            return {"ok": True, "reason": ""}
        failures = []
        for raw in dict.fromkeys(tuple(command) for command in commands):
            cmd = list(raw)
            try:
                out = await run_command(
                    cmd,
                    cwd=repo,
                    whitelist=whitelist,
                    timeout=timeout,
                    env_allow=env_allow,
                    forbidden=self._forbidden(),
                )
            except CommandDenied as exc:
                return {"ok": False, "reason": str(exc)}
            code_i = 1 if out.get("exit_code") is None else int(out.get("exit_code"))
            judged = judge_command(cmd, code_i, str(out.get("output") or ""), patterns)
            if out.get("timeout") or not judged["passed"]:
                failure = str(out.get("output") or "regression failed")
                if not automated or not code or out.get("timeout") or out.get("error_category"):
                    return {"ok": False, "reason": failure}
                from app.workflow.rework.retry import failure_excerpt

                failures.append({"cmd": cmd, "output": failure_excerpt(failure)})
        if failures:
            return {"ok": False, "failures": failures,
                    "reason": "\n".join(" ".join(f["cmd"]) + "\n" + f["output"] for f in failures)[:8000]}
        return {"ok": True, "reason": ""}

    async def prepare_automation_environment(self, run: RunState, root: Path, *, initial: bool = False) -> None:
        from app.workspace.execution_environment import prepare

        async with self._environment_locks.setdefault(run.project_id, asyncio.Lock()):
            await prepare(self, run, root, initial=initial)

    async def _apply_replan(self, run: RunState, payload: dict[str, Any]) -> dict[str, Any]:
        spec = SpecDoc.model_validate(run.artifacts["spec"])
        design = DesignDoc.model_validate(run.artifacts["design"])
        with self._usage_scope(run):
            graph = await call_agent(
                "decomposer",
                {"spec": spec.model_dump(), "design": design.model_dump(), "rewrite": payload},
                registry=self.registry,
                gateway=self._gateway_for(run),
            )
        self._require_model(graph, TaskGraph, "decomposer")
        result = propose_replan(graph, spec, design, int((run.limits.get("plan") or {})["capacity_points"]))
        if not result["ok"]:
            return {"status": "replan_failed", "errors": result["errors"]}
        has_baseline = bool(run_approved_baseline_hashes(run) or run.artifacts.get("approvals"))
        if has_baseline:
            source = next(
                (item.get("id") for item in reversed(run.gates) if item.get("kind") == "重排提案"),
                "",
            )
            candidate = self._create_candidate(
                run,
                {"plan": graph.model_dump()},
                ["PLAN"],
                source_kind="replan",
                source_gate_id=str(source or ""),
                mode="replan",
            )
            return {
                "status": "awaiting_baseline_reapproval",
                "candidate_id": candidate["candidate_id"],
                "tasks": list(run.tasks),
            }
        for task in run.tasks.values():
            if task["state"] not in {"done", "skipped", "cancelled"} and can_transition(task["state"], "cancel"):
                self._set_state(run, task, "cancel")
        run.artifacts["plan"] = graph.model_dump()
        self._materialize_tasks(run)
        return {"status": "replanned", "tasks": list(run.tasks)}

    async def control_task(
        self,
        run: RunState,
        code: str,
        action: str,
        expected_revision: int,
        reason: str,
        actor: str = "owner",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # Retry/resume/takeover can re-enter the model or scheduler. On a retired
        # DeepSeek-only run they must fail clearly instead of silently using 百炼.
        if action in {"retry", "resume", "skip", "force-pass", "takeover", "submit-takeover"}:
            self._reject_retired(run)
        task = run.tasks[code]
        rework = (getattr(self, "rework_blockers", {}) or {}).get(run.id, {}) or {}
        if action in {"retry", "submit-takeover", "force-pass", "takeover"} and (
            rework.get(code) or rework.get("")
        ):
            raise GrantRejected(
                "rework_blocked",
                "task has an active rework problem or human pause; resolve it through the problem route",
                status_code=409,
            )
        if action in {"retry", "submit-takeover", "force-pass", "takeover"}:
            # Reject before changing state/revisions or creating a worktree: a
            # granted run must not be half-way through a control action while
            # the safety gate is closed.
            await self._invalidate_if_drifted(run)
            if task.get("needs_reconciliation"):
                raise GrantRejected(
                    "needs_reconciliation",
                    "task was interrupted without complete evidence; needs manual reconciliation",
                    status_code=409,
                )
            await self._require_execution_authorization(run, "execute")
            self._require_execution_safety(run, code)
        if run_execution_profile(run) == PROFILE_GRANTED:
            # Same boundary as execute_task: retry is authorized before state
            # changes, and the legacy takeover/force-pass paths stay unreachable.
            if action == "retry":
                await self._authorize_granted_execution(run, code)
            elif action in {"submit-takeover", "takeover"}:
                raise GrantRejected(
                    "granted_manual_merge_disabled",
                    "granted_v1 runs cannot use the legacy takeover workspace or merge",
                    status_code=409,
                )
            elif action == "force-pass":
                raise GrantRejected(
                    "granted_force_pass_disabled",
                    "granted_v1 runs cannot bypass verification with a legacy force-pass",
                    status_code=409,
                )
        if task["revision"] != expected_revision:
            raise RevisionConflict("revision mismatch")
        require_control(action, task["state"], reason=reason)
        prev = task["state"]
        extra = payload or {}
        if action == "pause":
            task["paused"] = True
        elif action == "resume":
            task["paused"] = False
        elif action == "retry":
            event = "retry" if task["state"] == "failed" else "human_retry"
            self._set_state(run, task, event, reason=reason, actor=actor)
            run.revision += 1
            self.emit(run, f"control.{action}", code, {"from": prev, "to": task["state"], "reason": reason, "rev": task["revision"]}, actor)
            return await self.execute_task(run, code)
        elif action == "skip":
            self._set_state(run, task, "human_skip", reason=reason, actor=actor)
            if extra.get("downstream", "continue") == "continue":
                run.skip_continue.add(code)
        elif action == "takeover":
            task["locked_by"] = actor
            if getattr(self, "simulated_executor", None) is not None:
                task["takeover_workspace"] = f"simulated://runs/{run.id}/wt/{code}"
            else:
                repo = self._ensure_run_repo(run)
                wt = self.run_directory(run) / "wt" / code
                if not wt.exists():
                    create_worktree(repo, wt, self._task_branch(run, code))
                task["takeover_workspace"] = str(wt)
        elif action == "submit-takeover":
            task["takeover_submit"] = True
            task["revision"] += 1
            run.revision += 1
            self.emit(run, f"control.{action}", code, {"from": prev, "to": task["state"], "reason": reason, "rev": task["revision"]}, actor)
            return await self._submit_takeover(run, code)
        elif action == "force-pass":
            simulated = getattr(self, "simulated_executor", None) is not None
            repo = self.run_directory(run) / "repo"
            if not simulated and repo.exists():
                regression = await self._run_regression(run, repo)
                if not regression["ok"]:
                    raise ValidationFailed("集成回归失败，不能强制通过")
            self._set_state(run, task, "force_pass", reason=reason, actor=actor)
            task["evidence"].append(
                {"kind": "simulated" if simulated else "manual", "summary": reason, "path": ""}
            )
        elif action == "patch":
            raise ValidationFailed("patch 本轮未实现，见 Handoff")
        task["revision"] += 1
        run.revision += 1
        self.emit(run, f"control.{action}", code, {"from": prev, "to": task["state"], "reason": reason, "rev": task["revision"]}, actor)
        self._refresh_ready(run)
        return task

    async def _auto_assign_task(self, run: RunState, code: str) -> None:
        """Record responsibility after authorization, without changing execution identity."""
        task = run.tasks[code]
        role = str((task.get("card") or {}).get("role") or "")
        aliases = {
            "coder": {"coder", "developer", "dev", "开发"},
            "tester": {"tester", "qa", "test", "测试"},
        }.get(role, {role})
        role_config = self.registry.roles.get(role)
        slot = str(getattr(role_config, "slot", "") or "")
        async with self.db_session() as session:
            rows = (await session.execute(
                select(ProjectMembershipRow, BotRow)
                .join(BotRow, ProjectMembershipRow.bot_id == BotRow.bot_id)
                .where(ProjectMembershipRow.project_id == run.project_id)
            )).all()
            candidates = [
                (membership, BotInstance.model_validate(bot.payload))
                for membership, bot in rows
                if bot.status != "archived"
                and BotInstance.model_validate(bot.payload).status == "active"
            ]
            previous = task.get("assignment") or {}
            if any(bot.bot_id == previous.get("assignee_bot_id") for _, bot in candidates):
                return
            if not candidates:
                # Legacy runs with no project team may still execute by role.
                return

            def rank(candidate):
                membership, bot = candidate
                match = (
                    0 if membership.role_in_project in aliases else
                    1 if bot.role_template in aliases else
                    2 if slot and bot.slot == slot else 3
                )
                assigned = [
                    item for item in run.tasks.values()
                    if (item.get("assignment") or {}).get("assignee_bot_id") == bot.bot_id
                ]
                active = sum(item["state"] not in {"done", "skipped", "cancelled"} for item in assigned)
                return match, active, len(assigned), bot.bot_id

            selected = min(candidates, key=rank)
            bot = selected[1]
            self._commit_assignment(
                run, code, bot.bot_id, int(task.get("revision") or 1),
                actor="system", assignee_name=bot.display_name, source="auto",
                selection_reason=("project_role", "bot_role", "slot", "load_balance")[rank(selected)[0]],
            )

    async def assign_task(
        self,
        run: RunState,
        code: str,
        assignee_bot_id: str | None,
        expected_revision: int,
        *,
        actor: str,
    ) -> dict[str, Any]:
        """Leader-only dispatch overlay write (A1).

        The overlay is a classroom-visible annotation on the run task: it never
        changes the PLAN TaskCard, the scheduler selection, the model slots or
        the role-memory subject (run_id + task_code + role).  Execution keeps
        running by role through run_tool_agent / the simulated executor.

        CAS source (declared and locked by tests): the task-level
        ``task["revision"]`` — the same source ``control_task`` uses.  A
        successful write bumps both the task revision and ``run.revision``.
        ``assignee_bot_id=None`` clears the overlay.
        """

        task = run.tasks.get(code)
        if not isinstance(task, dict):
            raise KeyError(code)
        assignee_name = ""
        async with self.db_session() as session:
            actor_row = await session.get(BotRow, actor)
            if actor_row is None:
                raise AssignmentBotNotFound(actor)
            leader_row = await session.get(ProjectMembershipRow, (run.project_id, actor))
            if leader_row is None or int(leader_row.is_leader or 0) != 1:
                raise AssignmentForbidden(f"bot {actor} is not the project leader")
            if assignee_bot_id is not None:
                member_row = await session.get(ProjectMembershipRow, (run.project_id, assignee_bot_id))
                bot_row = await session.get(BotRow, assignee_bot_id)
                archived = (
                    bot_row is not None
                    and BotInstance.model_validate(bot_row.payload).status == "archived"
                )
                if member_row is None or bot_row is None or archived:
                    raise AssigneeNotMember(f"bot {assignee_bot_id} is not an active project member")
                assignee_name = str(bot_row.display_name or assignee_bot_id)
        if run.status in {"done", "terminated"}:
            raise AssignmentRunReadOnly(f"run {run.id} is {run.status}; assignment is read-only")
        try:
            expected = int(expected_revision)
        except (TypeError, ValueError) as exc:
            raise ValidationFailed("expected_revision must be an integer") from exc
        async with self._run_locks.write_scope(run.id, busy_timeout=ASSIGNMENT_WRITE_BUSY_SECONDS):
            return self._commit_assignment(
                run, code, assignee_bot_id, expected, actor=actor, assignee_name=assignee_name
            )

    def _commit_assignment(
        self,
        run: RunState,
        code: str,
        assignee_bot_id: str | None,
        expected_revision: int,
        *,
        actor: str,
        assignee_name: str,
        source: str = "manual",
        selection_reason: str = "",
    ) -> dict[str, Any]:
        """Copy-on-write commit; the caller holds the per-run write lock.

        The canonical task is not mutated until the snapshot write succeeds;
        on failure the run revision is restored and nothing is published.
        """

        task = run.tasks[code]
        if int(task.get("revision") or 1) != expected_revision:
            raise RevisionConflict("revision mismatch")
        previous = task.get("assignment")
        previous = previous if isinstance(previous, dict) else None
        previous_bot = (
            str(previous["assignee_bot_id"]) if previous and previous.get("assignee_bot_id") else None
        )
        role = str((task.get("card") or {}).get("role") or "")
        staged_tasks = copy.deepcopy(run.tasks)
        staged_task = staged_tasks[code]
        if assignee_bot_id is None:
            staged_task["assignment"] = None
        else:
            staged_task["assignment"] = {
                "assignee_bot_id": assignee_bot_id,
                "assigned_by_bot_id": actor,
                "assigned_at": datetime.now(timezone.utc).isoformat(),
                "revision": int((previous or {}).get("revision") or 0) + 1,
                "source": source,
            }
        staged_task["revision"] = int(task.get("revision") or 1) + 1
        old_run_revision = run.revision
        run.revision += 1
        try:
            self._persist_snapshot(run, tasks_override=staged_tasks)
        except BaseException:
            run.revision = old_run_revision
            raise
        task["assignment"] = staged_task["assignment"]
        task["revision"] = staged_task["revision"]
        # Events are read-only echoes of the overlay; the role payload never
        # implies the memory subject changed.  Not part of _SNAPSHOT_KINDS.
        if assignee_bot_id is None:
            self.emit(
                run,
                "task.assignment_cleared",
                code,
                {
                    "previous_assignee_bot_id": previous_bot,
                    "assigned_by_bot_id": actor,
                    "role": role,
                },
                actor,
            )
        else:
            self.emit(
                run,
                "task.assigned",
                code,
                {
                    "assignee_bot_id": assignee_bot_id,
                    "assignee_display_name": assignee_name or assignee_bot_id,
                    "assigned_by_bot_id": actor,
                    "previous_assignee_bot_id": previous_bot,
                    "role": role,
                    "source": source,
                    "selection_reason": selection_reason,
                },
                actor,
            )
        return task

    async def member_display_names(self, project_id: str) -> dict[str, str]:
        """Read-time display names for assignment overlays; falls back to id."""

        names: dict[str, str] = {}
        async with self.db_session() as session:
            rows = (
                await session.execute(
                    select(ProjectMembershipRow).where(ProjectMembershipRow.project_id == project_id)
                )
            ).scalars()
            for row in rows:
                bot = await session.get(BotRow, row.bot_id)
                names[str(row.bot_id)] = str((bot.display_name if bot is not None else "") or row.bot_id)
        return names

    def set_run_control(self, run: RunState, action: str, actor: str = "owner", *, confirm: bool = False) -> RunState:
        if action == "terminate" and not confirm:
            raise ValidationFailed("终止运行需二次确认")
        if action == "pause":
            run.paused = True
            # P5: invalidate in-flight generations so late replies are dropped.
            self._generations.bump(run.id)
        elif action == "resume":
            # A baseline re-approval block is not clearable by resume.
            if "baseline_reapproval_required" in (run.artifacts.get("workflow_blocks") or []):
                raise ValidationFailed("baseline_reapproval_required")
            # Resuming a retired DeepSeek-only run would let the loop call the retired
            # provider; keep it read-only. Pause/terminate stay available.
            self._reject_retired(run)
            run.paused = False
        elif action == "terminate":
            run.status = "terminated"
            run.paused = True
            self._generations.bump(run.id)
            if run.artifacts.get("design_input_status") == "importing":
                generation = int(run.artifacts.get("design_input_generation") or 0)
                self._fail_import(run, generation, "整理已取消。供应商可能仍会计费。")
            self._cancel_import_task(run.id)
            design_task = self._discussion_design_tasks.get(run.id)
            if run.artifacts.get("discussion_session_id"):
                # Invalidate even cancellation-resistant provider calls and direct
                # gate rewrites that are not present in the task registry.
                run.artifacts["design_attempt"] = int(run.artifacts.get("design_attempt") or 0) + 1
                if design_task and not design_task.done():
                    design_task.cancel()
                self._fail_discussion_design(run, ValidationFailed("设计生成已随运行终止"))
            for task in run.tasks.values():
                if task["state"] not in {"done", "skipped", "cancelled"} and can_transition(task["state"], "cancel"):
                    self._set_state(run, task, "cancel", actor=actor)
        run.revision += 1
        self.emit(run, f"control.{action}", "", {"status": run.status, "paused": run.paused}, actor)
        return run

    async def _submit_takeover(self, run: RunState, code: str) -> dict[str, Any]:
        self._require_execution_safety(run, code)
        if getattr(self, "simulated_executor", None) is not None:
            task = run.tasks[code]
            if task["state"] == "ready":
                self._set_state(run, task, "scheduled")
            evidence = {"kind": "simulated", "summary": f"模拟接管提交 {code}", "path": ""}
            task.setdefault("evidence", []).append(evidence)
            if can_transition(task["state"], "code_finished"):
                self._set_state(run, task, "code_finished")
            if can_transition(task["state"], "accepted"):
                self._set_state(run, task, "accepted")
            task["takeover_submit"] = False
            return {"state": task["state"], "kind": "simulated", "evidence": evidence}
        if run_execution_profile(run) == PROFILE_GRANTED:
            raise GrantRejected(
                "granted_manual_merge_disabled",
                "granted_v1 runs cannot submit a legacy takeover merge",
                status_code=409,
            )
        task = run.tasks[code]
        repo = self._ensure_run_repo(run)
        wt = Path(task.get("takeover_workspace") or (self.run_directory(run) / "wt" / code))
        if not wt.exists():
            create_worktree(repo, wt, self._task_branch(run, code))
            task["takeover_workspace"] = str(wt)
        if task["state"] == "ready":
            self._set_state(run, task, "scheduled")
        with self._usage_scope(run, task):
            return await self._accept_review_merge(run, code, wt, None)

    def todos(self, run: RunState) -> list[dict[str, Any]]:
        items = [g for g in run.gates if g["status"] == "pending"]
        for task in run.tasks.values():
            if task["state"] == "needs_human":
                items.append({"kind": "needs_human", "task": task["code"]})
        if run.pending_human:
            items.append({"kind": "pending_human", "revision": run.revision})
        return items

    def monitor_snapshot(self, run: RunState, assignee_names: dict[str, str] | None = None) -> dict[str, Any]:
        snapshot = build_monitor_snapshot(run, self.models, self.registry, assignee_names=assignee_names)
        cache = (getattr(self, "rework_blockers", {}) or {}).get(run.id, {}) or {}
        snapshot["rework"] = {
            "blockers": [
                {"task_code": code, "problem_id": problem_id, "reason": reason}
                for code, problems in cache.items()
                for problem_id, reason in problems.items()
            ],
            "projection_pending": bool(((run.artifacts.get("rework") or {}).get("projection_pending"))),
        }
        snapshot["workflow"] = self.workflow_projection(run)
        return snapshot

    def workflow_projection(self, run: RunState | None, discussion: Any | None = None) -> dict[str, Any]:
        """Read-only workflow view (stage/blocked/baseline) for API responses."""
        from app.workflow.evidence import evidence_for_run
        from app.workflow.projection import project_workflow_projection

        evidence = evidence_for_run(self, run) if run is not None else {}
        return project_workflow_projection(
            discussion=discussion,
            run=run,
            grants=(getattr(self, "_grant_cache", {}) or {}).get(getattr(run, "id", ""), []) if run is not None else [],
            model_mode=evidence.get("model_mode", "not_run"),
            execution_mode=evidence.get("execution_mode", "not_run"),
            evidence=evidence,
        ).to_dict()

    def budget(self, run: RunState) -> dict[str, Any]:
        orch = run.limits.get("orchestrator") or {}
        limit = int(orch.get("run_token_budget") or 0)
        info = check_budget(run.tokens_used, limit, warn_ratio=float(orch.get("warn_ratio") or 0.8))
        info["used"] = run.tokens_used
        info["limit"] = limit
        info["per_point"] = int(orch.get("tokens_per_point") or 1_500_000)
        return info

    async def accept(self, run: RunState) -> dict[str, Any]:
        self._reject_retired(run)
        await self._invalidate_if_drifted(run)
        if (getattr(self, "rework_blockers", {}) or {}).get(run.id):
            raise GrantRejected(
                "rework_active",
                "run has active rework problems; close or resolve them before whole-run acceptance",
                status_code=409,
            )
        await self._require_execution_authorization(run, "accept")
        self._require_execution_safety(run)
        if run_execution_profile(run) == PROFILE_GRANTED:
            raise GrantRejected(
                "granted_acceptance_disabled",
                "granted_v1 runs cannot use the legacy acceptance path",
                status_code=409,
            )
        self._maybe_tasks_complete(run)
        spec = SpecDoc.model_validate(run.artifacts["spec"])
        repo = self.run_directory(run) / "repo"
        if getattr(self, "simulated_executor", None) is None and not (repo / ".git").exists():
            repo = self._ensure_run_repo(run)
        if getattr(self, "simulated_executor", None) is None:
            from app.workflow.delivery import inspect_delivery
            from app.workflow.rework.delivery_repair import propose_delivery

            expected_mini = (run.artifacts.get("delivery_check") or {}).get("kind") == "wechat" or any(
                path.endswith(".wxml") for task in run.tasks.values() for path in task["card"].get("outputs", [])
            )
            delivery = await asyncio.to_thread(inspect_delivery, repo, compile_assets=True, expected_mini=expected_mini)
            run.artifacts["delivery_check"] = delivery
            if delivery["issues"]:
                result = propose_delivery(self, run, delivery)
                if result:
                    return result
                self._persist_snapshot(run)
                raise ValidationFailed("交付检查未通过：" + "；".join(delivery["issues"][:5]))
        items: list[AcceptanceItem] = []
        for feat in list(spec.features) + list(spec.nonfunc):
            related = [t for t in run.tasks.values() if feat.code in t["card"]["sources"]]
            result = "未验证"
            evidence = ""
            reason = ""
            if related:
                ok, evidence, reason = await self._verify_spec_item(repo, related)
                result = "通过" if ok else "未通过"
            if any(feat.manual) and feat.priority == "P0" and result != "通过":
                reason = reason or "P0 人工项未填写理由"
            items.append(
                AcceptanceItem(
                    code=feat.code,
                    kind=feat.kind,
                    priority=feat.priority,
                    result=result,
                    evidence_path=evidence,
                    manual=any(feat.manual) if feat.manual else False,
                    tasks=[t["code"] for t in related],
                    reason=reason,
                )
            )
        report = AcceptanceReport(
            features=[i for i in items if i.kind == "功能"],
            nonfunc=[i for i in items if i.kind == "非功能"],
            matrix=run.trace.matrix(),
        )
        run.artifacts["acceptance"] = report.model_dump()
        passed = acceptance_pass(report, {"p1_pass_ratio": float((run.limits.get("acceptance") or {})["p1_pass_ratio"])})
        pending_gate = next(
            (g for g in reversed(run.gates) if g.get("kind") == "验收确认" and g.get("status") == "pending"),
            None,
        )
        if pending_gate is not None:
            pending_gate["payload"] = {"pass": passed, "report": report.model_dump()}
            run.status = "waiting"
            run.pending_human = True
            gate = {"status": "need_human", "gate": pending_gate, "stage": run.engine.current, "state": "needs_human"}
        else:
            gate = self._gate(run, "验收确认", {"pass": passed, "report": report.model_dump()})
        if not passed:
            await self._spawn_acceptance_defects(run, items)
        return gate

    async def verify_run_product(
        self,
        run: RunState,
        *,
        suite_path: str = "",
        spec_hash: str = "",
        output_root: str = "",
    ) -> dict[str, Any]:
        """Run the independent real-browser product verification on the integrated candidate."""
        from app.workflow.product_verification import verify_product

        await self._require_execution_authorization(run, "accept")
        suite = suite_path or str(run.artifacts.get("browser_suite_path") or "") or os.environ.get("HEXAGRAPH_BROWSER_SUITE", "")
        if not suite:
            report = {
                "status": "unverified", "reason": "缺少外部浏览器验收套件",
                "checks": {"build": "unrun", "start": "unrun", "probe": "unrun",
                           "business": "unrun", "persistence": "unrun", "evidence": "unrun", "cleanup": "unrun"},
                "errors": ["缺少外部浏览器验收套件"], "run_id": run.id,
            }
            run.artifacts["product_verification"] = report
            self._persist_snapshot(run)
            return report
        suite_file = Path(suite).resolve()
        run.artifacts["browser_suite_path"] = str(suite_file)
        if not suite_file.is_file():
            raise ValidationFailed("浏览器验收套件文件不存在")
        repo = self.run_directory(run) / "repo"
        if not (repo / ".git").exists():
            repo = self._ensure_run_repo(run)
        digest = spec_hash or str(
            run.artifacts.get("approved_specification_sha256")
            or (run.artifacts.get("design_input") or {}).get("sha256")
            or hash_artifact(run.artifacts.get("spec") or {})
        )
        output = Path(output_root) if output_root else self.data_dir / "verification" / run.id
        report = await verify_product(
            candidate=repo,
            workspace=repo,
            suite_path=suite_file,
            output_root=output,
            run_id=run.id,
            spec_hash=digest,
            plan_version=int(run.artifacts.get("plan_approval_version") or 1),
            receipt_path=output / "preview_receipt.json",
        )
        run.artifacts["product_verification"] = report
        self.emit(run, "product.verification", run.id, {
            "status": report.get("status"), "checks": report.get("checks"),
            "round_dir": report.get("round_dir"),
        })
        self._persist_snapshot(run)
        return report

    async def _spawn_acceptance_defects(self, run: RunState, items: list[AcceptanceItem]) -> None:
        cycles = int(run.artifacts.get("accept_fix_cycles") or 0)
        max_cycles = int((run.limits.get("acceptance") or {}).get("max_fix_cycles") or 2)
        if cycles >= max_cycles:
            return
        run.artifacts["accept_fix_cycles"] = cycles + 1
        for item in items:
            if item.result != "未通过":
                continue
            try:
                await self.submit_cr(
                    run,
                    f"验收未通过 {item.code}: {item.reason or item.code}",
                    [item.code],
                    kind="小变更",
                    source="acceptance",
                )
            except Exception:  # noqa: BLE001
                continue

    async def _verify_spec_item(self, repo: Path, related: list[dict[str, Any]], *, evidence_dir: Path | None = None) -> tuple[bool, str, str]:
        if getattr(self, "simulated_executor", None) is not None:
            ok = bool(related) and all(self.simulated_executor.verify(task) for task in related)
            evidence = f"simulated://{related[0]['code']}" if related else ""
            return ok, evidence, "" if ok else "模拟执行证据缺失"
        outputs: list[str] = []
        ok = True
        reason = ""
        evidence = str(repo)
        for task in related:
            card = TaskCard.model_validate(task["card"])
            if not card.acceptance:
                ok = False
                reason = "无验收命令"
                continue
            for check in card.acceptance:
                try:
                    out = await run_command(
                        list(check.cmd),
                        cwd=repo,
                        whitelist=self._whitelist(),
                        timeout=int(self.limits["orchestrator"]["attempt_timeout_s"]),
                        env_allow=list(self.profile.get("env_allowlist") or ["PATH"]),
                        forbidden=self._forbidden(),
                    )
                except CommandDenied as exc:
                    ok = False
                    reason = str(exc)
                    outputs.append(str(exc))
                    continue
                code_i = 1 if out.get("exit_code") is None else int(out.get("exit_code"))
                judged = judge_command(list(check.cmd), code_i, str(out.get("output") or ""), self._judge_patterns())
                if out.get("timeout"):
                    judged.update(passed=False, timeout=True)
                outputs.append(f"{judged}\n{out.get('output') or ''}")
                evidence = str((evidence_dir or repo) / f"accept-{task['code']}.log")
                Path(evidence).write_text("\n".join(outputs) if evidence_dir else outputs[-1], encoding="utf-8")
                if not judged["passed"]:
                    ok = False
                    reason = reason or (out.get("output") or "未通过")
        return ok, evidence, reason or ("\n".join(outputs)[:200] if not ok else "")

    async def submit_cr(
        self,
        run: RunState,
        description: str,
        impact_codes: list[str],
        *,
        design_attempt: int | None = None,
        **flags: Any,
    ) -> dict[str, Any]:
        self._reject_retired(run)
        if design_attempt is not None and not self._design_attempt_current(run, design_attempt):
            raise asyncio.CancelledError()
        open_crs = [c for c in run.crs if c.get("status") not in {"closed", "rejected", "applied"}]
        if len(open_crs) >= int((run.limits.get("change") or {}).get("max_open") or 3):
            run.artifacts.setdefault("cr_queue", []).append({"description": description, "codes": impact_codes, **flags})
            return {"queued": True, "queue_size": len(run.artifacts["cr_queue"])}
        impact = run.trace.impact(impact_codes)
        impact.update(flags)
        kind = str(flags.get("kind") or "")
        level = classify_cr(impact, kind)
        scores: list[int] = []
        any_red = bool(flags.get("red_line"))
        any_block = bool(flags.get("blocking"))
        with self._usage_scope(run):
            for role in ("eval_value", "eval_impact", "eval_risk"):
                try:
                    if design_attempt is not None and not self._design_attempt_current(run, design_attempt):
                        raise asyncio.CancelledError()
                    score = await call_agent(
                        role,
                        {"change_request": {"description": description, "kind": kind}, "impact": impact, "baseline": run.artifacts.get("spec")},
                        registry=self.registry,
                        gateway=self._gateway_for(run),
                    )
                    if design_attempt is not None and not self._design_attempt_current(run, design_attempt):
                        raise asyncio.CancelledError()
                    scores.append(int(getattr(score, "score", 0)))
                    any_red = any_red or bool(getattr(score, "red_line", False))
                    any_block = any_block or bool(getattr(score, "blocking", False))
                except Exception:  # noqa: BLE001
                    break
        if design_attempt is not None and not self._design_attempt_current(run, design_attempt):
            raise asyncio.CancelledError()
        ok, ev_flags = evaluation_pass(scores, any_red_line=any_red, any_blocking=any_block)
        code = run.ids.next("CR")
        cr = {
            "code": code,
            "description": description,
            "impact": impact,
            "level": level,
            "kind": kind,
            "source": str(flags.get("source") or ""),
            "status": "analyzed",
            "eval_ok": ok,
            "eval_flags": ev_flags,
            "scores": scores,
        }
        if design_attempt is not None:
            cr["design_attempt"] = design_attempt
        run.crs.append(cr)
        return self._gate(run, "变更决定", {"cr": cr})

    async def decide_cr(self, run: RunState, payload: dict[str, Any]) -> dict[str, Any]:
        self._reject_retired(run)
        code = payload.get("code")
        if not code:
            for gate in reversed(run.gates):
                if gate.get("kind") != "变更决定":
                    continue
                candidate = ((gate.get("payload") or {}).get("cr") or {}).get("code")
                match = next((item for item in run.crs if item["code"] == candidate), None)
                if match and match.get("status") not in {"rejected", "applied", "closed"}:
                    code = candidate
                    break
        cr = next((item for item in run.crs if item["code"] == code), None)
        if cr is None:
            raise ValidationFailed("变更单不存在")
        cr["decision"] = payload.get("decision")
        cr["status"] = "decided"
        flags = cr.get("eval_flags") or {}
        if flags.get("red_line") or flags.get("blocking"):
            cr["eval_ok"] = False
        if cr["decision"] != "批准":
            cr["status"] = "rejected"
            self._mark_design_retryable_after_cr_reject(run)
            return cr
        for code in cr["impact"].get("downstream", []):
            if code not in run.tasks:
                continue
            task = run.tasks[code]
            if task["state"] == "done":
                self._set_state(run, task, "change_impact")
            elif task["state"] == "running":
                task["paused"] = True
                self.emit(run, "task.state_changed", code, {"code": code, "to": task["state"], "event": "change_pause"})
        await self._apply_incremental_docs(run, cr)
        self._mark_design_failed_after_cr_rewrite(run, cr)
        if cr.get("status") not in {"rewrite_failed", "awaiting_baseline_reapproval"}:
            cr["status"] = "applied"
        self._persist_snapshot(run)
        return cr

    def _affected_codes(self, cr: dict[str, Any]) -> set[str]:
        impact = cr.get("impact") or {}
        codes: set[str] = set()
        for key in (
            "codes",
            "downstream",
            "upstream",
            "features",
            "modules",
            "tasks",
            # Rework impact uses execution buckets; they are still the exact
            # set of task cards a baseline rewrite may touch.
            "redo",
            "reverify",
            "wait",
        ):
            for item in impact.get(key) or []:
                codes.add(str(item))
        return codes

    def _next_doc_version(self, run: RunState) -> str:
        best = (1, 0)
        for kind in ("SPEC", "DESIGN", "PLAN"):
            raw = str(run.artifacts.get(f"baseline_{kind}") or "1.0")
            parts = raw.split(".")
            try:
                major = int(parts[0])
                minor = int(parts[1]) if len(parts) > 1 else 0
            except ValueError:
                major, minor = 1, 0
            if (major, minor) > best:
                best = (major, minor)
        return f"{best[0]}.{best[1] + 1}"

    def _splice_affected(self, old: dict[str, Any], new: dict[str, Any], affected: set[str], fields: tuple[str, ...]) -> dict[str, Any]:
        result = copy.deepcopy(old)
        for section in fields:
            old_items = [item for item in (result.get(section) or []) if isinstance(item, dict)]
            new_items = [item for item in (new.get(section) or []) if isinstance(item, dict)]
            new_by_code = {_doc_item_code(item): item for item in new_items if _doc_item_code(item)}
            spliced: list[dict[str, Any]] = []
            seen: set[str] = set()
            for item in old_items:
                code = _doc_item_code(item)
                if code in affected:
                    if code in new_by_code:
                        spliced.append(new_by_code[code])
                        seen.add(code)
                    continue
                spliced.append(item)
                if code:
                    seen.add(code)
            for item in new_items:
                code = _doc_item_code(item)
                if code and code not in seen:
                    spliced.append(item)
                    seen.add(code)
            result[section] = spliced
        return result

    async def _apply_incremental_docs(
        self, run: RunState, cr: dict[str, Any], *, kinds: set[str] | None = None
    ) -> None:
        version = self._next_doc_version(run)
        affected = self._affected_codes(cr)
        has_baseline = bool(run_approved_baseline_hashes(run) or run.artifacts.get("approvals"))
        proposed: dict[str, Any] = {}
        work = dict(run.artifacts)
        note = {"code": cr["code"], "description": cr.get("description"), "version": version}
        rewrite_payload = {"change_request": cr, "affected": sorted(affected)}
        problem_id = str((cr.get("impact") or {}).get("rework_problem_id") or "")
        writers = (
            ("SPEC", "spec", ("features", "nonfunc", "open_questions", "review_followup", "out_of_scope"), "spec_writer", SpecDoc),
            ("DESIGN", "design", ("modules", "interfaces", "data", "decisions", "contingencies"), "architect", DesignDoc),
            ("PLAN", "plan", ("tasks",), "decomposer", TaskGraph),
        )
        # Rework baseline routes carry the affected document kind.  Rewriting
        # only that document preserves unrelated SPEC/DESIGN/PLAN content.  A
        # legacy change request with an unrecognised kind keeps the old
        # all-documents behaviour.
        selected = {str(item).upper() for item in (kinds or [])}
        kind_flag = str(cr.get("kind") or "").strip().upper()
        if not selected and kind_flag in {"SPEC", "DESIGN", "PLAN"}:
            selected = {kind_flag}
        with self._usage_scope(run):
            for kind, key, fields, role, expected in writers:
                if selected and kind not in selected:
                    continue
                doc = run.artifacts.get(key)
                if not isinstance(doc, dict):
                    continue
                if key == "design" and not isinstance(work.get("spec"), dict):
                    continue
                if key == "plan" and not isinstance(work.get("design"), dict):
                    continue
                prev = str(run.artifacts.get(f"baseline_{kind}") or "1.0")
                if f"{key}_{prev}" not in run.artifacts:
                    run.artifacts[f"{key}_{prev}"] = copy.deepcopy(doc)
                before = copy.deepcopy(doc)
                rewritten, errors = await self._write_checked(
                    run,
                    role,
                    self._incremental_inputs(run, cr, rewrite_payload, role, work=work),
                    lambda item, _old=before, _kind=kind: self._incremental_check(
                        {
                            "SPEC": lambda doc: self._check_spec_doc(run, doc),
                            "DESIGN": lambda doc: self._check_design_doc(run, doc, documents=work),
                            "PLAN": lambda doc: self._check_plan_doc(run, doc, documents=work),
                        }[_kind],
                        _old,
                        item,
                    ),
                    expected,
                    max_rewrites=self._max_rewrites(run, "spec"),
                )
                if errors or rewritten is None:
                    cr["status"] = "rewrite_failed"
                    cr["errors"] = errors
                    return
                checker = {
                    "SPEC": lambda doc: self._check_spec_doc(run, doc),
                    "DESIGN": lambda doc: self._check_design_doc(run, doc, documents=work),
                    "PLAN": lambda doc: self._check_plan_doc(run, doc, documents=work),
                }[kind]
                merged = self._splice_affected(before, rewritten.model_dump(), affected, fields)
                self._assert_unaffected(before, merged, affected, fields)
                try:
                    model = expected.model_validate(merged)
                    merge_errors = self._incremental_check(checker, before, model)
                except Exception as exc:  # noqa: BLE001
                    merge_errors = [str(exc)]
                if merge_errors:
                    cr["status"] = "rewrite_failed"
                    cr["errors"] = merge_errors
                    return
                for section in fields:
                    for item in merged.get(section) or []:
                        if isinstance(item, dict) and _doc_item_code(item) in affected:
                            item.setdefault("change_notes", []).append(note)
                if has_baseline:
                    proposed[key] = merged
                    work[key] = merged
                else:
                    run.artifacts[key] = merged
                    run.artifacts[f"{key}_{version}"] = copy.deepcopy(merged)
                    run.artifacts[f"baseline_{kind}"] = version
                    self.emit(run, "baseline.frozen", kind, {"version": version, "cr": cr["code"]})
        if has_baseline:
            changed = [{"spec": "SPEC", "design": "DESIGN", "plan": "PLAN"}[key] for key in proposed]
            candidate = self._create_candidate(
                run,
                proposed,
                changed,
                source_kind="cr",
                source_gate_id=str(cr.get("gate_id") or ""),
                mode="cr",
                affected=affected,
                rework_problem_id=problem_id,
            )
            cr["status"] = "awaiting_baseline_reapproval"
            cr["candidate_id"] = candidate["candidate_id"]
            return
        cr["applied_version"] = version
        self._sync_affected_task_cards(run, affected)

    def _incremental_inputs(
        self,
        run: RunState,
        cr: dict[str, Any],
        rewrite_payload: dict[str, Any],
        role: str,
        *,
        work: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        work = work or run.artifacts
        payload = {**rewrite_payload, "change_request": cr}
        if role == "spec_writer":
            return {
                "idea_card": run.artifacts.get("idea_card") or {},
                "proposal": run.artifacts.get("proposal") or {},
                "issue_list": run.artifacts.get("issues") or [],
                "review_sheet": run.artifacts.get("reviews") or [],
                "rewrite": {**payload, "old": work.get("spec")},
                "change_request": cr,
                "baseline": work.get("spec"),
            }
        if role == "architect":
            return {
                "spec": work.get("spec"),
                "rewrite": {**payload, "old": work.get("design")},
                "change_request": cr,
                "baseline": work.get("design"),
            }
        return {
            "spec": work.get("spec"),
            "design": work.get("design"),
            "rewrite": {**payload, "old": work.get("plan")},
            "change_request": cr,
            "baseline": work.get("plan"),
        }

    def _check_spec_doc(self, run: RunState, doc: SpecDoc) -> list[str]:
        issues = [Issue.model_validate(i) for i in (run.artifacts.get("issues") or [])]
        sheets = [ReviewSheet.model_validate(s) for s in (run.artifacts.get("reviews") or [])]
        return check_spec(doc, issues, sheets or None)

    def _check_design_doc(self, run: RunState, doc: DesignDoc, *, documents: dict[str, Any] | None = None) -> list[str]:
        spec = SpecDoc.model_validate((documents or run.artifacts)["spec"])
        issues = [Issue.model_validate(i) for i in (run.artifacts.get("issues") or [])]
        return check_design(
            doc,
            spec,
            issues,
            max_modules=int((run.limits.get("design") or {})["max_modules"]),
            extra_sources=self._design_scope_source_ids(run),
        )

    def _check_plan_doc(self, run: RunState, doc: TaskGraph, *, documents: dict[str, Any] | None = None) -> list[str]:
        spec = SpecDoc.model_validate((documents or run.artifacts)["spec"])
        design = DesignDoc.model_validate((documents or run.artifacts)["design"])
        return check_task_graph(
            doc,
            spec,
            design,
            int((run.limits.get("plan") or {})["capacity_points"]),
            extra_sources=self._design_scope_source_ids(run),
        )

    def _incremental_check(self, checker: Callable[[Any], list[str]], old_dump: dict[str, Any], new_doc: Any) -> list[str]:
        try:
            old_model = type(new_doc).model_validate(old_dump)
            old_errors = set(checker(old_model))
        except Exception:  # noqa: BLE001
            return []
        return [err for err in checker(new_doc) if err not in old_errors]

    def _assert_unaffected(
        self,
        before: dict[str, Any],
        after: dict[str, Any],
        affected: set[str],
        fields: tuple[str, ...],
    ) -> None:
        for section in fields:
            old_items = {_doc_item_code(item): item for item in (before.get(section) or []) if isinstance(item, dict)}
            new_items = {_doc_item_code(item): item for item in (after.get(section) or []) if isinstance(item, dict)}
            for code, old in old_items.items():
                if code in affected:
                    continue
                new = new_items.get(code)
                if json.dumps(old, sort_keys=True, ensure_ascii=False) != json.dumps(new, sort_keys=True, ensure_ascii=False):
                    raise ValidationFailed(f"未受影响条目被改写: {code}")

    async def import_feedback(self, run: RunState, rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
        self._reject_retired(run)
        with self._usage_scope(run):
            return await self._import_feedback_body(run, rows, key)

    async def _import_feedback_body(self, run: RunState, rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
        imported = []
        for row in rows:
            masked = mask_text(row.get("text") or "")
            item = {
                "id": len(run.raw_feedback) + 1,
                "text": masked,
                "text_masked": masked,
                "author_hash": hash_author(row.get("author") or "anon", key),
                "source": row.get("source") or "manual",
            }
            run.raw_feedback.append(item)
            imported.append(item)
        texts = [r["text_masked"] for r in imported]
        try:
            vectors = await self._gateway_for(run).embed(texts)
            if not vectors or len(vectors) != len(texts) or any(not vec for vec in vectors):
                raise RuntimeError("embedding unavailable")
            groups = cluster(vectors, threshold=float((run.limits.get("listening") or {}).get("cluster_threshold") or 0.78))
        except Exception:  # noqa: BLE001
            groups = await self._cluster_fast(run, texts)
        if not groups:
            groups = [[idx] for idx in range(len(imported))]
        known_texts = []
        for issue in run.artifacts.get("issues") or []:
            if issue.get("destination") == "本版不做" or issue.get("status") in {"待定", "未讨论"}:
                known_texts.append(issue.get("text") or "")
                known_texts.append(issue.get("code") or "")
        keywords = list((run.limits.get("listening") or {}).get("known_keywords") or [])
        group_payload = []
        for members in groups:
            group_payload.append(
                {
                    "quotes": [imported[i]["id"] for i in members],
                    "texts": [imported[i]["text_masked"] for i in members],
                    "authors": list({imported[i]["author_hash"] for i in members}),
                }
            )
        distilled: list[dict[str, Any]] = []
        try:
            batch = await call_agent("distiller", {"feedback_group": group_payload}, registry=self.registry, gateway=self._gateway_for(run))
            distilled = list(getattr(batch, "items", None) or [])
        except Exception:  # noqa: BLE001
            distilled = []
        scores: dict[str, Any] = {}
        any_red = False
        if distilled:
            for role in ("fb_eval_value", "fb_eval_cost", "fb_eval_risk"):
                try:
                    score = await call_agent(
                        role,
                        {"feedback_group": distilled, "baseline": run.artifacts.get("spec")},
                        registry=self.registry,
                        gateway=self._gateway_for(run),
                    )
                    scores[getattr(score, "dimension", role)] = int(getattr(score, "score", 0))
                    any_red = any_red or bool(getattr(score, "red_line", False))
                except Exception:  # noqa: BLE001
                    break
        raw_by_id = {row["id"]: row["text_masked"] for row in imported}
        for idx, members in enumerate(groups):
            texts = [imported[i]["text_masked"] for i in members]
            authors = {imported[i]["author_hash"] for i in members}
            agent_item = distilled[idx] if idx < len(distilled) else {}
            item = {
                "code": run.ids.next("FB"),
                "category": agent_item.get("category") or "",
                "summary": agent_item.get("summary") or "",
                "quotes": agent_item.get("quotes") or [imported[i]["id"] for i in members],
                "count": agent_item.get("count") if agent_item.get("count") is not None else len(members),
                "basis": agent_item.get("basis") or "归纳",
                "unique_authors": len(authors),
                "red_line": bool(agent_item.get("red_line") or any_red),
                "known": False,
                "new_direction": bool(agent_item.get("new_direction")),
                "linked_issue": agent_item.get("linked_issue") or "",
            }
            known = match_known(item["summary"] or " ".join(texts), known_texts, keywords=keywords)
            item["known"] = bool(known)
            if known and not item["linked_issue"] and known in {i.get("code") for i in (run.artifacts.get("issues") or [])}:
                item["linked_issue"] = known
            item["distill_errors"] = validate_distill(item, raw_by_id)
            item["route"] = route_feedback(item, scores)
            run.feedback.append(item)
        return imported

    async def _cluster_fast(self, run: RunState, texts: list[str]) -> list[list[int]]:
        try:
            batch = await call_agent(
                "cluster_fast",
                {"feedback_group": [{"index": idx, "text": text} for idx, text in enumerate(texts)]},
                registry=self.registry,
                gateway=self._gateway_for(run),
            )
            groups: list[list[int]] = []
            seen: set[int] = set()
            for raw in getattr(batch, "groups", None) or []:
                cleaned = [int(idx) for idx in raw if 0 <= int(idx) < len(texts) and int(idx) not in seen]
                seen.update(cleaned)
                if cleaned:
                    groups.append(cleaned)
            for idx in range(len(texts)):
                if idx not in seen:
                    groups.append([idx])
            return groups
        except Exception:  # noqa: BLE001
            return [[idx] for idx in range(len(texts))]

    def _supersede_plan_failures(self, run: RunState) -> None:
        for gate in run.gates:
            if (
                gate.get("kind") == "文档检查失败"
                and gate.get("status") == "pending"
                and (gate.get("payload") or {}).get("retry") == "plan"
            ):
                gate["status"] = "superseded"
                gate["decision"] = {"reason": "已有更新的任务计划生成结果"}
                gate["resolved_at"] = datetime.now(timezone.utc).isoformat()

    def _doc_check_failed(self, run: RunState, *, retry: str, errors: list[str], extra: dict[str, Any] | None = None) -> dict[str, Any]:
        if retry == "plan":
            self._supersede_plan_failures(run)
        payload = {"retry": retry, "errors": errors, **(extra or {})}
        return self._gate(run, "文档检查失败", payload)

    def _maybe_tasks_complete(self, run: RunState) -> None:
        if run.status == "terminated":
            return
        if run.engine.current != "7" or not run.tasks:
            return
        if all(task["state"] in {"done", "skipped", "cancelled"} for task in run.tasks.values()):
            run.engine.apply("tasks_complete")
            self.emit(run, "stage.changed", "8", {"event": "tasks_complete"})

    def _sync_affected_task_cards(self, run: RunState, affected: set[str]) -> None:
        plan = run.artifacts.get("plan")
        if not isinstance(plan, dict):
            return
        cards = {str(item.get("code") or ""): item for item in (plan.get("tasks") or []) if isinstance(item, dict) and item.get("code")}
        for code, task in list(run.tasks.items()):
            if code not in affected and task["state"] != "stale":
                continue
            new_card = cards.get(code)
            if new_card:
                task["card"] = copy.deepcopy(new_card)
        for code, card in cards.items():
            if code in run.tasks:
                continue
            run.tasks[code] = {
                "id": f"{run.id}:{code}",
                "code": code,
                "state": "pending",
                "revision": 1,
                "card": copy.deepcopy(card),
                "repair_rounds": 0,
                "signatures": [],
                "evidence": [],
                "paused": False,
                "locked_by": "",
                "tokens_used": 0,
                "prev_output": "",
                "review_issues": [],
            }
        self._sync_task_ids(run)

    def _gate(self, run: RunState, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        gate = {"id": str(uuid.uuid4()), "kind": kind, "status": "pending", "payload": payload}
        run.gates.append(gate)
        run.status = "waiting"
        run.pending_human = True
        self.emit(run, "gate.created", gate["id"], {"kind": kind})
        return {"status": "need_human", "gate": gate, "stage": run.engine.current, "state": "needs_human"}

    def _apply_verdicts(self, run: RunState, verdicts: list[dict[str, Any]]) -> None:
        issues = [Issue.model_validate(i) for i in run.artifacts["issues"]]
        by_code = {i.code: i for i in issues}
        for item in verdicts:
            issue = by_code.get(item["code"])
            if not issue:
                continue
            issue.status = item["status"]
            issue.basis = "人工裁决"
            issue.conclusion = item.get("reason") or issue.conclusion
            if item.get("assumption_unverified"):
                issue.basis = "待真人验证"
        run.artifacts["issues"] = [i.model_dump() for i in issues]

    def _freeze(self, run: RunState, kind: str) -> None:
        if f"baseline_{kind}" not in run.artifacts:
            run.artifacts[f"baseline_{kind}"] = "1.0"
        self.emit(run, "baseline.frozen", kind, {"version": run.artifacts[f"baseline_{kind}"]})


def _deep_merge_limits(dst: dict[str, Any], src: dict[str, Any]) -> None:
    if not isinstance(src, dict):
        raise ValidationFailed("limits patch 必须是对象")
    for key, value in src.items():
        if key not in dst:
            raise ValidationFailed(f"未知限制项: {key}")
        if isinstance(dst[key], dict):
            if not isinstance(value, dict):
                raise ValidationFailed(f"{key} 必须是对象")
            _deep_merge_limits(dst[key], value)
        else:
            dst[key] = value


def _ignore_write_noise(rel: str) -> bool:
    parts = Path(rel).parts
    return any(part in {"__pycache__", ".pytest_cache", ".git"} or part.endswith(".pyc") for part in parts)


def _exc_fields(exc: Exception) -> dict[str, Any]:
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    name = exc.__class__.__name__.lower()
    return {
        "http_status": status,
        "timeout": "timeout" in name or "timeout" in str(exc).lower(),
        "parse_error": isinstance(exc, AgentOutputError) or "parse" in name,
        "env_error": True,
    }
