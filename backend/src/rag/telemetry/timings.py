"""Per-stage timing and token accounting for one request; persisted to `stage_timings`."""

import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from rag.db.models import StageTiming


@dataclass(slots=True)
class StageRecord:
    stage: str
    duration_ms: float
    tokens_in: int | None = None
    tokens_out: int | None = None
    model: str | None = None


@dataclass(slots=True)
class Timings:
    request_id: uuid.UUID
    records: list[StageRecord] = field(default_factory=list)
    on_event: Callable[[str, str, float | None], None] | None = None  # (stage, start|end, ms)

    @contextmanager
    def stage(self, name: str) -> Iterator[StageRecord]:
        record = StageRecord(stage=name, duration_ms=0.0)
        if self.on_event:
            self.on_event(name, "start", None)
        start = time.perf_counter()
        try:
            yield record
        finally:
            record.duration_ms = (time.perf_counter() - start) * 1000
            self.records.append(record)
            if self.on_event:
                self.on_event(name, "end", record.duration_ms)

    def as_dict(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for r in self.records:
            out[r.stage] = round(out.get(r.stage, 0.0) + r.duration_ms, 1)
        return out

    def tokens(self) -> tuple[int, int]:
        return (
            sum(r.tokens_in or 0 for r in self.records),
            sum(r.tokens_out or 0 for r in self.records),
        )

    def persist(self, session: Session) -> None:
        session.add_all(
            StageTiming(
                request_id=self.request_id,
                stage=r.stage,
                duration_ms=r.duration_ms,
                tokens_in=r.tokens_in,
                tokens_out=r.tokens_out,
                model=r.model,
            )
            for r in self.records
        )
