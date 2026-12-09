"""Every route the wfc tools wrap refuses in one shape, and never with a 500.

A refused request is answered with ``{kind, message, reasons, hint}`` (and,
for a refusal about one node, ``nodeId``): the body an agent's tool and the
canvas both read. Bad input of every sort (a body of the wrong type, a
missing field, an id nothing has, a path segment that is not a number, a
method the route does not take, a route that does not exist) is a 4xx in
that shape. A database that cannot be reached is a 503
``database_unreachable`` on every route that reads it, the list routes
included; no project to serve is a 503 ``no_project``.
"""

from __future__ import annotations

import pytest
from axiom_annotations import Step, workflow

from tests.fixtures.routes import canvas_client


@pytest.fixture(autouse=True)
def _built_bundle(tmp_path, monkeypatch):
    """Serve a stand-in front end: unanswered paths reach the SPA mount, as in a built wfc."""
    from tests.fixtures.fakes import serve_built_bundle

    serve_built_bundle(monkeypatch, tmp_path / "dist")


#: The shape's keys every refusal carries.
SHAPE = {"kind", "message", "reasons", "hint"}

#: One bad request per wrapped route: (method, path, request kwargs).
BAD_INPUT = [
    ("POST", "/api/workflow/validate", {"json": "not a document"}),
    ("POST", "/api/workflow/validate", {"content": b"{not json",
                                        "headers": {"content-type": "application/json"}}),
    ("POST", "/api/workflow/run", {"json": {"nodes": "not a list"}}),
    ("POST", "/api/workflow/run", {"json": {"nodes": [], "links": [], "samples": []}}),
    ("POST", "/api/workflow/cancel/no-such-job", {}),
    ("GET", "/api/workflow/status/no-such-job", {}),
    ("POST", "/api/wfc/cache-status", {"json": ["not", "an", "object"]}),
    ("GET", "/api/wfc/run/not-a-number", {}),
    ("GET", "/api/wfc/run/999999", {}),
    ("PATCH", "/api/wfc/run/999999", {"json": {"annotation": 3}}),
    ("GET", "/api/wfc/run/999999/artifact/out.txt", {}),
    ("GET", "/api/wfc/run/999999/preview/out.txt", {}),
    ("GET", "/api/wfc/draft-step", {"params": {"draft": "not-a-draft"}}),
    ("GET", "/api/pipelines/no-such-pipeline/document", {}),
    ("GET", "/api/runs/999999/lineage-pipeline", {}),
    ("POST", "/api/wfc/export-runs", {"json": {"run_ids": []}}),
    ("POST", "/api/wfc/export-runs", {"json": {"run_ids": "1"}}),
    ("POST", "/api/contracts/no.such/output_options", {"json": {}}),
    ("GET", "/api/registry/methods/no_module/no_method/detail", {}),
    ("GET", "/api/registry/drafts/no_module/no_method/detail", {}),
    ("PATCH", "/api/registry/modules/no_module", {"json": {"color": "not a colour"}}),
    ("POST", "/api/registry/modules/color-check", {"json": {"color": 7}}),
    ("POST", "/api/registry/drafts", {"json": {}}),
    ("POST", "/api/registry/methods", {"json": {}}),
    ("POST", "/api/registry/samples", {"json": {}}),
    ("GET", "/api/fs/browse", {"params": {"path": "../../.."}}),
    ("DELETE", "/api/wfc/runs", {}),
    ("GET", "/api/no-such-route", {}),
]


def _assert_shape(resp) -> dict:
    """The response is a refusal in the one shape, and not a 500."""
    assert resp.status_code != 500, resp.text
    assert resp.status_code >= 400, resp.text
    body = resp.json()
    assert SHAPE <= set(body), body
    assert isinstance(body["kind"], str) and body["kind"], body
    assert isinstance(body["message"], str) and body["message"], body
    assert isinstance(body["reasons"], list), body
    return body


@pytest.mark.parametrize(("method", "path", "kwargs"), BAD_INPUT,
                         ids=[f"{m} {p}" for m, p, _ in BAD_INPUT])
@workflow(purpose="Bad input to each route the wfc tools wrap is refused in the one "
                  "shape {kind, message, reasons, hint}, never with a 500 (Tier 2)")
def test_bad_input_to_a_wrapped_route_is_refused_in_the_one_shape(
    tmp_project, monkeypatch, method, path, kwargs,
):
    """One bad request to one route: a 4xx (or 503) in the shape."""
    from tests.fixtures.fakes import bind_provider
    from wfc.canvas.wfc_provider import WfcProvider

    client = canvas_client(tmp_project, monkeypatch)
    bind_provider(monkeypatch, WfcProvider(str(tmp_project)))
    _assert_shape(client.request(method, path, **kwargs))


@workflow(purpose="With the project's database unreachable, History's and the "
                  "Registry's list routes answer a 503 database_unreachable in the "
                  "one shape, naming the database, never a 500 (Tier 2)")
def test_an_unreachable_database_is_a_503_on_every_route_that_reads_it(
    tmp_project, monkeypatch,
):
    """Persistence's unreachable-database error reaches the caller as a 503."""
    from tests.fixtures.fakes import bind_provider
    from wfc.canvas.wfc_provider import WfcProvider
    from wfc.persistence import reset_engine

    client = canvas_client(tmp_project, monkeypatch)
    bind_provider(monkeypatch, WfcProvider(str(tmp_project)))
    monkeypatch.setenv("DATABASE_URL",
                       f"sqlite:///{tmp_project.as_posix()}/no-such-dir/x.db")
    reset_engine()
    try:
        口 = Step(step_num=1, name="Read the lists",
                 purpose="History's and the Registry's lists: a 503, not a 500")
        answers = {path: client.get(path) for path in (
            "/api/wfc/runs", "/api/wfc/pipelines", "/api/registry/methods",
            "/api/registry/modules")}
    finally:
        reset_engine()

    口 = Step(step_num=2, name="Read each answer",
             purpose="Each is 503 database_unreachable naming the missing database")
    for path, resp in answers.items():
        assert resp.status_code == 503, (path, resp.text)
        body = _assert_shape(resp)
        assert body["kind"] == "database_unreachable", (path, body)
        assert "no-such-dir/x.db" in body["message"], (path, body)
        assert body["hint"], (path, body)


def test_an_empty_submission_with_no_project_is_a_503_no_project(
        tmp_project, monkeypatch, tmp_path_factory):
    """The project root does not resolve: the run is refused, not a 500."""
    from wfc import layout
    from wfc.persistence import reset_engine

    client = canvas_client(tmp_project, monkeypatch)

    # The server's root now names a directory that is no project: the
    # resolver refuses it, as it would for a deleted or moved project.
    bare = tmp_path_factory.mktemp("not-a-project")
    monkeypatch.setenv(layout.ROOT_ENV_VAR, str(bare))
    reset_engine()
    with pytest.raises(RuntimeError) as resolver:
        layout.resolve_project_root(str(bare), bare)

    resp = client.post("/api/workflow/run", json={"nodes": []})
    assert resp.status_code == 503, resp.text
    body = _assert_shape(resp)
    assert body["kind"] == "no_project"
    assert body["message"] == str(resolver.value)
