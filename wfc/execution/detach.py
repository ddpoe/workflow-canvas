"""A pipeline run in a process of its own, detached from the terminal that started it.

``wfc run-pipeline --detach`` checks the pipeline in the terminal's process
(``check_launch``: every refusal prints there, and nothing is started), mints
the pipeline's id, and starts ``wfc run-pipeline`` again with that id in a
process that outlives the terminal. The child's output goes to the pipeline's
log directory.

Before it returns the id, the terminal's process writes the pipeline's
``pipeline_runs`` row and its pipeline record naming the child as the owner,
so ``wfc pipelines`` lists it and ``wfc cancel`` can stop it at once. The child
takes the record over (its cancel flag kept); a child whose own checks then
refuse the pipeline ends it ``failed``, the reason kept in its run dir.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from axiom_annotations import AutoStep, Step, workflow

from .. import layout
from ..storage.lock_file import process_identity
from .pipeline import check_launch
from .pipeline_outcome import discard_pipeline_launch, record_pipeline_launch
from .pipeline_record import (
    ENTRY_POINT_CLI,
    PipelineRecordError,
    new_pipeline_id,
    reserve_pipeline_record,
)
from .recovery import kill_process_tree

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DetachedPipeline:
    """A pipeline started in a detached process.

    Attributes:
        pipeline_id: The pipeline's id, as the child runs it.
        log_dir: The pipeline's log directory, where the child writes.
        pid: The child process's id.
    """

    pipeline_id: str
    log_dir: Path
    pid: int


def _detached_spawn_options() -> dict:
    """The ``Popen`` options that keep a child out of this process's console.

    Returns:
        ``creationflags`` of a new process group with no console on Windows;
        ``start_new_session`` elsewhere.
    """
    if sys.platform == "win32":
        return {"creationflags": (subprocess.CREATE_NEW_PROCESS_GROUP
                                  | subprocess.DETACHED_PROCESS)}
    return {"start_new_session": True}


def spawn_detached(argv: list[str], cwd: Path, log_path: Path) -> int:
    """Start a process with no console of the caller's, its output appended to a log.

    Args:
        argv: The command.
        cwd: Its working directory.
        log_path: Where its stdout and stderr go.

    Returns:
        The process's id.

    Raises:
        OSError: It could not be started.
    """
    with open(log_path, "ab") as log:
        child = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT,
                                 close_fds=True, **_detached_spawn_options())
    return child.pid


@workflow(
    purpose="Start a pipeline in a process detached from the caller's terminal: "
            "check it here, mint its id, write its pipeline_runs row, start "
            "`wfc run-pipeline` again with that id (its output in the "
            "pipeline's log directory), then put it on record naming that "
            "process as its owner, all before the id is returned",
    inputs="Pipeline path, the caller's argv for a run under a given id, "
           "project root, the spawn",
    outputs="DetachedPipeline (id, log dir, child pid); raises the refusal of "
            "the first pre-launch check that fails, starting nothing",
    critical="Every refusal is raised here, in the caller's process, before "
             "anything is started; the child's stdin, stdout and stderr are "
             "never the caller's. The row and the record are written before "
             "the id is returned, so `wfc pipelines` lists it and `wfc cancel` "
             "stops it at once; the child waits for the record rather than "
             "the record being written twice, and a cancel asked first ends "
             "it before its own checks",
)
def start_detached_pipeline(
    pipeline_path: str,
    rerun_argv: Callable[[str, str], list[str]],
    project_root: str | None = None,
    spawn: Callable[[list[str], Path, Path], int] = spawn_detached,
) -> DetachedPipeline:
    """Check a pipeline, then run it in a detached process.

    Args:
        pipeline_path: Path to the pipeline JSON file.
        rerun_argv: Given the minted pipeline id and the project root, the
            argv that runs the pipeline under that id (the CLI's own
            ``run-pipeline``, which owns its switches' words).
        project_root: Root of the wfc project; defaults to the process's
            project root, and when given must be that root.
        spawn: Starts the child from its argv, working directory and log
            path and returns its pid (:func:`spawn_detached`).

    Returns:
        The started pipeline.

    Raises:
        Every refusal ``check_launch`` raises; nothing was started.
        OSError: The child could not be started.
    """
    口 = AutoStep(step_num=1, name="Check the pipeline can launch")
    checked = check_launch(pipeline_path, project_root)

    口 = Step(step_num=2, name="List the pipeline",
             purpose="Mint the pipeline's id, make its log directory and write "
                     "its pipeline_runs row, running: the row the launch "
                     "writes, so `wfc pipelines` lists it from now on")
    root = Path(checked.project_root)
    pipeline_id = new_pipeline_id()
    log_dir = layout.pipeline_run_dir(root, pipeline_id)
    log_dir.mkdir(parents=True, exist_ok=True)
    record_pipeline_launch(pipeline_id, checked.document)

    口 = Step(step_num=3, name="Start the detached run",
             purpose="Start `wfc run-pipeline --pipeline-id <id>` in a new "
                     "process group with no console (Windows) or a new session "
                     "(elsewhere), its output appended to the pipeline's "
                     "detached log; a child that cannot start takes the row "
                     "with it",
             outputs="The child process")
    argv = rerun_argv(pipeline_id, str(root))
    log_path = layout.detached_log_path(root, pipeline_id)
    try:
        child_pid = spawn(argv, root, log_path)
    except OSError:
        discard_pipeline_launch(pipeline_id)
        raise
    _log.info("detached pipeline %s: child pid %s, argv %s, log %s",
              pipeline_id, child_pid, argv, log_path)

    口 = Step(step_num=4, name="Put the pipeline on record for the child",
             purpose="Write the pipeline record naming the child as its owner, "
                     "unless the child wrote its own first; the child waits a "
                     "few seconds for it and takes it over, keeping a cancel "
                     "flag set meanwhile, so `wfc cancel <id>` works from the "
                     "moment the id is printed",
             critical="A record that cannot be written stops the child and "
                      "removes the row: no pipeline runs that nothing can "
                      "cancel")
    try:
        reserve_pipeline_record(root, pipeline_id, ENTRY_POINT_CLI,
                                owner=process_identity(child_pid))
    except PipelineRecordError:
        kill_process_tree(process_identity(child_pid))
        discard_pipeline_launch(pipeline_id)
        raise
    return DetachedPipeline(pipeline_id=pipeline_id, log_dir=log_dir, pid=child_pid)
