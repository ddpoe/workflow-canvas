"""The demo's method scripts say what they did, so a demo step's Output tab has a log.

Each script is run the way wfc runs a step: as its own process, given its
input, parameters and run folder through the ``WFC_*`` variables. The chain
runs on the demo's own ``ctrl_01`` sample with the demo pipeline's
parameters, and each script's printed counts are checked against the files
it read and wrote. The plot's drawing needs matplotlib, which the demo's
image installs and wfc does not, so its one decision -- whether to draw the
threshold line -- is checked as a function.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from axiom_annotations import Step, workflow

ASSETS = Path(__file__).resolve().parents[1] / "wfc" / "demo" / "assets"
SAMPLE = ASSETS / "samples" / "ctrl_01.csv"


def _run_method(method: str, data: Path, params: dict, run_dir: Path) -> tuple[str, Path]:
    """Run one demo method script on *data*; return its stdout and its work folder."""
    run_dir.mkdir(parents=True)
    env = dict(os.environ)
    env.update({
        "WFC_RUN_DIR": str(run_dir),
        "WFC_INPUT_PATHS": json.dumps({"data": [str(data)]}),
        "WFC_PARAMS": json.dumps(params),
        "WFC_DECLARED_NAMES": json.dumps({"inputs": {"data": {}}}),
        "WFC_SAMPLE": "__demo__ctrl_01",
        "PYTHONUNBUFFERED": "1",
    })
    script = ASSETS / "methods" / method / f"{method}.py"
    done = subprocess.run([sys.executable, str(script)], env=env, capture_output=True,
                          text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout, run_dir / "_workdir"


def _rows(path: Path) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def _says(out: str, phrase: str) -> bool:
    """*phrase* is in *out* with no digit run on into it at either end."""
    return re.search(rf"(?<![\d.]){re.escape(phrase)}(?![\d])", out) is not None


@workflow(purpose="Each demo step prints what it read, dropped, kept and wrote, "
                  "and the counts it prints are the counts of its files")
def test_each_demo_step_prints_what_it_read_dropped_and_wrote(tmp_path):
    """A demo run's Output tab shows each step's counts, and they are its files' counts."""
    口 = Step(step_num=1, name="preprocess",
             purpose="Rows read, rows dropped for a missing measurement, rows kept, the file written")
    out, work = _run_method("preprocess", SAMPLE,
                            {"drop_na": True, "value_column": "intensity"}, tmp_path / "pre")
    read, clean = _rows(SAMPLE), _rows(work / "clean.csv")
    assert _says(out, f"Read {len(read)} rows")
    assert _says(out, f"dropped {len(read) - len(clean)} rows")
    assert _says(out, f"kept {len(clean)}.")
    assert "clean.csv" in out

    口 = Step(step_num=2, name="filter_cells",
             purpose="Rows read, rows dropped for low quality, rows kept, the file written")
    out, work = _run_method("filter_cells", work / "clean.csv", {"min_quality": 0.5},
                            tmp_path / "filter")
    filtered = _rows(work / "filtered.csv")
    assert _says(out, f"Read {len(clean)} rows")
    assert _says(out, f"dropped {len(clean) - len(filtered)} with quality below 0.5")
    assert _says(out, f"kept {len(filtered)}.")
    assert "filtered.csv" in out

    口 = Step(step_num=3, name="label",
             purpose="The threshold, the cells above and below it, the file written")
    out, work = _run_method("label", work / "filtered.csv",
                            {"threshold": 150, "label_column": "label"}, tmp_path / "label")
    labelled = _rows(work / "labeled.csv")
    above = sum(r["label"] == "above" for r in labelled)
    assert _says(out, "threshold 150")
    assert _says(out, f"{above} above")
    assert _says(out, f"{len(labelled) - above} below")
    assert "labeled.csv" in out
    labelled_file = work / "labeled.csv"

    口 = Step(step_num=4, name="summarize",
             purpose="One line per group with its count, the file written")
    out, work = _run_method("summarize", labelled_file, {"group_by": "label"},
                            tmp_path / "summarize")
    for group in _rows(work / "summary.csv"):
        assert _says(out, f"{group['label']}: {group['n_cells']} cells")
    assert "summary.csv" in out


@workflow(purpose="The steps' optional settings print true counts too: "
                  "preprocess with drop_na off, filter_cells with an area gate")
def test_the_optional_settings_print_their_counts(tmp_path):
    """drop_na off drops nothing and says so; max_area reports its own drops apart from quality's."""
    口 = Step(step_num=1, name="preprocess, drop_na off",
             purpose="Every row is kept and the step says it dropped none")
    out, work = _run_method("preprocess", SAMPLE, {"drop_na": False}, tmp_path / "pre")
    read, clean = _rows(SAMPLE), _rows(work / "clean.csv")
    assert len(clean) == len(read)
    assert _says(out, f"dropped 0 rows, kept {len(read)}.")

    口 = Step(step_num=2, name="filter_cells, area gate",
             purpose="Quality and area drops are counted apart, and with the kept rows add up")
    _, work = _run_method("preprocess", SAMPLE, {"drop_na": True}, tmp_path / "pre2")
    clean = _rows(work / "clean.csv")
    out, work = _run_method("filter_cells", work / "clean.csv",
                            {"min_quality": 0.5, "max_area": 300}, tmp_path / "filter")
    kept = _rows(work / "filtered.csv")
    low = sum(float(r["quality"]) < 0.5 for r in clean)
    large = sum(float(r["quality"]) >= 0.5 and float(r["area"]) > 300 for r in clean)
    assert large > 0
    assert low + large + len(kept) == len(clean)
    assert _says(out, f"dropped {low} with quality below 0.5")
    assert _says(out, f"dropped {large} with area above 300")
    assert _says(out, f"kept {len(kept)}.")


def _plot_module():
    """The demo's plot script as a module (matplotlib is imported only when it draws)."""
    spec = importlib.util.spec_from_file_location(
        "demo_plot", ASSETS / "methods" / "plot" / "plot.py")
    module = importlib.util.module_from_spec(spec)
    # Write no __pycache__ into the shipped assets folder.
    writes, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes
    return module


def test_the_plot_places_the_threshold_line_only_for_the_labelled_column():
    """The line sits between the two sides for intensity; any other column, or one side alone, gets none."""
    plot = _plot_module()
    below, above = [100.0, 120.0, 140.0], [160.0, 190.0]

    split, note = plot.threshold_line("intensity", below, above)
    assert split == 150.0
    assert "150" in note

    for other in ("area", "quality"):
        split, note = plot.threshold_line(other, below, above)
        assert split is None
        assert other in note and "intensity" in note

    split, note = plot.threshold_line("intensity", below, [])
    assert split is None
