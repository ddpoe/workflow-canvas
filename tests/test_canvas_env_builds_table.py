"""The canvas server's table of the env builds it started stays bounded.

``EnvBuilds`` is driven directly: the job files are each build's record, so
the table drops the longest-held ended builds past its bound and never a
build still running. The routes over it are in
``tests/test_canvas_env_build_routes.py``.
"""

from __future__ import annotations

from wfc.canvas.state import EnvBuild, EnvBuilds


def _build(i: int, *, ended: bool) -> EnvBuild:
    build = EnvBuild(f"envbuild-{i}", f"env-{i}")
    if ended:
        build.ended.set()
    return build


def test_past_the_ended_builds_kept_the_longest_held_are_dropped_never_a_running_one():
    table = EnvBuilds()
    table.add(_build(0, ended=False))
    total = EnvBuilds.KEEP_ENDED + 3
    for i in range(1, total + 1):
        table.add(_build(i, ended=True))
    table.add(_build(total + 1, ended=False))

    assert table.get("envbuild-0") is not None, "a running build was dropped"
    assert [table.get(f"envbuild-{i}") for i in (1, 2, 3)] == [None, None, None]
    assert all(table.get(f"envbuild-{i}") is not None for i in range(4, total + 2))
