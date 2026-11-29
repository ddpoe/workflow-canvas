"""Orchestration: the pipeline's Snakefile, and the engine that runs it.

The unit's public surface. ``snakemake`` is the emitter: a ``PipelineDef``
and the values Execution's composer read (the samples' content hashes) to
the text of a Snakefile, :func:`generate_snakefile`. The emitter reads
nothing and launches nothing. ``engine`` is the hand-off: emit, write,
launch, register the live process, wait, and report an
:class:`EngineOutcome` (:func:`invoke_engine`). What to do about a failure
is Execution's; the outcome carries the message it raises.

Execution imports from this package; nothing else does. The package
imports Graph, Layout, Contracts and the standard library only: no
database, no session, and never Execution.
"""

from .engine import (
    ENGINE_LOCK_NO_RECORD_LINE,
    ENGINE_LOCK_REFUSAL,
    ENGINE_LOCK_REFUSAL_NO_RECORD,
    ENGINE_LOCK_RELEASED_LINE,
    ENGINE_STATE_DIR_NAME,
    EngineLockFile,
    EngineLocks,
    EngineOutcome,
    EngineStart,
    could_be_engine_name,
    engine_file_path,
    engine_lock_left_line,
    engine_lock_present,
    engine_lock_refusal_left,
    engine_lock_refusal_unreleased,
    engine_lock_release_failed_line,
    invoke_engine,
    is_engine_command,
    read_engine_locks,
    recorded_engine,
    remove_engine_locks,
    unreadable_process,
    unrecorded_engine_process,
)
from .snakemake import generate_snakefile

__all__ = [
    "ENGINE_LOCK_NO_RECORD_LINE", "ENGINE_LOCK_REFUSAL",
    "ENGINE_LOCK_REFUSAL_NO_RECORD", "ENGINE_LOCK_RELEASED_LINE",
    "ENGINE_STATE_DIR_NAME", "EngineLockFile", "EngineLocks", "EngineOutcome",
    "EngineStart", "could_be_engine_name", "engine_file_path",
    "engine_lock_left_line", "engine_lock_present", "engine_lock_refusal_left",
    "engine_lock_refusal_unreleased", "engine_lock_release_failed_line",
    "generate_snakefile", "invoke_engine", "is_engine_command",
    "read_engine_locks", "recorded_engine", "remove_engine_locks",
    "unreadable_process", "unrecorded_engine_process"]
