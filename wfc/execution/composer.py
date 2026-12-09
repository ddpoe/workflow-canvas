"""The composer: a pipeline document to a ``PipelineDef``, with its reads done.

The one place on the execution path that fetches what the Graph unit's pure
load takes as values: the referenced runs' outputs and sample (Storage's
``resolve_run_reference_outputs``), the contract map for the load's
single-input rule (Registration's ``load_contract_map``) and, once the load
has derived the sample list, the samples' content hashes (Registration's
``load_sample_hashes``) for the emitter's restore rule. The reads share one
session, opened after a connection probe: an unreachable database is one
typed failure before the launch (``DatabaseUnreachableError``), and a
failing query reports itself. A document Graph's load refuses is
``PipelineDocumentError``, the typed refusal the whole prepare-and-load
path raises.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from sqlalchemy.exc import InterfaceError, OperationalError

from .. import persistence
from ..graph import PipelineDef, load_pipeline, reference_nodes
from ..persistence import database_url, get_engine, get_session
from ..registration import load_contract_map, load_sample_hashes
from ..storage import resolve_run_reference_outputs


class DatabaseUnreachableError(persistence.DatabaseUnreachableError):
    """The project database could not be reached; the pipeline was not launched.

    Raised by the composer's connection probe before any of its reads, and
    so before ``prepare_launch``: nothing is frozen and no worker is started.
    Persistence's ``DatabaseUnreachableError`` with the launch's words: the
    message names the database with its password masked and says the
    pipeline was not launched. The driver's error is chained, never quoted.
    """

    def describe(self) -> str:
        """The message: the unreachable database, and that nothing launched.

        Returns:
            The sentence naming the database and the launch not made.
        """
        return (f"The project database is unreachable ({self.masked_url}); "
                "the pipeline was not launched.")


class PipelineDocumentError(ValueError):
    """A pipeline document the preparation or the load refuses; nothing was launched.

    Raised on the prepare-and-load path every run door shares: a pipeline
    file that is missing or is not a JSON object, a variable the document
    does not declare, a ``param_sets`` that is not a mapping, a method that
    is not registered, a validator refusal (``PipelineRefusedError``) and a
    refusal of Graph's load. The message names the node and the field where
    the refusal has one. A ``ValueError``, so a caller that catches
    ``ValueError`` keeps working.
    """


def document_error(exc: Exception) -> PipelineDocumentError:
    """The typed refusal for an error the preparation or the load raised.

    Args:
        exc: The ``ValueError`` or ``KeyError`` raised; a ``KeyError``'s
            message is its first argument, unquoted.

    Returns:
        A ``PipelineDocumentError`` with the same words; ``exc`` itself when
        it already is one.
    """
    if isinstance(exc, PipelineDocumentError):
        return exc
    if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str):
        return PipelineDocumentError(exc.args[0])
    return PipelineDocumentError(str(exc))


class LoadedPipeline(NamedTuple):
    """What the composer returns: the pipeline and its samples' content hashes.

    Attributes:
        pipeline: The ``PipelineDef`` the Graph load derives.
        sample_hashes: Sample name to content hash, for the pipeline's
            samples that are registered with a hash; the rest are absent.
    """

    pipeline: PipelineDef
    sample_hashes: dict[str, str]


@contextmanager
def _composer_session():
    """One session for the composer's reads, opened after a connection probe.

    A session is lazy, so the probe connects once first: a database that
    cannot be reached raises ``DatabaseUnreachableError`` here, before any
    read. Inside the session a query that fails propagates as itself.

    Yields:
        An open session on the process engine.

    Raises:
        DatabaseUnreachableError: When the engine cannot be built or the
            database cannot be connected to.
    """
    try:
        engine = get_engine()
        with engine.connect():
            pass
    except persistence.DatabaseUnreachableError as exc:
        raise DatabaseUnreachableError(database_url()) from exc.__cause__
    except (InterfaceError, OperationalError) as exc:
        raise DatabaseUnreachableError(database_url()) from exc
    with get_session() as session:
        yield session


def load_pipeline_from_document(document: dict) -> LoadedPipeline:
    """Load a pipeline document through the Graph package, fetching for it.

    The one place on the execution path that fetches what the pure load
    takes as values: the referenced runs' outputs and sample
    (``wfc.storage.resolve_run_reference_outputs``), the contract map for
    the load's single-input rule (``wfc.registration.load_contract_map``)
    and, once the load has derived the sample list, the samples' content
    hashes (``wfc.registration.load_sample_hashes``) for the emitter's
    restore rule. The reads share one session, opened after a connection
    probe, so an unreachable database is one failure before the launch and
    a failing query reports itself.

    Args:
        document: The pipeline document, already substituted.

    Returns:
        The ``PipelineDef`` the Graph load derives, with its sample hashes.

    Raises:
        DatabaseUnreachableError: When the database cannot be reached; no
            read has run.
        PipelineDocumentError: Graph's load refuses the document (its
            ``ValueError`` or ``KeyError``, in the same words).
    """
    with _composer_session() as session:
        refs = resolve_run_reference_outputs(reference_nodes(document), session)
        contract_map = load_contract_map(session)
        try:
            pipeline = load_pipeline(document, contract_map=contract_map,
                                     reference_outputs=refs)
        except (ValueError, KeyError) as exc:
            raise document_error(exc) from exc
        sample_hashes = load_sample_hashes(pipeline.samples, session)
    return LoadedPipeline(pipeline, sample_hashes)


def load_pipeline_from_path(path: Path) -> PipelineDef:
    """Read a pipeline document from ``path`` and load it.

    For the callers that need the pipeline only (the cancelled-row walk, the
    harness's expansion rung); the sample hashes are read and dropped.

    Args:
        path: Path to the JSON config file.

    Returns:
        The ``PipelineDef`` the Graph load derives.

    Raises:
        FileNotFoundError: If the config file does not exist.
        DatabaseUnreachableError: When the database cannot be reached.
    """
    return load_pipeline_from_document(json.loads(Path(path).read_text())).pipeline
