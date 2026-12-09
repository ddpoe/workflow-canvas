"""Layout's one answer to "do these two paths name the same folder or file".

The canvas's load route, the demo's database check, the canvas provider's
bound database and wfc-mcp's check of whose canvas answers all ask it.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from wfc import layout


def test_spellings_of_one_folder_name_it(tmp_path: Path):
    folder = tmp_path / "project"
    folder.mkdir()
    assert layout.same_path(folder, f"{folder}{os.sep}")
    assert layout.same_path(str(tmp_path / "project" / ".." / "project"), folder)


def test_two_folders_are_not_the_same(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert not layout.same_path(tmp_path / "a", tmp_path / "b")


@pytest.mark.skipif(os.name != "nt", reason="Windows folds case in paths")
def test_a_different_case_names_the_same_folder_on_windows(tmp_path: Path):
    folder = tmp_path / "Project"
    folder.mkdir()
    assert layout.same_path(folder, str(folder).upper())


def test_a_link_names_its_target(tmp_path: Path):
    target = tmp_path / "data.db"
    target.write_text("", encoding="utf-8")
    link = tmp_path / "link.db"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this account cannot create symbolic links")
    assert layout.same_path(link, target)
