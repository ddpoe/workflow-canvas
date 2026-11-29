"""Lineage synthesis: a run's ancestry as a literal-only pipeline document.

Given the loaded run records and a clicked run, synthesis follows input edges
back to the roots, across pipeline boundaries, and returns a flat pipeline
document that the canvas's ``loadPipeline()`` consumes without transformation.
It reads only the records it is handed: no database, and no ``pipeline.json``.

:func:`synthesize_lineage_pipeline` runs five phases:

1. **Collect** the clicked run and every run reachable over input edges,
   breadth-first, refusing past 1000 hops.
2. **Refuse** a lineage whose clicked run never ran (cancelled, or refused
   at its claim), saying so; otherwise refuse one holding a run whose record
   carries no version identity (a run made before versions carried an
   environment fingerprint), naming every such run: its node could not be
   pinned to the version it ran.
3. **Mint** one method node per collected run, carrying its literal method,
   module, params, NID label and a pin to the version the run ran.
4. **Wire** one link per input edge inside the collected set. A per-sample to
   ``__all__`` boundary collapses into one fan-in selector carrying the bundled
   samples. Each run that recorded sample reads is fed from an input-selector
   head into each slot it recorded, one shared head per sample (a collapsed
   run's own fan-in head for its bundle). A run that recorded no reads is fed
   only if it is a root: one link from a head, naming the input of the run's
   first recorded parent row, or no input when the run recorded no parent.
5. **Emit** the document, with the clicked run's samples.

Synthesis follows input edges only. It does not wire a reuse edge, which would
place each reused step in the pipeline twice.
"""
from __future__ import annotations

import secrets
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from axiom_annotations import AutoStep, task, workflow

from wfc.contracts import COLLAPSED_SAMPLE, DRAFT_PIN
from wfc.lineage.relation import RunRecord

__all__ = [
    "LineageSynthesisError",
    "SynthesisRecord",
    "synthesize_lineage_pipeline",
]


_HOP_CAP = 1000


class SynthesisRecord(RunRecord, Protocol):
    """A run record with the fields synthesis copies into the document.

    Attributes:
        parents: One ``{"slot": ..., "sourceRunId": ..., "sourceSlot": ...}``
            mapping per input edge, in slot order. ``sourceSlot`` is the
            source run's output slot the input consumed, or None when the
            input record names none.
        method: The method's name.
        module: The method's module.
        inputs: The run's literal params.
        nid: The node's NID label, or an empty string.
        dataSource: The run's sample, or ``__all__`` for a collapsed run.
        bundledSamples: The samples a collapsed run bundled.
        sampleInputs: One ``{"slot": ..., "sample": ...}`` mapping per sample
            the run recorded reading, or empty for a run that recorded none.
        versionIdentity: The content identity of the method version the run
            ran (what a pin holds). None when the run records no version, or
            when its version row has no environment fingerprint (a row made
            before versions carried one); synthesis refuses such a run.
        status: The run's status as the provider reports it.
        timestamp: The run's start time in Unix ms, ``0`` for a run with no
            start time.
    """

    parents: Sequence[Mapping[str, Any]]
    method: str
    module: str
    inputs: Mapping[str, Any]
    nid: str
    dataSource: str
    bundledSamples: Sequence[str]
    sampleInputs: Sequence[Mapping[str, str]]
    versionIdentity: str | None
    status: str
    timestamp: float


class LineageSynthesisError(Exception):
    """Raised when synthesis cannot produce a coherent lineage pipeline.

    Cases:
      - Unknown ``run_id`` (the caller should already have answered 404).
      - The 1000-hop cap exceeded, typically a malformed cycle.
      - The clicked run never ran (cancelled, or refused at its claim): it
        has no version to pin. The message names it by id with its
        ``module.method`` and says why it never ran.
      - A collected run whose record carries no version identity: its node
        cannot be pinned to the version it ran. The message names every such
        run by id with its ``module.method`` and points to the palette.
    """


def _new_node_id() -> str:
    """Return a synthetic ``node_<hex>`` id for a freshly-minted canvas node."""
    return f"node_{secrets.token_hex(4)}"


@task(purpose="Collect the clicked run and every run reachable over its input "
              "edges, breadth-first, under a 1000-hop cap",
      inputs="records: the loaded run records by id; start_run_id: the clicked run",
      outputs="the collected records, the clicked run first, then its ancestors")
def _collect_ancestor_runs(
    records: Mapping[str, SynthesisRecord], start_run_id: str
) -> list[SynthesisRecord]:
    """Walk input edges up from ``start_run_id``, breadth-first.

    Cycle defense: a visited set and a hard 1000-hop cap. The cap fires for
    pathological data (degenerate cycles, runaway chains) and surfaces as
    ``LineageSynthesisError`` so the endpoint can return 422.

    Args:
        records: The loaded run records, by id.
        start_run_id: The clicked run.

    Returns:
        The collected records, the clicked run first, then its ancestors.

    Raises:
        LineageSynthesisError: An unknown ``start_run_id``, or the hop cap
            exceeded.
    """
    if start_run_id not in records:
        raise LineageSynthesisError(f"Run not found: {start_run_id}")
    visited: dict[str, Any] = {}
    order: list[str] = []
    queue: list[str] = [start_run_id]
    hops = 0
    while queue:
        if hops > _HOP_CAP:
            raise LineageSynthesisError(
                f"Lineage walk exceeded {_HOP_CAP} hops; ancestor chain malformed"
            )
        rid = queue.pop(0)
        if rid in visited:
            continue
        run = records.get(rid)
        if run is None:
            # Parent missing from the loaded run set — skip silently. Common
            # when ancestors were archived; the chain ends there rather than
            # raising.
            continue
        visited[rid] = run
        order.append(rid)
        for parent_id in run.parentRunIds:
            if parent_id and parent_id not in visited:
                queue.append(parent_id)
        hops += 1
    return [visited[rid] for rid in order]


@task(purpose="Refuse a lineage whose clicked run never ran, saying so; "
              "otherwise refuse one holding a run whose record carries no "
              "version identity, naming every such run with its "
              "module.method, before any node is minted",
      inputs="the collected records, the clicked run first",
      outputs="nothing when the clicked run ran and every run carries a "
              "version identity",
      critical="Nothing is opened unpinned: no identity is derived from the "
               "code fingerprint alone and no record is rewritten")
def _refuse_unpinnable_runs(collected: Sequence[SynthesisRecord]) -> None:
    """Refuse the lineage when a collected run has no version identity.

    A run *never ran* when its record has no start time and its status is
    ``cancelled`` (cancelled before it started) or ``failed`` (refused at its
    claim). Such a run records no version, so a clicked run that never ran is
    refused saying why it has none. Only the clicked run is checked this way:
    a run that never ran has no outputs, so no run's input edge names it.

    Otherwise a run records no identity when it records no version, or when
    its version row has no environment fingerprint, as a run made before
    versions carried one. Its node could not be pinned to the version it
    ran, so the lineage is refused rather than opened following the newest
    version.

    Args:
        collected: The collected records, the clicked run first.

    Raises:
        LineageSynthesisError: The clicked run never ran; or one or more
            collected runs carry no version identity, and the message names
            each by run id and ``module.method`` in collection order, and
            says how to run a registered version.
    """
    clicked = collected[0] if collected else None
    if (clicked is not None and not clicked.versionIdentity
            and not clicked.timestamp
            and clicked.status in ("cancelled", "failed")):
        name = f"{clicked.module}.{clicked.method}"
        why = ("was cancelled before it ran" if clicked.status == "cancelled"
               else "was refused before it ran (its error says why)")
        raise LineageSynthesisError(
            f"Cannot open this lineage: run {clicked.id} ({name}) {why}, so "
            "it has no version to pin. Open its pipeline in Canvas from "
            "History to run it again."
        )
    unpinnable = [r for r in collected if not r.versionIdentity]
    if not unpinnable:
        return
    if len(unpinnable) == 1:
        run = unpinnable[0]
        name = f"{run.module}.{run.method}"
        raise LineageSynthesisError(
            f"Cannot open this lineage: run {run.id} ({name}) ran a version "
            "that no version list records, so its node cannot be pinned to "
            f"it. Add {name} from the palette to run one of its registered "
            "versions."
        )
    named = ", ".join(f"{r.id} ({r.module}.{r.method})" for r in unpinnable)
    raise LineageSynthesisError(
        f"Cannot open this lineage: runs {named} ran versions that no version "
        "list records, so their nodes cannot be pinned to them. Add these "
        "methods from the palette to run their registered versions."
    )


@task(purpose="Mint one method node per collected run, carrying its literal "
              "method, module, params, NID label and a pin to the version "
              "the run ran",
      inputs="the collected records",
      outputs="each run's synthetic node id, and the method nodes in "
              "collection order")
def _mint_nodes(
    collected: Sequence[SynthesisRecord],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Mint one method node per collected run.

    Position is left to the canvas: ``loadPipeline`` places a node that has no
    ``position``, as it does for an authored canvas.

    Each node is pinned to the version its run ran, so the opened lineage
    runs the same versions after a newer one is registered. Every collected
    run carries a version identity: the refusal step before this one
    refuses a lineage holding a run that does not.

    Args:
        collected: The collected records.

    Returns:
        The synthetic node id of each run, by run id, and the method nodes in
        collection order.
    """
    node_id_for_run: dict[str, str] = {r.id: _new_node_id() for r in collected}
    nodes: list[dict[str, Any]] = []
    for run in collected:
        method_node: dict[str, Any] = {
            "id": node_id_for_run[run.id],
            "type": "method",
            "method": run.method,
            "module": run.module,
            "params": dict(run.inputs or {}),
            "version": run.versionIdentity,
        }
        folder = getattr(run, "folder", None)
        if run.versionIdentity == DRAFT_PIN and folder:
            # A draft step runs from its draft's folder.
            method_node["folder"] = folder
        if run.nid:
            method_node["label"] = run.nid
        nodes.append(method_node)
    return node_id_for_run, nodes


def _link(source: str, target: str, *, source_slot: str | None = None,
          target_slot: str | None = None) -> dict[str, Any]:
    """One link of the synthesised document.

    Args:
        source: The source node's id.
        target: The target node's id.
        source_slot: The output the link leaves, or ``None`` when the record
            names none.
        target_slot: The input the link feeds, or ``None`` when the record
            names none.

    Returns:
        The link, carrying ``source_slot`` and ``target_slot`` only for the
        ends that are named.
    """
    link: dict[str, Any] = {"source": source, "target": target}
    if source_slot:
        link["source_slot"] = source_slot
    if target_slot:
        link["target_slot"] = target_slot
    return link


@task(purpose="Wire one link per input edge inside the collected set, collapse "
              "a per-sample to __all__ boundary into one fan-in selector, feed "
              "each recorded sample read from its sample's shared head into the "
              "recorded slot, and feed a root with no recorded reads from a "
              "head through one link naming the input of its first recorded "
              "parent row, or no input when it recorded no parent",
      inputs="the records, the collected records, and each run's synthetic "
             "node id",
      outputs="the selector nodes, and the links")
def _wire_links(
    records: Mapping[str, SynthesisRecord],
    collected: Sequence[SynthesisRecord],
    node_id_for_run: Mapping[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Wire the collected runs into links, adding the selector nodes they need.

    Each input-edge row gives a slot, a source run and the source run's
    output slot the input consumed. The source run maps to its synthetic node
    id, the slot becomes the link's ``target_slot``, and the recorded source
    slot becomes its ``source_slot`` (an end the record does not name is left
    off the link).

    Aggregator collapse: a run whose sample is ``__all__``, with bundled samples
    and at least one per-sample parent inside the collected set, gets an
    ``input_selector(fan_mode="in")`` between those parents and itself. The
    selector carries the bundled samples, and the per-sample parents wire into
    it instead of into the aggregator.

    Recorded sample reads: a collected run with ``sampleInputs`` gets one
    link per distinct recorded slot, from an ``input_selector`` head into
    that slot, whether it is a root or reads its sample beside an in-set
    parent. Every run that reads one sample shares that sample's head, so
    the document has one input per sample. A collapsed run's bundle rows
    feed its own fan-in head, carrying ``bundledSamples``, into the bundle
    slot.

    No recorded reads: a run recorded before sample rows existed is fed only
    if it is a root (no parent inside the collected set), from its sample's
    shared head, or its own fan-in head when collapsed, into its first input
    slot, or into no named slot when it has no parents. A run with recorded
    reads never also gets this link.

    Args:
        records: The loaded run records, by id.
        collected: The collected records.
        node_id_for_run: The synthetic node id of each collected run.

    Returns:
        The selector nodes, in the order they were minted, and the links.
    """
    selectors: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []

    for run in collected:
        in_set_parents = [
            p for p in (run.parents or []) if p.get("sourceRunId") in node_id_for_run
        ]
        # Aggregator collapse is the per-sample → ``__all__`` boundary: it
        # bundles many per-sample parent runs into one fan-in selector that
        # feeds the ``__all__`` aggregator. When parents are themselves
        # ``__all__`` (a linear chain of bundled runs), the fan-in already
        # happened upstream — emit normal pass-through edges so we don't
        # insert a redundant selector at every link, which leaves the
        # canvas with edges targeting input_selector nodes that have no
        # input handle (SvelteFlow silently drops them).
        has_per_sample_parent = any(
            (records.get(p["sourceRunId"]) is not None
             and records[p["sourceRunId"]].dataSource != COLLAPSED_SAMPLE)
            for p in in_set_parents
        )
        is_collapsed_aggregator = (
            run.dataSource == COLLAPSED_SAMPLE
            and bool(run.bundledSamples)
            and bool(in_set_parents)
            and has_per_sample_parent
        )
        if is_collapsed_aggregator:
            sel_id = _new_node_id()
            selectors.append(
                {
                    "id": sel_id,
                    "type": "input_selector",
                    "method": "",
                    "params": {},
                    "fan_mode": "in",
                    "samples": list(run.bundledSamples),
                }
            )
            # Per-sample parents → fan-in selector
            for parent_row in in_set_parents:
                src_run_id = parent_row["sourceRunId"]
                links.append(_link(node_id_for_run[src_run_id], sel_id,
                                   source_slot=parent_row.get("sourceSlot")))
            # fan-in selector → aggregator
            target_slot = in_set_parents[0].get("slot")
            links.append(_link(sel_id, node_id_for_run[run.id],
                               source_slot="output", target_slot=target_slot))
            continue

        for parent_row in run.parents or []:
            src_run_id = parent_row.get("sourceRunId")
            slot = parent_row.get("slot")
            if not src_run_id or src_run_id not in node_id_for_run:
                # Parent outside the collected set (cap hit, archived,
                # or missing). Skip the edge — the downstream node still
                # renders, just with one fewer wire.
                continue
            links.append(_link(node_id_for_run[src_run_id], node_id_for_run[run.id],
                               source_slot=parent_row.get("sourceSlot"),
                               target_slot=slot))

    in_set = set(node_id_for_run.keys())
    # One head per sample, shared by every run that reads it in any role:
    # one input per sample on the canvas, as the pipeline was authored.
    selector_for_sample: dict[str, str] = {}

    def sample_head(sample: str) -> str:
        """Return the sample's shared head, minting it on first use."""
        if sample not in selector_for_sample:
            selector_for_sample[sample] = _new_node_id()
            selectors.append({
                "id": selector_for_sample[sample],
                "type": "input_selector",
                "method": "",
                "params": {},
                "samples": [sample] if sample else [],
            })
        return selector_for_sample[sample]

    def fan_in_head(run: SynthesisRecord) -> str:
        """Mint a collapsed run's own fan-in head, carrying its bundle."""
        selector_id = _new_node_id()
        selectors.append({
            "id": selector_id,
            "type": "input_selector",
            "method": "",
            "params": {},
            "fan_mode": "in",
            "samples": list(run.bundledSamples),
        })
        return selector_id

    for run in collected:
        is_aggregator = run.dataSource == COLLAPSED_SAMPLE and bool(run.bundledSamples)
        recorded = list(run.sampleInputs or [])
        if recorded:
            # Wired only from what the run recorded reading, one link per
            # distinct slot. A bundle's rows share one slot, so they make
            # one link, from the run's fan-in head.
            sample_on_slot: dict[Any, str] = {}
            for row in recorded:
                sample_on_slot.setdefault(row.get("slot"), row.get("sample") or "")
            bundle_head = fan_in_head(run) if is_aggregator else None
            for slot, sample in sample_on_slot.items():
                links.append(_link(bundle_head or sample_head(sample),
                                   node_id_for_run[run.id],
                                   source_slot="output", target_slot=slot))
            continue

        # No recorded reads (a run recorded before sample rows existed):
        # only a root (no parent inside the collected set) is fed, by one
        # link from a head.
        if any(p.get("sourceRunId") in in_set for p in (run.parents or [])):
            continue
        selector_id = (
            fan_in_head(run) if is_aggregator else sample_head(run.dataSource or "")
        )
        # The link names the input of the run's first recorded parent row.
        # A run with no parent rows records no input name: its link names
        # no input, rather than a guessed name like "data" that may not
        # match the method's contract (e.g. ``merge_dec`` has slot
        # ``sources``).
        target_slot = run.parents[0].get("slot") if run.parents else None
        links.append(_link(selector_id, node_id_for_run[run.id],
                           source_slot="output", target_slot=target_slot))

    return selectors, links


@task(purpose="Emit the pipeline document, with the clicked run's sample or "
              "its bundled samples",
      inputs="the clicked record, its id, the nodes and the links",
      outputs="a pipeline document with name, nodes, links and samples")
def _emit_document(
    clicked: SynthesisRecord,
    run_id: str,
    nodes: list[dict[str, Any]],
    links: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble the pipeline document.

    The document's samples are the clicked run's bundled samples when it is an
    aggregator, else its sample.

    Args:
        clicked: The clicked run's record.
        run_id: The clicked run's id.
        nodes: The method nodes, then the selector nodes.
        links: The links.

    Returns:
        A pipeline document with keys ``name``, ``nodes``, ``links`` and
        ``samples``.
    """
    if clicked.dataSource == COLLAPSED_SAMPLE and clicked.bundledSamples:
        samples = list(clicked.bundledSamples)
    elif clicked.dataSource:
        samples = [clicked.dataSource]
    else:
        samples = []

    return {
        "name": f"lineage_{run_id}",
        "nodes": nodes,
        "links": links,
        "samples": samples,
    }


@workflow(
    purpose="Synthesize a literal-only pipeline document from a run's ancestry "
            "over input edges",
    inputs="records: the loaded run records by id; run_id: the clicked run",
    outputs="a pipeline document with name, nodes, links and samples",
)
def synthesize_lineage_pipeline(
    records: Mapping[str, SynthesisRecord], run_id: str
) -> dict[str, Any]:
    """Synthesize the lineage pipeline that ends at ``run_id``.

    Args:
        records: The loaded run records, by id.
        run_id: The clicked run, the lineage's terminal.

    Returns:
        A pipeline document with keys ``name``, ``nodes``, ``links`` and
        ``samples``, shaped as ``PipelineJSON`` so ``loadPipeline()`` consumes
        it without transformation.

    Raises:
        LineageSynthesisError: An unknown ``run_id``, the hop cap exceeded,
            or a collected run with no recorded version identity.
    """
    口 = AutoStep(step_num=1, name="Collect ancestors")
    collected = _collect_ancestor_runs(records, run_id)

    口 = AutoStep(step_num=2, name="Refuse runs with no recorded version")
    _refuse_unpinnable_runs(collected)

    口 = AutoStep(step_num=3, name="Mint nodes")
    node_id_for_run, method_nodes = _mint_nodes(collected)

    口 = AutoStep(step_num=4, name="Wire links")
    selector_nodes, links = _wire_links(records, collected, node_id_for_run)

    口 = AutoStep(step_num=5, name="Emit the document")
    document = _emit_document(
        records[run_id], run_id, method_nodes + selector_nodes, links
    )
    return document
