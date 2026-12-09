"""A sample's read copy: the one place a session or a reader reads a sample.

A pipeline's restored view of a sample (``.wfc/workspace/samples/<name>/``)
belongs to the pipelines holding it, and the end of the last one removes it.
A session, ``wfc cache pull --sample`` and the reader need a path that no
pipeline's end removes: the sample's read copy, Layout's
``sample_copy_path`` (``.wfc/runs/sample-copies/<hash>/<registered name>``),
under the project root, so a container's ``/work`` reaches it, and never
inside a directory entry's checkout folder.

:func:`sample_read_copy` builds it from a checked cache entry with Storage's
one view writer (``restore_from_cache``: a reflink or hardlink where the
filesystem allows, the hashing copy otherwise), read-only, and stamps it
beside itself (``sample_copy_stamp``). Registration and every restore build
it; only a cache prune removes it, with its entry; ``wfc verify`` checks it.
:func:`pull_samples` is ``wfc cache pull --sample``: every named sample's copy,
pulling its entry when it is only on the remote, before any path is given.
"""

from __future__ import annotations

import os
from pathlib import Path

from axiom_annotations import AutoStep, Step, task
from sqlmodel import select

from .. import layout
from ..persistence import Sample, get_session
from .cache import ChangedEntryError, restore_from_cache, sample_repair
from .integrity import check_entry, inputs_setting
from .resolve import KIND_SAMPLE, NotInCacheError, read_entry
from .restore import MalformedSampleRecordError, _is_bare_file_name, hold_sample


class UnknownSampleError(LookupError):
    """No sample of the given name is registered in the project."""


@task(purpose="Give a registered sample's read copy: keep a copy its stamp "
              "vouches for, else read the entry through the checked read "
              "(pulling only when the caller allows) and build the copy with "
              "the one view writer, read-only and stamped",
      inputs="the project root and the sample's name; its row (content hash, "
             "registered name, push status); the local cache; the DVC remote "
             "when pull is allowed",
      outputs="the copy's path, .wfc/runs/sample-copies/<hash>/<registered "
              "name>, read-only and stamped beside it; no row written")
def sample_read_copy(project_root: Path | str, name: str, *, pull: bool = False,
                     setting: str | None = None) -> Path:
    """Return a sample's read copy, building it from a checked cache entry when missing or changed.

    The copy keeps the sample's registered name, for a file sample and a
    directory sample alike, and is read-only (a file view, or the one
    checkout's read-only tree). A copy whose stamp still vouches for it is
    kept as it is. Anything else is rebuilt: the entry is read through
    ``read_entry`` (the shape check, the one integrity check, a pull when
    the entry is not local or changed and recorded pushed and ``pull`` is
    allowed), then ``restore_from_cache`` renames a view over the copy and
    stamps it only after it matches. The sample's lock (``hold_sample``) is
    held meanwhile, so the copy has one writer at a time; a caller must not
    hold it already.

    No pipeline's end removes the copy (it is not a pipeline's view); a
    cache prune removes it with its entry.

    Args:
        project_root: The project root.
        name: The sample's name.
        pull: Whether an entry recorded pushed but not local (or changed)
            is pulled from the remote.
        setting: ``[integrity] inputs``; the project's when None.

    Returns:
        The copy's absolute path.

    Raises:
        UnknownSampleError: No sample of that name is registered.
        ValueError: The row carries no content hash (a malformed record).
        MalformedSampleRecordError: The row's ``registered_path`` is not a
            bare file name.
        MalformedEntryError: The entry's address holds a directory tree.
        NotInCacheError: The entry is not local, or changed, and cannot be
            pulled (never pushed, or ``pull`` not allowed); or a member
            changed while the copy was built. The message names the
            sample, its hash and the repair.
        CheckoutFailedError: The entry is complete but could not be read.
    """
    口 = Step(step_num=1, name="Read the sample's row",
             purpose="An unknown name, a row with no content hash and a "
                     "registered_path that is not a bare name are refused")
    root = Path(project_root).resolve()
    with get_session() as session:
        row = session.exec(select(Sample).where(Sample.name == name)).first()
    if row is None:
        raise UnknownSampleError(f"sample '{name}' is not registered in {root}.")
    content_hash = row.content_hash
    if not content_hash:
        raise ValueError(
            f"sample '{name}' is a malformed record — its row carries no "
            f"content hash, so wfc cannot find its bytes in the cache. "
            f"{sample_repair(name)}")
    recorded = row.registered_path or ""
    if not _is_bare_file_name(recorded):
        raise MalformedSampleRecordError(name, recorded)
    copy = layout.sample_copy_path(root, content_hash, recorded)
    stamp = layout.sample_copy_stamp(root, content_hash, recorded)
    setting = setting if setting is not None else inputs_setting(root)

    with hold_sample(root, name):
        口 = Step(step_num=2, name="Keep an intact copy",
                 purpose="A copy the one integrity check finds intact (by its "
                         "stamp, or by a re-hash that then stamps it) is kept")
        if os.path.lexists(copy) and check_entry(
                copy, recorded_hash=content_hash, stamp=stamp,
                setting=setting).intact:
            return copy

        口 = Step(step_num=3, name="Read the entry, checked",
                 purpose="The checked read of a sample's entry: refuse a "
                         "malformed one, pull a pushed one only when allowed, "
                         "refuse one never pushed in Storage's words")
        read_entry(content_hash, KIND_SAMPLE, name=name, project_dir=root, pull=pull)

        口 = Step(step_num=4, name="Build and stamp the copy",
                 purpose="The one view writer renames a read-only view of the "
                         "entry over the copy and stamps it from what sits there",
                 critical="Never inside a directory entry's checkout folder: "
                          "the copy has its own Layout folder")
        try:
            built = restore_from_cache(content_hash, copy, root, stamp=stamp,
                                       setting=setting, check_dest=False)
        except ChangedEntryError as exc:
            raise NotInCacheError(
                f"sample '{name}' (content_hash={content_hash}): {exc}; its "
                f"read copy was not built. {sample_repair(name)}") from exc
        if not built:
            # read_entry found it local an instant ago: it went meanwhile.
            raise NotInCacheError(
                f"sample '{name}' (content_hash={content_hash}) left the local "
                f"cache while its read copy was built; ask again.")
    return copy


@task(purpose="Make each named sample local and give its read copy, pulling "
              "an entry recorded pushed; every copy is built before any is given",
      inputs="the project root and the sample names, in the order asked",
      outputs="list of (name, read copy path), one per distinct name",
      critical="all or nothing: the first refusal ends the call and no path "
               "is given")
def pull_samples(project_root: Path | str, names: list[str]) -> list[tuple[str, Path]]:
    """Return each sample's read copy, pulling its entry when it is only on the remote.

    This is ``wfc cache pull --sample``: :func:`sample_read_copy` with the pull
    allowed, for every name before any path is handed back, so a request
    holding one sample that cannot be made local answers with its refusal
    alone (export's rule: correct bytes or a clear error, never a partial
    answer). A name given twice is built once.

    Args:
        project_root: The project root.
        names: The sample names.

    Returns:
        ``(name, copy path)`` per distinct name, in the order asked.

    Raises:
        UnknownSampleError: A name is not registered.
        ValueError: A row is malformed (no content hash, or a
            ``registered_path`` that is not a bare name).
        ResolveOutputError: An entry is not local and cannot be pulled (never
            pushed, or changed and never pushed), or the pull did not bring
            it whole; the message is Storage's.
    """
    copies: list[tuple[str, Path]] = []
    for name in dict.fromkeys(names):
        口 = AutoStep(step_num=1.1, name="Build the sample's read copy, pulling")
        copy = sample_read_copy(project_root, name, pull=True)
        copies.append((name, copy))
    return copies
