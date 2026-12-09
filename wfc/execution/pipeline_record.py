"""The pipeline record: the durable fact that a pipeline is running.

``run_pipeline`` writes one into the pipeline run dir once ``prepare_launch``
has fixed the pipeline id, adds the engine's identity when the engine starts,
and removes it after its own end steps, on every ending. So a pipeline has a
record from the canvas and from ``wfc run-pipeline`` alike, and only while
its owner is running it.

The record names which entry point started the pipeline, the owning process
(the one running ``run_pipeline``) and the engine process, each by its pid and
its creation time, so a reused pid never reads as the same process; and the
cancel flag a canceller in another process sets and the owner's cancel probe
reads. It answers liveness and the cancel flag only: the run rows stay the
truth of each run's state. Its path is Layout's; every write replaces the
whole file, so a reader never sees half of one, and every read-modify-write
(the engine, the cancel flag) and the removal hold the record's lock file
beside it, across processes, so a flag set as the record goes never writes
the record back. That lock is Storage's ``hold_lock_file``: a file created
exclusively, naming its holder, taken over only when the holder is gone.

The step map a status route needs for a recorded pipeline is not stored: it
comes from the frozen ``pipeline.json`` (``frozen_step_map``).
"""
from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from axiom_annotations import task

from .. import layout
from ..storage import replace_file, retry_while_held
from ..storage.lock_file import ProcessIdentity, hold_lock_file, process_identity

#: The entry point a pipeline was started from: the ``wfc run-pipeline`` verb
#: (and any headless caller of ``run_pipeline``), or the canvas server.
ENTRY_POINT_CLI = "cli"
ENTRY_POINT_CANVAS = "canvas"


#: What a pipeline id may be: one path segment of letters, digits, ``_``,
#: ``-`` and ``.``, starting with a letter or digit (a UUID, or a name such
#: as ``run-2``), so it never names a path outside its run dir.
_PIPELINE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


class PipelineRecordError(RuntimeError):
    """The pipeline record could not be written, or what is on disk is not one."""


def is_pipeline_id(text: str) -> bool:
    """Whether ``text`` can be a pipeline id, and so may form a record path.

    Args:
        text: An id from a request, a command line or a file name.

    Returns:
        True for one path segment of letters, digits, ``_``, ``-`` and
        ``.`` that starts with a letter or digit (at most 128 characters);
        False for anything else, a separator or ``..`` among them.
    """
    return isinstance(text, str) and _PIPELINE_ID.fullmatch(text) is not None


#: The form of a pipeline id wfc mints: a version-4 UUID in lowercase hex.
_MINTED_PIPELINE_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def new_pipeline_id() -> str:
    """Mint a fresh pipeline id: the one place an id is made for a new pipeline.

    Returns:
        A version-4 UUID in its lowercase hyphenated form.
    """
    return str(uuid.uuid4())


def is_minted_pipeline_id(text: str) -> bool:
    """Whether ``text`` has the form :func:`new_pipeline_id` mints.

    A caller that chooses a new pipeline's id itself (the run route's
    ``pipeline_id``, a retry after a dropped connection) must give one of
    this form, so every new pipeline's id looks the same wherever it was
    chosen.

    Args:
        text: An id from a request.

    Returns:
        True for a lowercase hyphenated version-4 UUID; False otherwise.
    """
    return isinstance(text, str) and _MINTED_PIPELINE_ID.fullmatch(text) is not None


def pipeline_exists(project_root: Path | str, pipeline_id: str) -> bool:
    """Whether a pipeline of this id was ever launched in the project.

    A pipeline exists once its run dir holds its record (it is running) or
    its frozen document (it was launched, running or not); the run dir is
    what a launch writes first, so a run dir alone counts too.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        True when the run dir, the record or the frozen document is there;
        False otherwise, and for an id that is not a pipeline id.
    """
    if not is_pipeline_id(pipeline_id):
        return False
    return layout.pipeline_run_dir(Path(project_root), pipeline_id).exists()


@contextmanager
def _record_lock(project_root: Path | str, pipeline_id: str) -> Iterator[None]:
    """Hold the record's lock file around a read-modify-write or a removal.

    A pipeline with no run dir (or an id that is not a pipeline id) has no
    record to change, so nothing is locked and no folder is made.
    """
    if not is_pipeline_id(pipeline_id):
        yield
        return
    root = Path(project_root)
    if not layout.pipeline_run_dir(root, pipeline_id).is_dir():
        yield
        return
    with hold_lock_file(layout.pipeline_record_lock_path(root, pipeline_id)):
        yield


@dataclass(frozen=True)
class PipelineRecord:
    """What the pipeline record holds.

    Attributes:
        pipeline_id: The pipeline it records.
        entry_point: ``cli`` or ``canvas``: what started it.
        owner: The process running ``run_pipeline`` for it.
        engine: The engine process, once it has started.
        cancel_requested: Whether a cancel was asked for.
    """

    pipeline_id: str
    entry_point: str
    owner: ProcessIdentity
    engine: ProcessIdentity | None = None
    cancel_requested: bool = False

    def to_json(self) -> dict[str, Any]:
        """The record as it is written to disk."""
        return {
            "pipeline_id": self.pipeline_id,
            "entry_point": self.entry_point,
            "owner": self.owner.to_json(),
            "engine": self.engine.to_json() if self.engine is not None else None,
            "cancel_requested": self.cancel_requested,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> PipelineRecord:
        """Read a record from its on-disk form.

        Args:
            data: What ``to_json`` wrote.

        Returns:
            The record.
        """
        engine = data.get("engine")
        return cls(
            pipeline_id=str(data["pipeline_id"]),
            entry_point=str(data["entry_point"]),
            owner=ProcessIdentity.from_json(data["owner"]),
            engine=ProcessIdentity.from_json(engine) if engine else None,
            cancel_requested=bool(data.get("cancel_requested", False)),
        )


def _record_path(project_root: Path | str, pipeline_id: str) -> Path | None:
    """The record file of a pipeline, or None when the id is not a pipeline id.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        Layout's record path; None for an id :func:`is_pipeline_id` refuses,
        which never forms a path.
    """
    if not is_pipeline_id(pipeline_id):
        return None
    return layout.pipeline_record_path(Path(project_root), pipeline_id)


def _store(project_root: Path, record: PipelineRecord) -> None:
    """Replace the record file with ``record``, whole.

    Args:
        project_root: The wfc project root.
        record: The record to write.

    Raises:
        PipelineRecordError: The file could not be written, or the id is not
            a pipeline id.
    """
    path = _record_path(project_root, record.pipeline_id)
    if path is None:
        raise PipelineRecordError(
            f"{record.pipeline_id!r} is not a pipeline id: no record written")
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(record.to_json(), indent=2), encoding="utf-8")
        replace_file(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise PipelineRecordError(
            f"could not write the pipeline record {path}: {exc}") from exc


@task(purpose="Write a pipeline's record into its run dir: the pipeline id, the "
              "entry point, this process as its owner, no engine yet, no cancel",
      inputs="project root, pipeline id, entry point",
      outputs="the record written; PipelineRecordError when it could not be",
      critical="the whole file is replaced, so a reader never sees half a record")
def write_pipeline_record(
    project_root: Path | str,
    pipeline_id: str,
    entry_point: str,
    owner: ProcessIdentity | None = None,
) -> PipelineRecord:
    """Write the record of a pipeline this process is about to run.

    A record already there is taken over: the one ``run-pipeline --detach``
    wrote for this process before it started it (:func:`reserve_pipeline_record`).
    Its cancel flag is kept, so a cancel asked before the launch got here
    still counts.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline; its run dir must exist (``prepare_launch``
            made it).
        entry_point: ``ENTRY_POINT_CLI`` or ``ENTRY_POINT_CANVAS``.
        owner: The owning process; this process when omitted.

    Returns:
        The record written.

    Raises:
        PipelineRecordError: The file could not be written.
    """
    with _record_lock(project_root, pipeline_id):
        try:
            prior = read_pipeline_record(project_root, pipeline_id)
        except PipelineRecordError:
            prior = None
        record = PipelineRecord(
            pipeline_id=pipeline_id,
            entry_point=entry_point,
            owner=owner if owner is not None else process_identity(os.getpid()),
            cancel_requested=bool(prior is not None and prior.cancel_requested),
        )
        _store(Path(project_root), record)
    return record


@task(purpose="Put a pipeline on record for the process that is to run it, "
              "before that process gets there: the pipeline id, the entry "
              "point, that process as its owner; a record already there is "
              "left as it is",
      inputs="project root, pipeline id, entry point, the owning process",
      outputs="the record on disk; PipelineRecordError when it could not be "
              "written",
      critical="written under the record's lock, so it never replaces the "
               "record the owner wrote first")
def reserve_pipeline_record(
    project_root: Path | str,
    pipeline_id: str,
    entry_point: str,
    owner: ProcessIdentity,
) -> PipelineRecord:
    """Record a pipeline another process is about to run (``run-pipeline --detach``).

    From then on the pipeline can be cancelled: a cancel sets the flag, and
    the owner keeps it when it writes its own record
    (:func:`write_pipeline_record`).

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline; its run dir must exist.
        entry_point: ``ENTRY_POINT_CLI`` or ``ENTRY_POINT_CANVAS``.
        owner: The process that runs it.

    Returns:
        The record on disk: this one, or the owner's when it was first.

    Raises:
        PipelineRecordError: The file could not be read or written.
    """
    with _record_lock(project_root, pipeline_id):
        prior = read_pipeline_record(project_root, pipeline_id)
        if prior is not None:
            return prior
        record = PipelineRecord(pipeline_id=pipeline_id, entry_point=entry_point,
                                owner=owner)
        _store(Path(project_root), record)
        return record


def read_pipeline_record(project_root: Path | str, pipeline_id: str) -> PipelineRecord | None:
    """Read a pipeline's record.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        The record, or None when the pipeline has none (an id that is not a
        pipeline id has none).

    Raises:
        PipelineRecordError: The file exists but is not a record.
    """
    path = _record_path(project_root, pipeline_id)
    if path is None:
        return None
    try:
        text = retry_while_held(lambda: path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PipelineRecordError(f"could not read the pipeline record {path}: {exc}") from exc
    try:
        return PipelineRecord.from_json(json.loads(text))
    except (ValueError, KeyError, TypeError) as exc:
        raise PipelineRecordError(f"{path} is not a pipeline record: {exc}") from exc


def wait_for_pipeline_record(project_root: Path | str, pipeline_id: str,
                             timeout: float, poll: float = 0.05) -> PipelineRecord | None:
    """Wait for a pipeline's record to be written by the process that started this one.

    ``run-pipeline --detach`` writes its child's record just after it starts
    the child, so the child may look before it is there; it waits for it
    here instead of the parent writing it twice.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.
        timeout: Seconds to wait at most.
        poll: Seconds between looks.

    Returns:
        The record once there; None when none was written in time (or what
        is there still cannot be read).
    """
    import time

    deadline = time.monotonic() + timeout
    while True:
        try:
            record = read_pipeline_record(project_root, pipeline_id)
        except PipelineRecordError:
            record = None
        if record is not None or time.monotonic() >= deadline:
            return record
        time.sleep(poll)


def list_pipeline_records(project_root: Path | str) -> list[PipelineRecord]:
    """Every pipeline record in the project, read now.

    A file that is not a record is skipped, with a line on stderr naming it.

    Args:
        project_root: The wfc project root.

    Returns:
        The records, in pipeline-id order.
    """
    import sys

    pipelines = layout.pipelines_dir(Path(project_root))
    if not pipelines.is_dir():
        return []
    records: list[PipelineRecord] = []
    for path in sorted(pipelines.glob(f"*/{layout.PIPELINE_RECORD_FILENAME}")):
        try:
            record = read_pipeline_record(project_root, path.parent.name)
        except PipelineRecordError as exc:
            print(f"[pipeline_record] skipped: {exc}", file=sys.stderr)
            continue
        if record is not None:
            records.append(record)
    return records


@task(purpose="Add the engine's identity (pid and creation time) to a pipeline's "
              "record, keeping what else it holds",
      inputs="project root, pipeline id, the engine's pid",
      outputs="the updated record, or None when the pipeline has no record")
def record_engine(project_root: Path | str, pipeline_id: str, pid: int) -> PipelineRecord | None:
    """Record the engine process of a running pipeline.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.
        pid: The engine's process id.

    Returns:
        The updated record, or None when the pipeline has none.

    Raises:
        PipelineRecordError: The record could not be read or written.
    """
    with _record_lock(project_root, pipeline_id):
        record = read_pipeline_record(project_root, pipeline_id)
        if record is None:
            return None
        updated = replace(record, engine=process_identity(pid))
        _store(Path(project_root), updated)
        return updated


def request_cancel(project_root: Path | str, pipeline_id: str) -> PipelineRecord | None:
    """Set a pipeline's cancel flag, which its owner's cancel probe reads.

    The read and the write hold the record's lock file, as its removal does,
    so a flag set as the record goes never writes the record back.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        The updated record, or None when the pipeline has none.

    Raises:
        PipelineRecordError: The record could not be read or written.
    """
    with _record_lock(project_root, pipeline_id):
        record = read_pipeline_record(project_root, pipeline_id)
        if record is None:
            return None
        updated = replace(record, cancel_requested=True)
        _store(Path(project_root), updated)
        return updated


def cancel_requested(project_root: Path | str, pipeline_id: str) -> bool:
    """Whether a pipeline's record asks for a cancel.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        True when the record exists and its flag is set; False otherwise,
        including when the record cannot be read.
    """
    try:
        record = read_pipeline_record(project_root, pipeline_id)
    except PipelineRecordError:
        return False
    return bool(record is not None and record.cancel_requested)


@task(purpose="Remove a pipeline's record: the pipeline is no longer running",
      inputs="project root, pipeline id",
      outputs="True when a record was removed, False when there was none")
def remove_pipeline_record(project_root: Path | str, pipeline_id: str) -> bool:
    """Remove a pipeline's record.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        True when a record was removed, False when there was none (an id
        that is not a pipeline id has none).

    Raises:
        PipelineRecordError: The file could not be removed.
    """
    path = _record_path(project_root, pipeline_id)
    if path is None:
        return False

    def _unlink() -> bool:
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    try:
        with _record_lock(project_root, pipeline_id):
            return bool(retry_while_held(_unlink))
    except OSError as exc:
        raise PipelineRecordError(f"could not remove the pipeline record {path}: {exc}") from exc


def frozen_document(project_root: Path | str, pipeline_id: str) -> dict | None:
    """A pipeline's frozen document, as its launch wrote it.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        The document, or None when the pipeline has no readable frozen
        document (or the id is not a pipeline id).
    """
    if not is_pipeline_id(pipeline_id):
        return None
    path = layout.pipeline_doc_path(Path(project_root), pipeline_id)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def frozen_step_map(project_root: Path | str, pipeline_id: str) -> dict[str, str] | None:
    """Each node of a pipeline's frozen document mapped to its method name.

    The same map the canvas builds when it submits a document: a method
    node's id to its method, a system node's id to an empty string.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline.

    Returns:
        The step map, or None when the pipeline has no readable frozen
        document (or the id is not a pipeline id).
    """
    document = frozen_document(project_root, pipeline_id)
    if document is None:
        return None
    try:
        return {str(n["id"]): str(n.get("method") or "")
                for n in document.get("nodes", [])}
    except (KeyError, TypeError, AttributeError):
        return None
