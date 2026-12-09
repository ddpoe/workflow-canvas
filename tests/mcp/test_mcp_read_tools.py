"""The read tools against their routes over the real app (case 18, US-1 and US-2).

One fixture project is built through production paths: a run of ``imaging.plot``
whose folder output ``out`` holds a raster image, an SVG, a table and a long
text file, archived as a run's outputs are. Each tool is called through the
SDK's in-memory client over the real canvas app (``tests/mcp/harness.py``).
"""

from __future__ import annotations

import base64
import io

import httpx
import pytest
from axiom_annotations import workflow
from PIL import Image

from tests.fixtures.canvas_tabs import open_tab
from tests.fixtures.fakes import bind_provider
from tests.fixtures.images import set_previews, tiff_header
from tests.fixtures.pipeline_verbs import docker_up_project, fit_document, undeclared_slot_document
from tests.fixtures.routes import canvas_client, completed_run
from tests.harness import node, wire
from tests.harness.scenario import SELECTOR_ID, Behavior
from tests.mcp.harness import call_tools, run_session, server_for, text_of
from wfc.canvas.wfc_provider import WfcProvider
from wfc.mcp.tools.lookup import VIEW_TEXT_BYTES
from wfc.storage import archive_outputs


def _png(size=(3000, 1000)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 40, 40)).save(buffer, format="PNG")
    return buffer.getvalue()


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
TABLE = ("gene,count\n" + "".join(f"g{i},{i}\n" for i in range(150))).encode()
LONG_TEXT = ("x" * 99 + "\n").encode() * 1000  # 100 KB


@pytest.fixture
def project(tmp_project, monkeypatch):
    """The fixture project: one archived run with an image, an SVG, a table and a text file.

    Returns:
        ``(app, root, run_id)``.
    """
    run = completed_run(
        tmp_project, monkeypatch=monkeypatch, method="plot", module="imaging", sample="s1",
        outputs={"out": "directory"}, output_files={"out": "out"},
        behavior=Behavior(outputs={"out": {"plot.png": _png(), "plot.svg": SVG,
                                           "counts.csv": TABLE, "notes.txt": LONG_TEXT,
                                           "data.bin": bytes(range(256)) * 4,
                                           "huge.tif": tiff_header(16384, 16384)}}))
    archive_outputs(tmp_project, run_id=run.run_id)
    client = canvas_client(tmp_project, monkeypatch)
    bind_provider(monkeypatch, WfcProvider(str(tmp_project)))
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    return client.app, tmp_project, str(run.run_id)


@workflow(purpose="list lists each kind its registry or history route lists; runs come "
                  "newest first, filtered on the server, and a cut list says what was left out")
def test_list_reads_each_kind_from_its_route(project):
    app, root, run_id = project
    kinds = ["modules", "methods", "samples", "envs", "drafts", "runs", "pipelines"]
    results = call_tools(app, root, [("list", {"what": k}) for k in kinds] + [
        ("list", {"what": "runs", "method": "imaging.plot", "status": "success"}),
        ("list", {"what": "runs", "status": "failed"}),
        ("list", {"what": "modules", "limit": 0}),
        ("list", {"what": "methods", "status": "success"}),
    ])
    texts = dict(zip(kinds, (text_of(r) for r in results), strict=False))
    assert all(not r.is_error for r in results[:-2]), [text_of(r) for r in results]
    assert "imaging" in texts["modules"].splitlines()[1]
    assert "imaging.plot" in texts["methods"] and "s1" in texts["samples"]
    assert texts["drafts"] == "No drafts."
    run_line = texts["runs"].splitlines()[1].split()
    assert run_line[:4] == [run_id, "imaging.plot", "s1", "success"]
    assert run_id in text_of(results[7]) and text_of(results[8]) == "No runs match."
    assert results[9].is_error and "limit must be 1 or more, not 0" in text_of(results[9])
    assert results[10].is_error and "only for runs and pipelines" in text_of(results[10])


@workflow(purpose="method gives the contract its detail route gives; show_run the run's "
                  "parameters, metrics and outputs; logs the run's last lines")
def test_method_show_run_and_logs_read_their_routes(project):
    app, root, run_id = project
    contract, run, logs = call_tools(app, root, [
        ("method", {"module": "imaging", "method": "plot"}),
        ("show_run", {"run_id": run_id}),
        ("logs", {"id": run_id, "tail": 5}),
    ])
    assert not contract.is_error, text_of(contract)
    assert "Method: imaging.plot" in text_of(contract) and '"out"' in text_of(contract)
    assert f"Run: {run_id}" in text_of(run) and "Status: success" in text_of(run)
    for heading in ("Parameters:", "Metrics:", "Outputs:"):
        assert heading in text_of(run)
    assert "Status: success" in text_of(logs) and "stderr:" in text_of(logs)


@workflow(purpose="view returns a raster as a view-sized PNG image, an SVG as its source, "
                  "and a table or text capped at 100 rows or 64 KB with a cut footer")
def test_view_shows_a_raster_an_svg_and_a_capped_table_and_text(project):
    app, root, run_id = project
    raster, svg, csv, text = call_tools(app, root, [
        ("view", {"run_id": run_id, "path": f"out/{name}"})
        for name in ("plot.png", "plot.svg", "counts.csv", "notes.txt")])

    assert len(raster.content) == 1 and raster.content[0].type == "image"
    image = Image.open(io.BytesIO(base64.b64decode(raster.content[0].data)))
    assert raster.content[0].mime_type == "image/png" and max(image.size) == 2048

    assert "shown as its source" in text_of(svg) and "<rect" in text_of(svg)

    rows = text_of(csv).splitlines()
    assert rows[0].split() == ["gene", "count"] and rows[100].split() == ["g99", "99"]
    assert "(cut: showing the first 100 rows" in text_of(csv)

    body = text_of(text)
    assert len(body.encode()) < VIEW_TEXT_BYTES + 400
    assert "(cut: showing the first" in body and body.startswith("x" * 99)


@workflow(purpose="view refuses a file that is neither an image nor a table, JSON or text, "
                  "naming it with both routes' words, and passes on the image route's "
                  "image_too_large refusal with its message and hint")
def test_view_refuses_a_file_it_cannot_show_in_the_canvas_words(project):
    app, root, run_id = project
    set_previews(root, "memory_mb = 64\n")
    binary, huge = call_tools(app, root, [
        ("view", {"run_id": run_id, "path": f"out/{name}"}) for name in ("data.bin", "huge.tif")])

    assert binary.is_error, text_of(binary)
    assert "out/data.bin is none of these" in text_of(binary)
    assert "into a run bundle (a zip)" in text_of(binary)

    assert huge.is_error, text_of(huge)
    refusal = _image_refusal(app, run_id, "out/huge.tif")
    assert refusal["kind"] == "image_too_large"
    assert text_of(huge).endswith(f"{refusal['message']} {refusal['hint']}")


def _image_refusal(app, run_id, path):
    """The image route's own refusal body for *path*, asked for at the size view asks."""
    import asyncio

    async def ask():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://canvas.test") as http:
            return (await http.get(f"/api/wfc/run/{run_id}/image/{path}",
                                   params={"size": "view"})).json()
    return asyncio.run(ask())


@workflow(purpose="list shows runs newest first, and a list cut at its limit says more "
                  "match and how to see them")
def test_list_shows_the_newest_first_and_says_more_match(tmp_project, monkeypatch):
    older = completed_run(tmp_project, monkeypatch=monkeypatch, method="local",
                          pipeline_id="older-pipeline", name="older")
    newer = completed_run(tmp_project, monkeypatch=monkeypatch, method="local", sample="s2",
                          pipeline_id="newer-pipeline", name="newer")
    app = canvas_client(tmp_project, monkeypatch).app
    bind_provider(monkeypatch, WfcProvider(str(tmp_project)))
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    runs, one_run = call_tools(app, tmp_project, [
        ("list", {"what": "runs"}), ("list", {"what": "runs", "limit": 1})])

    first_column = [line.split()[0] for line in text_of(runs).splitlines()[1:3]]
    assert first_column == [str(newer.run_id), str(older.run_id)], text_of(runs)
    assert text_of(one_run).splitlines()[1].split()[0] == str(newer.run_id)
    assert text_of(one_run).endswith(
        "(cut: more runs match; raise limit, or narrow with the filters.)")


@workflow(purpose="status and logs route an envbuild- id to the env-build routes and any "
                  "other id to the pipeline or run routes, refusing in the canvas's words")
def test_status_and_logs_pick_the_route_by_the_ids_form(project):
    app, root, _run_id = project
    build, pipeline, build_logs = call_tools(app, root, [
        ("status", {"id": "envbuild-00000000-0000-4000-8000-000000000000"}),
        ("status", {"id": "not-a-pipeline"}),
        ("logs", {"id": "envbuild-00000000-0000-4000-8000-000000000000"}),
    ])
    assert build.is_error and "No env build has the id" in text_of(build)
    assert "/api/" not in text_of(build), "the hint names a route the agent cannot call"
    assert pipeline.is_error and "Unknown job: not-a-pipeline" in text_of(pipeline)
    assert build_logs.is_error and "No env build has the id" in text_of(build_logs)


@workflow(purpose="return_lineage returns a run's lineage document from History's route, "
                  "and refuses neither or both ids")
def test_return_lineage_reads_historys_lineage_route(project):
    app, root, run_id = project
    lineage, neither, both = call_tools(app, root, [
        ("return_lineage", {"run_id": run_id}),
        ("return_lineage", {}),
        ("return_lineage", {"run_id": run_id, "pipeline_id": "p"}),
    ])
    assert not lineage.is_error, text_of(lineage)
    assert f"The lineage of run {run_id}" in text_of(lineage) and '"nodes"' in text_of(lineage)
    for refused in (neither, both):
        assert refused.is_error and "exactly one of run_id and pipeline_id" in text_of(refused)


@pytest.fixture
def served(tmp_project, monkeypatch):
    """A project with ``fit`` registered (Docker said up), served by the canvas app."""
    project = docker_up_project(tmp_project, monkeypatch, node("fit", inputs=[wire(SELECTOR_ID)]))
    client = canvas_client(project.root, monkeypatch)
    monkeypatch.setenv("WFC_CANVAS_URL", "http://canvas.test")
    return client.app, project.root


@workflow(purpose="check gives the validate route's verdict: a pass with the cache prediction "
                  "on request, and a refusal naming its node")
def test_check_gives_the_validate_routes_verdict(served):
    app, root = served
    passing, refused = call_tools(app, root, [
        ("check", {"document": fit_document(name="alpha"), "predict_cache": True}),
        ("check", {"document": undeclared_slot_document()}),
    ])
    assert text_of(passing).startswith("The check passes.")
    assert "What a run would do with each step:" in text_of(passing)
    assert "fit" in text_of(passing).split("What a run would do", 1)[1]
    assert not refused.is_error
    assert text_of(refused).startswith("The check refuses this pipeline")
    assert "- node " in text_of(refused)


@workflow(purpose="builder returns the active tab's pipeline, selection and stamp; with two "
                  "tabs open it says so first, naming the tab it read and the other")
def test_builder_reads_the_active_tab_and_names_it_when_two_are_open(served):
    app, root = served

    async def scenario(client):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://canvas.test") as http:
            a = await open_tab(app, "tab-a")
            await http.put("/api/canvas/tabs/tab-a", json={
                "pipeline": fit_document(name="alpha"), "selection": ["fit"], "stamp": "s-a"})
            one = await client.call_tool("builder", {})
            b = await open_tab(app, "tab-b")
            await http.put("/api/canvas/tabs/tab-b", json={
                "pipeline": fit_document(name="beta"), "stamp": "s-b"})
            two = await client.call_tool("builder", {})
            named = await client.call_tool("builder", {"tab": "tab-a"})
            await a.close()
            await b.close()
            return one, two, named

    one, two, named = run_session(server_for(root, app), scenario)
    assert text_of(one).startswith("Tab: tab-a (alpha), last active "), text_of(one)
    assert "Stamp: s-a" in text_of(one) and "Selected nodes: fit" in text_of(one)
    assert "canvas tabs are open" not in text_of(one)
    first = text_of(two).splitlines()[0]
    assert first.startswith("2 canvas tabs are open. This used tab tab-b ('beta').")
    assert "tab-a ('alpha')" in first
    assert "Stamp: s-b" in text_of(two) and '"name": "beta"' in text_of(two)
    assert "This used tab tab-a ('alpha')" in text_of(named)
