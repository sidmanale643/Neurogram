"""Restart-safe ingestion, annotation, and vector indexing workers."""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

DEFAULT_POLL_INTERVAL = 1.0
DEFAULT_STALE_AFTER = 300.0

def retry_delay(attempt: int, *, base_retry: float = 1.0, max_retry: float = 60.0) -> float:
    return min(max_retry, base_retry * 2 ** max(0, int(attempt) - 1))

async def _call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    value = fn(*args, **kwargs)
    return await value if inspect.isawaitable(value) else value

def _iso(value: datetime) -> str: return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def _error(error: BaseException) -> str: return str(error) or error.__class__.__name__

class JobWorker:
    """Shared queue mechanics; subclasses only implement the successful work."""
    table: str
    default_max_attempts: int
    def __init__(self, db: Any, *, now: Callable[[], datetime] | None = None, poll_interval: float = DEFAULT_POLL_INTERVAL, stale_after: float = DEFAULT_STALE_AFTER, base_retry: float = 1.0, max_retry: float = 60.0, max_attempts: int | None = None, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        if min(poll_interval, stale_after, base_retry, max_retry) < 0 or max_retry < base_retry: raise ValueError("worker intervals must be non-negative and max_retry >= base_retry")
        self.db, self.now, self.poll_interval, self.stale_after = db, now or (lambda: datetime.now(timezone.utc)), poll_interval, stale_after
        self.base_retry, self.max_retry, self.max_attempts, self.sleep = base_retry, max_retry, max_attempts or self.default_max_attempts, sleep
        if self.max_attempts < 1: raise ValueError("max_attempts must be positive")
        self._stopped = False
        self._running: asyncio.Task[None] | None = None
    def _time(self) -> datetime:
        value = self.now()
        if not isinstance(value, datetime): raise TypeError("now must return a datetime")
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    async def _claim(self, now: str) -> Mapping[str, Any] | None: return await _call(getattr(self.db, f"claim_{self.table}_job"), now=now)
    async def _recover(self, now: datetime) -> int:
        return await _call(getattr(self.db, f"recover_{self.table}_jobs"), now=_iso(now), retry_at=_iso(now), stale_before=_iso(now-timedelta(seconds=self.stale_after)))
    async def _complete(self, job: Mapping[str, Any], when: datetime) -> None: await _call(getattr(self.db, f"complete_{self.table}_job"), job_id=job["id"], completed_at=_iso(when))
    async def _reschedule(self, job: Mapping[str, Any], error: BaseException) -> dict[str, Any]:
        attempts, limit, failed_at = max(1, int(job.get("attempts", 1))), min(int(job.get("max_attempts") or self.max_attempts), self.max_attempts), self._time()
        message = _error(error)
        if attempts >= limit:
            await _call(getattr(self.db, f"fail_{self.table}_job"), job["id"], error=message, failed_at=_iso(failed_at), attempts=attempts)
            return {"status": "failed", "job": job, "error": error}
        delay = retry_delay(attempts, base_retry=self.base_retry, max_retry=self.max_retry)
        retry_at = failed_at + timedelta(seconds=delay)
        await _call(getattr(self.db, f"retry_{self.table}_job"), job_id=job["id"], error=message, retry_at=_iso(retry_at), updated_at=_iso(failed_at), terminal=False)
        return {"status": "retrying", "job": job, "error": error, "retry_at": retry_at, "delay": delay}
    async def run_once(self) -> dict[str, Any]:
        job = await self._claim(_iso(self._time()))
        if not job: return {"status": "idle"}
        try: return await self._perform(job)
        except BaseException as error: return await self._reschedule(job, error)
    async def run(self, *, recover: bool = True, stop_event: asyncio.Event | None = None) -> None:
        self._stopped = False
        if recover: await self._recover(self._time())
        while not self._stopped and not (stop_event and stop_event.is_set()):
            result = await self.run_once()
            if result["status"] == "idle":
                if stop_event: 
                    try: await asyncio.wait_for(stop_event.wait(), timeout=self.poll_interval)
                    except asyncio.TimeoutError: pass
                else: await self.sleep(self.poll_interval)
    def start(self) -> asyncio.Task[None]:
        if self._running is None or self._running.done(): self._running = asyncio.create_task(self.run())
        return self._running
    async def stop(self) -> None:
        self._stopped = True
        if self._running: await self._running
    async def _perform(self, job: Mapping[str, Any]) -> dict[str, Any]: raise NotImplementedError

class IngestionWorker(JobWorker):
    table, default_max_attempts = "ingestion", 5
    def __init__(self, db: Any, ingestion_service: Any, **kwargs: Any) -> None:
        if not callable(getattr(ingestion_service, "run_ingestion", None)): raise TypeError("ingestion_service must provide run_ingestion")
        super().__init__(db, **kwargs); self.ingestion_service = ingestion_service
    async def _perform(self, job: Mapping[str, Any]) -> dict[str, Any]:
        source_id = job.get("source_id")
        if not source_id: raise ValueError(f"ingestion job {job['id']} has no source_id")
        result = await _call(self.ingestion_service.run_ingestion, source_id)
        await self._complete(job, self._time())
        return {"status": "completed", "job": job, "result": result}

class VectorWorker(JobWorker):
    table, default_max_attempts = "vector_index", 8
    def __init__(self, db: Any, index_memory_vector: Callable[[Mapping[str, Any]], Any], **kwargs: Any) -> None:
        if not callable(index_memory_vector): raise TypeError("index_memory_vector must be callable")
        super().__init__(db, **kwargs); self.index_memory_vector = index_memory_vector
    async def _perform(self, job: Mapping[str, Any]) -> dict[str, Any]:
        memory = await _call(self.db.get_memory, job["memory_id"])
        if not memory: raise ValueError(f"Memory not found: {job['memory_id']}")
        if int(memory["version"]) != int(job["memory_version"]):
            await self._complete(job, self._time()); return {"status": "superseded", "job": job}
        await _call(self.index_memory_vector, memory)
        # Do not let a stale index operation claim success over a new revision.
        current = await _call(self.db.get_memory, job["memory_id"])
        if not current or int(current["version"]) != int(job["memory_version"]):
            # The vector store is keyed by memory ID, so a revision can race
            # the expensive embedding call.  Immediately write the current
            # snapshot back before yielding; this leaves the index current
            # even though this old job is recorded as superseded.
            if current:
                await _call(self.index_memory_vector, current)
            await self._complete(job, self._time()); return {"status": "superseded", "job": job}
        await self._complete(job, self._time()); return {"status": "completed", "job": job}

class CognitiveWorker(JobWorker):
    table, default_max_attempts = "annotation", 5
    def __init__(self, db: Any, annotate_memory: Callable[..., Any], *, map_regions: Callable[[Mapping[str, Any]], Iterable[Mapping[str, Any]]] | None = None, mapping_version: int = 1, **kwargs: Any) -> None:
        if not callable(annotate_memory): raise TypeError("annotate_memory must be callable")
        super().__init__(db, **kwargs); self.annotate_memory, self.map_regions, self.mapping_version = annotate_memory, map_regions or (lambda _: []), mapping_version
    async def _perform(self, job: Mapping[str, Any]) -> dict[str, Any]:
        memory = await _call(self.db.get_memory, job["memory_id"])
        if not memory: raise ValueError(f"Memory not found: {job['memory_id']}")
        if int(memory["version"]) != int(job["memory_version"]):
            await self._complete(job, self._time()); return {"status": "superseded", "job": job}
        extraction = await _call(self.db.get_latest_extraction, job["memory_id"])
        if not extraction: raise ValueError(f"Semantic extraction not found: {job['memory_id']}")
        semantic = extraction["extraction_json"]
        annotation = await _call(self.annotate_memory, {**semantic, "text": semantic.get("text", memory["raw_text"])}, {"job": job, "memory": memory})
        if not isinstance(annotation, Mapping): raise TypeError("annotate_memory must return a mapping")
        activations = list(self.map_regions({**semantic, **annotation}))
        completed_at = _iso(self._time())
        saved = await _call(self.db.complete_cognitive_annotation, memory_id=job["memory_id"], expected_version=int(job["memory_version"]), annotation=dict(annotation), activations=activations, mapping_version=self.mapping_version, model=job["model"], schema_version=int(job["schema_version"]), job_id=job["id"], completed_at=completed_at)
        return {"status": "completed" if saved else "superseded", "job": job, "annotation": annotation, "activations": activations}

async def run_ingestion_worker_cycle(*args: Any, **kwargs: Any) -> dict[str, Any]: return await IngestionWorker(*args, **kwargs).run_once()
async def run_cognitive_worker_cycle(*args: Any, **kwargs: Any) -> dict[str, Any]: return await CognitiveWorker(*args, **kwargs).run_once()
async def run_vector_worker_cycle(*args: Any, **kwargs: Any) -> dict[str, Any]: return await VectorWorker(*args, **kwargs).run_once()
