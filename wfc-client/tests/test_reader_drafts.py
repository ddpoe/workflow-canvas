"""Unit tests for the reader's drafts: read from their two files, never the database.

Pure stdlib; the records here are written by hand in the shape wfc writes.
The reader over a record wfc itself wrote, compared with wfc's own draft
lookup, is in the host suite (``tests/test_cli_try.py``).
"""

import json
import os
from pathlib import Path

import pytest
from axiom_annotations import workflow

from wfc_client import reader
from wfc_client.reader import ReaderError, connect

_VARS = ("WFC_PROJECT_ROOT", "WFC_CACHE_DIR", "WFC_RUN_DIR",
         "WFC_READER_URL", "WFC_READER_TOKEN")


def _project(tmp_path: Path, record, *, module="lab.img", method="seg") -> Path:
    """A project marker, a draft pointer, and ``record`` as its draft-run.json."""
    (tmp_path / ".wfc").mkdir(exist_ok=True)
    (tmp_path / ".wfc" / "wf-canvas.toml").write_text("")
    folder = tmp_path / ".wfc" / "runs" / "drafts" / module / method
    (folder / "seg" / "s1").mkdir(parents=True, exist_ok=True)
    (folder / "seg" / "s1" / "masks.txt").write_text("m\n")
    (folder / "draft.json").write_text(json.dumps({"module": module, "method": method}))
    if record is not None:
        text = record if isinstance(record, str) else json.dumps(record)
        (folder / "draft-run.json").write_text(text)
    return folder


def _record(**extra):
    step = {"node_id": "seg", "sample": "s1", "status": "completed",
            "params": {"k": 3}, "metrics": {"n": 7},
            "outputs": {"masks": "seg/s1/masks.txt"}}
    running = {"node_id": "seg", "sample": "s2", "status": "running", "outputs": {}}
    return {"module": "lab.img", "method": "seg", "pipeline_id": "p1",
            "pipeline_name": "try-seg", "started_at": "2026-12-03T10:00:00+00:00",
            "steps": {"seg": {"s1": step, "s2": running}}, **extra}


@pytest.fixture
def host(monkeypatch):
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)


@workflow(purpose="A draft's latest draft run reads as a table of its steps with "
                  "the string to copy, says only the latest try is kept, and "
                  "gives each step's params, metrics and absolute output paths")
def test_a_draft_reads_as_its_steps_with_absolute_outputs(tmp_path, host):
    folder = _project(tmp_path, _record(format=1))
    draft = connect(tmp_path).get_draft("lab.img.seg")
    shown = repr(draft)
    assert "Only the latest try" in shown and "draft:lab.img.seg/seg@s1" in shown
    assert "completed" in shown and "running" in shown and "masks" in shown
    assert "draft:lab.img.seg/seg@s1" in draft._repr_html_()
    first = draft.steps[0]
    assert (first.node, first.sample, first.status) == ("seg", "s1", "completed")
    assert first.params == {"k": 3} and first.metrics == {"n": 7}
    assert first.outputs == {"masks": folder / "seg" / "s1" / "masks.txt"}
    entry = draft.record["steps"]["seg"]["s1"]
    assert Path(entry["outputs"]["masks"]).is_absolute()
    assert entry["outputs"]["masks"] == str(folder / "seg" / "s1" / "masks.txt")


def test_a_record_with_no_format_reads_as_format_one(tmp_path, host):
    _project(tmp_path, _record())
    step = connect(tmp_path).get_run("draft:lab.img.seg/seg@s1")
    assert step.output("masks").read_text() == "m\n"
    assert step.output().name == "masks.txt"


@pytest.mark.parametrize("got", [2, "1", True])
def test_a_record_in_a_format_the_reader_does_not_know_is_refused(tmp_path, host, got):
    _project(tmp_path, _record(format=got))
    project = connect(tmp_path)
    for ask in (lambda: project.get_draft("lab.img.seg"),
                lambda: project.get_run("draft:lab.img.seg/seg@s1")):
        with pytest.raises(ReaderError) as refused:
            ask()
        assert refused.value.kind == "draft-format"
        assert refused.value.command == "pip install --upgrade wfc-client"
        assert "draft-run.json" in str(refused.value)


@workflow(purpose="S9: a draft-run.json cut short is read once more after a wait, "
                  "then refused naming the file, never answered from part of it; "
                  "the file is not held open, so wfc's replace goes through")
def test_a_record_cut_short_is_refused_naming_the_file(tmp_path, host, monkeypatch):
    whole = json.dumps(_record())
    folder = _project(tmp_path, whole[: len(whole) // 2])
    path = folder / "draft-run.json"
    waits = []
    monkeypatch.setattr(reader.time, "sleep", waits.append)
    project = connect(tmp_path)
    with pytest.raises(ReaderError) as refused:
        project.get_run("draft:lab.img.seg/seg@s1")
    assert refused.value.kind == "draft-unreadable"
    assert str(path) in str(refused.value)
    assert waits == [reader.REREAD_WAIT_SECONDS]
    replacement = folder / "draft-run.json.tmp"
    replacement.write_text(whole)
    os.replace(replacement, path)

    path.write_text(whole[:-3])

    def writer_finishes(_seconds):
        path.write_text(whole)

    monkeypatch.setattr(reader.time, "sleep", writer_finishes)
    assert project.get_run("draft:lab.img.seg/seg@s1").status == "completed"


@pytest.mark.parametrize("ask, kind", [
    ("draft:lab.img.seg/seg@s2", "draft-not-completed"),
    ("draft:lab.img.seg/seg@s9", "unknown-sample"),
    ("draft:lab.img.seg/other@s1", "unknown-node"),
    ("draft:lab.img.gone/seg@s1", "no-draft"),
    ("draft:lab.img.seg/seg", "bad-draft-string"),
])
def test_a_draft_string_that_names_no_readable_output_is_refused(tmp_path, host, ask, kind):
    _project(tmp_path, _record())
    project = connect(tmp_path)
    with pytest.raises(ReaderError) as refused:
        project.get_run(ask).output("masks")
    assert refused.value.kind == kind


def test_a_draft_with_no_draft_run_is_refused(tmp_path, host):
    _project(tmp_path, None)
    with pytest.raises(ReaderError) as refused:
        connect(tmp_path).get_draft("lab.img.seg")
    assert refused.value.kind == "no-draft-run"


def test_a_session_reads_drafts_with_no_service(tmp_path, host, monkeypatch):
    _project(tmp_path, _record())
    monkeypatch.setenv("WFC_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("WFC_CACHE_DIR", str(tmp_path / "cache"))
    project = connect()
    assert project.mode == "session"
    assert project.get_draft("lab.img.seg").steps[0].status == "completed"
    with pytest.raises(ReaderError) as refused:
        project.samples()
    assert refused.value.kind == "no-service"
