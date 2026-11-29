"""Document preparation: the one path from a submitted document to a loadable one.

A pipeline document reaches the engine through three doors -- the canvas's
submission, ``wfc run-pipeline`` and the cache-status preview -- and all
three prepare it here, so a document the canvas runs is a document the CLI
runs and the preview predicts:

1. name every link end by its slot key (Graph's ``links_named_by_slot``):
   a link's ``sourceHandle`` and ``targetHandle`` become its
   ``source_slot`` and ``target_slot``, so the prepared document carries
   the slot keys alone; a link that names one end twice and differently
   is refused (Graph's ``link_name_errors``);
2. substitute the document's ``{$var}`` references through Graph's
   ``resolve_variables``, so everything after sees literals;
3. validate it through ``validation.refuse_invalid`` (unknown keys, each
   method node's params and each of its ``param_sets`` variants against
   its version's contract), refusing it before anything else reads it;
4. enrich it against the registered contract map (each method node's
   version, slot filenames, slot types and env) through the Contracts
   unit's pure ``enrich_pipeline``; an already enriched document keeps its
   slots and only has its versions resolved (``resolve_versions``);
5. name the input every link into a method node feeds (Graph's
   ``link_inputs``): a link that names no slot gains the name of the one
   input its node's version declares, so every later reader of the
   document reads a named input; a link that names no slot into a method
   that does not declare exactly one input is refused first (Graph's
   ``nameless_link_errors``);
6. normalize every method node's ``int`` and ``float`` params, and those
   of each of its ``param_sets`` variants, by its version's contract (Contracts' ``normalize_document_params``), so
   ``1.0`` and ``1`` for an ``int`` param, or ``1`` and ``1.0`` for a
   ``float`` one, are one value under one cache key;
7. fill every parameter a method node, or one of its ``param_sets``
   variants, leaves out with the declared default of the version the node
   runs (Contracts' ``fill_document_defaults``), so a step that leaves a
   parameter out and one that writes its default are one params dict and
   one cache key, and the run records every value it ran with. A value the
   document writes, ``null`` included, is kept.

Validation sees the document as written. The fill adds only usable
defaults (non-null, and not ``""`` for a required parameter); a default
that breaks its own type or constraints is refused at registration.

Every prepared document carries a ``version`` on every method node: a pin
is kept, an unpinned node gains its method's newest version. The frozen
``pipeline.json`` both paths write is the prepared document, so it records
what each node ran, and a node whose method is not registered is refused by
name. A document is already enriched when every method node carries its
``slot_outputs`` -- the frozen ``pipeline.json`` the canvas writes is.

Every refusal on this path is a ``PipelineDocumentError`` naming the node
and the field where it has one: a pipeline file that is missing or is not a
JSON object (``read_pipeline_document``), an undeclared variable or a
``param_sets`` that is not a mapping (``substitute_variables``), the
validator's refusals (``PipelineRefusedError``, a subclass) and a method
that is not registered.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from axiom_annotations import AutoStep, Step, task

from ..contracts import (
    MethodNotFoundError,
    enrich_pipeline,
    fill_document_defaults,
    normalize_document_params,
    resolve_versions,
)
from ..graph import (
    UnknownVariableError,
    link_inputs,
    link_name_errors,
    links_named_by_slot,
    nameless_link_errors,
    resolve_variables,
)
from ..registration import (
    MalformedMethodRecordError,
    load_contract_map,
    version_contracts,
)
from .composer import PipelineDocumentError, _composer_session, document_error
from .validation import PipelineRefusedError, refuse_invalid

_SYSTEM_NODE_TYPES = ("input_selector", "run_reference")


def _method_nodes(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """A document's method nodes, in document order."""
    return [
        n for n in document.get("nodes", [])
        if (n.get("type") or "method") not in _SYSTEM_NODE_TYPES
    ]


def is_enriched(document: Mapping[str, Any]) -> bool:
    """Whether every method node of a document already carries its slot map.

    Args:
        document: A pipeline document.

    Returns:
        True when the document has method nodes and each has
        ``slot_outputs``; False for a sparse (canvas-form) document.
    """
    method_nodes = _method_nodes(document)
    return bool(method_nodes) and all("slot_outputs" in n for n in method_nodes)


_ENRICHED_KEYS = ("slot_outputs", "slot_types", "env")


@task(purpose="Read a pipeline file into a document, refusing a file that is "
              "missing, is not JSON or is not a JSON object with one typed "
              "refusal naming the file",
      inputs="The pipeline file's path",
      outputs="The document, or PipelineDocumentError")
def read_pipeline_document(path: str | Path) -> dict[str, Any]:
    """Read a pipeline file into a document.

    Args:
        path: The pipeline JSON file.

    Returns:
        The document it holds.

    Raises:
        PipelineDocumentError: The file is missing or cannot be read, is
            not UTF-8 JSON (the message names the line and column), or holds
            something other than a JSON object.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise PipelineDocumentError(f"Pipeline file not found: {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise PipelineDocumentError(
            f"Pipeline file {path} cannot be read: {exc}") from exc
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PipelineDocumentError(
            f"Pipeline file {path} is not valid JSON: {exc.msg} (line "
            f"{exc.lineno}, column {exc.colno})") from exc
    if not isinstance(document, dict):
        raise PipelineDocumentError(
            f"Pipeline file {path} must hold a JSON object, got "
            f"{type(document).__name__}")
    return document


@task(purpose="Resolve a document's {$var} refs to literals so everything "
              "after sees only literals; an undeclared variable or an "
              "unreadable variables or param_sets block is one typed refusal",
      inputs="A pipeline document as submitted",
      outputs="The substituted document, or PipelineDocumentError",
      critical="The same words at the verdict and the run path")
def substitute_variables(document: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve a document's ``{$var}`` refs to literals, refusing in one typed error.

    Args:
        document: The document as submitted.

    Returns:
        The document with every ref replaced by its variable's value.

    Raises:
        PipelineDocumentError: A ref names a variable the ``variables``
            block does not declare, or the variables (or a top-level
            ``param_sets`` that is not a mapping) cannot be resolved.
    """
    try:
        return resolve_variables(dict(document))
    except UnknownVariableError as exc:
        raise PipelineDocumentError(
            f"Unknown pipeline variable: '{exc.name}' -- the document's "
            f"'variables' block declares no such name") from exc
    except ValueError as exc:
        raise document_error(exc) from exc


def read_contract_map() -> dict:
    """The registered contract map, read in one composer session.

    Raises:
        DatabaseUnreachableError: The database cannot be reached.
    """
    with _composer_session() as session:
        return load_contract_map(session)


@task(purpose="Name every link end of a document by its slot key, refusing "
              "a link that names one end twice and differently",
      inputs="A pipeline document as submitted",
      outputs="The document, its links carrying source_slot and target_slot "
              "and no handle key, or PipelineRefusedError",
      critical="A document already named by slot comes back equal")
def name_link_ends(document: Mapping[str, Any]) -> dict[str, Any]:
    """Name every link end by its slot key, refusing a contradicted end.

    Graph's ``links_named_by_slot`` reads a link's ``sourceHandle`` and
    ``targetHandle`` as its ``source_slot`` and ``target_slot``; a link
    that gives both names of one end with different values is refused in
    Graph's words (``link_name_errors``).

    Args:
        document: The document as submitted.

    Returns:
        The document with no handle key on any link; the input is not
        mutated.

    Raises:
        PipelineRefusedError: A link names one end twice and differently;
            carries one refusal per such end.
    """
    named = links_named_by_slot(document)
    refusals = link_name_errors(named.get("links") or [])
    if refusals:
        raise PipelineRefusedError(refusals)
    return named


def enrich_document(document: Mapping[str, Any],
                    contract_map: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Enrich a document against the registered contract map.

    The document's link ends are named by slot first (``name_link_ends``),
    so enrichment is handed slot keys. The contract fills what the document does not say: a node's own
    ``slot_outputs``, ``slot_types`` or ``env`` wins over the
    contract's, and a node's or link's other fields are kept, so a
    hand-written document that already names them loads as it did. Every
    method node gains the version it runs (its pin, else the newest).

    Args:
        document: The substituted document, as plain dicts.
        contract_map: The registered contract map; read from the database
            when omitted.

    Returns:
        The canonical pipeline document the engine's loader expects.

    Raises:
        DatabaseUnreachableError: The database cannot be reached; the
            composer's own connection probe raises it before the read, so
            preparation reports it exactly as the load does.
        MethodNotFoundError: A method node names a method that is not
            registered (a ``ValueError``).
        PipelineRefusedError: A link names one end twice and differently.
        ValueError: A registered method's stored output slot type is unusable.
    """
    if contract_map is None:
        contract_map = read_contract_map()
    document = name_link_ends(document)
    enriched = enrich_pipeline(document, contract_map)
    nodes = []
    for original, filled in zip(document.get("nodes", []), enriched["nodes"]):
        own = {k: original[k] for k in _ENRICHED_KEYS
               if original.get(k) is not None}
        nodes.append({**original, **filled, **own})
    links = []
    for original, filled in zip(document.get("links", []), enriched["links"]):
        links.append({**original, **filled})
    return {**enriched, "nodes": nodes, "links": links}


@task(purpose="Write on every link into a method node the name of the input "
              "it feeds, so a link that named no slot is explicit in the "
              "prepared document; a link that names no slot into a method "
              "that does not declare exactly one input is refused",
      inputs="A document whose method nodes carry their versions, and the "
             "registered contract map",
      outputs="The document, each such link carrying target_slot, or "
              "PipelineRefusedError",
      critical="A link that names its slot keeps the name it has; no name "
               "is ever written for a refused link")
def name_link_inputs(document: Mapping[str, Any],
                     contract_map: Mapping[str, Any]) -> dict[str, Any]:
    """Name the input each link into a method node feeds.

    Graph's ``link_inputs`` answers the input per link, against the contract
    of the version the target node runs; the answer is written as the link's
    ``target_slot``. A link that already carries that ``target_slot`` is
    returned as it is, so a document whose links name their slots, and a
    prepared one, come back unchanged. Graph's nameless-link rule runs
    first, so a link that names no slot is only ever given the name of its
    method's one declared input.

    Args:
        document: The enriched or version-resolved document.
        contract_map: The registered contract map.

    Returns:
        The document with the named links; the input is not mutated.

    Raises:
        PipelineRefusedError: A link names no slot and its target method
            does not declare exactly one input; carries one refusal per
            such link.
    """
    nodes = list(document.get("nodes") or [])
    links = list(document.get("links") or [])
    refusals = nameless_link_errors(nodes, links, dict(contract_map))
    if refusals:
        raise PipelineRefusedError(refusals)
    named = []
    for link, slot in zip(links, link_inputs(nodes, links, contract_map)):
        if slot is not None and link.get("target_slot") != slot:
            link = {**link, "target_slot": slot}
        named.append(link)
    return {**document, "links": named}


@task(purpose="Prepare a pipeline document for the load: name every link end "
              "by its slot key, substitute its variables, "
              "validate it, then enrich a sparse document against the registered "
              "contract map, resolve every method node's version, name the "
              "input every link into a method node feeds, normalize "
              "its int and float params and fill every declared default it "
              "leaves out -- the one preparation the canvas, run-pipeline and "
              "the cache preview share",
      inputs="A pipeline document, sparse (canvas form) or already enriched",
      outputs="The substituted, enriched document the composer loads, with a "
              "version on every method node, every link end named by its "
              "slot key and no handle key, the fed input named on every "
              "link into a method node, and params that are normalized "
              "and carry every declared default",
      critical="Validation sees the document as written; the fill runs after "
               "it and keeps every value the document writes, null included; "
               "a link that names its slot keeps it; "
               "preparing a prepared document changes nothing")
def prepare_document(document: Mapping[str, Any]) -> dict[str, Any]:
    """Name link ends, substitute, validate, enrich, pin, name, normalize and fill a pipeline document.

    Step 1 names every link end by its slot key (``name_link_ends``), so a
    document that spells them ``sourceHandle`` and ``targetHandle`` and one
    that spells them ``source_slot`` and ``target_slot`` prepare to the same
    document, and the prepared one carries no handle key.
    Step 6 writes, on every link into a method node, the name of the input
    it feeds (``name_link_inputs``), on both document forms: the readers of
    the prepared document that hold no contract then read a named input.
    Step 7 gives every ``int`` and ``float`` parameter value its declared
    type's form by the contract of the version its node runs (an ``int``
    param's ``1.0`` becomes ``1``, a ``float`` param's ``1`` becomes
    ``1.0``), on both document forms. Step 8 then adds, for every parameter
    a method node or one of its ``param_sets`` variants leaves out, the
    default its version declares. So the frozen ``pipeline.json``, the cache
    key, the run row and the script see one params dict: one spelling of
    each value, and every value the step runs with.

    Args:
        document: The document as submitted.

    Returns:
        The prepared document: every method node carries ``version`` and
        its params in their declared types' form, with every declared
        default its version has filled in, and every link into a method
        node carries ``target_slot``.

    Raises:
        DatabaseUnreachableError: The contract map is needed and the
            database cannot be reached; nothing was launched.
        PipelineRefusedError: A link names one end twice and differently,
            a link names no slot into a method that does not declare
            exactly one input, or the validator refuses the substituted
            document (an unknown key, or a parameter its version's contract
            does not accept); carries every refusal (a
            ``PipelineDocumentError``).
        PipelineDocumentError: The document names a variable its
            ``variables`` block does not declare, its variables or its
            ``param_sets`` cannot be read, a method node names a method
            that is not registered (whatever ``env`` it carries) or whose
            record names no version, or a stored output slot type is
            unusable; the message names the node where there is one.
    """
    口 = AutoStep(step_num=1, name="Name every link end by its slot")
    slot_named = name_link_ends(document)

    口 = AutoStep(step_num=2, name="Substitute variables")
    substituted = substitute_variables(slot_named)

    口 = AutoStep(step_num=3, name="Validate")
    refuse_invalid(substituted)

    口 = Step(step_num=4, name="Read the contract map",
             purpose="One read of every registered method version's contract, "
                     "for the enrichment and the version resolution below")
    contract_map = read_contract_map()

    口 = Step(step_num=5, name="Enrich a sparse document, or resolve an enriched one's versions",
             purpose="A sparse document gains each method node's version, slot "
                     "filenames, slot types and env; an already enriched one "
                     "keeps its slots and gains only the versions its nodes "
                     "leave unpinned",
             critical="Every returned method node carries a version, so the "
                      "frozen pipeline.json records what each node ran; a node "
                      "whose module.method is not registered is refused")
    try:
        try:
            if is_enriched(substituted):
                resolved = resolve_versions(substituted, contract_map)
            else:
                resolved = enrich_document(substituted, contract_map)
        except MethodNotFoundError as missing:
            _raise_malformed_record(missing)
            raise
    except (ValueError, KeyError) as exc:
        raise document_error(exc) from exc

    口 = AutoStep(step_num=6, name="Name every link's input")
    named = name_link_inputs(resolved, contract_map)

    口 = AutoStep(step_num=7, name="Normalize int and float params")
    normalized = normalize_document_params(named, contract_map)

    口 = AutoStep(step_num=8, name="Fill declared defaults")
    prepared = fill_document_defaults(normalized, contract_map)
    return prepared


def _raise_malformed_record(missing: MethodNotFoundError) -> None:
    """Re-raise a miss as its method's malformed-record refusal, when it is one.

    The contract map leaves out a registered method whose version list is
    missing or malformed; its node is then refused with Registration's own
    message (naming ``wfc register-method``), not called unregistered.

    Raises:
        MalformedMethodRecordError: The method is registered but its record
            names no version.
    """
    if not (missing.module and missing.method):
        return
    from sqlmodel import select

    from ..persistence import Method, Module

    with _composer_session() as session:
        row = session.exec(select(Method).join(Module).where(
            Module.name == missing.module, Method.name == missing.method)).first()
    if row is None:
        return  # not registered at all: the miss's own refusal stands
    try:
        version_contracts(missing.module, missing.method)
    except MalformedMethodRecordError:
        raise
    except Exception:  # an unregistered method: the miss's own refusal stands
        return


class ResolvedVersion(NamedTuple):
    """The version run-pipeline resolved for a node the document left unpinned.

    Attributes:
        node_id: The node's document id.
        module: The node's module.
        method: The node's method.
        label: The resolved version's label (``2`` for v2).
    """

    node_id: str
    module: str
    method: str
    label: int


def unpinned_resolutions(submitted: Mapping[str, Any],
                         prepared: Mapping[str, Any]) -> list[ResolvedVersion]:
    """The versions the preparation chose for the nodes a document left unpinned.

    Args:
        submitted: The document as submitted (before preparation).
        prepared: What ``prepare_document`` returned for it.

    Returns:
        One entry per method node of ``submitted`` with no ``version``, in
        document order, naming the label of the version it resolved. Empty
        (and no read) when every method node is pinned, as the canvas's
        frozen copy is.

    Raises:
        DatabaseUnreachableError: The database cannot be reached.
    """
    unpinned = [str(n.get("id")) for n in _method_nodes(submitted)
                if not n.get("version")]
    if not unpinned:
        return []
    by_id = {str(n.get("id")): n for n in _method_nodes(prepared)}
    contract_map = read_contract_map()
    out: list[ResolvedVersion] = []
    for node_id in unpinned:
        node = by_id.get(node_id)
        if node is None:
            continue
        module, method = node.get("module") or "", node.get("method") or ""
        entry = contract_map.get(f"{module}.{method}") or {}
        version = (entry.get("versions") or {}).get(node.get("version")) or {}
        if "label" in version:
            out.append(ResolvedVersion(node_id, module, method, version["label"]))
    return out


class FilledDefaults(NamedTuple):
    """The declared defaults one node, or one of its variants, runs.

    Attributes:
        node_id: The node's document id.
        module: The node's module.
        method: The node's method.
        variant: The ``param_sets`` variant's name, or ``None`` for the
            node's own params.
        values: Each parameter the submitted document left out and
            preparation filled, with its value, in the prepared order.
    """

    node_id: str
    module: str
    method: str
    variant: str | None
    values: dict[str, Any]


def _param_sets(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """A document's ``param_sets`` block, or an empty one."""
    param_sets = document.get("param_sets")
    return param_sets if isinstance(param_sets, Mapping) else {}


def _left_out(written: Any, prepared: Any) -> dict[str, Any]:
    """The keys of ``prepared`` that ``written`` lacks, with their values."""
    if not isinstance(prepared, Mapping):
        return {}
    written = written if isinstance(written, Mapping) else {}
    return {name: value for name, value in prepared.items() if name not in written}


def filled_defaults(submitted: Mapping[str, Any],
                    prepared: Mapping[str, Any]) -> list[FilledDefaults]:
    """The declared defaults preparation filled into a document, where they run.

    Compares the submitted document with what ``prepare_document`` returned,
    by key (variable substitution adds none): for each method node, the
    parameters present in the prepared params and absent from the submitted
    ones. Reads no contract.

    A node's own params run unless its ``param_sets`` table names every
    variant the pipeline runs (the engine runs a node's own params under a
    variant name its table lacks, and under ``default`` when it has no
    table), so a node whose own params never run gets no entry for them.
    Each of its variants that runs a default gets its own entry.

    Args:
        submitted: The document as submitted (before preparation).
        prepared: What ``prepare_document`` returned for it.

    Returns:
        One entry per node, and per variant, that runs at least one filled
        default, in document order (a node's own entry before its
        variants'). Empty for a document that was already filled, as the
        canvas's frozen copy is.
    """
    written_nodes = {str(n.get("id")): n for n in _method_nodes(submitted)}
    written_sets = _param_sets(submitted)
    prepared_sets = _param_sets(prepared)
    nodes = _method_nodes(prepared)
    axis: set[str] = set()
    for node in nodes:
        table = prepared_sets.get(str(node.get("id")))
        axis.update(table if isinstance(table, Mapping) else ("default",))
    axis = axis or {"default"}
    out: list[FilledDefaults] = []
    for node in nodes:
        node_id = str(node.get("id"))
        module, method = node.get("module") or "", node.get("method") or ""
        table = prepared_sets.get(node_id)
        if not isinstance(table, Mapping) or not axis <= set(table):
            values = _left_out((written_nodes.get(node_id) or {}).get("params"),
                               node.get("params"))
            if values:
                out.append(FilledDefaults(node_id, module, method, None, values))
        if not isinstance(table, Mapping):
            continue
        written_table = written_sets.get(node_id)
        written_table = written_table if isinstance(written_table, Mapping) else {}
        for variant, params in table.items():
            values = _left_out(written_table.get(variant), params)
            if values:
                out.append(FilledDefaults(node_id, module, method, str(variant), values))
    return out
