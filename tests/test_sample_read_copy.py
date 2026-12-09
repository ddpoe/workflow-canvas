"""A sample's read copy: the path a session and the reader read, which no pipeline's end removes.

Registration and every restore build it at Layout's
``.wfc/runs/sample-copies/<hash>/<registered name>``, read-only and stamped,
from a checked cache entry. A pipeline's end leaves it; a cache prune removes
it with its entry; ``wfc verify`` finds it changed and ``--repair`` rebuilds
it. Every project state is built through production paths; the declared
deviations are named where they occur.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from axiom_annotations import Step, workflow
from sqlmodel import select

from wfc import layout
from wfc.persistence import Sample, get_session

DIR_FILES = {"a.csv": b"a\n", "sub/b.csv": b"b\n"}


def _row(name: str) -> Sample:
    with get_session() as session:
        return session.exec(select(Sample).where(Sample.name == name)).one()


def _tree(path: Path) -> dict[str, bytes]:
    return {p.relative_to(path).as_posix(): p.read_bytes()
            for p in sorted(path.rglob("*")) if p.is_file()}


def _register(project: Path, name: str, *, file_name: str | None = None,
              data: bytes | None = None, tree: dict[str, bytes] | None = None) -> Sample:
    """Register a file sample (``data``) or a directory sample (``tree``) through production."""
    from wfc.registration import register_sample

    sources = project.parent / f"{project.name}-sources"
    sources.mkdir(exist_ok=True)
    src = sources / (file_name or name)
    if tree is None:
        src.write_bytes(data if data is not None else f"id,value\n1,{name}\n".encode())
    else:
        for rel, body in tree.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_bytes(body)
    register_sample(name, src, project_root=project)
    return _row(name)


def _copy_of(project: Path, row: Sample) -> Path:
    return layout.sample_copy_path(project, row.content_hash, row.registered_path)


def _replace_view(path: Path, data: bytes) -> None:
    """Save other bytes at a view's path as a new file, never writing into the view."""
    from wfc.storage import links
    from wfc.storage.cache import open_dirs

    open_dirs(path.parent)
    tmp = path.with_name(path.name + ".edited")
    tmp.write_bytes(data)
    links.replace_over(tmp, path)


@workflow(
    purpose="registration leaves a read copy of a file sample and of a "
            "directory sample under the project root, each keeping the "
            "sample's registered name, read-only, stamped, and outside the "
            "directory entry's checkout folder, whose own stamp still vouches",
    inputs="a file sample 'counts.csv' and a directory sample 'plate.zarr' "
           "registered through production",
    outputs="sample_read_copy hands back the copy registration made, the "
            "registered bytes under the registered name",
)
def test_registration_leaves_a_read_only_copy_under_the_registered_name(tmp_project):
    from wfc.storage import check_entry, local_path, sample_read_copy

    口 = Step(step_num=1, name="Register a file and a directory sample",
             purpose="Production registration builds each read copy")
    f_row = _register(tmp_project, "F1", file_name="counts.csv", data=b"id,v\n1,F\n")
    d_row = _register(tmp_project, "D1", file_name="plate.zarr", tree=DIR_FILES)

    口 = Step(step_num=2, name="The file sample's copy",
             purpose="Registered name, registered bytes, read-only, stamped, "
                     "under the project root")
    f_copy = _copy_of(tmp_project, f_row)
    assert f_copy.name == "counts.csv"
    assert f_copy.read_bytes() == b"id,v\n1,F\n"
    assert not os.access(f_copy, os.W_OK), "the read copy is read-only"
    assert f_copy.resolve().is_relative_to(tmp_project.resolve())
    assert layout.sample_copy_stamp(tmp_project, f_row.content_hash, "counts.csv").is_file()
    assert sample_read_copy(tmp_project, "F1") == f_copy

    口 = Step(step_num=3, name="The directory sample's copy",
             purpose="A tree under the registered name, every file read-only, "
                     "never inside the entry's checkout folder")
    d_copy = _copy_of(tmp_project, d_row)
    assert d_copy.name == "plate.zarr" and d_copy.is_dir()
    assert _tree(d_copy) == DIR_FILES
    assert all(not os.access(p, os.W_OK) for p in d_copy.rglob("*") if p.is_file())
    assert not d_copy.resolve().is_relative_to(layout.checkouts_dir(tmp_project).resolve())
    assert sample_read_copy(tmp_project, "D1") == d_copy
    checkout = local_path(tmp_project, d_row.content_hash)
    assert check_entry(checkout, recorded_hash=d_row.content_hash,
                       stamp=layout.checkout_stamp(tmp_project, d_row.content_hash),
                       setting="hash").intact, "the checkout still holds exactly its files"


@workflow(
    purpose="the end of a pipeline that restored a sample removes its "
            "restored view and leaves the sample's read copy whole (D-570)",
    inputs="a file sample and a directory sample registered, then restored "
           "by pipeline p1 through the restore rule's body",
    outputs="end_pipeline_samples removes both workspace views; both read "
            "copies still hold the registered bytes",
)
def test_a_read_copy_outlives_the_end_of_a_pipeline(tmp_project, monkeypatch):
    from wfc.storage import end_pipeline_samples, restore_sample

    monkeypatch.delenv("WFC_PIPELINE_ID", raising=False)
    口 = Step(step_num=1, name="Pipeline p1 restores both samples",
             purpose="Production registration, then the restore rule's body")
    f_row = _register(tmp_project, "F1")
    d_row = _register(tmp_project, "D1", tree=DIR_FILES)
    restore_sample("F1", project_root=tmp_project, pipeline_id="p1")
    restore_sample("D1", project_root=tmp_project, pipeline_id="p1")

    口 = Step(step_num=2, name="Pipeline p1 ends",
             purpose="Its views go; the read copies stay")
    assert end_pipeline_samples(tmp_project, "p1") == ["D1", "F1"]
    assert not layout.sample_dir(tmp_project, "F1").exists()
    assert _copy_of(tmp_project, f_row).read_bytes() == b"id,value\n1,F1\n"
    assert _tree(_copy_of(tmp_project, d_row)) == DIR_FILES


@workflow(
    purpose="a cache prune that removes a pushed sample's entry lists its "
            "read copy in the dry run and removes the copy and its stamp with "
            "the entry",
    inputs="a file sample registered and pushed to the project's archive",
    outputs="the dry run names the copy's folder and removes nothing; the "
            "prune removes the entry, the copy and its stamp",
)
def test_a_prune_removes_the_read_copy_with_its_entry(tmp_project, capsys):
    from wfc.persistence import PushStatus
    from wfc.storage.prune import cache_prune, prune_dvc_cache

    口 = Step(step_num=1, name="Register and push a sample",
             purpose="Registration pushes to the project's archive")
    row = _register(tmp_project, "F1")
    assert row.push_status == PushStatus.pushed.value
    copy = _copy_of(tmp_project, row)
    folder = layout.sample_copy_dir(tmp_project, row.content_hash)

    口 = Step(step_num=2, name="Dry-run the prune",
             purpose="The copy's folder is listed with the views; nothing goes")
    capsys.readouterr()
    assert cache_prune(include_local=True, dry_run=True) == 0
    out = capsys.readouterr().out
    views = out.split("Views removed with them", 1)[1]
    assert str(folder) in views, out
    assert copy.is_file()

    口 = Step(step_num=3, name="Prune",
             purpose="The entry, its read copy and the copy's stamp go")
    prune_dvc_cache(tmp_project)
    assert not layout.dvc_cache_entry(tmp_project, row.content_hash).exists()
    assert not copy.exists() and not folder.exists()
    assert not layout.sample_copy_stamp(tmp_project, row.content_hash,
                                        row.registered_path).exists()


def test_a_restore_builds_a_missing_read_copy(tmp_project, monkeypatch):
    """A restore whose view is still intact builds the sample's read copy
    when the copy is missing."""
    from wfc.storage import remove_view, restore_sample

    monkeypatch.delenv("WFC_PIPELINE_ID", raising=False)
    row = _register(tmp_project, "F1")
    restore_sample("F1", project_root=tmp_project, pipeline_id="p1")
    copy = _copy_of(tmp_project, row)
    remove_view(copy)
    assert not copy.exists()

    restore_sample("F1", project_root=tmp_project, pipeline_id="p1")
    assert copy.read_bytes() == b"id,value\n1,F1\n"
    assert not os.access(copy, os.W_OK), "the rebuilt copy is read-only"


@workflow(
    purpose="wfc verify finds a sample's read copy that is not what wfc "
            "registered, and --repair rebuilds it from its checked entry",
    inputs="a file sample registered; other bytes saved at its read copy's "
           "path as a new file (the cache entry untouched)",
    outputs="verify lists the read copy under samples; --repair rebuilds it "
            "and a second verify is clean",
)
def test_verify_finds_a_changed_read_copy_and_repair_rebuilds_it(tmp_project, capsys):
    from wfc.cli import cli_main

    口 = Step(step_num=1, name="Change the read copy",
             purpose="Declared deviation: other bytes saved at its path, as an "
                     "editor that saves by rename does")
    row = _register(tmp_project, "F1")
    copy = _copy_of(tmp_project, row)
    genuine = copy.read_bytes()
    _replace_view(copy, b"id,value\n1,TAMPERED\n")

    口 = Step(step_num=2, name="Verify",
             purpose="The read copy is listed under samples")
    capsys.readouterr()
    assert cli_main(["verify", "--json"]) != 0
    report = json.loads(capsys.readouterr().out)
    subjects = [p["subject"] for p in report["problems"]["samples"]]
    assert subjects == ["sample 'F1' read copy"], report

    口 = Step(step_num=3, name="Repair",
             purpose="The copy is rebuilt from its entry; verify is clean after")
    assert cli_main(["verify", "--repair"]) == 0, capsys.readouterr().out
    assert copy.read_bytes() == genuine
    assert not os.access(copy, os.W_OK)
    capsys.readouterr()
    assert cli_main(["verify"]) == 0, capsys.readouterr().out


def test_a_read_copy_that_cannot_be_rebuilt_is_listed_and_verify_goes_on(
        tmp_project, capsys):
    """--repair meets an error writing one sample's read copy: that copy is
    listed with the error, and the next sample's copy is still rebuilt."""
    from wfc.cli import cli_main

    rows = [_register(tmp_project, name) for name in ("F1", "F2")]
    for row in rows:
        _replace_view(_copy_of(tmp_project, row), b"id,value\n1,TAMPERED\n")
    # Declared deviation: a folder saved where F1's copy keeps its stamp, so
    # the rebuild's first write (dropping the old stamp) fails there, as a
    # held file or a full disk makes a write fail.
    stamp = layout.sample_copy_stamp(tmp_project, rows[0].content_hash,
                                     rows[0].registered_path)
    os.chmod(stamp, 0o644)
    stamp.unlink()
    stamp.mkdir()
    (stamp / "notes.txt").write_text("mine\n", encoding="utf-8")
    capsys.readouterr()
    assert cli_main(["verify", "--repair", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    (problem,) = report["problems"]["samples"]
    assert problem["subject"] == "sample 'F1' read copy"
    assert problem["action"].startswith("It cannot be rebuilt: ")
    assert (stamp / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert [p["subject"] for p in report["repaired"]["samples"]] == ["sample 'F2' read copy"]
    assert _copy_of(tmp_project, rows[1]).read_bytes() == b"id,value\n1,F2\n"


@workflow(
    purpose="building a read copy is idempotent: an intact copy is kept as it "
            "is, a missing one is rebuilt from its entry, and an entry neither "
            "local nor ever pushed is refused in Storage's words",
    inputs="a file sample registered inside a pipeline, so its push is left "
           "pending and it is never pushed",
    outputs="a second build keeps the same file; a removed copy comes back; "
            "with the copy and the entry gone the build refuses naming the "
            "sample and its re-registration",
)
def test_building_a_read_copy_is_idempotent_and_refuses_a_lost_entry(tmp_project, monkeypatch):
    from wfc.persistence import PushStatus
    from wfc.storage import NotInCacheError, links, remove_view, sample_read_copy

    口 = Step(step_num=1, name="Register a sample that is never pushed",
             purpose="A registration inside a pipeline leaves its push to the "
                     "push worker, which never runs here")
    monkeypatch.setenv("WFC_PIPELINE_ID", "p0")
    row = _register(tmp_project, "F1")
    monkeypatch.delenv("WFC_PIPELINE_ID")
    assert row.push_status != PushStatus.pushed.value
    copy = _copy_of(tmp_project, row)
    stamp = layout.sample_copy_stamp(tmp_project, row.content_hash, row.registered_path)
    before = (copy.stat().st_ino, copy.stat().st_mtime_ns, stamp.read_bytes())

    口 = Step(step_num=2, name="Build it again",
             purpose="The intact copy and its stamp are kept as they are")
    assert sample_read_copy(tmp_project, "F1") == copy
    assert (copy.stat().st_ino, copy.stat().st_mtime_ns, stamp.read_bytes()) == before

    口 = Step(step_num=3, name="Remove the copy, build again",
             purpose="A missing copy is rebuilt from the checked entry")
    remove_view(copy)
    assert sample_read_copy(tmp_project, "F1") == copy
    assert copy.read_bytes() == b"id,value\n1,F1\n"

    口 = Step(step_num=4, name="Lose the entry",
             purpose="Declared deviation: the copy and the cache object deleted; "
                      "the build refuses in Storage's words")
    remove_view(copy)
    links.delete_file(layout.dvc_cache_entry(tmp_project, row.content_hash))
    with pytest.raises(NotInCacheError) as refused:
        sample_read_copy(tmp_project, "F1", pull=True)
    message = str(refused.value)
    assert "sample 'F1'" in message and row.content_hash in message
    assert "wfc register-sample --name F1" in message
    assert not copy.exists()


def test_an_unknown_sample_has_no_read_copy(tmp_project):
    from wfc.storage import UnknownSampleError, sample_read_copy

    with pytest.raises(UnknownSampleError, match="'nope' is not registered"):
        sample_read_copy(tmp_project, "nope")
