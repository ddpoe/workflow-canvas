"""The one form of a new pipeline's id: what Execution mints and what a caller may choose."""

from __future__ import annotations

import pytest

from wfc.execution import is_minted_pipeline_id, is_pipeline_id, new_pipeline_id


def test_a_minted_id_has_the_form_a_caller_must_give():
    minted = {new_pipeline_id() for _ in range(20)}
    assert len(minted) == 20
    assert all(is_minted_pipeline_id(pid) and is_pipeline_id(pid) for pid in minted)


@pytest.mark.parametrize("given", [
    "run-2",                                    # a pipeline id, but not one wfc mints
    "8F14E45F-CEEA-467F-A0E6-9C5F1F3C2B9A",     # upper case
    "8f14e45fceea467fa0e69c5f1f3c2b9a",         # no hyphens
    "8f14e45f-ceea-167f-a0e6-9c5f1f3c2b9a",     # version 1
    "../8f14e45f-ceea-467f-a0e6-9c5f1f3c2b9a",  # a path
    "",
])
def test_an_id_in_another_form_is_not_one_a_caller_may_choose(given):
    assert not is_minted_pipeline_id(given)
