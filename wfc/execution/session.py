"""What a dev-loop session's container is given.

``wfc shell``, ``wfc jupyter`` and ``wfc exec`` start a container of an env.
:func:`compose_session` decides what that container is given: the env, the
variables (from :func:`~wfc.execution.container_vars.container_variables`),
the extra binds and the facts a starter notebook records. The CLI parses the
flags, calls it, and hands the result to Environments' dev loop, which never
imports Execution.

Two shapes:

- **Env-only** (``wfc shell <env> [--sample NAME ...]``): the project and
  cache variables, and ``WFC_SAMPLE_PATHS`` mapping each named sample to its
  read copy, which no pipeline's end removes.
- **Wired** (``--method <dir> --module <m>``): the env ``method.yaml`` names
  and a step's variables, as ``wfc try`` would give the step (the run folder
  is the draft's session scratch, emptied at each start, never a draft run;
  the one sample feeds the one input no parent entry feeds, through its read
  copy), the project and cache variables, and the method folder bound
  read-write at :data:`wfc.layout.METHOD_MOUNT` wherever it lies.

Either shape names the notebook folder ``wfc jupyter`` opens in: the typed
``--notebook-dir``, else the method folder, else the project's
``notebooks/``. A folder no bind covers is bound read-write at
:data:`wfc.layout.NOTEBOOKS_MOUNT`.

``wfc jupyter`` writes a starter notebook there (Environments'
``starter_notebook`` writes it; :func:`starter_notebook` gives it its
values: the session's facts, the relaunch command
:func:`relaunch_command` spells and, wired, the declared inputs).
``wfc jupyter --notebook <file>`` reads the setup a notebook saved and
merges the typed flags over it (:func:`notebook_request`, the pure
:func:`merge_saved_setup`).

:func:`run_session` is the one entry the three verbs go through. It starts
the session read service (:mod:`wfc.execution.session_service`) where
Environments says the container reaches the host
(:func:`~wfc.environments.host_reach.session_host_reach`), composes the
session with the service's address and token as ``WFC_READER_URL`` and
``WFC_READER_TOKEN``, and once the session is composed (a refused one prints
only its refusal) asks Environments for the project's sessions and prints
one note (:func:`disconnected_note`) when any is disconnected (a listing
that fails prints nothing), then the line to keep the window open; it runs
the dev-loop verb in the foreground and stops the service on every way out.
With no address the session starts without the service, after one note. The
address and token are per launch and never reach a file: not the starter
notebook, its metadata or the relaunch command.

A session creates no run, no cache entry and no draft run.
"""

from __future__ import annotations

import itertools
import json
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from axiom_annotations import AutoStep, Step, task, workflow

from .. import layout


class SessionRefusedError(ValueError):
    """A session, or a try, is refused before anything starts; the message says why."""


@dataclass(frozen=True)
class SessionRequest:
    """What the flags of a dev-loop verb ask for.

    Attributes:
        env: The env named (positional or ``--env``); ``None`` with a method.
        method_dir: The method folder (``--method``); ``None`` for an env alone.
        module: ``--module``.
        samples: Each ``--sample``, in the order typed.
        params: ``--params`` as typed (JSON text), or ``None``.
        parent_entries: Each ``--parent-run-id`` as typed.
        notebook_dir: ``--notebook-dir`` (``wfc jupyter``), or ``None``.
    """

    env: str | None = None
    method_dir: str | Path | None = None
    module: str | None = None
    samples: tuple[str, ...] = ()
    params: str | None = None
    parent_entries: tuple[str, ...] = ()
    notebook_dir: str | Path | None = None


@dataclass(frozen=True)
class Session:
    """A composed session: what its container is given.

    Attributes:
        env: The env the container runs.
        variables: ``{name: value}``, container paths, for ``-e`` flags.
        extra_mounts: Binds beyond the project and the cache (a wired
            session's method folder at ``/method``; a notebook folder
            outside the project at ``/notebooks``).
        facts: What was opened (env, module, method, method folder,
            samples, params, parent entries): what a starter notebook
            records.
        notebook_dir: The host folder JupyterLab opens in: the typed one,
            else the method folder, else the project's ``notebooks/``. It
            lies under one of the session's binds.
        relaunch: The ``wfc jupyter`` command that opens the same session.
        input_slots: A wired session's declared inputs, for the starter
            notebook's ``ctx`` cell; ``None`` for an env alone.
    """

    env: str
    variables: dict[str, str]
    extra_mounts: tuple[layout.Mount, ...] = ()
    facts: dict[str, Any] = field(default_factory=dict)
    notebook_dir: Path | None = None
    relaunch: str = ""
    input_slots: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ReaderAccess:
    """How a session's container reaches its read service.

    Attributes:
        url: The service's address as the container names it, with the port.
        token: The token the service accepts.
    """

    url: str
    token: str = field(repr=False)


class MethodInputs:
    """A method folder with its inputs, as the shared flags gave them.

    Shared by ``wfc try`` and a wired session.

    Attributes:
        folder: The method folder, absolute.
        method: The method's name (the folder's name).
        module: The module.
        contract: ``method.yaml`` as Contracts parsed it.
        env: The env ``method.yaml`` names (registered).
        env_record: That env's registered record.
        params: The parameters.
        entries: The parent entries as typed.
        parsed: The parsed entries.
        sample: The sample, or ``None``.
    """

    def __init__(self, *, method_dir: str | Path, module: str | None,
                 params: str | None, parent_entries, sample: str | None,
                 root: Path) -> None:
        """Read the folder's ``method.yaml``, its env, the params and the entries.

        Raises:
            SessionRefusedError: Any of them cannot be read (named).
        """
        from ..contracts import parse_method_yaml
        from ..environments import get as get_env
        from .parents import parse_parent_entries

        self.folder = Path(method_dir).resolve()
        self.method = self.folder.name
        if not module:
            raise SessionRefusedError("--module is required: the folder becomes a "
                                      "draft of a method in that module.")
        self.module = module
        try:
            contract = parse_method_yaml(self.folder)
        except (ValueError, OSError) as exc:
            raise SessionRefusedError(
                f"{self.folder}/method.yaml cannot be read: {exc}") from exc
        if contract is None:
            raise SessionRefusedError(f"{self.folder} has no method.yaml; pick the "
                                      f"method folder that holds it.")
        self.contract = contract
        self.env = str(contract.get("env") or "")
        try:
            record = get_env(self.env, root) if self.env else None
        except ValueError as exc:
            raise SessionRefusedError(str(exc)) from exc
        if record is None:
            raise SessionRefusedError(
                f"{self.folder.name}'s method.yaml names env '{self.env}', which is "
                f"not registered. Register it first (`wfc register-env "
                f"{self.env or '<name>'} --help`); nothing was added or run.")
        self.env_record = record
        try:
            self.params = json.loads(params) if params else {}
        except ValueError as exc:
            raise SessionRefusedError(f"--params is not JSON: {exc}") from exc
        if not isinstance(self.params, dict):
            raise SessionRefusedError("--params must be a JSON object of parameter "
                                      "values.")
        self.entries = list(parent_entries or [])
        try:
            self.parsed = parse_parent_entries(self.entries, step=self.method,
                                               allow_drafts=True)
        except ValueError as exc:
            raise SessionRefusedError(str(exc)) from exc
        self.sample = sample


def use_draft(inputs: MethodInputs, root: Path):
    """Use the method's draft, adding the folder as it when it has none; say which.

    Args:
        inputs: The method folder and its inputs.
        root: The project root.

    Returns:
        The draft's pointer.

    Raises:
        SessionRefusedError: The module is not registered, or the method's
            draft is another folder's (named).
    """
    from ..registration import DraftRefusedError, add_draft, plan_draft

    try:
        plan = plan_draft(inputs.module, inputs.folder, root)
    except DraftRefusedError as exc:
        raise SessionRefusedError(str(exc)) from exc
    qualified = f"{inputs.module}.{inputs.method}"
    if plan.existing is not None:
        print(f"Uses {qualified}'s draft, from {plan.folder}.")
        return plan.existing
    print(f"Adds {plan.folder} as the draft of {qualified}. {plan.message}")
    try:
        return add_draft(inputs.module, inputs.folder, root)
    except DraftRefusedError as exc:
        raise SessionRefusedError(str(exc)) from exc


def _read_copy(name: str, root: Path) -> Path:
    """Return a sample's read copy, refusing in Storage's words when it cannot be built."""
    from ..storage import sample_read_copy

    try:
        return sample_read_copy(root, name, pull=True)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - named for the user
        raise SessionRefusedError(f"sample '{name}' cannot be read: {exc}") from exc


@task(purpose="Give each input of a wired session its host paths: each parent "
              "entry's output (a run's, or a draft step's), then the sample's "
              "read copy into the one input no parent entry feeds",
      inputs="the method folder's inputs, the project root",
      outputs="{input slot: [host path, ...]}",
      critical="The sample is its read copy, never the shared restored view: "
               "another pipeline's end does not take it away")
def session_inputs(inputs: MethodInputs, root: Path) -> dict[str, list[str]]:
    """Each input's host paths for a wired session: parent entries, then the sample.

    The sample feeds the one input no parent entry feeds, by Contracts'
    rule (the one ``wfc try`` uses).

    Args:
        inputs: The method folder and its inputs.
        root: The project root.

    Returns:
        ``{input slot: [host path, ...]}``.

    Raises:
        SessionRefusedError: An entry or the sample cannot be read, or the
            sample could feed several inputs (named).
    """
    from ..storage import ResolveOutputError, resolve_input
    from .draft import draft_step_output

    paths: dict[str, list[str]] = {}
    for entry in inputs.parsed:
        口 = Step(step_num=1.1, name="Locate a parent entry's output",
                 purpose="A draft step's output, or a recorded run's")
        if entry.draft is not None:
            found = draft_step_output(entry.draft, entry.source_slot, root)
            if found.path is None:
                raise SessionRefusedError(f"input '{entry.input_slot}' from "
                                          f"{entry.draft}: {found.refusal}")
            located = found.path
        else:
            try:
                located = resolve_input(run_id=entry.run_id, slot=entry.source_slot)
            except (ResolveOutputError, Exception) as exc:  # noqa: BLE001
                raise SessionRefusedError(f"input '{entry.input_slot}' from run "
                                          f"{entry.run_id}: {exc}") from exc
            if not located:
                raise SessionRefusedError(f"input '{entry.input_slot}': run "
                                          f"{entry.run_id} has no such output.")
        paths.setdefault(entry.input_slot, []).append(str(located))
    口 = Step(step_num=2, name="Pick the sample's input",
             purpose="The one input no parent entry feeds, by Contracts' rule")
    slot = None
    if inputs.sample:
        from ..contracts import SampleInputError, sample_input
        from .try_run import FEED_THE_OTHERS
        try:
            slot = sample_input(f"{inputs.module}.{inputs.method}",
                                inputs.contract.get("inputs"),
                                {entry.input_slot for entry in inputs.parsed})
        except SampleInputError as exc:
            raise SessionRefusedError(f"{exc} {FEED_THE_OTHERS}") from exc
    if slot is not None:
        assert inputs.sample is not None  # a slot is picked only for a sample
        口 = Step(step_num=3, name="Feed it the sample's read copy",
                 purpose="Storage's read copy, which no pipeline's end removes")
        paths.setdefault(slot, []).append(str(_read_copy(inputs.sample, root)))
    return paths


def _shape_refusal(request: SessionRequest) -> str | None:
    """Return why the request's flags do not make a session, or ``None``."""
    if (request.env is None) == (request.method_dir is None):
        return ("A session takes either an env name or --method <dir> --module "
                "<module>: one of the two.")
    if request.method_dir is None:
        if any((request.module, request.params, request.parent_entries)):
            return "--module, --params and --parent-run-id need --method <dir>."
        return None
    if len(set(request.samples)) > 1:
        return ("A session wired to a method takes one --sample: it feeds the "
                "method's one input no parent entry feeds. Several samples open "
                "with the env alone (--env NAME --sample a --sample b).")
    return None


def _session_values(root: Path, sample_paths: dict[str, str] | None = None,
                    reader: ReaderAccess | None = None,
                    relaunch: str | None = None) -> dict[str, str]:
    """Return the session's own values, host-side.

    The project, the cache, the samples, the reader and the relaunch command.
    """
    from .container_vars import session_variables

    return session_variables(project_root=str(root),
                             cache_dir=str(layout.dvc_cache_dir(root)),
                             sample_paths=sample_paths,
                             reader_url=reader.url if reader else None,
                             reader_token=reader.token if reader else None,
                             relaunch=relaunch)


def _notebook_folder(request: SessionRequest, default: Path, root: Path,
                     rows: tuple[layout.Mount, ...] = ()
                     ) -> tuple[Path, tuple[layout.Mount, ...]]:
    """Pick the notebook folder and the bind it needs beyond *rows*.

    The typed ``--notebook-dir`` wins over *default*. A folder the project
    or one of *rows* already covers is reached at its container path there;
    any other gets the :data:`~wfc.layout.NOTEBOOKS_MOUNT` row, read-write.

    Args:
        request: The flags.
        default: The folder when none is typed (the method folder, or the
            project's ``notebooks/``).
        root: The project root.
        rows: The session's extra rows so far.

    Returns:
        ``(host folder, rows with the notebook row when one is needed)``.
    """
    folder = Path(request.notebook_dir or default).resolve()
    table = layout.mount_table(root, layout.dvc_cache_dir(root), extra=rows)
    if layout.translate_host_path(str(folder), table) == str(folder):
        rows = rows + (layout.Mount(folder, layout.NOTEBOOKS_MOUNT),)
    return folder, rows


def _env_bin(env: str, root: Path) -> str | None:
    """Return the env image's ``bin``, or ``None`` when the env cannot be read.

    An unreadable or unregistered env leaves the ``bin`` out: the dev loop
    then refuses the env itself, naming why.
    """
    from ..environments import CaptureError, version_bin_dir
    from ..environments import get as get_env

    try:
        record = get_env(env, root)
        if record is not None:
            return version_bin_dir(env, record.env_fingerprint, root)
    except (ValueError, CaptureError):
        return None
    return None


@task(purpose="Compose an env-only session: the env's bin on PATH, the "
              "project and cache variables, and each named sample's read "
              "copy in WFC_SAMPLE_PATHS",
      inputs="the env, the samples named, the project root",
      outputs="the Session; its notebook folder is the project's notebooks/ "
              "unless one is typed, and only a typed one outside the project "
              "adds a bind (/notebooks)",
      critical="Each sample is its read copy, never a pipeline's restored view")
def env_session(request: SessionRequest, root: Path,
                reader: ReaderAccess | None = None, *, verb: str = "jupyter",
                cmd=()) -> Session:
    """Compose a session of an env alone.

    Args:
        request: The flags (an env, samples).
        root: The project root.
        reader: The session's read service, or ``None`` for none.
        verb: The dev-loop verb that runs it, for ``WFC_SESSION_RELAUNCH``.
        cmd: ``wfc exec``'s command.

    Returns:
        The session.

    Raises:
        SessionRefusedError: A sample cannot be read (named).
    """
    from .container_vars import container_variables

    names = list(dict.fromkeys(request.samples))
    sample_paths: dict[str, str] = {}
    for name in names:
        口 = Step(step_num=1.1, name="Build the sample's read copy",
                 purpose="Storage's copy under the registered name, pulled when "
                         "only the remote holds it")
        sample_paths[name] = str(_read_copy(name, root))
    口 = Step(step_num=2, name="Pick the notebook folder",
             purpose="The typed one, else the project's notebooks/; a folder "
                     "outside the project gets the /notebooks bind")
    notebook_dir, extra = _notebook_folder(request, layout.notebooks_dir(root), root)
    facts = {"env": request.env, "samples": names, "notebook_dir": str(notebook_dir)}
    口 = Step(step_num=3, name="Translate the variables",
             purpose="Project, cache and sample paths become container paths; "
                     "the relaunch command keeps its host paths")
    mounts = layout.mount_table(root, layout.dvc_cache_dir(root), extra=extra)
    relaunch = relaunch_command(facts, layout.notebooks_dir(root), verb=verb, cmd=cmd)
    variables = container_variables(
        session=_session_values(root, sample_paths, reader, relaunch),
        env_bin=_env_bin(str(request.env), root), mounts=mounts)
    return Session(env=str(request.env), variables=variables, extra_mounts=extra,
                   facts=facts, notebook_dir=notebook_dir,
                   relaunch=relaunch_command(facts, layout.notebooks_dir(root)))


@task(purpose="Compose a session wired to a method folder: its env, a step's "
              "variables over the draft's emptied session scratch, the project "
              "and cache variables, and the method folder bound read-write at "
              "/method",
      inputs="the method folder, module, sample, params and parent entries; "
             "the project root",
      outputs="the Session, with the method folder as its extra bind",
      critical="Never a draft run: the scratch is emptied and nothing is "
               "recorded. The sample is its read copy")
def wired_session(request: SessionRequest, root: Path,
                  reader: ReaderAccess | None = None, *, verb: str = "jupyter",
                  cmd=()) -> Session:
    """Compose a session wired to a method folder.

    Args:
        request: The flags (a method folder, module, at most one sample,
            params, parent entries).
        root: The project root.
        reader: The session's read service, or ``None`` for none.
        verb: The dev-loop verb that runs it, for ``WFC_SESSION_RELAUNCH``.
        cmd: ``wfc exec``'s command.

    Returns:
        The session.

    Raises:
        SessionRefusedError: Why the session cannot start (nothing was started).
    """
    from ..contracts import declared_names
    from ..environments import version_bin_dir
    from .container_vars import container_variables, step_variables

    口 = Step(step_num=1, name="Read the method folder and its inputs",
             purpose="method.yaml, its env, the params and the parent entries")
    assert request.method_dir is not None  # compose_session wires only a method's request
    sample = request.samples[0] if request.samples else None
    inputs = MethodInputs(method_dir=request.method_dir, module=request.module,
                          params=request.params, parent_entries=request.parent_entries,
                          sample=sample, root=root)
    口 = AutoStep(step_num=2, name="Use the method's draft")
    pointer = use_draft(inputs, root)
    口 = Step(step_num=3, name="Empty the session scratch",
             purpose="The draft's session scratch is the run folder; never a draft run")
    scratch = layout.draft_session_dir(root, pointer.module, pointer.method)
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir(parents=True)
    print(f"Outputs go to {scratch}, emptied at each session start; they are "
          f"never a draft run.")
    口 = AutoStep(step_num=4, name="Locate the inputs")
    slot_paths = session_inputs(inputs, root)
    口 = Step(step_num=5, name="Build the variables, notebook folder and facts",
             purpose="A step's values, the declared names, the session's own "
                     "values; container paths over the table with /method; the "
                     "notebook folder and its mount, the notebook's facts and "
                     "the relaunch command")
    env_bin = version_bin_dir(inputs.env, inputs.env_record.env_fingerprint, root)
    step = step_variables(run_id="session", run_dir=str(scratch.resolve()),
                          sample=inputs.sample or "", params=inputs.params,
                          node_id=inputs.method, pipeline_id="session",
                          variant="default", slot_paths=slot_paths)
    declared = declared_names(inputs.contract.get("inputs"),
                              inputs.contract.get("outputs"))
    method_row = layout.Mount(inputs.folder, layout.METHOD_MOUNT)
    notebook_dir, extra = _notebook_folder(request, inputs.folder, root, (method_row,))
    mounts = layout.mount_table(root, layout.dvc_cache_dir(root), extra=extra)
    facts = {"env": inputs.env, "module": inputs.module, "method": inputs.method,
             "method_dir": str(inputs.folder),
             "samples": [inputs.sample] if inputs.sample else [],
             "params": inputs.params, "parent_run_ids": list(inputs.entries),
             "notebook_dir": str(notebook_dir)}
    relaunch = relaunch_command(facts, inputs.folder, verb=verb, cmd=cmd)
    variables = container_variables(
        step=step, session=_session_values(root, reader=reader, relaunch=relaunch),
        declared=declared, env_bin=env_bin, mounts=mounts)
    return Session(env=inputs.env, variables=variables, extra_mounts=extra,
                   facts=facts, notebook_dir=notebook_dir,
                   relaunch=relaunch_command(facts, inputs.folder),
                   input_slots=tuple(declared["inputs"]))


@workflow(purpose="Decide what a dev-loop session's container is given: its "
                  "env, variables, extra binds and the facts a notebook "
                  "records, for an env alone or a method folder wired as a step",
          inputs="the verb's flags as a SessionRequest, the project root",
          outputs="a Session the CLI hands to Environments' dev loop",
          critical="A session creates no run, no cache entry and no draft "
                   "run; a step's container never gets a session variable")
def compose_session(request: SessionRequest, root: Path,
                    reader: ReaderAccess | None = None, *, verb: str = "jupyter",
                    cmd=()) -> Session:
    """Compose a dev-loop session from the verb's flags.

    Args:
        request: The flags.
        root: The project root.
        reader: The session's read service (its ``WFC_READER_URL`` and
            ``WFC_READER_TOKEN``), or ``None`` for a session without one.
        verb: The dev-loop verb that runs the session: its
            ``WFC_SESSION_RELAUNCH`` is that verb's command.
        cmd: ``wfc exec``'s command, the end of that command line.

    Returns:
        The session.

    Raises:
        SessionRefusedError: The flags do not make a session, or what they
            name cannot be read (named; nothing was started).
    """
    口 = Step(step_num=1, name="Check the flags' shape",
             purpose="An env or a method; --module, --params and parent entries "
                     "only with a method; one sample with a method")
    refusal = _shape_refusal(request)
    if refusal is not None:
        raise SessionRefusedError(refusal)
    if request.method_dir is None:
        口 = AutoStep(step_num=2, name="Compose an env-only session")
        session = env_session(request, root, reader, verb=verb, cmd=cmd)
    else:
        口 = AutoStep(step_num=3, name="Compose a wired session")
        session = wired_session(request, root, reader, verb=verb, cmd=cmd)
    return session


# ----------------------------------------------------------------------------
# The starter notebook's facts, and relaunching from a notebook
# ----------------------------------------------------------------------------

def _quoted(argv: list[str]) -> str:
    """Join *argv* into one command line, quoting what a shell would split."""
    return " ".join(shlex.quote(arg) for arg in argv)


def relaunch_command(facts: dict[str, Any], default_notebook_dir: str | Path, *,
                     verb: str = "jupyter", cmd=()) -> str:
    """The ``wfc`` command that opens the session *facts* describe again.

    A path or value a shell would split (a space, quotes, JSON) is quoted.
    ``--notebook-dir`` appears only for ``wfc jupyter`` and only when the
    folder is not the default one; ``wfc exec``'s command ends the line.
    It holds no address and no token: the facts hold none.

    Args:
        facts: The session's facts (as :class:`Session` holds them).
        default_notebook_dir: The folder the session opens in when none is
            typed: the method folder, or the project's ``notebooks/``.
        verb: ``"jupyter"`` (the starter notebook's command), ``"shell"``
            or ``"exec"``.
        cmd: ``wfc exec``'s command.

    Returns:
        The command line.
    """
    argv = ["wfc", verb]
    if facts.get("method_dir"):
        argv += ["--method", str(facts["method_dir"]), "--module", str(facts.get("module"))]
    else:
        argv += ["--env", str(facts.get("env"))]
    for sample in facts.get("samples") or ():
        argv += ["--sample", str(sample)]
    if facts.get("params"):
        argv += ["--params", json.dumps(facts["params"])]
    for entry in facts.get("parent_run_ids") or ():
        argv += ["--parent-run-id", str(entry)]
    folder = facts.get("notebook_dir")
    if (verb == "jupyter" and folder
            and Path(folder).resolve() != Path(default_notebook_dir).resolve()):
        argv += ["--notebook-dir", str(folder)]
    if verb == "exec":
        argv += [str(arg) for arg in cmd]
    return _quoted(argv)


def merge_saved_setup(saved: dict[str, Any], typed: SessionRequest) -> SessionRequest:
    """Merge a notebook's saved setup with the flags typed beside ``--notebook``.

    The decision table, one row per flag: a flag typed (a value, or for a
    repeatable flag at least one use) replaces the saved value whole; a flag
    not typed takes the saved one.

    - ``--method``: typed, the typed folder; else the saved method folder.
    - env (positional or ``--env``): typed, the typed env; else the saved
      env for a notebook of an env alone, and none for a wired one (its
      env is the one ``method.yaml`` names).
    - ``--module``: typed, the typed module; else the saved module.
    - ``--sample``: typed, the typed samples; else the saved samples.
    - ``--params``: typed, the typed JSON; else the saved params (none
      when they are empty).
    - ``--parent-run-id``: typed, the typed entries; else the saved ones.
    - ``--notebook-dir``: typed, the typed folder; else the saved notebook
      folder.

    The merged request goes through the same shape check as a typed one:
    an env typed beside a wired notebook (or ``--method`` beside a notebook
    of an env) is refused there, as the two typed together are.

    Args:
        saved: The setup read from the notebook (its facts).
        typed: The flags typed beside ``--notebook``.

    Returns:
        The request the session is composed from.
    """
    wired = bool(saved.get("method_dir"))
    saved_params = saved.get("params")
    return SessionRequest(
        env=typed.env if typed.env is not None else (None if wired else saved.get("env")),
        method_dir=(typed.method_dir if typed.method_dir is not None
                    else saved.get("method_dir") or None),
        module=typed.module if typed.module is not None else saved.get("module"),
        samples=(tuple(typed.samples) if typed.samples
                 else tuple(saved.get("samples") or ())),
        params=(typed.params if typed.params is not None
                else (json.dumps(saved_params) if saved_params else None)),
        parent_entries=(tuple(typed.parent_entries) if typed.parent_entries
                        else tuple(saved.get("parent_run_ids") or ())),
        notebook_dir=(typed.notebook_dir if typed.notebook_dir is not None
                      else saved.get("notebook_dir")),
    )


@task(purpose="Turn `wfc jupyter --notebook <file>` into a session request: "
              "the setup the notebook saved, with each flag typed beside it "
              "overriding its saved value",
      inputs="the notebook file, the typed flags",
      outputs="the merged SessionRequest",
      critical="Refused, naming why, when the file has no wfc setup, its "
               "format is unknown, or a saved folder it still uses is gone")
def notebook_request(notebook: str | Path, typed: SessionRequest) -> SessionRequest:
    """The session a notebook's saved setup describes, with the typed flags over it.

    Args:
        notebook: The notebook file (``--notebook``).
        typed: The flags typed beside it.

    Returns:
        The merged request.

    Raises:
        SessionRefusedError: The notebook cannot be read, holds no ``wfc``
            setup or one in a format this wfc does not know, or a saved
            method folder or notebook folder the merged request uses is gone.
    """
    from ..environments import StarterNotebookError, read_saved_setup

    口 = Step(step_num=1, name="Read the saved setup",
             purpose="The notebook's wfc metadata, in a format this wfc knows")
    try:
        saved = read_saved_setup(notebook)
    except StarterNotebookError as exc:
        raise SessionRefusedError(str(exc)) from exc
    口 = Step(step_num=2, name="Merge the typed flags",
             purpose="Each typed flag replaces its saved value")
    merged = merge_saved_setup(saved, typed)
    口 = Step(step_num=3, name="Check the saved folders",
             purpose="A saved method folder or notebook folder still in use "
                     "must still exist")
    for label, value, saved_value in (
            ("method folder", merged.method_dir, saved.get("method_dir")),
            ("notebook folder", merged.notebook_dir, saved.get("notebook_dir"))):
        if value is not None and value == saved_value and not Path(value).is_dir():
            raise SessionRefusedError(
                f"{notebook} was made for the {label} {value}, which is gone. "
                f"Type the {label} it moved to beside --notebook, or start the "
                f"session with its flags.")
    return merged


def starter_notebook(session: Session, path: str | Path | None = None):
    """The starter notebook a ``wfc jupyter`` session writes, as Environments' values.

    Args:
        session: The composed session.
        path: The notebook file (``--notebook``); ``None`` names it in the
            session's notebook folder for the combination opened (Layout's
            :func:`~wfc.layout.notebook_filename`).

    Returns:
        A :class:`wfc.environments.StarterNotebook`.
    """
    from ..environments import StarterNotebook

    facts = session.facts
    if path is None:
        wired = bool(facts.get("method_dir"))
        name = layout.notebook_filename(
            env=None if wired else facts.get("env"),
            module=facts.get("module") if wired else None,
            method=facts.get("method") if wired else None,
            samples=facts.get("samples") or ())
        path = Path(session.notebook_dir or ".") / name
    return StarterNotebook(path=Path(path).resolve(), facts=dict(facts),
                           relaunch=session.relaunch, input_slots=session.input_slots)


# ----------------------------------------------------------------------------
# Running a session: the read service for as long as the container runs
# ----------------------------------------------------------------------------

#: The dev-loop verbs :func:`run_session` runs.
SESSION_VERBS = ("jupyter", "shell", "exec")


#: The line a session launch prints on stderr when its reader can look things up.
KEEP_TERMINAL_OPEN = ("Keep this window open while you work: closing it stops run and "
                      "sample lookups in the session.")

#: The note a session launch prints on stderr when it starts without lookups.
NO_LOOKUPS = ("Note: this session starts without run and sample lookups "
              "(wfc_client.connect() will not find runs or samples in it). "
              "Everything else works.")

#: The line printed once when the lookups stopped and wfc could not bring them back.
LOOKUPS_STOPPED = ("Run and sample lookups have stopped in this session; everything "
                   "else in it still works. To get them back, stop the session and "
                   "start it again.")

#: How often, in seconds, a session checks that its read service still runs.
READER_WATCH_INTERVAL = 0.5


def _plain_then_cause(line: str, cause: str) -> None:
    """Print *line*, then ``Cause: <cause>.``, on stderr."""
    print(line, file=sys.stderr)
    print(f"Cause: {cause.rstrip('.')}.", file=sys.stderr)


def _start_reader(reach):
    """Start the session's read service where *reach* says, or say why there is none.

    Args:
        reach: Environments' :class:`~wfc.environments.host_reach.HostReach`.

    Returns:
        ``(service, ReaderAccess)``, or ``(None, None)`` after
        :data:`NO_LOOKUPS` and the cause as the code has it, on stderr.
    """
    from .session_service import ReadServiceBindError, start_read_service

    why = reach.reason
    if reach.bind_host is not None:
        try:
            service = start_read_service(reach.bind_host)
        except (ReadServiceBindError, OSError) as exc:
            why = f"the read service could not listen on {reach.bind_host}: {exc!r}"
        else:
            return service, ReaderAccess(url=service.url_for(reach.container_host),
                                         token=service.token)
    _plain_then_cause(NO_LOOKUPS, str(why))
    return None, None


class ReaderWatch:
    """A session's read service, watched while the container runs.

    :func:`watch_read_service` runs on a daemon thread; :meth:`stop` ends
    the watch and then stops whichever service is current (the first, or
    the one started again).

    Attributes:
        service: The current read service.
        interval: Seconds between two checks.
        done: Set when the watch is to end.
    """

    def __init__(self, service, interval: float = READER_WATCH_INTERVAL):
        import threading

        self.service = service
        self.interval = interval
        self.done = threading.Event()
        self._thread = threading.Thread(target=watch_read_service, args=(self,),
                                        name="wfc-session-reader-watch", daemon=True)

    def start(self) -> None:
        """Start watching."""
        self._thread.start()

    def stop(self) -> None:
        """End the watch, then stop the current service (its port closed)."""
        self.done.set()
        if self._thread.is_alive():
            self._thread.join()
        self.service.stop()


def _ended_cause(service) -> str:
    """Say how *service* ended, with the error that ended it when there was one."""
    where = f"the read service on {service.host}:{service.port} ended"
    error = service.error
    return f"{where}: {error!r}" if error is not None else f"{where} without an error"


@task(purpose="Watch a session's read service while the container runs: when "
              "it has ended, start it again once on the same address, port "
              "and token; when that fails, or it ends a second time, say so "
              "once and stop trying",
      inputs="the watch: the running service, the interval, the end signal",
      outputs="nothing; the watch's service is the one running",
      critical="One restart, silent. The line and its cause are printed once. "
               "The session goes on in every case; the watch ends when the "
               "launch returns")
def watch_read_service(watch: ReaderWatch) -> None:
    """Check the service every interval; restart it once; report a second end once.

    Args:
        watch: The watch, whose ``service`` this replaces after a restart.
    """
    from .session_service import ReadServiceBindError, start_read_service

    restarted = False
    for _check in itertools.count():
        口 = Step(step_num=1.1, name="Wait one interval",
                 purpose="End when the launch has returned")
        if watch.done.wait(watch.interval):
            return
        口 = Step(step_num=1.2, name="Check the service",
                 purpose="Its serving thread is alive: nothing to do")
        ended = watch.service
        if ended.running:
            continue
        ended.stop()
        if restarted:
            口 = Step(step_num=1.3, name="Ended a second time",
                     purpose="Say so once, with the cause, and stop trying")
            _plain_then_cause(LOOKUPS_STOPPED, f"{_ended_cause(ended)}, a second time")
            return
        restarted = True
        口 = Step(step_num=1.4, name="Start it again",
                 purpose="Same address, port, token and database: the "
                         "container's variables stay true; nothing printed")
        try:
            watch.service = start_read_service(ended.host, url=ended.database_url,
                                               port=ended.port, token=ended.token)
        except (ReadServiceBindError, OSError) as exc:
            _plain_then_cause(LOOKUPS_STOPPED, f"{_ended_cause(ended)} and could not "
                                               f"listen there again: {exc!r}")
            return


def disconnected_note(sessions) -> str | None:
    """The launch's note about the project's disconnected sessions, or ``None``.

    Args:
        sessions: Environments' listing
            (:func:`wfc.environments.list_sessions`).

    Returns:
        One line naming the one disconnected session (verb, env, when it
        started) or giving their number, with ``wfc sessions`` and
        ``wfc close-sessions --disconnected``; ``None`` when none is
        disconnected.
    """
    from ..environments import session_phrase, started_text

    gone = [s for s in sessions if s.disconnected]
    if not gone:
        return None
    if len(gone) == 1:
        started = started_text(gone[0])
        what = session_phrase(gone[0]) + (f", started {started}" if started else "")
        return ("Note: an earlier session of this project is disconnected: the wfc "
                f"command that started it has ended ({what}). `wfc sessions` shows "
                "it; `wfc close-sessions --disconnected` closes it. This session "
                "starts now.")
    return (f"Note: {len(gone)} earlier sessions of this project are disconnected: "
            "the wfc commands that started them have ended. `wfc sessions` shows "
            "them; `wfc close-sessions --disconnected` closes them. This session "
            "starts now.")


def _note_disconnected(root: Path) -> None:
    """Print :func:`disconnected_note` on stderr; nothing when the sessions cannot be listed."""
    import logging

    from ..environments import list_sessions

    try:
        sessions = list_sessions(root)
    except Exception:  # noqa: BLE001 - the note never stops a launch
        logging.getLogger(__name__).debug(
            "session launch: the sessions could not be listed", exc_info=True)
        return
    note = disconnected_note(sessions)
    if note is not None:
        print(note, file=sys.stderr)


def _launch(kind: str, session: Session, *, run_flags, notebook, port, cmd,
            verbose: bool = False, open_browser: bool = True) -> int:
    """Run the dev-loop verb *kind* on the composed session; its exit code.

    *verbose* and *open_browser* are ``wfc jupyter``'s and passed through
    as they are; ``shell`` and ``exec`` keep their terminal.
    """
    from ..environments import dev_loop

    if kind == "jupyter":
        starter = starter_notebook(session, notebook)
        return dev_loop.jupyter(session.env, port=port, variables=session.variables,
                                extra_mounts=session.extra_mounts,
                                notebook_dir=session.notebook_dir, starter=starter,
                                run_flags=run_flags, verbose=verbose,
                                open_browser=open_browser)
    if kind == "shell":
        return dev_loop.shell(session.env, variables=session.variables,
                              extra_mounts=session.extra_mounts, run_flags=run_flags)
    return dev_loop.exec_(session.env, list(cmd), variables=session.variables,
                          extra_mounts=session.extra_mounts, run_flags=run_flags)


@workflow(purpose="Run a dev-loop session (wfc jupyter, shell or exec): start the "
                  "session read service where the container reaches the host, "
                  "compose the session with its address and token, run the "
                  "container in the foreground, and stop the service when it "
                  "returns",
          inputs="the verb, its flags as a SessionRequest, the project root; "
                 "--notebook, --port and exec's command",
          outputs="the container's exit code",
          critical="The service lives exactly as long as the command: it is "
                   "stopped on every way out (an exit, an error, Ctrl-C). No "
                   "address means a session without it and one note, never a "
                   "refusal. Its address and token are only in the container's "
                   "variables, never in a file")
def run_session(kind: str, request: SessionRequest, root: Path, *,
                notebook: str | Path | None = None, port: int | None = None,
                cmd=(), verbose: bool = False, open_browser: bool = True) -> int:
    """Run one dev-loop session with its read service, start to stop.

    Args:
        kind: ``"jupyter"``, ``"shell"`` or ``"exec"``.
        request: The flags.
        root: The project root.
        notebook: ``wfc jupyter --notebook``: the notebook whose saved setup
            the flags are merged over.
        port: ``wfc jupyter --port``.
        cmd: ``wfc exec``'s command.
        verbose: ``wfc jupyter --verbose``: show what JupyterLab prints.
        open_browser: ``wfc jupyter`` without ``--no-open``: open the browser
            once JupyterLab answers.

    Returns:
        The container's exit code (1 when the dev loop refused).

    Raises:
        SessionRefusedError: The flags do not make a session (named;
            nothing was started, and the service is stopped).
    """
    from ..environments.host_reach import session_host_reach

    if kind not in SESSION_VERBS:
        raise ValueError(f"{kind!r} is not a dev-loop verb; known: {SESSION_VERBS}.")
    if notebook is not None:
        口 = AutoStep(step_num=1, name="Merge the notebook's saved setup")
        request = notebook_request(notebook, request)
    口 = AutoStep(step_num=2, name="Ask how the container reaches the host")
    reach = session_host_reach()
    口 = Step(step_num=3, name="Start the read service",
             purpose="Listen where the container reaches the host; with no "
                     "address, one note and no service",
             outputs="the running service and its address for the container, "
                     "or neither")
    service, reader = _start_reader(reach)
    watch = None
    try:
        口 = AutoStep(step_num=4, name="Compose the session")
        session = compose_session(request, root, reader, verb=kind, cmd=cmd)
        口 = Step(step_num=5, name="Say the session starts",
                 purpose="Only once the session is composed (a refused one "
                         "prints only its refusal): one note naming the "
                         "project's disconnected session (or their number), wfc "
                         "sessions and wfc close-sessions --disconnected, "
                         "nothing when the listing fails; then, with the read "
                         "service and no JupyterLab banner to say it, the line "
                         "to keep the window open")
        _note_disconnected(root)
        if service is not None and kind != "jupyter":
            print(KEEP_TERMINAL_OPEN, file=sys.stderr)
        if service is not None:
            口 = Step(step_num=6, name="Watch the read service",
                     purpose="While the container runs: an ended service starts "
                             "again once on the same address, port and token; a "
                             "failed restart or a second end prints one line and "
                             "its cause, and the session goes on")
            watch = ReaderWatch(service)
            watch.start()
        口 = Step(step_num=7, name="Run the container",
                 purpose="The dev-loop verb's docker run in the foreground, "
                         "with the flag that makes the host's name resolve; "
                         "jupyter's --verbose and --no-open passed through")
        code = _launch(kind, session, run_flags=reach.run_flags, notebook=notebook,
                       port=port, cmd=cmd, verbose=verbose, open_browser=open_browser)
    finally:
        口 = Step(step_num=8, name="End the watch and stop the read service",
                 purpose="On every way out; the port is closed and the threads ended")
        if watch is not None:
            watch.stop()
        elif service is not None:
            service.stop()
    return code
