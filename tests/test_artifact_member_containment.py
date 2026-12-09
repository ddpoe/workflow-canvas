"""The artifact member route serves a directory output's members and nothing
outside them.

Tier 2, entered at the provider (the route's one callee) and at the route for
the status a browser sees. The run is driven through the harness, archived
through production, and read through the directory's checkout.

Declared fixture deviation: ``test_a_symlink_out_of_a_checkout_is_refused``
plants a symlink in a checkout, to a file in one case and to a directory in
the other, which neither collection (it refuses symlinks) nor checkout
writes; it is the state a hand edit leaves.

The directory output's members are ``.tif``: an on-access scanner can write
an extended attribute on a fresh ``.png`` between collect and the archive
pass, and the pass then refuses the output as changed; these tests are
about the member route, not that race.
"""
from __future__ import annotations

import os
from urllib.parse import quote

import pytest
from axiom_annotations import workflow

from tests.fixtures.fakes.server_state import bind_provider
from tests.fixtures.routes import canvas_client, completed_run
from tests.harness.scenario import Behavior

TRAVERSALS = [
    ("tiles/../report.csv", "'..'"),
    ("tiles/sub/../../report.csv", "'..'"),
    ("/tiles/t0.tif", "absolute"),
    ("C:/Windows/win.ini", "drive"),
    ("tiles\\t0.tif", "backslash"),
    ("tiles/..\\..\\report.csv", "backslash"),
    ("tiles/%2e%2e/report.csv", "percent-escape"),
    ("tiles%2ft0.tif", "percent-escape"),
]


def _archived_run(root, monkeypatch):
    """A completed run with a file and a directory output, archived."""
    from wfc.canvas.wfc_provider import WfcProvider
    from wfc.storage import archive_outputs

    run = completed_run(
        root, monkeypatch=monkeypatch, method="m", module="mod", sample="s1",
        outputs={"report": ".csv", "tiles": "directory"},
        output_files={"report": "report.csv", "tiles": "tiles"},
        behavior=Behavior(outputs={
            "report": "x,y\n1,2\n",
            "tiles": {"t0.tif": "TIF-a", "t1.tif": "TIF-b"},
        }),
    )
    archive_outputs(root, run_id=run.run_id)
    return str(run.run_id), WfcProvider(str(root))


@workflow(purpose="The member route serves a directory output's member and "
                  "refuses '..', absolute, drive, backslash and "
                  "percent-encoded traversal by name, never rewriting them")
def test_member_route_serves_members_and_refuses_traversal(tmp_project,
                                                           monkeypatch):
    from wfc.canvas.wfc_provider import ArtifactPathRefusedError

    rid, provider = _archived_run(tmp_project, monkeypatch)

    assert provider.get_artifact_path(rid, "tiles/t0.tif").read_bytes() == b"TIF-a"
    assert provider.get_artifact_path(rid, "tiles/t1.tif").read_bytes() == b"TIF-b"
    for name, reason in TRAVERSALS:
        with pytest.raises(ArtifactPathRefusedError, match=reason):
            provider.get_artifact_path(rid, name)

    client = canvas_client(tmp_project, monkeypatch)
    bind_provider(monkeypatch, provider)
    ok = client.get(f"/api/wfc/run/{rid}/artifact/tiles/t0.tif")
    assert ok.status_code == 200 and ok.content == b"TIF-a"
    refused = client.get(f"/api/wfc/run/{rid}/artifact/tiles%5Ct0.tif")
    assert refused.status_code == 400
    assert "backslash" in refused.json()["message"]


#: The routes that read an artifact by its displayed name besides the file route.
READING_ROUTES = ["preview", "image", "image-info"]


def _url_path(name):
    """Encode a displayed name so the route receives it exactly as written.

    Each segment is percent-encoded whole, dots included, so the client never
    resolves a ``..`` segment; and encoded twice, because the test client
    decodes a path twice before the route sees it (a literal ``%2e`` must
    arrive as ``%2e``). The reasons asserted below fail if that changes.
    """
    once = (quote(seg, safe="").replace(".", "%2E") for seg in name.split("/"))
    return "/".join(quote(seg, safe="") for seg in once)


@pytest.mark.parametrize("route", READING_ROUTES)
@workflow(purpose="Every route that reads an artifact by name refuses each unsafe "
                  "name the file route refuses, with the file route's status and reason")
def test_reading_routes_refuse_what_the_file_route_refuses(tmp_project, monkeypatch, route):
    rid, provider = _archived_run(tmp_project, monkeypatch)
    client = canvas_client(tmp_project, monkeypatch)
    bind_provider(monkeypatch, provider)

    for name, reason in TRAVERSALS:
        path = _url_path(name)
        by_file = client.get(f"/api/wfc/run/{rid}/artifact/{path}")
        by_route = client.get(f"/api/wfc/run/{rid}/{route}/{path}")
        assert by_file.status_code == 400, (name, by_file.text)
        assert reason in by_file.json()["message"], name
        assert (by_route.status_code, by_route.json()) == (400, by_file.json()), name


@pytest.mark.parametrize("route", READING_ROUTES)
@workflow(purpose="A symlink planted in a directory output's checkout is never read "
                  "through any route that reads an artifact by name")
def test_reading_routes_never_follow_a_planted_symlink(tmp_project, monkeypatch, route):
    rid, provider = _archived_run(tmp_project, monkeypatch)
    checkout = provider.get_artifact_path(rid, "tiles")
    outside = tmp_project / "outside.txt"
    outside.write_text("not an output\n")
    os.chmod(checkout, 0o755)
    try:
        (checkout / "leak.txt").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"this host cannot create a symlink ({exc})")
    client = canvas_client(tmp_project, monkeypatch)
    bind_provider(monkeypatch, provider)

    by_file = client.get(f"/api/wfc/run/{rid}/artifact/tiles/leak.txt")
    by_route = client.get(f"/api/wfc/run/{rid}/{route}/tiles/leak.txt")

    assert by_file.status_code == 404
    assert (by_route.status_code, by_route.json()) == (404, by_file.json())


def _checkout_tree(checkout):
    """Every entry under a checkout by relative path, and which are links."""
    entries, links = [], []
    for root, dirs, files in os.walk(checkout):
        for name in dirs + files:
            path = os.path.join(root, name)
            rel = os.path.relpath(path, checkout).replace(os.sep, "/")
            entries.append(rel)
            if os.path.islink(path):
                links.append(rel)
    return sorted(entries), links


@pytest.mark.parametrize("kind", ["file", "directory"])
@workflow(purpose="A symlink planted in a directory output's checkout, to a "
                  "file or to a directory, fails the checkout's checks: the "
                  "checkout is rebuilt to exactly the output's files and the "
                  "link is never served")
def test_a_symlink_out_of_a_checkout_is_refused(tmp_project, monkeypatch, kind):
    rid, provider = _archived_run(tmp_project, monkeypatch)
    checkout = provider.get_artifact_path(rid, "tiles")
    assert _checkout_tree(checkout) == (["t0.tif", "t1.tif"], [])

    outside_dir = tmp_project / "outside"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("not an output\n")
    os.chmod(checkout, 0o755)
    try:
        if kind == "file":
            (checkout / "leak.txt").symlink_to(outside_dir / "secret.txt")
        else:
            (checkout / "leak").symlink_to(outside_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"this host cannot create a symlink ({exc})")
    leaked = "tiles/leak.txt" if kind == "file" else "tiles/leak/secret.txt"

    assert provider.get_artifact_path(rid, leaked) is None
    rebuilt = provider.get_artifact_path(rid, "tiles")
    assert _checkout_tree(rebuilt) == (["t0.tif", "t1.tif"], [])
    assert (rebuilt / "t0.tif").read_bytes() == b"TIF-a"
    assert (outside_dir / "secret.txt").read_text() == "not an output\n"
