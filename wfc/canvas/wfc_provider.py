"""Data provider that serves wfc run history to the Workflow Canvas.

Reads wfc's SQLite database (.wfc/wfc.db) and converts run data
to the format expected by the Workflow Canvas history view.

Structure mapping:
- Module (wfc) = Module (canvas)  — e.g., data_preprocessing, data_labeling
- Method (wfc) = Method (canvas)  — e.g., ploidy_filtering, binary_labeling
- Run (wfc)    = Run (canvas)     — individual executions with params, metrics, artifacts
- RunInput.source_run_id = parentRunId  — lineage linking between runs
- Run.sample = dataSource              — the sample identifier
"""

import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from sqlmodel import Session, col, select

from wfc.persistence import (
    Method,
    MethodVersion,
    Module,
    OutputIntegrity,
    Run,
    RunAnnotation,
    RunInput,
    RunOutput,
    Sample,
    get_engine,
    stored_time_iso,
    stored_time_utc,
)

from .. import layout
from ..contracts import COLLAPSED_SAMPLE, declared_param_types
from ..execution.pipeline_list import (
    ListFilters,
    PipelineDocument,
    list_pipelines,
    run_samples,
)
from ..execution.pipeline_outcome import pipeline_document_name
from ..identity import (
    KEY_RECIPE,
    SampleIdentity,
    UpstreamRunIdentity,
    build_input_fingerprint,
    build_version_identity,
    canonical_json_hash,
)
from ..lineage.relation import cancelled_descendants, upstreams
from ..registration import contracts_by_version

#: ``WfcRun.outputAvailability`` values: an output as its run wrote it, as
#: far as wfc's record says, and one Storage found changed after that.
OUTPUT_AVAILABLE = "available"
OUTPUT_CHANGED = "changed"


class ArtifactPathRefusedError(ValueError):
    """An artifact name that is not a path inside one of the run's outputs.

    Attributes:
        name: The requested artifact name.
        reason: Why it was refused.
    """

    def __init__(self, name: str, reason: str) -> None:
        self.name = name
        self.reason = reason
        super().__init__(f"artifact path {name!r} is refused: {reason}")


def _refuse_unsafe_artifact_name(name: str) -> None:
    """Refuse an artifact name that could step outside its output.

    Checked on the name as the route hands it over (already URL-decoded
    once), before any output is looked at.

    Args:
        name: The requested artifact name.

    Raises:
        ArtifactPathRefusedError: The name holds a backslash, is absolute or
            names a drive, has a ``..`` segment, or still carries a
            percent-escape (an encoded traversal).
    """
    from pathlib import PurePosixPath, PureWindowsPath
    from urllib.parse import unquote

    if "\\" in name:
        reason = "a backslash is not a path separator here"
    elif PurePosixPath(name).is_absolute() or PureWindowsPath(name).drive:
        reason = "an absolute or drive path is not inside an output"
    elif ".." in name.split("/"):
        reason = "a '..' segment steps outside the output"
    elif unquote(name) != name:
        reason = "it still carries a percent-escape after decoding"
    else:
        return
    raise ArtifactPathRefusedError(name, reason)


def recorded_params_hash(params: Any) -> str | None:
    """Return the hash of a run's recorded params, for the History payload.

    Identity's canonical JSON hash, so equal params give an equal hash
    whatever their key order. No recorded params are the empty params the
    key was built over.

    Args:
        params: The run's params as the provider read them.

    Returns:
        The hash, or ``None`` when canonical JSON refuses the params.
    """
    try:
        return canonical_json_hash(params if params is not None else {})
    except (TypeError, ValueError):
        return None


def recorded_inputs_hash(cache_key: str | None, keyed_under_earlier_rule: bool,
                         parents: list[dict[str, str | None]],
                         sample_inputs: list[dict[str, str | None]],
                         inputs_complete: bool = True) -> str | None:
    """Return the input fingerprint over a run's inputs as the run recorded them.

    Each parent becomes ``UpstreamRunIdentity(input slot, source slot, run
    id, the parent's cache key)`` and each sample read ``SampleIdentity(slot,
    content hash)``; Identity fingerprints them. Only recorded values are
    used: resolving a parent entry that named no output is Execution's, at
    the claim, against that day's rows, so such a run gets no hash rather
    than one computed from today's.

    Args:
        cache_key: The run's cache key.
        keyed_under_earlier_rule: Whether that key was built under an earlier
            key recipe.
        parents: The run's payload ``parents`` (slot, sourceRunId,
            sourceSlot, cacheKey).
        sample_inputs: The run's payload ``sampleInputs`` (slot, sample,
            contentHash).
        inputs_complete: False when an input the key was built over is no
            longer readable: an input row whose source was removed (``wfc
            demo --remove`` nulls it), or a parent with no run row. The
            remaining inputs would hash to a fingerprint the key was never
            built over.

    Returns:
        The fingerprint, or ``None`` when the run has no key, its key is
        under an earlier rule, an input is no longer readable, a parent
        records no source slot or a sample read records no content hash.
    """
    if not cache_key or keyed_under_earlier_rule or not inputs_complete:
        return None
    if any(not p.get("sourceSlot") for p in parents):
        return None
    if any(not s.get("contentHash") for s in sample_inputs):
        return None
    return build_input_fingerprint(
        [UpstreamRunIdentity(input_slot=cast(str, p["slot"]),
                             source_slot=cast(str, p["sourceSlot"]),
                             run_id=int(cast(str, p["sourceRunId"])),
                             cache_key=p.get("cacheKey"))
         for p in parents],
        [SampleIdentity(input_slot=cast(str, s["slot"]),
                        content_hash=cast(str, s["contentHash"]))
         for s in sample_inputs],
    )


@dataclass
class WfcRun:
    """Represents a wfc run in workflow canvas format."""
    id: str  # wfc uses int IDs, converted to string for canvas
    module: str
    method: str
    # The label of the method version the run ran (``v<label>`` on screen),
    # read from its ``MethodVersion`` row; None when the run records no
    # version or its version has no label.
    version: int | None = None
    # That version's content identity (what a pin holds), so a lineage
    # opened from the run pins each node to the version it ran. None when
    # the run records no version, or when its version row has no env
    # fingerprint (a row made before versions carried one); the provider
    # reports that and decides nothing, and lineage synthesis refuses it.
    versionIdentity: str | None = None
    timestamp: float = 0  # Unix timestamp in ms
    duration: float | None = 0  # Duration in seconds; None for a run that never started
    status: str = "unknown"
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    # Each output's availability, keyed like ``outputs``: ``changed`` when
    # Storage's check found the output changed after the run wrote it (the
    # mark on its record), else ``available``. Read from the record only;
    # no file is looked at when History loads.
    outputAvailability: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)
    dataSource: str = ""  # sample name
    # Full lineage: every upstream run that fed this one, in slot order.
    # A method node with fan-in (multiple input slots from different
    # parents) contributes one entry per slot, so the frontend can walk the
    # real DAG.
    parentRunIds: list[str] = field(default_factory=list)
    # Slot-aware view of the same data. ``slot`` is the method input name
    # (``experiment_config``, ``corrected_dir``, …), ``sourceRunId`` is the
    # run that produced it and ``sourceSlot`` is the output slot of that run
    # the input consumed (None when the input record names none).
    # ``cacheKey`` is that parent run's own cache key, the value this run's
    # key was built over (None for a keyless parent). Order matches
    # ``parentRunIds``.
    parents: list[dict[str, str | None]] = field(default_factory=list)
    # The samples this run read, as recorded at the claim: ``slot`` is the
    # method input the sample arrived on, ``sample`` the sample's name and
    # ``contentHash`` the sample's content hash at the claim (the value the
    # key is over; None when the read predates its recording), in record
    # order. Sample reads are not parents: they never appear in
    # ``parents``, ``parentRunIds`` or ``upstreamRunIds``. Empty for a run
    # that read no sample or whose reads were never recorded.
    sampleInputs: list[dict[str, str | None]] = field(default_factory=list)
    # The rest of the cache key's inputs: the method version's code
    # fingerprint, and the run's own env name and env fingerprint. None
    # when the run did not record them; the env name is never read from
    # the method version instead.
    codeFingerprint: str | None = None
    envName: str | None = None
    envFingerprint: str | None = None
    # Recorded by the claim, not in the key: the commit the run ran at, the
    # installed wfc version and the hash of the pipeline document it came
    # from. None when the run did not record them.
    gitCommit: str | None = None
    wfcVersion: str | None = None
    pipelineDocHash: str | None = None
    # Whether the run's key was composed under an earlier key recipe than
    # the one Identity composes today. A keyless run is never flagged. The
    # recipe number itself is not sent.
    keyedUnderEarlierRule: bool = False
    # Computed when History loads, never stored: Identity's hash of the
    # params (None when canonical JSON refuses them), and the input
    # fingerprint over the recorded inputs -- the one the key was built over
    # (None per ``recorded_inputs_hash``).
    paramsHash: str | None = None
    inputsHash: str | None = None
    # Each param's type as the run's method version's contract declares it,
    # by name; a param the contract does not declare is absent.
    paramTypes: dict[str, str] = field(default_factory=dict)
    experimentId: str = ""  # pipeline_id
    runName: str = ""
    user: str = ""
    favorite: bool = False
    nid: str = ""  # Node ID: auto-versioned (v1, v2...) or custom label
    tags: list[str] = field(default_factory=list)
    archivedAt: float | None = None  # Unix ms; None = live (not archived)
    # Samples bundled into a collapsed fan-in run. Empty for normal per-sample
    # runs; populated when dataSource == COLLAPSED_SAMPLE so the UI can show
    # the real sample list instead of the collapsed-sample sentinel.
    bundledSamples: list[str] = field(default_factory=list)
    # wfc-specific fields
    pipelineId: str | None = None
    # Human-readable pipeline name from the Builder toolbar at submission
    # time, read from the pipeline record on disk. None for legacy or
    # unnamed pipelines.
    pipelineName: str | None = None
    scriptPath: str | None = None
    # Populated for runs that ended in failure. Both NULL for successful
    # and in-progress runs.
    error_message: str | None = None
    error_traceback: str | None = None
    # Causality link for rows with status='cancelled': ID of the failed
    # run whose subtree caused this target to be skipped. NULL on
    # executed rows. Stored as string to match the ``parentRunId``
    # convention on the frontend (all run IDs are strings canvas-side).
    cancelledDueToRunId: str | None = None
    # That failed run's method and sample, so a reason can name the step and
    # sample before the run id. None when the row names no failed run, or
    # the run it names is no longer in the table.
    cancelledDueToMethod: str | None = None
    cancelledDueToSample: str | None = None
    # Why a cancelled run was cancelled: ``user``, ``upstream_failed``,
    # ``not_run``, ``interrupted`` or ``engine_failed``. None on a run that
    # was not cancelled.
    cancelReason: str | None = None
    # The pipeline node the run executed, by the node's document id. None
    # for a run no node wrote.
    nodeId: str | None = None
    # For cache-hit audit rows: the original run whose outputs were reused.
    # NULL for fresh executions. Surfaced in RunDetailPanel so users can
    # see "Cached from #N" and click through to the source.
    cacheSourceRunId: str | None = None
    # Resolved upstreams from the lineage relation: the input edges in slot
    # order, then ``cacheSourceRunId`` for a cache-hit row. The History
    # tab's views walk this field instead of re-deriving the rule.
    upstreamRunIds: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return asdict(self)


class WfcProvider:
    """Provider for reading wfc's SQLite database.

    Reads the project structure:
    {project_root}/
        .wfc/
            wfc.db          ← SQLite database
        .wfc/runs/
            {id:08d}/      ← Run archive directories
                meta.json
                output.parquet / output.csv / etc.
        .wfc/workspace/samples/
            {name}/        ← Restored sample files
    """

    def __init__(self, project_root: str):
        """Initialize provider with path to wfc project root.

        Args:
            project_root: Absolute path to the wfc project directory (contains
                .wfc/ and .wfc/runs/).

        Raises:
            FileNotFoundError: The project has no ``.wfc/wfc.db``.
        """
        self.project_root = Path(project_root)
        self.db_path = layout.db_path(self.project_root)

        if not self.db_path.exists():
            raise FileNotFoundError(
                f"wfc database not found: {self.db_path}\n"
                f"Expected a wfc project at: {project_root}"
            )

        self._runs: dict[str, WfcRun] = {}
        # Each pipeline's expected targets, counted once and kept: a frozen
        # document never changes. A frozen document that cannot be loaded is
        # kept as None too; a pipeline with no frozen document yet is not
        # kept, so a document frozen later is still counted.
        self._expected: dict[str, PipelineDocument | None] = {}
        self._modules: dict[int, str] = {}  # id → name
        self._methods: dict[int, dict[str, Any]] = {}  # id → {name, module_id, script_path}
        self._loaded = False

    @contextmanager
    def _session(self):
        """Open a Persistence session on this project's database.

        The provider holds no engine of its own: it reads through the process
        engine, which Persistence binds by the URL rule. When that engine is
        bound to any database other than ``<project_root>/.wfc/wfc.db``, the
        provider would answer for the wrong project, so it refuses instead.

        Yields:
            A session on the process engine.

        Raises:
            RuntimeError: The process engine is bound to another database.
        """
        engine = get_engine()
        bound = engine.url
        if not self._names_file(bound.database, self.db_path):
            raise RuntimeError(
                f"The process database is {bound.render_as_string(hide_password=True)}, "
                f"not this project's {self.db_path}. Bind "
                f"{layout.database_url(self.project_root)} before loading the "
                f"history of {self.project_root}."
            )
        with Session(engine) as session:
            yield session

    @staticmethod
    def _names_file(bound: str | None, expected: Path) -> bool:
        """Return whether a bound SQLite database path names ``expected``.

        Args:
            bound: The engine URL's database path, or ``None`` for an
                in-memory database.
            expected: The database file the provider reads.

        Returns:
            True when both resolve to the same file.
        """
        if not bound:
            return False
        return layout.same_path(bound, expected)

    def _load_bundled_samples(self, pipeline_id: str) -> list[str]:
        """Return the sample list bundled into a fan-in collapsed pipeline.

        Collapsed runs carry sample=COLLAPSED_SAMPLE in the DB; the real sample
        list lives on the originating input_selector node's ``samples``
        array when ``fan_mode == "in"``. Reads the pipeline.json the run
        route writes at submission. Returns [] if the file is
        missing, malformed, or contains no fan-in selector.
        """
        pipeline_json = layout.pipeline_doc_path(self.project_root, pipeline_id)
        if not pipeline_json.exists():
            return []
        try:
            raw = json.loads(pipeline_json.read_text())
        except (json.JSONDecodeError, OSError):
            return []
        for node in raw.get("nodes", []):
            if (
                node.get("type") == "input_selector"
                and node.get("fan_mode") == "in"
            ):
                samples = node.get("samples", [])
                if isinstance(samples, list):
                    return [str(s) for s in samples]
        return []

    def _load_pipeline_name(self, pipeline_id: str) -> str | None:
        """Return the pipeline name recorded at submission time.

        The name is read from ``pipeline.editable.json`` (which preserves
        the user-submitted shape), then from ``pipeline.json``. Returns
        None when neither file carries a usable name.
        """
        return pipeline_document_name(self.project_root, pipeline_id)

    def _iso_to_epoch_ms(self, iso_str: str | None) -> float:
        """Convert an ISO datetime string to Unix epoch milliseconds."""
        if not iso_str:
            return 0
        try:
            # Handle various datetime formats from SQLite
            for fmt in [
                "%Y-%m-%d %H:%M:%S.%f",
                "%Y-%m-%d %H:%M:%S.%f%z",
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M:%S%z",
                "%Y-%m-%dT%H:%M:%S.%f",
                "%Y-%m-%dT%H:%M:%S.%f%z",
                "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%dT%H:%M:%S%z",
            ]:
                try:
                    dt = stored_time_utc(datetime.strptime(iso_str, fmt))
                    return dt.timestamp() * 1000
                except ValueError:
                    continue
            return 0
        except Exception:
            return 0

    @staticmethod
    def _coerce_json_obj(value: Any) -> Any:
        """Normalise a JSON column value to the shape the canvas expects.

        The ORM deserializes JSON columns, so ``value`` is usually already a
        Python object (``dict`` / ``list`` / ``None``). A populated object
        passes through unchanged; a
        ``None`` (stored JSON ``null`` or unset column) stays ``None``; a stray
        JSON string is parsed; anything unparseable degrades to ``{}`` rather
        than raising.

        Args:
            value: The deserialized (or raw) JSON column value.

        Returns:
            The object as-is when it is a dict/list/None, the parsed value when
            it is a JSON string, or ``{}`` on a parse failure.
        """
        if value is None or isinstance(value, (dict, list)):
            return value
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return {}
        return value

    def _to_epoch_ms(self, value: Any) -> float:
        """Convert a timestamp to Unix epoch milliseconds, accepting either shape.

        The SQLModel ORM hands back timestamp columns as Python ``datetime``
        objects; an ISO **string** goes through :meth:`_iso_to_epoch_ms`. Both
        shapes give the same epoch-ms for ``timestamp`` / ``duration`` /
        ``archivedAt`` — a naive ``datetime`` is treated as UTC, exactly as
        :meth:`_iso_to_epoch_ms` does for a naive ISO string.

        Args:
            value: A ``datetime``, an ISO datetime string, or ``None``.

        Returns:
            Epoch milliseconds as a float; ``0`` for ``None`` / unparseable input.
        """
        if value is None:
            return 0
        if isinstance(value, datetime):
            return stored_time_utc(value).timestamp() * 1000
        return self._iso_to_epoch_ms(value)

    def load(self) -> None:
        """Load all runs from the wfc database.

        Builds into local dicts and swaps them in at the end: endpoints run
        in FastAPI's threadpool and ``get_all_runs`` reloads on every call,
        so concurrent readers must only ever observe a complete registry —
        old or new — never a cleared/partial one.
        """
        runs: dict[str, WfcRun] = {}
        modules: dict[int, str] = {}
        methods: dict[int, dict[str, Any]] = {}

        with self._session() as session:
            # Load modules
            for module in session.exec(select(Module)):
                modules[module.id] = module.name

            # Load methods. Columns come straight from the model;
            # ``ensure_schema`` guarantees the ``env`` column exists on the
            # on-disk schema.
            for method in session.exec(select(Method)):
                methods[method.id] = {
                    "name": method.name,
                    "module_id": method.module_id,
                    "script_path": method.script_path,
                    "env": method.env,
                }

            # Each method version's label and content identity, for the run
            # that ran it. A row with no env fingerprint (made before
            # versions carried one) has no identity: None, never one
            # derived from the code fingerprint alone.
            version_labels: dict[int, int | None] = {}
            version_identities: dict[int, str | None] = {}
            version_code_fps: dict[int, str | None] = {}
            for version_id, label, code_fp, env_fp in session.exec(
                    select(MethodVersion.id, MethodVersion.label,
                           MethodVersion.code_fingerprint,
                           MethodVersion.env_fingerprint)):
                version_labels[version_id] = label
                version_code_fps[version_id] = code_fp or None
                version_identities[version_id] = (
                    build_version_identity(code_fp, env_fp)
                    if code_fp and env_fp else None)

            # Each version's declared param types, from the contract
            # Registration stored for it, read once per version.
            version_param_types: dict[int, dict[str, str]] = {
                version_id: declared_param_types(contract.params_schema)
                for version_id, contract
                in contracts_by_version(session, version_labels).items()}

            # Aggregate every ``run_inputs`` row up front, ordered by id to
            # keep each list in stable slot order. A row is one of three
            # kinds:
            # - a source run: a parent. A run with several input slots
            #   (fan-in) carries all its parents. ``input_name`` is the slot
            #   the parent filled, which labels per-slot parent chips in
            #   RunDetailPanel; ``source_slot`` is the parent's output slot
            #   it consumed, which lineage synthesis wires the edge from.
            # - a sample name: a sample read, reported as the slot it
            #   arrived on, the sample's name and its content hash at the
            #   claim.
            # - neither: a parent whose run was deleted (``wfc demo
            #   --remove`` nulls the source), skipped; its run is noted, as
            #   its recorded inputs no longer rebuild its key.
            # A parent's cache key is filled in after the runs are read.
            parents_by_run: dict[str, list[dict[str, str | None]]] = {}
            samples_by_run: dict[str, list[dict[str, str | None]]] = {}
            orphaned_runs: set[str] = set()
            for ri in session.exec(select(RunInput).order_by(col(RunInput.id))):
                rid = str(ri.run_id)
                if ri.source_run_id is not None:
                    parents_by_run.setdefault(rid, []).append({
                        "slot": ri.input_name or "upstream",
                        "sourceRunId": str(ri.source_run_id),
                        "sourceSlot": ri.source_slot,
                    })
                elif ri.sample_name is not None:
                    samples_by_run.setdefault(rid, []).append({
                        "slot": ri.input_name,
                        "sample": ri.sample_name,
                        "contentHash": ri.content_hash,
                    })
                else:
                    orphaned_runs.add(rid)

            cache_keys: dict[str, str | None] = {}
            for run_row in session.exec(select(Run)):
                method_info = methods.get(run_row.method_id, {})
                module_name = modules.get(
                    method_info.get("module_id", -1), "unknown"
                )
                method_name = method_info.get("name", "unknown")

                # JSON columns are deserialized by the ORM. They may be a
                # dict (populated), None (stored JSON null / unset), or a
                # malformed value; a non-dict passes through as parsed.
                params = self._coerce_json_obj(run_row.params)
                metrics = self._coerce_json_obj(run_row.metrics)

                # Calculate timing (datetime objects from the ORM; the
                # helper also accepts ISO strings).
                started_ms = self._to_epoch_ms(run_row.started_at)
                finished_ms = self._to_epoch_ms(run_row.finished_at)
                # A run that never started (refused at the claim, cancelled
                # because an upstream failed) has no duration, not one
                # measured from the epoch.
                duration: float | None = (
                    None if run_row.started_at is None
                    else (finished_ms - started_ms) / 1000.0
                    if finished_ms > started_ms else 0
                )

                # Map status
                status = run_row.status or "unknown"
                if status == "completed":
                    status = "success"

                # Full parent list assembled above from run_inputs.
                run_id_str = str(run_row.id)
                parents_list = parents_by_run.get(run_id_str, [])
                # Every parent entry above records its sourceRunId as a str.
                parent_run_ids = [cast(str, p["sourceRunId"]) for p in parents_list]

                # Build run name: method/sample for readability
                sample = run_row.sample or ""
                run_name = f"{method_name}/{sample}" if sample else method_name

                # Normalise causality/audit FKs to string so frontend
                # consumers never see a mixed int/str union (parentRunId is
                # string; these mirror that).
                cancelled_due = (
                    str(run_row.cancelled_due_to_run_id)
                    if run_row.cancelled_due_to_run_id is not None else None
                )
                cache_source = (
                    str(run_row.cache_source_run_id)
                    if run_row.cache_source_run_id is not None else None
                )

                run = WfcRun(
                    id=str(run_row.id),
                    module=module_name,
                    method=method_name,
                    version=(version_labels.get(run_row.version_id)
                             if run_row.version_id is not None else None),
                    versionIdentity=(version_identities.get(run_row.version_id)
                                     if run_row.version_id is not None else None),
                    timestamp=started_ms,
                    duration=duration,
                    status=status,
                    inputs=params,
                    outputs={},
                    metrics=metrics,
                    dataSource=sample,
                    parentRunIds=parent_run_ids,
                    parents=parents_list,
                    sampleInputs=samples_by_run.get(run_id_str, []),
                    experimentId=run_row.pipeline_id or "",
                    runName=run_name,
                    user="",
                    favorite=False,
                    nid=run_row.nid or "",  # placeholder; computed below
                    pipelineId=run_row.pipeline_id,
                    scriptPath=method_info.get("script_path"),
                    error_message=run_row.error_message,
                    error_traceback=run_row.error_traceback,
                    cancelledDueToRunId=cancelled_due,
                    cancelReason=run_row.cancel_reason,
                    nodeId=run_row.node_id,
                    cacheSourceRunId=cache_source,
                    codeFingerprint=(version_code_fps.get(run_row.version_id)
                                     if run_row.version_id is not None else None),
                    envName=run_row.env_name,
                    envFingerprint=run_row.env_fingerprint,
                    gitCommit=run_row.git_commit,
                    wfcVersion=run_row.wfc_version,
                    pipelineDocHash=run_row.pipeline_doc_hash,
                    # Compared here, against Identity's recipe, so the
                    # client never holds the number. A keyless row (the
                    # backfill gives it recipe 1 too) has no key to flag.
                    keyedUnderEarlierRule=(
                        run_row.cache_key is not None
                        and run_row.key_recipe is not None
                        and run_row.key_recipe < KEY_RECIPE),
                    paramTypes=dict(version_param_types.get(run_row.version_id, {})
                                    if run_row.version_id is not None else {}),
                )

                runs[run.id] = run
                cache_keys[run.id] = run_row.cache_key

            # The failed run behind a cancellation, named by its method and
            # sample from that run's own record.
            for run in runs.values():
                cause = runs.get(run.cancelledDueToRunId or "")
                if cause is not None:
                    run.cancelledDueToMethod = cause.method
                    run.cancelledDueToSample = cause.dataSource

            # Each parent's own cache key, from the parent's row read above;
            # None for a parent no longer in the table.
            for parents_list in parents_by_run.values():
                for parent in parents_list:
                    parent["cacheKey"] = cache_keys.get(
                        cast(str, parent["sourceRunId"]))

            # The params hash and the inputs hash, from the values just read.
            # A run with an orphaned input row, or a parent no longer in the
            # table, cannot rebuild the fingerprint its key was built over.
            for rid, run in runs.items():
                run.paramsHash = recorded_params_hash(run.inputs)
                run.inputsHash = recorded_inputs_hash(
                    cache_keys[rid], run.keyedUnderEarlierRule,
                    run.parents, run.sampleInputs,
                    inputs_complete=(
                        rid not in orphaned_runs
                        and all(p["sourceRunId"] in cache_keys
                                for p in run.parents)))

            # Load outputs for each run, keyed by the slot each one fills. A
            # record that names no slot is malformed and is not listed; its
            # run's readers report it when its outputs are read. Each
            # output's availability is its record's changed mark.
            for out in session.exec(select(RunOutput)):
                run_id = str(out.run_id)
                if run_id in runs and out.slot:
                    runs[run_id].outputs[out.slot] = out.artifact_path or ""
                    runs[run_id].outputAvailability[out.slot] = (
                        OUTPUT_CHANGED
                        if out.integrity_status == OutputIntegrity.changed.value
                        else OUTPUT_AVAILABLE)

            # Load user annotations (favorite / tags / archived). The
            # ``run_annotations`` table and its ``archived_at`` column are
            # guaranteed present by ``ensure_schema`` + ``create_all``.
            for ann in session.exec(select(RunAnnotation)):
                rid = str(ann.run_id)
                if rid not in runs:
                    continue
                run = runs[rid]
                run.favorite = bool(ann.favorite)
                raw_tags = ann.tags
                if raw_tags:
                    try:
                        parsed = (
                            json.loads(raw_tags)
                            if isinstance(raw_tags, str) else raw_tags
                        )
                        if isinstance(parsed, list):
                            run.tags = [str(t) for t in parsed]
                    except (json.JSONDecodeError, TypeError):
                        pass
                run.archivedAt = self._to_epoch_ms(ann.archived_at) or None

        # Resolve each run's upstreams through the lineage relation, so the
        # runs payload carries the one answer every view reads.
        for run in runs.values():
            run.upstreamRunIds = upstreams(run)

        # Resolve bundled sample lists for collapsed fan-in runs. A run with
        # sample=COLLAPSED_SAMPLE was produced by a step downstream of an
        # input_selector(fan_mode="in"); the actual sample list is stored in
        # the pipeline.json at .wfc/runs/pipelines/<pipeline_id>/pipeline.json.
        # Cache per pipeline_id so we only read each file once.
        pipeline_samples_cache: dict[str, list[str]] = {}
        for run in runs.values():
            if run.dataSource != COLLAPSED_SAMPLE or not run.pipelineId:
                continue
            if run.pipelineId not in pipeline_samples_cache:
                pipeline_samples_cache[run.pipelineId] = self._load_bundled_samples(run.pipelineId)
            samples = pipeline_samples_cache[run.pipelineId]
            if samples:
                run.bundledSamples = list(samples)

        # Resolve pipeline display names from the on-disk pipeline record,
        # cached per pipeline_id like the bundled-samples pass above.
        pipeline_name_cache: dict[str, str | None] = {}
        for run in runs.values():
            if not run.pipelineId:
                continue
            if run.pipelineId not in pipeline_name_cache:
                pipeline_name_cache[run.pipelineId] = self._load_pipeline_name(run.pipelineId)
            run.pipelineName = pipeline_name_cache[run.pipelineId]

        # Compute NID auto-versions for runs without a custom nid.
        # Group runs by (sample, method_name), sort by timestamp, and
        # assign v1, v2, v3... to each run.  Runs with a custom nid
        # (non-empty string) keep their value; runs without get the
        # auto-version but still occupy a version slot.
        from collections import defaultdict
        groups: dict[tuple, list[WfcRun]] = defaultdict(list)
        for run in runs.values():
            key = (run.dataSource, run.method)
            groups[key].append(run)

        for _key, group_runs in groups.items():
            group_runs.sort(key=lambda r: r.timestamp)
            for i, run in enumerate(group_runs, start=1):
                if not run.nid:
                    run.nid = f"v{i}"
                # else: keep custom nid as-is

        # Atomic swap: publish the complete new registries in one step each.
        self._modules = modules
        self._methods = methods
        self._runs = runs
        self._loaded = True
        print(
            f"WfcProvider: Loaded {len(self._modules)} modules, "
            f"{len(self._methods)} methods, {len(self._runs)} runs"
        )

    def get_all_runs(self, filters: ListFilters | None = None) -> list[dict[str, Any]]:
        """Get the runs in workflow canvas format, those *filters* keep.

        Args:
            filters: Execution's list filters; ``None`` gives every run. A
                run's status is matched as shown here (``success`` for a
                completed run), its method as ``module.method``, its sample
                as its own or one a fan-in run bundled; *limit* keeps the
                highest run ids.
        """
        self.load()
        runs = list(self._runs.values())
        if filters is not None:
            runs = filters.newest(
                [run for run in runs if filters.matches(
                    status=run.status, pipeline_id=run.pipelineId,
                    methods=(f"{run.module}.{run.method}",),
                    samples=run_samples(run.dataSource, run.bundledSamples))],
                lambda run: int(run.id))
        return [run.to_dict() for run in runs]

    def get_pipeline_summaries(self, filters: ListFilters | None = None,
                               ) -> list[dict[str, Any]]:
        """Each pipeline as Execution's ``list_pipelines`` gives it, plus its draft fields.

        The name, start, stored status, ``expected`` (the recorded steps the
        frozen document expects), ``done`` (the steps that completed) and
        ``nodeOrder`` are Execution's, which also applies *filters*; the
        frozen documents it reads are kept on the provider. Added here: the
        draft fields, whether it ran in draft mode, its drafts, its
        draft-step count, the draft steps that still exist (from the draft
        runs) and, once some are cleared, the one line that says why.

        Args:
            filters: What to keep; ``None`` lists every pipeline.

        Returns:
            ``PipelineSummary`` per pipeline.
        """
        from . import draft_views

        self.load()
        root = self.project_root.resolve()
        listings = list_pipelines(root, filters, documents=self._expected)
        rows = {listing.pipeline_id: listing.row for listing in listings}
        steps_by_pipeline: dict[str, list[dict[str, Any]]] = {}
        for step in draft_views.draft_steps(root, rows=rows):
            steps_by_pipeline.setdefault(step["pipelineId"], []).append(step)
        return [{
            "pipelineId": listing.pipeline_id,
            "status": listing.status,
            "expected": listing.expected,
            "done": listing.done,
            "nodeOrder": listing.node_order,
            "name": listing.name,
            "startedAt": listing.started_at,
            **draft_views.pipeline_draft_fields(
                listing.row, steps_by_pipeline.get(listing.pipeline_id, []), root),
        } for listing in listings]

    def run_records(self) -> dict[str, WfcRun]:
        """Return the loaded run records by id, loading them first if needed.

        Lineage synthesis reads these records.
        """
        if not self._loaded:
            self.load()
        return self._runs

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Get a specific run by ID, never in a state the database has left.

        The registry is reloaded when the run is not held (it may have
        started since the last load), or is held as running and its row
        says it no longer is (it ended since). A run still running is
        answered from the one row's status, not a reload of every run.
        """
        if not self._loaded:
            self.load()
        run = self._runs.get(run_id)
        if run is None or (run.status == "running"
                           and self._stored_status(run_id) != "running"):
            self.load()
            run = self._runs.get(run_id)
        return run.to_dict() if run else None

    def _stored_status(self, run_id: str) -> str | None:
        """Read one run's status from its row.

        Args:
            run_id: The run's id as the registry keys it.

        Returns:
            The row's status, or ``None`` when no row has that id.
        """
        if not run_id.isdigit():
            return None
        with self._session() as session:
            return session.exec(
                select(Run.status).where(Run.id == int(run_id))).first()

    def get_cancelled_descendants(self, run_id: str) -> list[dict[str, Any]]:
        """Return runs cancelled because this run (or its subtree) failed.

        The rule is the lineage package's :func:`cancelled_descendants`, a
        filter on each run's cancellation pointer.
        """
        if not self._loaded:
            self.load()
        runs = self._runs
        return [runs[rid].to_dict() for rid in cancelled_descendants(runs, run_id)]

    def get_modules(self) -> list[str]:
        """Get list of unique module names."""
        if not self._loaded:
            self.load()
        return list(set(self._modules.values()))

    def get_samples_detail(self) -> list[dict[str, Any]]:
        """Get detailed info for all registered samples.

        Returns:
            List of dicts with name, file_type, registered_path, file_size,
            registered_at, description (``None`` when none was given) and
            file_count (a directory's member count; ``None`` for a file)
            for each sample.
        """
        if not self._loaded:
            self.load()
        try:
            with self._session() as session:
                samples = session.exec(
                    select(Sample).order_by(Sample.name)
                ).all()
                return [
                    {
                        "name": s.name,
                        "file_type": s.file_type,
                        "registered_path": s.registered_path,
                        "file_size": s.file_size,
                        "registered_at": self._registered_at_str(s.registered_at),
                        "description": s.description,
                        "file_count": s.file_count,
                    }
                    for s in samples
                ]
        except Exception:
            return []

    @staticmethod
    def _registered_at_str(value: Any) -> Any:
        """Render ``registered_at`` as ISO 8601 that names its zone.

        A ``datetime`` is written by :func:`wfc.persistence.stored_time_iso`.
        Non-datetime values (already a string, or ``None``) pass through.

        Args:
            value: A ``datetime``, an ISO string, or ``None``.

        Returns:
            The ISO 8601 text with its UTC offset, or ``value`` unchanged.
        """
        if isinstance(value, datetime):
            return stored_time_iso(value)
        return value

    def get_completed_runs(self) -> list[dict[str, Any]]:
        """Get completed runs with their output slots.

        Returns:
            List of dicts with id, method, module, sample, params,
            output_slots, pipeline_id, and finished_at for each
            completed run.
        """
        if not self._loaded:
            self.load()
        result = []
        for run in self._runs.values():
            if run.status != "success":
                continue
            result.append({
                "id": run.id,
                "method": run.method,
                "module": run.module,
                "sample": run.dataSource,
                "params": run.inputs,
                "output_slots": list(run.outputs.keys()),
                "pipeline_id": run.pipelineId or "",
                "finished_at": "",
            })
        return result

    def get_methods(self) -> list[dict[str, Any]]:
        """Get all registered methods with their module info."""
        if not self._loaded:
            self.load()
        return [
            {
                "name": m["name"],
                "module": self._modules.get(m["module_id"], "unknown"),
                "script_path": m.get("script_path"),
                "env": m.get("env"),
            }
            for m in self._methods.values()
        ]

    def _named_outputs(self, run_id) -> list[tuple]:
        """Resolve a run's outputs to local cache paths, each with its name.

        Storage holds the rules. :func:`wfc.storage.provider_outputs`
        enumerates the run's records, following a cache-hit audit row one hop
        to its source run, raises when a record is malformed, names every
        record it found, and resolves each from the local cache only,
        skipping the ones it cannot resolve with a log line (the GUI never
        blocks an HTTP request on a remote pull). The naming covers the run's
        whole set of records, so the listing, the zip and the served file all
        call an output what ``wfc export --all`` calls it.

        Args:
            run_id: Run id (string, as used throughout the provider).

        Returns:
            List of ``(name, RunOutput, cache_path)`` tuples for resolvable
            records.

        Raises:
            wfc.storage.ResolveOutputError: The run has a malformed record,
                or its outputs cannot be named apart.
        """
        from wfc.storage import provider_outputs

        try:
            rid = int(run_id)
        except (ValueError, TypeError):
            return []

        with self._session() as session:
            return provider_outputs(
                rid, project_dir=self.project_root, session=session
            )

    def list_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        """List top-level artifacts for a run from the DVC cache.

        One row per archived ``RunOutput``, named by
        :func:`wfc.storage.output_export_names` (the file name, or
        ``<slot>/<file name>`` when two outputs share one): file outputs are
        returned as ``type='file'`` rows; directory outputs are returned as
        ``type='dir'`` rows carrying a descendant-file ``count``, a summed
        ``size``, and one-level ``children`` for the expand-in-place UI.
        Outputs that are un-archived or missing from the local cache are
        skipped (logged). A run with a malformed record raises.

        Raises:
            wfc.storage.ResolveOutputError: The run has a malformed record,
                or its outputs cannot be named apart.
        """
        from .previews import extension_of, viewer_kind

        artifacts: list[dict[str, Any]] = []

        for name, _ro, cache_path in self._named_outputs(run_id):
            if cache_path.is_dir():
                count = 0
                total = 0
                for child in cache_path.rglob("*"):
                    if child.is_file():
                        count += 1
                        total += child.stat().st_size
                # Direct children (one level) for the expand-in-place UI.
                # Shallow by design — deep dirs still only show the first
                # tier, matching the flat-list rendering in RunDetailPanel.
                direct_children: list[dict[str, Any]] = []
                try:
                    for child in sorted(
                        cache_path.iterdir(),
                        key=lambda p: (not p.is_dir(), p.name.lower()),
                    ):
                        if child.name.startswith("."):
                            continue
                        if child.is_file():
                            direct_children.append({
                                "name": child.name,
                                "size": child.stat().st_size,
                                "extension": extension_of(child.name),
                                "viewer": viewer_kind(child.name),
                            })
                        elif child.is_dir():
                            # A subdirectory row opens nothing.
                            direct_children.append({
                                "name": child.name + "/",
                                "size": 0,
                                "extension": "",
                                "viewer": None,
                            })
                except OSError:
                    pass
                artifacts.append(
                    {
                        "name": name + "/",
                        "type": "dir",
                        "size": total,
                        "count": count,
                        "viewer": None,
                        "extension": "",
                        "children": direct_children,
                    }
                )
            else:
                # Classified from the displayed name: the cache entry of a
                # file output has no extension.
                artifacts.append(
                    {
                        "name": name,
                        "type": "file",
                        "size": cache_path.stat().st_size,
                        "viewer": viewer_kind(name),
                        "extension": extension_of(name),
                    }
                )

        # Presentation order: directories first, then case-insensitive by
        # name.
        artifacts.sort(key=lambda a: (a["type"] != "dir", a["name"].lower()))
        return artifacts

    def get_artifacts(
        self, run_ids: list[str] | None = None, extensions: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Collect artifact file paths for the given runs (or all runs if None).

        Args:
            run_ids: List of run IDs to search (None = all loaded runs).
            extensions: File extensions to include, without dot, e.g. ['csv', 'json'].
                        None means include all file types.

        Returns a list of dicts:
            { run_id, run_name, method, artifact_name, file_path, extension, size_bytes }

        Raises:
            wfc.storage.ResolveOutputError: A requested run has a malformed
                record, or its outputs cannot be named apart.
        """
        if not self._loaded:
            self.load()

        target_ids = run_ids if run_ids else list(self._runs.keys())
        ext_set = {f'.{e.lstrip(".").lower()}' for e in extensions} if extensions else None
        results = []

        for rid in target_ids:
            run = self._runs.get(rid)
            if not run:
                continue

            for name, _ro, cache_path in self._named_outputs(rid):
                if cache_path.is_dir():
                    # Directory outputs are stored as real directories —
                    # enumerate member files so the zip keeps per-file entries.
                    for member in cache_path.rglob("*"):
                        if not member.is_file():
                            continue
                        if ext_set is not None and member.suffix.lower() not in ext_set:
                            continue
                        rel = member.relative_to(cache_path).as_posix()
                        results.append(
                            {
                                "run_id": rid,
                                "run_name": run.runName or rid,
                                "method": run.method,
                                "artifact_name": f"{name}/{rel}",
                                "file_path": str(member),
                                "extension": member.suffix.lstrip(".").lower(),
                                "size_bytes": member.stat().st_size,
                            }
                        )
                else:
                    artifact_name = name
                    # Filter on the name's suffix (the cache entry itself is
                    # a hash name and carries none).
                    suffix = Path(artifact_name).suffix.lower()
                    if ext_set is not None and suffix not in ext_set:
                        continue
                    results.append(
                        {
                            "run_id": rid,
                            "run_name": run.runName or rid,
                            "method": run.method,
                            "artifact_name": artifact_name,
                            "file_path": str(cache_path),
                            "extension": suffix.lstrip("."),
                            "size_bytes": cache_path.stat().st_size,
                        }
                    )

        return results

    def get_artifact_path(self, run_id: str, artifact_name: str) -> Path | None:
        """Resolve an artifact display name to its local cache path.

        ``artifact_name`` is the name this provider hands out elsewhere,
        from the same naming (:meth:`_named_outputs`): the output's name for
        a file output, or the name / ``<name>/<member path>`` for a directory
        output. Resolution is local-cache-only; unknown names return None.

        A member path must stay inside its output: ``..`` segments, an
        absolute or drive path, a backslash separator, a percent-escape the
        route's decoding left behind, and a member that resolves outside the
        output (a symlink out) are refused, never rewritten.

        Raises:
            ArtifactPathRefusedError: The name is not a path inside an
                output.
            wfc.storage.ResolveOutputError: The run has a malformed record,
                or its outputs cannot be named apart.
        """
        resolved = self.get_artifact_content(run_id, artifact_name)
        return resolved[0] if resolved is not None else None

    def get_artifact_content(
        self, run_id: str, artifact_name: str
    ) -> tuple[Path, str | None] | None:
        """Resolve an artifact display name to its local cache path and its content key.

        The same resolution as :meth:`get_artifact_path`, which returns its
        path. The content key names the bytes without reading them: the
        output's content hash for a file output or a whole folder, and
        ``<hash>/<member path>`` for a folder member. It changes when the
        content does, and a cache-hit run, whose outputs follow its source
        run's records, has its source's keys.

        Returns:
            ``(path, content key)``, the key ``None`` when the record has no
            hash; ``None`` for an unknown name.

        Raises:
            ArtifactPathRefusedError: The name is not a path inside an
                output.
            wfc.storage.ResolveOutputError: The run has a malformed record,
                or its outputs cannot be named apart.
        """
        _refuse_unsafe_artifact_name(artifact_name)
        requested = artifact_name

        for name, ro, cache_path in self._named_outputs(run_id):
            content = ro.content_hash
            if cache_path.is_dir():
                if requested == name:
                    return cache_path, content
                if requested.startswith(name + "/"):
                    relative = requested[len(name) + 1:]
                    member = cache_path / relative
                    if not member.exists():
                        continue
                    root = cache_path.resolve()
                    if not member.resolve().is_relative_to(root):
                        raise ArtifactPathRefusedError(
                            artifact_name,
                            f"it resolves outside the output '{name}'")
                    return member, (f"{content}/{relative}" if content else None)
            else:
                if requested == name:
                    return cache_path, content
        return None
