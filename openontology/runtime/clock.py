"""First-class Clock / Deadline scheduler belonging to Runtime (PSM).

Handles time-driven business & government rules (statutory deadlines, invoice overdue,
daily settlement) by invoking governed ``@action``s strictly via OSDK when due.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable

from ..dsl import ActionResult, Actor

if TYPE_CHECKING:
    from .engine import OntologyRuntime


def _action_label(action_ref: str | Callable[..., Any]) -> str:
    if isinstance(action_ref, str):
        return action_ref
    return str(getattr(action_ref, "__oo_action_name__", getattr(action_ref, "__qualname__", repr(action_ref))))


@dataclass
class ScheduledJob:
    job_id: str
    run_at: datetime
    actor: Actor
    action_ref: str | Callable[..., Any]
    kwargs: dict[str, Any] = field(default_factory=dict)
    interval: timedelta | None = None
    active: bool = True
    job_key: str | None = None


class Clock:
    """Deterministic & wall-clock scheduler that triggers governed OSDK actions on time.

    When attached to a persistent ``OntologyRuntime``, logical clock watermark ``now`` and
    named job ``next_run_at`` schedules are persisted in ``ontology_registry`` so restarts
    never move time backwards or double-fire already-executed periodic scans.
    """

    def __init__(self, runtime: "OntologyRuntime", *, start_time: datetime | None = None) -> None:
        self._runtime = runtime
        self._registry_key = f"__clock__:{runtime.ontology.name}"
        self._jobs: list[ScheduledJob] = []
        self._saved_jobs: dict[str, dict[str, Any]] = {}

        saved = self._load_persisted_state()
        if start_time is not None:
            self.now: datetime = start_time
        elif saved and saved.get("clock_now"):
            self.now = datetime.fromisoformat(str(saved["clock_now"]))
        else:
            self.now = datetime.now(timezone.utc)

        if saved and isinstance(saved.get("jobs"), dict):
            self._saved_jobs = {str(k): dict(v) for k, v in saved["jobs"].items() if isinstance(v, dict)}

    def _load_persisted_state(self) -> dict[str, Any] | None:
        reader = getattr(self._runtime, "_read_registry_json", None)
        if not callable(reader):
            return None
        return reader(self._registry_key)

    def _persist_state(self) -> None:
        writer = getattr(self._runtime, "_write_registry_json", None)
        if not callable(writer):
            return
        jobs_map = dict(self._saved_jobs)
        for job in self._jobs:
            if job.job_key:
                jobs_map[job.job_key] = {
                    "next_run_at": job.run_at.isoformat(),
                    "active": job.active,
                }
        self._saved_jobs = jobs_map
        writer(
            self._registry_key,
            {
                "clock_now": self.now.isoformat(),
                "jobs": jobs_map,
            },
        )

    def schedule_at(
        self,
        run_at: datetime,
        *,
        actor: Actor,
        action: str | Callable[..., Any],
        job_key: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Schedule a one-shot statutory deadline or delayed action."""
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        resolved_run_at = run_at
        active = True
        if job_key and job_key in self._saved_jobs:
            saved_job = self._saved_jobs[job_key]
            if saved_job.get("next_run_at"):
                resolved_run_at = datetime.fromisoformat(str(saved_job["next_run_at"]))
            active = bool(saved_job.get("active", True))
        self._jobs.append(
            ScheduledJob(
                job_id=job_id,
                run_at=resolved_run_at,
                actor=actor,
                action_ref=action,
                kwargs=dict(kwargs),
                interval=None,
                active=active,
                job_key=job_key,
            )
        )
        if job_key:
            self._persist_state()
        return job_id

    def schedule_after(
        self,
        delay: timedelta,
        *,
        actor: Actor,
        action: str | Callable[..., Any],
        job_key: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Schedule a one-shot job ``delay`` after ``self.now``."""
        if delay.total_seconds() < 0:
            raise ValueError("delay must be non-negative")
        return self.schedule_at(self.now + delay, actor=actor, action=action, job_key=job_key, **kwargs)

    def schedule_every(
        self,
        interval: timedelta,
        *,
        actor: Actor,
        action: str | Callable[..., Any],
        start_at: datetime | None = None,
        job_key: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Schedule a recurring periodic job (e.g., daily overdue scan)."""
        if interval.total_seconds() <= 0:
            raise ValueError("interval must be positive")
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        resolved_key = job_key or (
            f"every:{actor.role}:{_action_label(action)}:{interval.total_seconds()}:"
            f"{json.dumps(kwargs, sort_keys=True, default=str)}"
        )
        resolved_run_at = start_at or (self.now + interval)
        active = True
        if resolved_key in self._saved_jobs:
            saved_job = self._saved_jobs[resolved_key]
            if saved_job.get("next_run_at"):
                resolved_run_at = datetime.fromisoformat(str(saved_job["next_run_at"]))
            active = bool(saved_job.get("active", True))
        self._jobs.append(
            ScheduledJob(
                job_id=job_id,
                run_at=resolved_run_at,
                actor=actor,
                action_ref=action,
                kwargs=dict(kwargs),
                interval=interval,
                active=active,
                job_key=resolved_key,
            )
        )
        self._persist_state()
        return job_id

    def cancel(self, job_id: str) -> bool:
        for job in self._jobs:
            if job.job_id == job_id and job.active:
                job.active = False
                self._persist_state()
                return True
        return False

    def advance_to(self, target_time: datetime) -> list[ActionResult]:
        """Advance logical time to ``target_time`` and execute all due jobs in chronological order."""
        if target_time < self.now:
            raise ValueError(f"Clock cannot move backwards: {target_time} < {self.now}")

        results: list[ActionResult] = []
        while True:
            due = [j for j in self._jobs if j.active and j.run_at <= target_time]
            if not due:
                break
            due.sort(key=lambda j: j.run_at)
            job = due[0]
            self.now = job.run_at
            if job.interval is not None:
                job.run_at = job.run_at + job.interval
            else:
                job.active = False

            sdk = self._runtime.osdk(job.actor)
            res = sdk.actions.invoke(job.action_ref, **job.kwargs)
            res = res.model_copy(update={"virtual_time": self.now.isoformat()})
            results.append(res)
            self._persist_state()

        self.now = target_time
        self._persist_state()
        return results

    def advance(
        self,
        delta: timedelta | None = None,
        *,
        days: float = 0,
        hours: float = 0,
        minutes: float = 0,
        seconds: float = 0,
    ) -> list[ActionResult]:
        """Advance logical time by a relative delta and execute all due jobs in order."""
        if delta is None:
            delta = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        elif any((days, hours, minutes, seconds)):
            delta = delta + timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        return self.advance_to(self.now + delta)

    def _normalize_to_clock_tz(self, dt: datetime) -> datetime:
        """Align ``dt`` timezone awareness to match ``self.now`` so comparisons never raise TypeError."""
        if self.now.tzinfo is None:
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(self.now.tzinfo)

    def sync_wall_clock(self, now: datetime | None = None, *, persist: bool = True) -> list[ActionResult]:
        """Catch logical time up to current wall-clock time and persisted multi-worker watermark (monotonic).

        Re-reads ``clock_now`` from ``ontology_registry`` so long-lived sibling worker processes sharing
        the same SQLite database never emit timestamps earlier than another worker's committed writes.
        Pass ``persist=False`` for read-only previews (e.g. ``dry_run``) to align ``self.now`` in memory
        without writing to SQLite or firing scheduled jobs.
        """
        saved = self._load_persisted_state()
        persisted_now: datetime | None = None
        if saved:
            if saved.get("clock_now"):
                try:
                    persisted_now = self._normalize_to_clock_tz(datetime.fromisoformat(str(saved["clock_now"])))
                except ValueError:
                    persisted_now = None
            if isinstance(saved.get("jobs"), dict):
                self._saved_jobs = {str(k): dict(v) for k, v in saved["jobs"].items() if isinstance(v, dict)}

        wall_target = self._normalize_to_clock_tz(now or datetime.now(timezone.utc))
        effective_target = max(self.now, wall_target)
        if persisted_now is not None and persisted_now > effective_target:
            effective_target = persisted_now

        if not persist:
            self.now = effective_target
            return []

        if effective_target > self.now:
            return self.advance_to(effective_target)
        if persisted_now is None or persisted_now < self.now:
            self._persist_state()
        return []

    def status(self) -> dict[str, Any]:
        """Return deterministic snapshot of current logical time and scheduled jobs."""
        return {
            "now": self.now.isoformat(),
            "jobs": [
                {
                    "job_id": j.job_id,
                    "job_key": j.job_key,
                    "action": _action_label(j.action_ref),
                    "actor_role": j.actor.role,
                    "run_at": j.run_at.isoformat(),
                    "interval_seconds": j.interval.total_seconds() if j.interval is not None else None,
                    "active": j.active,
                }
                for j in self._jobs
            ],
        }
