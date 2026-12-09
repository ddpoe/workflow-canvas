"""The pipeline list and the filters every run and pipeline list takes.

One place answers "which pipelines are there": :func:`list_pipelines` reads
each ``pipeline_runs`` row (its name, start and stored status), what its
frozen document expects (the recorded steps and their node order) and how
many of its steps completed. History's pipelines route, the canvas provider
and ``wfc pipelines`` all read it; the Canvas API adds its draft fields on
top.

:class:`ListFilters` is the one reading of a list's filters (``status``,
``pipeline``, ``method``, ``sample`` and ``limit``), for the run list as for
the pipeline list. The filters run in Python over the rows read; filtering
in SQL is Persistence's to add.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from sqlmodel import col, select

from .. import layout
from ..persistence import (
    Method,
    Module,
    PipelineRun,
    Run,
    get_session,
    split_method_name,
    stored_time_iso,
    stored_time_utc,
)
from .lifecycle import PIPELINE_RUNNING, expected_targets

T = TypeVar("T")

#: A run row's stored status once it completed (ran or reused a run).
_COMPLETED = "completed"


@dataclass(frozen=True)
class ListFilters:
    """What a run or pipeline list keeps; ``None`` keeps everything.

    Attributes:
        status: Keep the rows with exactly this status, as the list shows it.
        pipeline: Keep this pipeline's rows, by its id.
        method: Keep the rows of this method, named with its module
            (``module.method``).
        sample: Keep the rows that ran on this sample.
        limit: Keep only the newest this many rows.

    Raises:
        ValueError: *method* is not named with its module, or *limit* is
            below 1.
    """

    status: str | None = None
    pipeline: str | None = None
    method: str | None = None
    sample: str | None = None
    limit: int | None = None

    def __post_init__(self) -> None:
        if self.method is not None:
            split_method_name(self.method)
        if self.limit is not None and self.limit < 1:
            raise ValueError(f"limit must be 1 or more, not {self.limit}")

    def matches(self, *, status: str, pipeline_id: str | None,
                methods: Iterable[str], samples: Iterable[str]) -> bool:
        """Whether one row passes the status, pipeline, method and sample filters.

        Args:
            status: The row's status, as its list shows it.
            pipeline_id: The pipeline the row belongs to (a pipeline's own id).
            methods: The ``module.method`` names the row ran.
            samples: The samples the row ran on.
        """
        return ((self.status is None or status == self.status)
                and (self.pipeline is None or pipeline_id == self.pipeline)
                and (self.method is None or self.method in set(methods))
                and (self.sample is None or self.sample in set(samples)))

    def newest(self, rows: list[T], newness: Callable[[T], Any]) -> list[T]:
        """The rows *limit* keeps: the newest ones, in the order given.

        Args:
            rows: The rows that passed :meth:`matches`, in the list's order.
            newness: A row's sort key, larger for newer; ties keep the later
                row of the list.
        """
        if self.limit is None or len(rows) <= self.limit:
            return rows
        ranked = sorted(range(len(rows)), key=lambda i: (newness(rows[i]), i))
        kept = set(ranked[-self.limit:])
        return [row for i, row in enumerate(rows) if i in kept]


@dataclass(frozen=True)
class PipelineDocument:
    """What a pipeline's frozen document says, read once and kept.

    Attributes:
        expected: How many recorded steps the document expects.
        node_order: Its method nodes by document id, in document order.
        methods: Every ``module.method`` it names, draft-mode steps too.
        samples: Every sample its steps run on.
    """

    expected: int
    node_order: list[str]
    methods: frozenset[str]
    samples: frozenset[str]


@dataclass(frozen=True)
class PipelineListing:
    """One pipeline as the pipeline list gives it.

    Attributes:
        pipeline_id: The pipeline's id.
        name: Its name, or ``None`` (shown as its id).
        status: Its stored status: ``running``, ``succeeded``, ``failed``,
            ``cancelled`` or ``mixed``.
        started_at: When it started, ISO 8601 naming its zone; ``None`` when
            not known.
        expected: The recorded steps its frozen document expects; ``None``
            without a readable document.
        done: How many of its steps completed (ran, or reused a run).
        node_order: Its method nodes in document order; ``None`` without a
            readable document.
        row: Its ``pipeline_runs`` row, for the fields a caller adds.
    """

    pipeline_id: str
    name: str | None
    status: str
    started_at: str | None
    expected: int | None
    done: int
    node_order: list[str] | None
    row: PipelineRun


def pipeline_rows(pipeline_ids: set[str] | None = None) -> dict[str, PipelineRun]:
    """The ``pipeline_runs`` rows by pipeline id (all of them, or those named).

    Args:
        pipeline_ids: Only these pipelines; ``None`` reads every row.

    Returns:
        ``{pipeline_id: row}``; a pipeline without a row is absent.
    """
    with get_session() as session:
        query = select(PipelineRun)
        if pipeline_ids is not None:
            if not pipeline_ids:
                return {}
            query = query.where(col(PipelineRun.pipeline_id).in_(sorted(pipeline_ids)))
        rows = session.exec(query).all()
        for row in rows:
            session.expunge(row)
    return {row.pipeline_id: row for row in rows}


def pipeline_running(pipeline_id: str) -> bool:
    """Whether a pipeline is running: Execution's one answer for every surface.

    The answer is the pipeline's stored status, as Execution's status helper
    keeps it (recovery ends the record of a pipeline whose process died), so
    the list, the draw and the CLI all say the same thing.

    Args:
        pipeline_id: The pipeline.

    Returns:
        ``True`` when its record says ``running``; ``False`` when it ended or
        has no record.
    """
    row = pipeline_rows({pipeline_id}).get(pipeline_id)
    return row is not None and row.status == PIPELINE_RUNNING


def pipeline_document(pipeline_id: str, project_root: Path,
                      cache: dict[str, PipelineDocument | None] | None = None,
                      ) -> PipelineDocument | None:
    """What a pipeline's frozen document expects, kept in *cache* once read.

    A frozen document never changes, so one read serves every later list. A
    document that exists but does not load is kept as ``None``; a pipeline
    with no frozen document yet is not kept, so one frozen later is read.

    Args:
        pipeline_id: The pipeline.
        project_root: The project root, which holds the frozen document.
        cache: Documents already read, by pipeline id; filled as read.

    Returns:
        The document's expectations, or ``None`` without a readable one.
    """
    if cache is not None and pipeline_id in cache:
        return cache[pipeline_id]
    targets = expected_targets(pipeline_id, str(project_root))
    if targets is not None:
        every = [*targets.targets, *targets.draft_targets]
        document: PipelineDocument | None = PipelineDocument(
            expected=len(targets.targets), node_order=targets.node_order,
            methods=frozenset(f"{s.module_name}.{s.method_name}" for s in targets.steps),
            samples=frozenset(t.sample for t in every))
    elif layout.pipeline_doc_path(project_root, pipeline_id).exists():
        document = None
    else:
        return None
    if cache is not None:
        cache[pipeline_id] = document
    return document


def _runs_by_pipeline() -> dict[str, list[tuple[str, str | None, str | None]]]:
    """Each pipeline's run rows as ``(status, module.method, sample)``."""
    # sqlmodel's select() overloads stop at four columns; five run as one.
    query = (select(Run.pipeline_id, Run.status, Module.name, Method.name,  # type: ignore[call-overload]
                    Run.sample)
             .outerjoin(Method, col(Run.method_id) == col(Method.id))
             .outerjoin(Module, col(Method.module_id) == col(Module.id))
             .where(col(Run.pipeline_id).is_not(None)))
    out: dict[str, list[tuple[str, str | None, str | None]]] = {}
    with get_session() as session:
        for pipeline_id, status, module, method, sample in session.exec(query):
            name = f"{module}.{method}" if method is not None else None
            out.setdefault(str(pipeline_id), []).append((status, name, sample))
    return out


def list_pipelines(project_root: Path | str, filters: ListFilters | None = None, *,
                   documents: dict[str, PipelineDocument | None] | None = None,
                   ) -> list[PipelineListing]:
    """List the project's pipelines, those *filters* keep.

    One entry per ``pipeline_runs`` row, read on every call, in start
    order, oldest first (one with no start first, ties in the rows' stored
    order); :func:`newest_first` turns it round. The status is the row's, as
    Execution's status helper stored it; nothing here works one out. A
    pipeline ran a method or a sample when its frozen document names it or
    one of its runs ran it; *limit* keeps the pipelines that started last.

    Args:
        project_root: The project root.
        filters: What to keep; ``None`` lists every pipeline.
        documents: Frozen documents already read, by pipeline id, kept
            between calls by a caller that lists often.

    Returns:
        One :class:`PipelineListing` per pipeline kept.
    """
    root = Path(project_root).resolve()
    filters = filters or ListFilters()
    runs = _runs_by_pipeline()
    listings = []
    for pipeline_id, row in pipeline_rows().items():
        document = pipeline_document(pipeline_id, root, documents)
        own = runs.get(pipeline_id, [])
        methods = {m for _s, m, _x in own if m} | set(document.methods if document else ())
        samples = {x for _s, _m, x in own if x} | set(document.samples if document else ())
        if not filters.matches(status=row.status, pipeline_id=pipeline_id,
                               methods=methods, samples=samples):
            continue
        listings.append(PipelineListing(
            pipeline_id=pipeline_id, name=row.name, status=row.status,
            started_at=stored_time_iso(row.started_at),
            expected=document.expected if document else None,
            done=sum(1 for status, _m, _x in own if status == _COMPLETED),
            node_order=list(document.node_order) if document else None,
            row=row))
    listings.sort(key=_started)
    return filters.newest(listings, _started)


def newest_first(listings: list[PipelineListing]) -> list[PipelineListing]:
    """The pipelines of :func:`list_pipelines`, the one that started last first.

    Args:
        listings: Pipelines as :func:`list_pipelines` gives them.

    Returns:
        The same pipelines by start, newest first (ties: the later row
        first); one with no start last.
    """
    return sorted(listings, key=_started)[::-1]


def _started(listing: PipelineListing) -> tuple[bool, datetime]:
    """A pipeline's newness: its start; one with no start is the oldest."""
    if listing.row.started_at is None:
        return (False, datetime.min.replace(tzinfo=UTC))
    return (True, stored_time_utc(listing.row.started_at))


def run_samples(sample: str | None, bundled: Collection[str]) -> list[str]:
    """The samples one run ran on: its own, and those a fan-in run bundled.

    Args:
        sample: The run's sample.
        bundled: The samples a collapsed fan-in run read.
    """
    return [s for s in (sample, *bundled) if s]
