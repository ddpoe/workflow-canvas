"""``wfc cache pull``: bring a sample or a run's outputs here from the remote, and print their read-only paths.

The project's remote is the real local archive ``wfc init`` configures
(``tests.fixtures.routes.project_archive_dir``); no transport is faked.

Declared fixture deviation: ``_lose_local_bytes`` removes one sample's read
copy and local cache object by hand, the state a machine is in when its
local cache is lost before the entry was ever pushed (as in
``test_sample_read_copy``).
"""

from __future__ import annotations

import os
from pathlib import Path

from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.fixtures.routes import completed_run, create_sample_csv
from tests.harness.scenario import Behavior
from wfc import layout
from wfc.persistence import PushStatus, RunOutput, Sample, get_session
from wfc.storage import archive_outputs

PAYLOAD = "pulled masks\n"


def _lose_local_bytes(project: Path, row: Sample) -> None:
    """Declared deviation: the sample's read copy and local object are gone."""
    from wfc.storage import links, remove_view

    remove_view(layout.sample_copy_path(project, row.content_hash, row.registered_path))
    links.delete_file(layout.dvc_cache_entry(project, row.content_hash))


def _sample(name: str) -> Sample:
    with get_session() as session:
        return session.exec(select(Sample).where(Sample.name == name)).one()


def _output(run_id: int) -> RunOutput:
    with get_session() as session:
        return session.exec(select(RunOutput).where(RunOutput.run_id == run_id)).one()


@workflow(purpose="With a local-folder remote: a sample and a run's output are "
                  "pushed and pruned locally, then wfc cache pull --sample and wfc cache pull "
                  "--run make them local again and print read-only paths holding "
                  "the same bytes (the run form answers what wfc export --path "
                  "answers); a sample never pushed is refused in Storage's words, "
                  "and a request holding it prints no path at all")
def test_cache_pull_brings_back_a_pruned_sample_and_run_output(cli, tmp_project, monkeypatch):
    口 = Step(step_num=1, name="A sample and a run output, pushed",
             purpose="Registration and the archive pass through production; "
                     "wfc cache push leaves both recorded pushed")
    run = completed_run(
        tmp_project, monkeypatch=monkeypatch, method="seg", module="mod", sample="s",
        outputs={"masks": ".txt"}, output_files={"masks": "masks.txt"},
        behavior=Behavior(outputs={"masks": PAYLOAD}),
    )
    archive_outputs(tmp_project, run_id=run.run_id)
    source = create_sample_csv(tmp_project, "plate", num_rows=3)
    assert cli("cache", "push").returncode == 0
    sample, output = _sample("plate"), _output(run.run_id)
    assert sample.push_status == output.push_status == PushStatus.pushed.value

    口 = Step(step_num=2, name="Prune locally",
             purpose="The pushed entries and the sample's read copy leave this machine")
    pruned = cli("cache", "prune", "--include-local", "--yes")
    assert pruned.returncode == 0, pruned.stdout + pruned.stderr
    for content_hash in (sample.content_hash, output.content_hash):
        assert not layout.dvc_cache_entry(tmp_project, content_hash).exists()
    assert not layout.sample_copy_dir(tmp_project, sample.content_hash).exists()

    口 = Step(step_num=3, name="Pull the sample back",
             purpose="Its read copy is rebuilt from the pulled entry; stdout is "
                     "its one read-only path; the note says read-only and "
                     "names no command (wfc export takes only --run)")
    pulled = cli("cache", "pull", "--sample", "plate")
    assert pulled.returncode == 0, pulled.stderr
    assert "Read-only" in pulled.stderr and "wfc export" not in pulled.stderr
    copy = Path(pulled.stdout.strip())
    assert copy == layout.sample_copy_path(tmp_project, sample.content_hash,
                                           sample.registered_path)
    assert copy.read_bytes() == source.read_bytes()
    assert not os.access(copy, os.W_OK)
    assert layout.dvc_cache_entry(tmp_project, sample.content_hash).exists()

    口 = Step(step_num=4, name="Pull the run's output back",
             purpose="--slot gives export --path's one path; with no --slot every "
                     "output, one slot<TAB>path line each; the note names "
                     "wfc export --dest for a writable copy")
    pulled = cli("cache", "pull", "--run", str(run.run_id), "--slot", "masks")
    assert pulled.returncode == 0, pulled.stderr
    assert "`wfc export --dest` makes a writable copy" in pulled.stderr
    path = Path(pulled.stdout.strip())
    assert path.read_text() == PAYLOAD
    exported = cli("export", "--run", str(run.run_id), "--slot", "masks", "--path")
    assert exported.stdout.strip() == str(path)
    every = cli("cache", "pull", "--run", str(run.run_id))
    assert every.returncode == 0, every.stderr
    assert every.stdout.splitlines() == [f"masks\t{path}"]

    口 = Step(step_num=5, name="A sample never pushed is refused",
             purpose="Registered inside a pipeline (its push left to the push "
                     "worker, which never runs here), its local bytes then "
                     "lost: the refusal is Storage's, and asked with a "
                     "pullable sample no path is printed")
    monkeypatch.setenv("WFC_PIPELINE_ID", "p0")
    create_sample_csv(tmp_project, "unsent", num_rows=2)
    monkeypatch.delenv("WFC_PIPELINE_ID")
    unsent = _sample("unsent")
    assert unsent.push_status != PushStatus.pushed.value
    _lose_local_bytes(tmp_project, unsent)
    refused = cli("cache", "pull", "--sample", "plate", "--sample", "unsent")
    assert refused.returncode == 1
    assert refused.stdout == ""
    assert "unsent" in refused.stderr and "never pushed" in refused.stderr


def test_cache_pull_names_one_kind_of_entry(cli, tmp_project):
    """--sample or --run, not both and not neither; --slot goes with --run."""
    for argv, words in [
        (("cache", "pull",), "one of the arguments --sample --run is required"),
        (("cache", "pull", "--sample", "a", "--run", "1"), "not allowed with argument"),
        (("cache", "pull", "--sample", "a", "--slot", "masks"), "--slot goes with --run"),
    ]:
        result = cli(*argv)
        assert result.returncode == 2, argv
        assert words in result.stderr, (argv, result.stderr)
        assert result.stdout == ""


def test_cache_pull_of_an_unknown_sample_says_so(cli, tmp_project):
    result = cli("cache", "pull", "--sample", "nobody")
    assert result.returncode == 1
    assert "nobody" in result.stderr and "not registered" in result.stderr
    assert result.stdout == ""
