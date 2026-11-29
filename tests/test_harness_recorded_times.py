"""The standing pack's fourth invariant: recorded times are right.

For a scenario that launched a pipeline the pack checks the times the
pipeline and its runs recorded, and the start History's answer gives the
pipeline, read as a browser reads it. A scenario that launched none names
the invariant as skipped.
"""

from __future__ import annotations

import copy
from datetime import UTC, timedelta

import pytest
from axiom_annotations import Step, workflow

from tests.harness import (
    Scenario,
    check_invariants,
    node,
    run_scenario,
    run_target,
    selector,
    wire,
)
from tests.harness.invariants import BROWSER_ZONE, read_as_a_browser

NAME = "recorded-times-are-right"
SAMPLES = ["S1", "S2"]


def _scenario(pid: str) -> Scenario:
    """sel -> a -> b over two samples."""
    return Scenario(
        nodes=[selector(), node("a", inputs=[wire("sel")]),
               node("b", inputs=[wire("a")])],
        samples=list(SAMPLES), pipeline_id=pid,
    )


@workflow(purpose="A pipeline that ends before any step starts (the engine "
                  "failed at once) has no run with a start, and History's "
                  "answer gives it its recorded start: read in a browser "
                  "whose zone is not UTC, the time is the launch's to the "
                  "second")
def test_a_pipeline_no_step_of_which_started_is_listed_at_its_recorded_start(
    git_project, monkeypatch,
):
    口 = Step(step_num=1, name="Launch, and end before any step starts",
             purpose="The launch is recorded; no target is scheduled; the "
                     "pipeline-end walk closes every expected target")
    obs = run_scenario(_scenario("p-nothing-started"), root=git_project,
                       monkeypatch=monkeypatch, engine_fails_at_start=True)

    口 = Step(step_num=2, name="No run has a start",
             purpose="The premise: the pipeline's time can come only from "
                     "its own row")
    rows = [r for r in obs.run_rows if r["pipeline_id"] == "p-nothing-started"]
    assert len(rows) == 4
    assert all((r["status"], r["cancel_reason"], r["started_at"])
               == ("cancelled", "engine_failed", None) for r in rows), rows

    口 = Step(step_num=3, name="History gives the recorded start",
             purpose="The pack held, and the answer's start names its zone")
    assert NAME in obs.invariants.passed, obs.invariants
    recorded = obs.pipeline_row()["started_at"]
    answered = read_as_a_browser(obs.history_pipeline()["startedAt"])
    assert BROWSER_ZONE.utcoffset(None) != timedelta(0)
    assert abs((answered.astimezone(UTC).replace(tzinfo=None)
                - recorded).total_seconds()) < 1


@workflow(purpose="A scenario with steps that ran also holds the invariant, "
                  "and a run of one target, which launches no pipeline, names "
                  "it as skipped")
def test_the_invariant_holds_for_a_launched_pipeline_and_is_skipped_without_one(
    git_project, monkeypatch,
):
    obs = run_scenario(_scenario("p-ran"), root=git_project,
                       monkeypatch=monkeypatch)
    assert NAME in obs.invariants.passed, obs.invariants

    single = run_target(_scenario("p-one-target"), "a", root=git_project,
                        monkeypatch=monkeypatch)
    assert NAME in single.invariants.skipped, single.invariants
    assert "no pipeline was launched" in single.invariants.skipped[NAME]
    assert single.history_pipelines is None


@workflow(purpose="A run of one target launches no pipeline but records its "
                  "runs: a run that ends before it starts fails the "
                  "invariant, naming that run, and the same observation with "
                  "sound times reports only the pipeline part skipped")
def test_a_run_of_one_target_has_its_run_times_checked(git_project, monkeypatch):
    口 = Step(step_num=1, name="Run one target",
             purpose="No pipeline row; the target's runs are recorded")
    single = run_target(_scenario("p-one-target"), "a", root=git_project,
                        monkeypatch=monkeypatch)
    assert single.pipeline_row() is None
    assert NAME in single.invariants.skipped, single.invariants
    assert "no pipeline was launched" in single.invariants.skipped[NAME]

    口 = Step(step_num=2, name="Spoil one run's finish",
             purpose="The run now ends before it starts")
    spoiled = copy.copy(single)
    spoiled.run_rows = copy.deepcopy(single.run_rows)
    row = next(r for r in spoiled.run_rows if r["started_at"] and r["finished_at"])
    row["finished_at"] = row["started_at"] - timedelta(seconds=5)

    口 = Step(step_num=3, name="The invariant fails, naming the run",
             purpose="The run-row relations hold without a pipeline")
    report = check_invariants(spoiled)
    assert f"run {row['id']} ends" in report.failures.get(NAME, ""), report.failures
    assert NAME not in report.skipped


def _start_in_the_future(obs):
    obs.pipeline_row()["started_at"] += timedelta(hours=5)
    return "later than the check"


def _run_ends_before_it_starts(obs):
    row = next(r for r in obs.run_rows if r["started_at"] and r["finished_at"])
    row["finished_at"] = row["started_at"] - timedelta(seconds=5)
    return "before it starts"


def _pipeline_starts_after_a_run(obs):
    first = min(r["started_at"] for r in obs.run_rows if r["started_at"])
    later = first + timedelta(microseconds=1)
    obs.pipeline_row()["started_at"] = later
    obs.history_pipeline()["startedAt"] = later.isoformat() + "+00:00"
    return "after its run"


def _pipeline_ends_before_a_run(obs):
    obs.pipeline_row()["ended_at"] -= timedelta(microseconds=1)
    return "before its run"


def _start_moved_past_the_end(obs):
    """Move the pipeline's recorded start (and History's) just past its end."""
    later = obs.pipeline_row()["ended_at"] + timedelta(microseconds=1)
    obs.pipeline_row()["started_at"] = later
    obs.history_pipeline()["startedAt"] = later.isoformat() + "+00:00"
    return later


def _pipeline_ends_before_it_starts(obs):
    end = obs.pipeline_row()["ended_at"]
    start = _start_moved_past_the_end(obs)
    return f"pipeline 'p-spoiled' ends ({end}) before it starts ({start})"


def _history_drops_the_zone(obs):
    obs.history_pipeline()["startedAt"] = obs.pipeline_row()["started_at"].isoformat()
    return "History's answer gives"


def _history_lists_no_such_pipeline(obs):
    obs.history_pipelines.clear()
    return "lists no pipeline"


@pytest.mark.parametrize("spoil", [
    _start_in_the_future, _run_ends_before_it_starts,
    _pipeline_starts_after_a_run, _pipeline_ends_before_a_run,
    _pipeline_ends_before_it_starts, _history_drops_the_zone, _history_lists_no_such_pipeline,
], ids=lambda f: f.__name__.strip("_"))
@workflow(purpose="Each relation of the invariant fails the pack by itself: "
                  "a bundle that held is spoiled in one recorded time, or in "
                  "History's answer, and the report names what is wrong")
def test_each_wrong_time_fails_the_invariant(git_project, monkeypatch, spoil):
    obs = run_scenario(_scenario("p-spoiled"), root=git_project,
                       monkeypatch=monkeypatch)
    spoiled = copy.copy(obs)
    spoiled.pipeline_rows = copy.deepcopy(obs.pipeline_rows)
    spoiled.run_rows = copy.deepcopy(obs.run_rows)
    spoiled.history_pipelines = copy.deepcopy(obs.history_pipelines)

    expected = spoil(spoiled)

    report = check_invariants(spoiled)
    assert expected in report.failures.get(NAME, ""), report.failures
    with pytest.raises(AssertionError, match=NAME):
        report.assert_clean()


@workflow(purpose="When the bundle before this one saw another start for the "
                  "pipeline (the test launched it again, and the launch has "
                  "no rows of its own here), a recorded start later than the "
                  "stored end is not held against the pipeline: the "
                  "invariant passes, where the same times fail it for a "
                  "pipeline launched once")
def test_a_pipeline_launched_again_is_not_asked_to_end_after_its_start(
        git_project, monkeypatch):
    obs = run_scenario(_scenario("p-spoiled"), root=git_project,
                       monkeypatch=monkeypatch)
    again = copy.copy(obs)
    again.pipeline_rows = copy.deepcopy(obs.pipeline_rows)
    again.history_pipelines = copy.deepcopy(obs.history_pipelines)
    again.earlier_launch_start = obs.pipeline_row()["started_at"]
    _start_moved_past_the_end(again)

    report = check_invariants(again)

    assert NAME not in report.failures, report.failures
    assert NAME not in report.skipped
    report.assert_clean()
