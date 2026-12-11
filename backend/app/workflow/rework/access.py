"""Local identity and decision permissions for rework (RW-10).

``X-Bot-Id`` is a local identity declaration, not strong authentication.  The
server assigns the actor kind; a request body can never claim ``system``.  A
Bot may report/diagnose/verify but never approve a baseline change or an
execution.  Execution additionally requires the existing run authorization.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.workflow.rework.diagnosis import role_for_kind


@dataclass(frozen=True)
class Actor:
    actor_id: str
    kind: str  # human | bot | system | policy
    roles: tuple[str, ...] = ()

    @property
    def is_human(self) -> bool:
        return self.kind == "human"

    @property
    def is_bot(self) -> bool:
        return self.kind == "bot"


class AccessDenied(PermissionError):
    pass


def actor_from_headers(headers: Any) -> Actor | None:
    human = str(headers.get("X-Actor") or "").strip()
    bot = str(headers.get("X-Bot-Id") or "").strip()
    if human:
        return Actor(human, "human", ("owner",))
    if bot:
        return Actor(bot, "bot", ())
    return None


def can_read(actor: Actor | None) -> bool:
    # Local workbench: any declared identity can read; an absent identity is
    # still allowed for GETs so the browser can render before choosing one.
    return True


def can_report(actor: Actor | None) -> bool:
    return actor is not None


def can_diagnose(actor: Actor, *, problem_kind: str, problem: Any = None) -> bool:
    if actor.is_human:
        return True
    if not actor.is_bot:
        return False
    # A Bot may diagnose only in its assigned role for the affected task.  The
    # caller passes the role template via ``roles``; unknown roles stay denied.
    needed = role_for_kind(problem_kind)
    return needed in actor.roles or "reviewer" in actor.roles


def can_decide(actor: Actor) -> bool:
    return actor.is_human


def can_execute(actor: Actor) -> bool:
    # A human decision is necessary but not sufficient; the service still
    # re-checks the run's execution authorization and baseline.
    return actor.is_human


def can_verify(actor: Actor, *, repair_actor: str = "") -> bool:
    if actor.actor_id == repair_actor and actor.is_bot:
        return False
    return actor.is_human or actor.is_bot


def assert_same_project(problem: Any, run: Any) -> None:
    if str(getattr(problem, "run_id", "")) != str(getattr(run, "id", "")):
        raise AccessDenied("problem does not belong to this run")
    problem_project = str(getattr(problem, "project_id", "") or "")
    run_project = str(getattr(run, "project_id", "") or "")
    if problem_project and run_project and problem_project != run_project:
        raise AccessDenied("problem does not belong to this project")


__all__ = [
    "AccessDenied",
    "Actor",
    "actor_from_headers",
    "assert_same_project",
    "can_decide",
    "can_diagnose",
    "can_execute",
    "can_read",
    "can_report",
    "can_verify",
]