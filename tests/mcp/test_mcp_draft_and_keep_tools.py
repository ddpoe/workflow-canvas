"""The draft tools, annotate_run and export against the real app (US-2, US-3).

Each tool is called through the SDK's in-memory client
(``tests/mcp/harness.py``) against the real canvas app. The method and its
draft folder are built as the draft route tests build them
(``tests/test_canvas_drafts_api.py``); runs are ``completed_run``'s,
production's phases on the harness's stub rung.
"""

from __future__ import annotations

import zipfile

from axiom_annotations import Step, workflow
from sqlmodel import select

from tests.fixtures.routes import completed_run, register_test_method
from tests.fixtures.draft_project import METHOD, MODULE, author_folder, draft_chain
from tests.mcp.harness import call_tools, text_of
from wfc import layout
from wfc.persistence import RunAnnotation, get_session


def _token(result) -> str:
    """The token a plan's result names."""
    return text_of(result).split('token="')[1].split('"')[0]


@workflow(purpose="A draft through its tools: draft_add adds the folder, draft_check and "
                  "draft_update read it, draft_run says why there is no draft run yet, and "
                  "draft_remove shows what it deletes with a token, deleting it only with "
                  "that token and never the folder")
def test_a_draft_is_added_checked_updated_and_removed_through_its_plan(
        served, tmp_path_factory):
    app, root = served
    register_test_method(root, module_name=MODULE, method_dir=root / "methods" / METHOD)
    folder = author_folder(tmp_path_factory)
    draft = {"module": MODULE, "method": METHOD}

    Step(step_num=1, name="Add, check, update, read its draft run",
         purpose="The draft registers as v2 and passes its check; it has no draft run")
    added, checked, updated, no_run = call_tools(app, root, [
        ("draft_add", {"module": MODULE, "folder": str(folder)}),
        ("draft_check", draft), ("draft_update", draft), ("draft_run", draft)])
    assert not added.is_error, text_of(added)
    assert f"Draft: {MODULE}/{METHOD}" in text_of(added) and "Registers as: v2" in text_of(added)
    assert text_of(checked).startswith("Registration check: passes.")
    assert not updated.is_error and "Valid: yes" in text_of(updated)
    assert no_run.is_error

    Step(step_num=2, name="Remove it through its plan",
         purpose="The plan deletes nothing; its token removes the draft, keeping the folder")
    (plan,) = call_tools(app, root, [("draft_remove", draft)])
    assert not plan.is_error, text_of(plan)
    assert layout.draft_dir(root, MODULE, METHOD).exists()
    (removed,) = call_tools(app, root, [("draft_remove", {**draft, "token": _token(plan)})])
    assert not removed.is_error, text_of(removed)
    assert not layout.draft_dir(root, MODULE, METHOD).exists()
    assert folder.is_dir()


@workflow(purpose="draft_run reads the draft run a pipeline that ran the draft left: its "
                  "pipeline, its status and the draft step with its draft run id; export "
                  "refuses that draft step, saying once that nothing was written")
def test_draft_run_reads_the_draft_run_a_pipeline_left(tmp_project, monkeypatch):
    from tests.fixtures.fakes import bind_provider
    from tests.fixtures.fakes.docker import stub_docker_image_content, stub_docker_image_inspect
    from tests.fixtures.routes import canvas_client
    from tests.harness.drivers import run_scenario
    from tests.harness.project import STUB_DIGEST
    from wfc.canvas.wfc_provider import WfcProvider
    from wfc.execution.draft import spell_draft_ref

    Step(step_num=1, name="Run up -> mid (draft) -> low",
         purpose="Production's run of a pipeline with a draft node leaves mid's draft run")
    scenario = draft_chain()
    mid = scenario.node_by_id("mid")
    stub_docker_image_inspect(monkeypatch, f"sha256:{STUB_DIGEST}")
    stub_docker_image_content(monkeypatch)
    run_scenario(scenario, root=tmp_project, monkeypatch=monkeypatch)
    app = canvas_client(tmp_project, monkeypatch).app
    bind_provider(monkeypatch, WfcProvider(str(tmp_project)))
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    ref = spell_draft_ref(mid.module, mid.method_name, "mid", "s1")

    Step(step_num=2, name="Read it with draft_run; export the draft step",
         purpose="The draft run's pipeline and mid's step; the export refused once")
    ran, refused = call_tools(app, tmp_project, [
        ("draft_run", {"module": mid.module, "method": mid.method_name}),
        ("export", {"run_ids": [ref], "out": "exports/draft.zip"})])
    text = text_of(ran)
    assert not ran.is_error, text
    assert f"Draft run of: {mid.module}/{mid.method_name}" in text
    assert "Pipeline id: draft-chain" in text
    mid_row = next(line for line in text.splitlines() if line.startswith("mid"))
    assert "s1" in mid_row and ref in mid_row, text
    assert refused.is_error and "'mid'" in text_of(refused)
    assert text_of(refused).count("Nothing was written.") == 1, text_of(refused)


@workflow(purpose="annotate_run sets the tags and favourite it is given on the run's "
                  "annotation; a call that gives nothing to set is refused")
def test_annotate_run_sets_what_it_is_given_and_refuses_nothing_to_set(served, monkeypatch):
    app, root = served
    run_id = str(completed_run(root, monkeypatch=monkeypatch, method="local").run_id)
    tagged, nothing = call_tools(app, root, [
        ("annotate_run", {"run_id": run_id, "tags": ["keep", "plate-3"], "favorite": True}),
        ("annotate_run", {"run_id": run_id})])
    assert text_of(tagged) == f"Run {run_id}: tags keep, plate-3; a favourite."
    assert nothing.is_error and "give at least one of tags" in text_of(nothing)
    with get_session() as session:
        (note,) = session.exec(select(RunAnnotation).where(
            RunAnnotation.run_id == int(run_id))).all()
    assert (note.tags, note.favorite, note.archived_at) == (["keep", "plate-3"], True, None)


@workflow(purpose="export shows the bundle's plan and a token, writing nothing; with the "
                  "token it writes the zip to out, writing over a file already there "
                  "(Run bundle's rule)")
def test_export_writes_the_bundle_its_plan_showed(served, monkeypatch):
    app, root = served
    run_id = str(completed_run(root, monkeypatch=monkeypatch, method="local").run_id)
    out = "exports/bundle.zip"

    Step(step_num=1, name="The plan", purpose="Its steps and a token; no zip written")
    (plan,) = call_tools(app, root, [("export", {"run_ids": [run_id], "out": out})])
    assert not plan.is_error, text_of(plan)
    assert run_id in text_of(plan)
    assert not (root / out).exists()

    Step(step_num=2, name="Write it, then write it again over the first",
         purpose="The zip at out; the same call again writes over it and says so")
    written, again = call_tools(app, root, [
        ("export", {"run_ids": [run_id], "out": out, "token": _token(plan)}),
        ("export", {"run_ids": [run_id], "out": out, "token": _token(plan)})])
    assert not written.is_error, text_of(written)
    assert "over the file" not in text_of(written)
    assert not again.is_error, text_of(again)
    assert text_of(again).endswith("bytes), over the file that was there."), text_of(again)
    assert zipfile.is_zipfile(root / out)


@workflow(purpose="export to an out that names a folder is refused on the plan in the "
                  "canvas's words (Run bundle's rule: out is the zip file), writing nothing")
def test_export_to_a_folder_is_refused_in_the_canvas_words(served, monkeypatch):
    from wfc.run_bundle import REFUSED_TEXT, out_refusal

    app, root = served
    run_id = str(completed_run(root, monkeypatch=monkeypatch, method="local").run_id)
    (root / "exports").mkdir()

    (refused,) = call_tools(app, root, [("export", {"run_ids": [run_id], "out": "exports"})])
    text = text_of(refused)
    assert refused.is_error, text
    assert text.splitlines()[0].endswith(REFUSED_TEXT)
    assert f"- {out_refusal(root / 'exports', name='out')}" in text.splitlines()
    assert list((root / "exports").iterdir()) == []
