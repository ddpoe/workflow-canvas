"""The canvas server's table of open tabs and the draws held for them.

``CanvasTabs`` is driven directly here: which tab is the active one, what
the table keeps once tabs close and draws go unanswered, and how a draw's
wait and the tab's answer agree on ``late``. The routes over it are in
``tests/test_canvas_agent_draw.py``.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout

import pytest

from tests.fixtures.fakes import stub_wall_clock
from wfc.canvas.state import CanvasTabs, DrawNotFound

T0 = 1_800_000_000.0


def _open(tabs: CanvasTabs, loop: asyncio.AbstractEventLoop, *tab_ids: str) -> dict:
    """Open an event stream for each tab; returns each tab's queue."""
    queues = {}
    for tab_id in tab_ids:
        queues[tab_id] = asyncio.Queue()
        tabs.subscribe(tab_id, loop, queues[tab_id])
    return queues


@pytest.fixture
def loop():
    """An event loop the streams' queues belong to (never run: events queue up)."""
    event_loop = asyncio.new_event_loop()
    yield event_loop
    event_loop.close()


def test_two_pushes_in_one_clock_tick_make_the_second_pusher_active(monkeypatch, loop):
    stub_wall_clock(monkeypatch, T0)
    tabs = CanvasTabs()
    _open(tabs, loop, "tab-a", "tab-b")
    for _ in range(3):
        tabs.push("tab-a", None, [], None)
        tabs.push("tab-b", None, [], None)
        assert tabs.open_tab(None).tab_id == "tab-b"
        tabs.push("tab-a", None, [], None)
        assert tabs.open_tab(None).tab_id == "tab-a"
    assert [t.tab_id for t in tabs.open_tabs()] == ["tab-a", "tab-b"]


def test_a_closed_tab_is_kept_for_a_while_then_forgotten_with_its_unanswered_draws(
        monkeypatch, loop):
    stub_wall_clock(monkeypatch, T0)
    tabs = CanvasTabs()
    queues = _open(tabs, loop, "tab-a", "tab-b")
    tabs.push("tab-a", {"name": "kept", "nodes": []}, [], "s-1")
    draw = tabs.send_draw("tab-a", {"type": "draw"})
    tabs.unsubscribe("tab-a", queues["tab-a"])

    # Reconnecting inside the bound finds the tab as it was and its draw re-sent.
    stub_wall_clock(monkeypatch, T0 + CanvasTabs.CLOSED_TAB_SECONDS - 1)
    tabs.push("tab-b", None, [], None)
    again = _open(tabs, loop, "tab-a")
    assert tabs.open_tab("tab-a").name == "kept"
    assert again["tab-a"].get_nowait()["drawId"] == draw.draw_id
    tabs.unsubscribe("tab-a", again["tab-a"])

    # Closed past the bound: the tab and the draw held for it are gone.
    stub_wall_clock(monkeypatch, T0 + 2 * CanvasTabs.CLOSED_TAB_SECONDS)
    tabs.push("tab-b", None, [], None)
    fresh = _open(tabs, loop, "tab-a")
    assert tabs.open_tab("tab-a").pipeline is None
    assert fresh["tab-a"].empty(), "a forgotten tab's draw was sent again"
    with pytest.raises(DrawNotFound):
        tabs.answer(draw.draw_id, {"outcome": "dismissed"})
    assert tabs.last_draw("tab-a") is None


def test_past_the_most_closed_tabs_kept_the_longest_closed_are_forgotten(monkeypatch, loop):
    tabs = CanvasTabs()
    total = CanvasTabs.KEEP_CLOSED_TABS + 5
    for i in range(total):
        stub_wall_clock(monkeypatch, T0 + i)
        queues = _open(tabs, loop, f"tab-{i}")
        tabs.push(f"tab-{i}", {"name": f"p{i}", "nodes": []}, [], None)
        tabs.unsubscribe(f"tab-{i}", queues[f"tab-{i}"])

    _open(tabs, loop, "tab-5", "tab-4")
    assert tabs.open_tab("tab-5").name == "p5"
    assert tabs.open_tab("tab-4").pipeline is None


def test_a_draw_nobody_answers_is_dropped_past_its_bound_while_the_tab_stays_open(
        monkeypatch, loop):
    stub_wall_clock(monkeypatch, T0)
    tabs = CanvasTabs()
    _open(tabs, loop, "tab-a")
    old = tabs.send_draw("tab-a", {"type": "draw"})

    stub_wall_clock(monkeypatch, T0 + CanvasTabs.UNANSWERED_DRAW_SECONDS - 1)
    tabs.push("tab-a", None, [], None)
    assert tabs.last_draw("tab-a") is old

    stub_wall_clock(monkeypatch, T0 + CanvasTabs.UNANSWERED_DRAW_SECONDS + 1)
    new = tabs.send_draw("tab-a", {"type": "draw"})
    assert tabs.last_draw("tab-a") is new
    with pytest.raises(DrawNotFound):
        tabs.answer(old.draw_id, {"outcome": "dismissed"})
    assert tabs.answer(new.draw_id, {"outcome": "dismissed"}) is new


class _AnsweredAsTheWaitEnds(Future):
    """A draw's answer that the tab gives just as the route's wait times out."""

    def __init__(self, land) -> None:
        super().__init__()
        self._land = land

    def result(self, timeout=None):
        if timeout is not None and not self.done():
            self._land()
            raise FutureTimeout()
        return super().result(timeout)


def test_an_answer_landing_as_the_wait_times_out_agrees_with_what_the_agent_is_told(loop):
    tabs = CanvasTabs()
    _open(tabs, loop, "tab-a")
    draw = tabs.send_draw("tab-a", {"type": "draw"})
    late = []
    draw.answer = _AnsweredAsTheWaitEnds(
        lambda: late.append(tabs.answer(draw.draw_id, {"outcome": "dismissed"}).waited_out))

    told = tabs.wait_answer(draw, 0.1)

    # The tab's answer said "not late", so the agent hears the answer, not "showing".
    assert late == [False]
    assert told == {"outcome": "dismissed"}


def test_an_answer_after_the_wait_ended_is_late(loop):
    tabs = CanvasTabs()
    _open(tabs, loop, "tab-a")
    draw = tabs.send_draw("tab-a", {"type": "draw"})
    assert tabs.wait_answer(draw, 0.01) is None
    assert tabs.answer(draw.draw_id, {"outcome": "dismissed"}).waited_out is True
