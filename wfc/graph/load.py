"""The load: a pipeline document to a ``PipelineDef``, on values alone.

``load_pipeline(document, *, contract_map, reference_outputs)`` composes
the stages in order -- parse (the document's nodes, links and samples into
steps, remembering the system-node facts), bind references (the referenced
runs' outputs and sample, handed in), order and legality (with the
single-input rule, which reads the contract map, handed in), collapse
propagation -- and refuses a definition with steps but no samples. Nothing
here opens a database or reads a file: the caller reads the document,
resolves the referenced runs and fetches the map
(``wfc.execution.load_pipeline_from_path`` is the one composer on the
execution path).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from axiom_annotations import AutoStep, Step, task

from ..contracts import COLLAPSED_SAMPLE
from ..contracts.refusal import Refusal, mention, mention_list, refusal_about
from .link_names import link_name_errors, links_named_by_slot
from .model import PipelineDef, StepDef
from .order import topo_sort_steps
from .validation import (
    declared_input_slots,
    fan_in_upstream_errors,
    input_file_counts,
    link_inputs,
    link_slot_errors,
    link_target_slot,
    nameless_link_errors,
    second_selector_errors,
    single_input_errors,
    unnamed_output_errors,
    unwired_input_errors,
)
from .variables import param_sets_refusal

logger = logging.getLogger(__name__)


@dataclass
class ParsedDocument:
    """What the parse stage remembers for the stages after it.

    ``steps`` and ``samples`` are the definition in progress (binding
    appends the referenced runs' samples and injects their artifacts; the
    collapse stage marks steps). The rest are the system-node facts the
    later stages need: which raw ids are system nodes, the references the
    document declares, the links out of them, the fan-in selectors and
    which method node each one feeds directly.
    """
    steps: list[StepDef]
    samples: list[str]
    param_sets: dict[str, dict[str, dict]]
    explicit_combos: list[dict[str, str]] | None
    nodes: list[dict]  # method nodes, document order (parallel to ``steps``)
    system_node_ids: set[str] = field(default_factory=set)
    reference_nodes: dict[str, dict] = field(default_factory=dict)
    # ref raw id -> {run_id, label} as the document says
    reference_links: list[dict] = field(default_factory=list)
    # links whose source is a run_reference node, document order
    fan_in_selectors: dict[str, list[str]] = field(default_factory=dict)
    # selector raw id -> bundled samples, for selectors with fan_mode="in"
    fan_in_direct_upstream: dict[str, tuple[str, str]] = field(default_factory=dict)
    # method raw id -> (selector raw id, target slot) for direct fan-in consumers
    per_sample_selector_upstream: dict[str, list[str]] = field(default_factory=dict)
    # method raw id -> distinct per-sample selector raw ids wired into it, link order
    fan_in_selector_upstream: dict[str, list[str]] = field(default_factory=dict)
    # method raw id -> distinct fan-in selector raw ids wired into it, link order
    upstream_link_counts: dict[str, int] = field(default_factory=dict)
    # method raw id -> incoming link count, every upstream kind, before filtering
    input_file_counts: dict[tuple[str, str], int] = field(default_factory=dict)
    # (raw id, input slot) -> files reaching it (a fan-in selector counts its samples)
    links: list[dict] = field(default_factory=list)
    # every link as the document wrote it, system-node links included, document order


def reference_nodes(document: dict) -> dict[str, dict]:
    """The references a document declares, keyed by node id.

    A reference is the run it names: ``run_id``, plus the node's canvas
    ``label`` for messages. Which output of that run feeds a consumer is
    each link's own ``source_slot``, resolved in ``bind_references``.

    Args:
        document: The pipeline document.

    Returns:
        ``{node id: {"run_id", "label"}}`` in document order.
    """
    out: dict[str, dict] = {}
    for n in document["nodes"]:
        if n.get("type", "method") == "run_reference":
            out[str(n["id"])] = {
                "run_id": n.get("run_id", ""),
                "label": n.get("label", ""),
            }
    return out


@dataclass(frozen=True)
class InboundLink:
    """One link feeding a node's input slot, as the document declares it.

    Attributes:
        target_slot: The fed input slot (``link_target_slot``'s reading), or
            ``None`` for a link that names no input and whose target is not
            known to declare exactly one.
        source_id: The source node's document id, as the executor keys
            sidecars.
        raw_source_id: The source node's id as written in the document
            (the same id as ``source_id``).
        source_kind: The source node's ``type`` (``"method"`` when absent).
        source_slot: The source output slot the link names, or ``None``.
        run_id: For a ``run_reference`` source, the run id the node names
            (``""`` when it names none -- reported, not decided); ``""``
            for every other kind.
        source_node: The source node's document entry.
    """

    target_slot: str | None
    source_id: str
    raw_source_id: str
    source_kind: str
    source_slot: str | None
    run_id: str
    source_node: dict


def document_node(document: dict, node_id: str) -> dict | None:
    """The document node a node id names.

    A node's identity is its document id: ``node_id`` is matched against
    each node's own id, as a string.

    Args:
        document: The pipeline document.
        node_id: A node's document id.

    Returns:
        The node's document entry, or ``None`` when no node has that id.
    """
    for n in document.get("nodes", []):
        if str(n["id"]) == node_id:
            return n
    return None


class UncheckedLinkError(ValueError):
    """A link that names no input, met where no contract can say which it feeds.

    Attributes:
        source: The link's source node id.
        target: The link's target node id.
    """

    def __init__(self, source: str, target: str):
        self.source = source
        self.target = target
        super().__init__(refusal_about(
            target, "the link from ", mention(source),
            " does not name the input it feeds, and nothing here says which "
            "input that is. Run the pipeline with wfc run-pipeline, which "
            "names the input or refuses the link; or set \"target_slot\" on "
            "the link.", other_node_id=source))


def inbound_wiring(document: dict, node_id: str,
                   declared_inputs: Iterable[str] | None = None,
                   ) -> list[InboundLink]:
    """The links feeding a node's input slots, in document order.

    Pure over the document: no run, no database. ``node_id`` is the fed
    node's document id. A link whose source or target is not a node of the
    document is ignored. The slot each link feeds is ``link_target_slot``'s
    reading. The load passes the node's declared inputs; a reader of a
    prepared document passes none, because preparation has written the
    input's name on every link into a method node. A link that names no
    input, read with no declared inputs, comes back with ``target_slot``
    ``None``: a reader that only displays the document shows it so, and a
    reader on the run path asks ``checked_inbound_wiring``.

    Args:
        document: The pipeline document.
        node_id: The fed node's document id.
        declared_inputs: The node's declared input names, for a link that
            names no slot.

    Returns:
        One ``InboundLink`` per link into the node.
    """
    nodes_by_id = {str(n["id"]): n for n in document.get("nodes", [])}

    out: list[InboundLink] = []
    for link in document.get("links", []):
        tgt = str(link.get("target", ""))
        src = str(link.get("source", ""))
        src_node = nodes_by_id.get(src)
        if tgt != node_id or tgt not in nodes_by_id or src_node is None:
            continue
        kind = src_node.get("type", "method")
        run_id = str(src_node.get("run_id") or "").strip() if kind == "run_reference" else ""
        out.append(InboundLink(
            target_slot=link_target_slot(link, declared_inputs),
            source_id=src,
            raw_source_id=src,
            source_kind=kind,
            source_slot=link.get("source_slot"),
            run_id=run_id,
            source_node=src_node,
        ))
    return out


@dataclass(frozen=True)
class CheckedInboundLink(InboundLink):
    """An ``InboundLink`` that names the input it feeds.

    Attributes:
        target_slot: The fed input slot, never ``None``.
    """

    target_slot: str


def checked_inbound_wiring(document: dict, node_id: str) -> list[CheckedInboundLink]:
    """The links feeding a node, for a reader on the run path.

    ``inbound_wiring`` with no declared inputs, refusing a link that names
    no input: such a reader holds no contract, so nothing can say which
    input the link feeds.

    Args:
        document: The prepared pipeline document.
        node_id: The fed node's document id.

    Returns:
        One ``CheckedInboundLink`` per link into the node, each naming its input.

    Raises:
        UncheckedLinkError: A link into the node names no input.
    """
    checked: list[CheckedInboundLink] = []
    for wire in inbound_wiring(document, node_id):
        if wire.target_slot is None:
            raise UncheckedLinkError(wire.raw_source_id, node_id)
        checked.append(CheckedInboundLink(
            target_slot=wire.target_slot,
            source_id=wire.source_id,
            raw_source_id=wire.raw_source_id,
            source_kind=wire.source_kind,
            source_slot=wire.source_slot,
            run_id=wire.run_id,
            source_node=wire.source_node,
        ))
    return checked


def _selector_wire(document: dict, node_id: str,
                   declared_inputs: Iterable[str] | None = None,
                   ) -> InboundLink | None:
    """The first selector link into a node, or None when no selector feeds it."""
    for wire in inbound_wiring(document, node_id, declared_inputs):
        if wire.source_kind == "input_selector":
            return wire
    return None


def selector_slot(document: dict, node_id: str,
                  declared_inputs: Iterable[str] | None = None) -> str | None:
    """The input slot a node reads its sample(s) into, if any.

    The one answer to "does this node read a sample": an ``input_selector``
    wired into the node feeds the slot the link names, whatever else feeds
    the node -- method parents and references do not suppress it. For a
    per-sample selector the slot receives the target's own sample; for a
    fan-in selector it receives the bundle. Pure over the document, so the
    classifier the claim and materialize ask and the value the load stamps
    on the step for the emitter cannot disagree.

    Args:
        document: The pipeline document.
        node_id: The fed node's document id.
        declared_inputs: The node's declared input names, as
            ``inbound_wiring`` takes them.

    Returns:
        The target slot of the first selector link into the node
        (``link_target_slot``'s reading), or ``None`` when no selector
        feeds it.

    Raises:
        UncheckedLinkError: The selector's link names no input and the
            declared inputs at hand do not settle it.
    """
    wire = _selector_wire(document, node_id, declared_inputs)
    if wire is None:
        return None
    if wire.target_slot is None:
        raise UncheckedLinkError(wire.raw_source_id, node_id)
    return wire.target_slot


# =============================================================================
# Stage: parse
# =============================================================================

@task(purpose="Parse a pipeline document's nodes, links and samples into step "
              "definitions, remembering the system-node facts the later "
              "stages need")
def parse_document(document: dict,
                   contract_map: Mapping[str, Any] | None = None) -> ParsedDocument:
    """Parse the document into steps plus the remembered system-node facts.

    The JSON uses a graph-native format with ``nodes`` and ``links``
    (compatible with LiteGraph.js exports).  ``depends_on`` is derived
    from the links rather than being stored redundantly.

    Links may carry an optional ``target_slot`` field that specifies which
    named input slot the upstream feeds into; a link naming none feeds the
    input ``link_inputs`` answers for its target's contract (the method's
    input when it declares exactly one). A link that feeds no input is
    parsed under no slot and left for the legality stage to refuse.
    ``StepDef.inputs`` is populated from these slots.

    Minimal example::

        {
          "nodes": [
            {"id": "pre", "method": "preprocess",
             "params": {"normalize": true}},
            {"id": "filt", "method": "filter_cells",
             "params": {"min_quality": 0.5}}
          ],
          "links": [
            {"source": "pre", "target": "filt"}
          ],
          "samples": ["Pa16c"]
        }

    Optional keys: ``param_sets``, ``explicit_combos``, ``module``
    (per-node), ``position`` (per-node, preserved for canvas roundtrip).

    Args:
        document: The pipeline document.
        contract_map: Registration's contract map, for the input a link
            naming no slot feeds; with ``None`` or ``{}`` such a link feeds
            no input.

    Returns:
        The parsed document: steps, samples and the system-node facts.

    Raises:
        KeyError: If required fields are missing.
        ValueError: A method node with no incoming edge in a document that
            has system nodes; a link naming an unknown node; a method node
            declaring no env; a top-level ``param_sets`` that is not a
            mapping (``param_sets_refusal``).
    """
    口 = Step(step_num=1, name="Parse the document",
             purpose="Read nodes, links, samples, and param_sets, refusing a "
                     "top-level param_sets that is not a mapping by name; "
                     "separate system nodes from method nodes")
    raw = document

    all_nodes = raw["nodes"]
    links = raw.get("links", [])
    samples = list(raw.get("samples", []))
    refusal = param_sets_refusal(raw)
    if refusal is not None:
        raise ValueError(refusal)
    # A link with an end that is not a node, in the words the structure
    # check refuses it with (both ends named).
    from .validation import unknown_link_end_errors
    dangling = unknown_link_end_errors(all_nodes, links)
    if dangling:
        raise ValueError(dangling[0])
    param_sets = raw.get("param_sets") or {}
    explicit_combos = raw.get("explicit_combos", None)
    # The input each link feeds, by the one reading (a link naming no slot
    # is read against its target's declared inputs), keyed by the link
    # object so the filtered link lists below can ask it.
    declared_inputs = declared_input_slots(all_nodes, contract_map or {})
    fed_input = {
        id(lnk): slot
        for lnk, slot in zip(links, link_inputs(all_nodes, links, contract_map))
    }

    # ── System node extraction ──────────────────────────────────────────────
    # Separate system nodes (input_selector, run_reference) from method nodes.
    # System nodes do not become StepDefs — they are data sources resolved
    # before Snakemake execution.
    system_node_ids: set[str] = set()
    run_reference_nodes: dict[str, dict] = {}  # node_id → {run_id, label}
    # Map of input_selector raw_id → bundled sample list, for selectors with
    # fan_mode="in". Used below to mark downstream steps as sample_collapsed.
    fan_in_selectors: dict[str, list[str]] = {}
    for n in all_nodes:
        node_type = n.get("type", "method")
        nid = str(n["id"])
        if node_type == "input_selector":
            system_node_ids.add(nid)
            sel_samples = list(n.get("samples", []))
            # Merge selected samples into the pipeline sample list
            for s in sel_samples:
                if s not in samples:
                    samples.append(s)
            if n.get("fan_mode", "out") == "in":
                fan_in_selectors[nid] = sel_samples
        elif node_type == "run_reference":
            system_node_ids.add(nid)
            run_reference_nodes[nid] = {
                "run_id": n.get("run_id", ""),
                "label": n.get("label", ""),
            }

    # Capture links from run_reference nodes → downstream method nodes
    # before filtering them out of the main link list.
    run_ref_links: list[dict] = []  # [{source: ref_id, target: method_id, ...}]
    for lnk in links:
        src_id = str(lnk["source"])
        if src_id in run_reference_nodes:
            run_ref_links.append(lnk)

    # Filter to method nodes only for step construction
    nodes = [n for n in all_nodes if str(n["id"]) not in system_node_ids]

    # Enforce: when the pipeline contains system nodes, every method node must
    # have at least one incoming edge in the original links (from any source,
    # including system nodes).  A method node with no incoming edges is an
    # invalid root -- the pipeline should use an input_selector or
    # run_reference system node as the root.  Pipelines without system nodes
    # are legacy/standalone and skip this check.
    if system_node_ids:
        original_targets = {str(lnk["target"]) for lnk in links}
        for n in nodes:
            nid = str(n["id"])
            if nid not in original_targets:
                raise ValueError(refusal_about(
                    nid, "has no incoming edges and cannot be a pipeline root. Add "
                    "an input_selector or run_reference system node upstream "
                    "of this method node.", noun="Method node", method=f"method={n['method']}", as_subject=True))

    # Capture direct fan-in upstreams (method_raw_id → selector_raw_id) before
    # filtering selector→method links. Each method that consumes a fan-in
    # selector directly gets marked sample_collapsed below; downstream steps
    # inherit collapse transitively.
    # target_raw → (selector_raw, target_slot). Carrying the slot here is
    # essential: the selector→method link is filtered out of slot_map below
    # (source is a system node), so without capturing it now we'd lose the
    # fan-in slot name downstream.
    #
    # ``fan_in_selector_upstream`` and ``upstream_link_counts`` are the
    # legality stage's view of the same wiring: every fan-in selector a node
    # consumes (not only the last one to arrive) and how many incoming links
    # it has in total. ``check_legality`` refuses a second fan-in selector
    # before anything downstream reads ``fan_in_direct_upstream``, which is
    # why that dict can stay single-valued.
    fan_in_direct_upstream: dict[str, tuple[str, str]] = {}
    fan_in_selector_upstream: dict[str, list[str]] = {}
    upstream_link_counts: dict[str, int] = {}
    for lnk in links:
        tgt_raw = str(lnk["target"])
        upstream_link_counts[tgt_raw] = upstream_link_counts.get(tgt_raw, 0) + 1
    if fan_in_selectors:
        for lnk in links:
            src_raw = str(lnk["source"])
            tgt_raw = str(lnk["target"])
            if src_raw in fan_in_selectors:
                fed = fed_input[id(lnk)]
                # A link that feeds no input is refused by ``check_legality``
                # before this map is read; it names no fan-in slot.
                if fed is not None:
                    fan_in_direct_upstream[tgt_raw] = (src_raw, fed)
                feeds = fan_in_selector_upstream.setdefault(tgt_raw, [])
                if src_raw not in feeds:
                    feeds.append(src_raw)

    # Remember which per-sample selectors feed each method node (distinct,
    # link order) for the legality stage's second-selector rule, before
    # the selector links are filtered out below.
    per_sample_selector_upstream: dict[str, list[str]] = {}
    for lnk in links:
        src_raw = str(lnk["source"])
        if src_raw in system_node_ids and src_raw not in run_reference_nodes \
                and src_raw not in fan_in_selectors:
            feeds = per_sample_selector_upstream.setdefault(str(lnk["target"]), [])
            if src_raw not in feeds:
                feeds.append(src_raw)

    # Filter links: remove links where source is a system node
    # (run_reference links are handled separately via run_ref_inputs)
    links = [
        lnk for lnk in links
        if str(lnk["source"]) not in system_node_ids
    ]

    口 = Step(step_num=2, name="Resolve link dependencies",
             purpose="Loop through each link to map which nodes must run before which")
    # Build node lookup and adjacency (target_node_id → list of source_node_ids)
    node_map: dict[str, dict] = {str(n["id"]): n for n in nodes}
    deps: dict[str, list[str]] = defaultdict(list)
    # slot_map: target_raw_id → {slot → [source_raw_ids]}
    slot_map: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    source_slot_map: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for link in links:
        口 = Step(step_num=2.1, name="Validate node references",
                 purpose="Raise if source or target node ID doesn't exist")
        src_id = str(link["source"])
        tgt_id = str(link["target"])
        if src_id not in node_map:
            raise ValueError(f"Link references unknown source node {src_id}")
        if tgt_id not in node_map:
            raise ValueError(f"Link references unknown target node {tgt_id}")

        口 = Step(step_num=2.2, name="Record dependency",
                 purpose="Add source node as an upstream requirement of the target node")
        if src_id not in deps[tgt_id]:
            deps[tgt_id].append(src_id)

        # The fed input (the one reading) and the optional source_slot. A
        # link that feeds no input is refused by ``check_legality`` before
        # any step is used, so it gives its target no input here.
        slot = fed_input[id(link)]
        if slot is None:
            continue
        source_slot = link.get("source_slot", None)
        if src_id not in slot_map[tgt_id][slot]:
            slot_map[tgt_id][slot].append(src_id)
            source_slot_map[tgt_id][slot].append(source_slot)

    口 = Step(step_num=3, name="Build step definitions",
             purpose="Convert each node into a runnable step with its upstream "
                     "node requirements; a node's script is never read from the "
                     "document (a legacy `script` key is ignored): what runs is "
                     "resolved from the method's registered snapshot")
    # A node's identity is its document id, always.
    steps = []
    for n in nodes:
        method = n["method"]
        module = n["module"]
        raw_id = str(n["id"])
        resolved_deps = list(deps.get(raw_id, []))

        # Build inputs dict from slot_map (slot → [upstream node ids])
        raw_slots = slot_map.get(raw_id, {})
        inputs: dict[str, list[str]] = {}
        input_source_slots_for_step: dict[str, list] = {}
        for slot, src_raw_ids in raw_slots.items():
            inputs[slot] = list(src_raw_ids)
            # Mirror source_slot list (same length as upstream_id list)
            input_source_slots_for_step[slot] = list(
                source_slot_map.get(raw_id, {}).get(slot, [None] * len(src_raw_ids))
            )

        # env is required (missing-value guard, not a backend allow-list):
        # prefer an explicit ``env``, fall back to the legacy ``env_strategy``
        # alias, and raise when NEITHER is present/non-empty. A truthy
        # ``container:<name>`` / bare manifest name passes through untouched.
        step_env = n.get("env") or n.get("env_strategy")
        if not step_env:
            raise ValueError(Refusal(
                f"env required (pixi/conda/byo): node '{raw_id}' "
                f"(method={method}) declares no env", raw_id,
                parts=("declares no env; an env is required (pixi/conda/byo)",)))

        steps.append(StepDef(
            method_name=method,
            module_name=module,
            params=n.get("params", {}),
            depends_on=resolved_deps,
            output_ext=n.get("output_ext", ".parquet"),
            node_id=raw_id,
            inputs=inputs,
            env=step_env,
            slot_outputs=n.get("slot_outputs", {}),
            slot_types=n.get("slot_types", {}),
            input_source_slots=input_source_slots_for_step,
            selector_slot=getattr(
                _selector_wire(document, raw_id, declared_inputs.get(raw_id)),
                "target_slot", None),
        ))

    return ParsedDocument(
        steps=steps,
        samples=samples,
        param_sets=param_sets,
        explicit_combos=explicit_combos,
        nodes=nodes,
        system_node_ids=system_node_ids,
        reference_nodes=run_reference_nodes,
        reference_links=run_ref_links,
        fan_in_selectors=fan_in_selectors,
        fan_in_direct_upstream=fan_in_direct_upstream,
        per_sample_selector_upstream=per_sample_selector_upstream,
        fan_in_selector_upstream=fan_in_selector_upstream,
        upstream_link_counts=upstream_link_counts,
        input_file_counts=input_file_counts(all_nodes, raw.get("links", []),
                                            contract_map),
        links=list(raw.get("links", [])),
    )


# =============================================================================
# Stage: bind references
# =============================================================================

def _reference_name(ref_id: str, info: dict) -> str:
    """The reference as the user named it: its canvas label, else its id."""
    return info.get("label") or ref_id


def _run_phrase(info: dict) -> str:
    """``run <id> (<method>)`` for a message, the method dropped when unknown."""
    run_id = info.get("run_id", "")
    method = info.get("method") or ""
    return f"run {run_id} ({method})" if method else f"run {run_id}"


def _output_listing(output_paths: dict) -> str:
    """``slot (file name)`` pairs for the run's outputs, in record order."""
    return ", ".join(
        f"{slot} ({PurePath(path).name})" for slot, path in output_paths.items()
    )


def _no_run_reference(ref_id: str, info: dict) -> ValueError:
    """The error for a reference link whose node names no run.

    Args:
        ref_id: The reference node's id.
        info: The reference's resolved entry (``label``).

    Returns:
        The error for the caller to raise.
    """
    logger.warning(
        "Run reference node %s names no run, so its links cannot be served",
        ref_id,
    )
    return ValueError(
        f"Reference '{_reference_name(ref_id, info)}' names no run; select a "
        f"run for it."
    )


def _invalid_reference(ref_id: str, info: dict, source_slot: str | None) -> ValueError:
    """The invalid-reference error for a link its referenced run cannot serve.

    Logs the detail (the output the link named and the run's outputs, or
    that the run's records are malformed) and returns the one sentence the
    user sees, naming the reference node (its label, else its id) and the
    run.

    Args:
        ref_id: The reference node's id.
        info: The reference's resolved entry (``run_id``, ``label``,
            ``method``, ``malformed``, ``output_paths``).
        source_slot: The output the link names, or ``None``.

    Returns:
        The error for the caller to raise.
    """
    run_id = info.get("run_id", "")
    if info.get("malformed"):
        logger.warning(
            "Run reference node %s: run %s has a malformed record, so output "
            "%r cannot be served", ref_id, run_id, source_slot,
        )
    elif source_slot:
        logger.warning(
            "Run reference node %s: output %r is not one of run %s's outputs "
            "(%s)", ref_id, source_slot, run_id,
            sorted(info.get("output_paths") or {}),
        )
    else:
        logger.warning(
            "Run reference node %s: run %s has no outputs to serve its link",
            ref_id, run_id,
        )
    return ValueError(
        f"Reference '{_reference_name(ref_id, info)}' is invalid for "
        f"{_run_phrase(info)}; re-run that step and select the new run."
    )


def _unreadable_reference(ref_id: str, info: dict, slot: str) -> ValueError:
    """The error for a link whose chosen output wfc can no longer read.

    The output is recorded, but its bytes are in neither the cache, the run
    folder nor the remote (the resolver's ``unreadable_slots``), so the
    consumer could never read it; the only fix is a new run to select.

    Args:
        ref_id: The reference node's id.
        info: The reference's resolved entry (``run_id``, ``label``,
            ``method``).
        slot: The output the link reads.

    Returns:
        The error for the caller to raise.
    """
    logger.warning(
        "Run reference node %s: output %r of run %s is recorded but its bytes "
        "are in neither the cache, the run folder nor the remote",
        ref_id, slot, info.get("run_id", ""),
    )
    return ValueError(
        f"Reference '{_reference_name(ref_id, info)}' reads output '{slot}' of "
        f"{_run_phrase(info)}, which wfc can no longer read from the cache, the "
        f"run folder or the remote; re-run that step and select the new run."
    )


def _unnamed_output_reference(ref_id: str, info: dict) -> ValueError:
    """The error for a link naming no output on a run with several.

    Unlike an invalid reference, this one has a fix other than re-running:
    name one of the run's outputs on the link. The message lists them.

    Args:
        ref_id: The reference node's id.
        info: The reference's resolved entry (``run_id``, ``label``,
            ``method``, ``output_paths``).

    Returns:
        The error for the caller to raise.
    """
    output_paths = info.get("output_paths") or {}
    logger.warning(
        "Run reference node %s: a link names no output and run %s has several "
        "(%s)", ref_id, info.get("run_id", ""), sorted(output_paths),
    )
    return ValueError(
        f"Reference '{_reference_name(ref_id, info)}' draws on "
        f"{_run_phrase(info)}, which has several outputs: "
        f"{_output_listing(output_paths)}. Name the one to use on the link."
    )


def reference_link_error(ref_id: str, info: dict,
                         source_slot: str | None) -> ValueError | None:
    """The refusal for a reference link its referenced run cannot serve, if any.

    The one rule for whether a reference link resolves to an artifact: the
    node names a run, the run's records are well formed, the output the
    link names is one of the run's -- or, naming none, the run has exactly
    one -- and that chosen output is not one wfc can no longer read
    (``unreadable_slots``: in neither the cache, the run folder nor the
    remote). Only the output the link uses is checked, so a run with one
    unreadable output still serves links to its others. The load's binding
    and the claim's reference branch both ask it, so a link is refused for
    the same reason, with the same message, at either moment. It reads the
    entry it is handed and opens nothing.

    Args:
        ref_id: The reference node's id.
        info: The reference's resolved entry (``run_id``, ``label``,
            ``method``, ``malformed``, ``output_paths``,
            ``unreadable_slots``).
        source_slot: The output the link names, or ``None``.

    Returns:
        The error to raise, or ``None`` when the link resolves.
    """
    output_paths = info.get("output_paths") or {}
    if not info.get("run_id"):
        return _no_run_reference(ref_id, info)
    if info.get("malformed"):
        return _invalid_reference(ref_id, info, source_slot)
    if source_slot:
        if source_slot not in output_paths:
            return _invalid_reference(ref_id, info, source_slot)
        chosen = source_slot
    elif len(output_paths) == 1:
        chosen = next(iter(output_paths))
    elif not output_paths:
        return _invalid_reference(ref_id, info, source_slot)
    else:
        return _unnamed_output_reference(ref_id, info)
    if chosen in (info.get("unreadable_slots") or ()):
        return _unreadable_reference(ref_id, info, chosen)
    return None


@task(purpose="Bind the referenced runs' resolved outputs and sample into the "
              "parsed document: merge each reference's sample, and inject the "
              "output each reference link names -- or the run's only output "
              "when it names none -- onto the input the link feeds")
def bind_references(parsed: ParsedDocument, reference_outputs: dict[str, dict],
                    contract_map: Mapping[str, Any] | None = None) -> None:
    """Bind resolved reference outputs into the parsed document, in place.

    ``reference_outputs`` is what the caller's resolver returns for the
    document's references: ``{node id: {output_paths, unreadable_slots,
    sample, method, malformed}}``. A reference with no entry, or one whose
    entry carries no ``output_paths``, has no output to serve its links.

    A reference node is the run it names, and each link names the output it
    draws from that run. Every link from a node that names no run fails the
    load. An output the link names must be one of the run's; a link that
    names none takes the run's only output, and fails when the run has
    several or none. The output a link takes must be readable: one in
    ``unreadable_slots`` fails the load (:func:`reference_link_error`).

    The output is carried under the input the link feeds, which is
    ``link_inputs``' reading. A link that feeds no input carries nothing:
    the legality stage refuses the document for it.

    Args:
        parsed: The parse stage's result; ``samples`` and the steps'
            ``run_ref_inputs`` are mutated.
        reference_outputs: Resolved outputs keyed by reference node id.
        contract_map: Registration's contract map, for the input a link
            naming no slot feeds; with ``None`` or ``{}`` such a link feeds
            no input.

    Raises:
        ValueError: A reference link is invalid for its referenced run, or
            names no output on a run with several.
    """
    resolved: dict[str, dict] = {
        ref_id: {**declared, **(reference_outputs.get(ref_id) or {})}
        for ref_id, declared in parsed.reference_nodes.items()
    }

    # Merge each run_reference's referenced Run.sample into the pipeline
    # sample list. Same dedup-preserving pattern as input_selector above.
    # Without this, a pipeline rooted solely at a run_reference ends up with
    # samples=[] and Snakemake generates a zero-job DAG that silently exits 0.
    for info in resolved.values():
        ref_sample = info.get("sample", "")
        if ref_sample and ref_sample not in parsed.samples:
            parsed.samples.append(ref_sample)

    # ── Inject run_reference inputs ──────────────────────────────────────────
    # For each link from a run_reference node to a method node, add the
    # resolved artifact path as a static input on the downstream StepDef.
    # Each link carries its own ``source_slot`` (which output of the prior
    # run it draws from); that output selects from ``output_paths``. A link
    # naming none takes the run's only output, the rule an unnamed link
    # between two methods already follows.
    if parsed.reference_links:
        step_by_raw_id: dict[str, StepDef] = {}
        for n_raw, s in zip(parsed.nodes, parsed.steps):
            step_by_raw_id[str(n_raw["id"])] = s
        # The input each link feeds, by the one reading, keyed by the link
        # object: the reference links are the document's own.
        fed_input = {
            id(lnk): slot
            for lnk, slot in zip(
                parsed.links, link_inputs(parsed.nodes, parsed.links, contract_map))
        }

        for rl in parsed.reference_links:
            ref_id = str(rl["source"])
            tgt_raw_id = str(rl["target"])
            ref_info = resolved.get(ref_id, {})
            source_slot = rl.get("source_slot")
            output_paths = ref_info.get("output_paths") or {}
            error = reference_link_error(ref_id, ref_info, source_slot)
            if error is not None:
                raise error
            output_path = (output_paths[source_slot] if source_slot
                           else next(iter(output_paths.values())))
            if output_path and tgt_raw_id in step_by_raw_id:
                tgt_step = step_by_raw_id[tgt_raw_id]
                # Label the ref-input with the input the link feeds, so
                # ``--ref-input <slot>=<path>`` lands the artifact in the
                # slot the downstream method actually reads. A second link
                # onto an already-present slot APPENDS: the slot is the
                # method's contract and N references wired into it are N
                # artifacts under that one name, not N invented slots the
                # method never declared. A link that feeds no input carries
                # nothing here: no name is made up for it, and the legality
                # stage refuses the document.
                label = fed_input.get(id(rl))
                if label is not None:
                    tgt_step.run_ref_inputs.setdefault(label, []).append(output_path)


# =============================================================================
# Stage: order and legality
# =============================================================================

@task(purpose="Refuse a document the engine cannot give a meaning to: a cycle "
              "in the step DAG, a method node fed by more than one per-sample "
              "selector, a method node fed by more than one fan-in selector, "
              "or a fan-in selector beside another upstream on one consumer, "
              "or more than one file into an input that takes one, or a link "
              "naming a slot its node's version does not declare, or a link "
              "end named twice and differently, or a link naming no input "
              "into a method that does not declare exactly one, or a "
              "required input nothing is connected to (all eight rules shared, "
              "message for message, with structural validation); then a link "
              "naming no input that no contract at hand can settle")
def check_legality(parsed: ParsedDocument, contract_map: dict | None = None) -> None:
    """Refuse illegal wirings over the parsed steps.

    Args:
        parsed: The parse stage's result, references bound.
        contract_map: Registration's contract map; the link-slot,
            nameless-link, unwired-input and single-input rules read each
            node's declared slots from it (``None`` or ``{}`` skips those
            rules).

    Raises:
        ValueError: The DAG contains a cycle, a link names one of its ends
            twice and differently, a link names a slot its
            node's version does not declare, a link names no input and
            its target method does not declare exactly one, a required input (one not
            ``required: false``) has no link into it, a method node has more than
            one per-sample selector upstream, a method node has more than
            one fan-in selector upstream, or a fan-in selector is not the
            sole upstream of its consumer.
        UncheckedLinkError: A link into a method node names no input and
            the map holds no contract for that node to settle it (a
            ``ValueError``).
    """
    # Cycle detection (topological sort via Kahn's algorithm)
    topo_sort_steps(parsed.steps)

    # A link end named twice and differently -- the rule, and the message,
    # structural validation gives.
    errors = link_name_errors(parsed.links)

    # A link naming a slot its node's version does not declare -- the rule,
    # and the message, structural validation gives.
    if contract_map:
        errors.extend(link_slot_errors(parsed.nodes, parsed.links, contract_map))

    # A link naming no output out of a method that declares several -- the
    # rule, and the message, structural validation gives.
    if contract_map:
        errors.extend(unnamed_output_errors(parsed.nodes, parsed.links, contract_map))

    # A link naming no input into a method that does not declare exactly
    # one -- the rule, and the message, structural validation gives.
    if contract_map:
        errors.extend(nameless_link_errors(parsed.nodes, parsed.links, contract_map))

    # A required input nothing is connected to -- the rule, and the
    # message, structural validation gives.
    if contract_map:
        errors.extend(unwired_input_errors(parsed.nodes, parsed.links, contract_map))

    # One per-sample selector per method node -- the same rule, and the
    # same message, structural validation gives.
    errors.extend(second_selector_errors(parsed.per_sample_selector_upstream))

    # The fan-in shape rules, from the same module, so the launch path and
    # the canvas's preview refuse the same documents for the same reasons.
    errors.extend(
        fan_in_upstream_errors(
            parsed.fan_in_selector_upstream, parsed.upstream_link_counts
        )
    )

    # More than one file into an input without `multiple: true` -- the rule
    # canvas validate gives, so `wfc run-pipeline` refuses the same wiring.
    if contract_map:
        errors.extend(single_input_errors(
            parsed.input_file_counts, declared_input_slots(parsed.nodes, contract_map)))
    if errors:
        raise ValueError(errors[0])

    # A link naming no input that no rule above could read against a
    # contract (no map, or no contract for its target): nothing says which
    # input it feeds, so no definition is built from it.
    method_ids = {str(n.get("id")) for n in parsed.nodes}
    fed = link_inputs(parsed.nodes, parsed.links, contract_map)
    for lnk, slot in zip(parsed.links, fed):
        if slot is None and str(lnk.get("target")) in method_ids:
            raise UncheckedLinkError(str(lnk.get("source")), str(lnk.get("target")))


# =============================================================================
# Stage: collapse
# =============================================================================

@task(purpose="Mark every step downstream of a fan-in selector as "
              "sample-collapsed, then reject a collapsed step that also "
              "consumes a per-sample method step's outputs -- the one "
              "collapse shape the engine cannot schedule")
def propagate_collapse(parsed: ParsedDocument) -> None:
    """Propagate sample collapse from fan-in selectors, in place.

    Args:
        parsed: The parse stage's result; the steps' ``sample_collapsed``,
            ``collapsed_samples`` and fan-in slot are mutated.

    Raises:
        ValueError: A collapsed step consumes a per-sample method step's
            outputs.
    """
    # ── Sample-collapse propagation ─────────────────────────────────────────
    # A step is sample_collapsed when:
    #   (a) it directly consumes a fan-in input_selector upstream, or
    #   (b) any of its resolved upstream steps is already sample_collapsed.
    # Collapse is contagious: no re-fan-out is supported.
    steps = parsed.steps
    fan_in_selectors = parsed.fan_in_selectors
    if fan_in_selectors:
        sorted_steps = topo_sort_steps(steps)
        step_by_nid: dict[str, StepDef] = {s.node_id: s for s in steps}
        # A step's node_id is its document id, so the parse stage's
        # direct-selector map is already keyed by it.
        direct_fan_in_nid = parsed.fan_in_direct_upstream

        for step in sorted_steps:
            if step.node_id in direct_fan_in_nid:
                sel_raw, target_slot = direct_fan_in_nid[step.node_id]
                step.sample_collapsed = True
                step.collapsed_samples = list(fan_in_selectors[sel_raw])
                # Record the fan-in slot on step.inputs so _input_path emits
                # sentinels under this key and _generate_rule passes
                # --ref-input <slot>=<path> in the shell command.
                step.inputs.setdefault(target_slot, [])
                continue
            # Inherit from any upstream step that is already collapsed
            for up_nid in step.depends_on:
                up = step_by_nid.get(up_nid)
                if up is not None and up.sample_collapsed:
                    step.sample_collapsed = True
                    step.collapsed_samples = list(up.collapsed_samples)
                    break

        # A collapsed step consuming a per-sample method step's outputs is
        # a shape the engine cannot schedule: collapse is decided per node,
        # so the consumer would run once at COLLAPSED_SAMPLE while its
        # upstream runs once per sample, and the generated rule's input
        # would carry a {sample} wildcard its output cannot bind. Bundling
        # an upstream method's per-sample outputs is not supported, so the
        # document is rejected here -- the one place every consumer
        # (generator, cancelled-rows walk, harness) loads it.
        for step in sorted_steps:
            if not step.sample_collapsed:
                continue
            per_sample_upstreams = [
                up for up in step.depends_on
                if up in step_by_nid and not step_by_nid[up].sample_collapsed
            ]
            if per_sample_upstreams:
                raise ValueError(refusal_about(
                    step.node_id,
                    "is sample-collapsed (it consumes a fan-in input_selector, "
                    "directly or through a collapsed upstream) but also "
                    "consumes the per-sample outputs of upstream method "
                    "step(s) [", *mention_list(per_sample_upstreams, quoted=True),
                    "]: a collapsed step cannot "
                    f"consume per-sample outputs of an upstream method step. "
                    f"Collapse is decided per node, so this node would run "
                    f"once at sample '{COLLAPSED_SAMPLE}' while its upstream "
                    f"runs once per sample. Bundling an upstream method's "
                    f"per-sample outputs is not supported; feed the fan-in "
                    f"selector and the per-sample chain into separate nodes.",
                    noun="Method node", method=f"method={step.method_name}",
                    as_subject=True))


# =============================================================================
# The load
# =============================================================================

@task(purpose="Parse a pipeline document into a PipelineDef for execution, on "
              "values alone: the document, the contract map and the "
              "referenced runs' outputs are handed in")
def load_pipeline(
    document: dict,
    *,
    contract_map: dict,
    reference_outputs: dict[str, dict],
) -> PipelineDef:
    """Parse a pipeline document into a PipelineDef.

    Args:
        document: The pipeline document (the caller reads the file).
        contract_map: Registration's contract map, ``{"<module>.<method>":
            {"input_slots", "output_slots", ...}}``; the single-input rule
            reads each node's declared inputs from it; ``{}`` skips it.
        reference_outputs: The referenced runs' resolved outputs,
            ``{node id: {"output_paths", "sample", "method", "malformed"}}``
            (what ``wfc.storage.resolve_run_reference_outputs``
            returns); a reference with no resolved outputs cannot serve
            its links.

    Returns:
        A ``PipelineDef`` ready for ``generate_snakefile()``.

    Raises:
        KeyError: If required fields are missing.
        ValueError: If the graph contains cycles or dangling references,
            a method node is an invalid root, a node declares no env, a
            collapsed step consumes a per-sample method step's outputs, or
            the document resolves to zero samples.
    """
    口 = Step(step_num=1, name="Name every link end by its slot",
             purpose="A link's sourceHandle and targetHandle are read as its "
                     "source_slot and target_slot, so every stage below reads "
                     "the slot keys alone")
    document = links_named_by_slot(document)

    口 = AutoStep(step_num=2, name="Parse the document")
    parsed = parse_document(document, contract_map)

    口 = AutoStep(step_num=3, name="Bind references")
    bind_references(parsed, reference_outputs, contract_map)

    口 = AutoStep(step_num=4, name="Order and legality")
    check_legality(parsed, contract_map)

    口 = AutoStep(step_num=5, name="Propagate sample collapse; reject a collapsed step over per-sample outputs")
    propagate_collapse(parsed)

    口 = Step(step_num=6, name="Refuse zero samples; assemble the definition",
             purpose="A pipeline with method steps but no samples would be a "
                     "zero-job DAG that silently exits 0 -- fail loudly")
    # Defensive: a pipeline with method steps but no samples produces a
    # zero-job Snakemake DAG that silently exits 0. That happens when a
    # run_reference is the sole root and its Run.sample can't be
    # resolved. Fail loudly instead of letting the pipeline "succeed"
    # with zero runs and no outputs.
    if parsed.steps and not parsed.samples:
        raise ValueError(
            "Pipeline has method nodes but resolves to zero samples. "
            "Add an input_selector, or ensure every run_reference's "
            "referenced Run has a sample in the database."
        )

    return PipelineDef(
        steps=parsed.steps,
        samples=parsed.samples,
        param_sets=parsed.param_sets,
        explicit_combos=parsed.explicit_combos,
    )
