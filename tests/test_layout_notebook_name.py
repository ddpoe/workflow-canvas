"""Layout unit: the starter notebook's file name, named for the combination opened.

The decision table of ``layout.notebook_filename``: a wired session with and
without a sample, an env-only session with sorted samples and alone, the
long form past ``NOTEBOOK_NAME_MAX_CHARS``, and characters a file name
cannot hold. Expectations are typed out, never computed with the function.
"""
from __future__ import annotations

import re

import pytest
from axiom_annotations import workflow

from wfc import layout

TABLE = [
    # (case, keyword arguments, literal file name)
    ("wired-with-sample", dict(module="seg", method="segment", samples=["s1"]),
     "seg.segment@s1.ipynb"),
    ("wired-no-sample", dict(module="seg", method="segment"), "seg.segment.ipynb"),
    ("wired-ignores-env", dict(env="image-io", module="seg", method="segment",
                               samples=["s1"]),
     "seg.segment@s1.ipynb"),
    ("env-samples-sorted", dict(env="image-io", samples=["b", "a"]),
     "image-io@a+b.ipynb"),
    ("env-sample-named-once", dict(env="image-io", samples=["a", "a"]),
     "image-io@a.ipynb"),
    ("env-alone", dict(env="image-io"), "image-io.ipynb"),
    ("unholdable-characters", dict(env="image-io", samples=["x/y", 'a:b"c']),
     "image-io@a%3Ab%22c+x%2Fy.ipynb"),
    ("join-character-in-a-name", dict(env="image-io", samples=["a+b"]),
     "image-io@a%2Bb.ipynb"),
]

_LONG_FORM = re.compile(r"^image-io@(\d+)-samples-([0-9a-f]{8})\.ipynb$")


@pytest.mark.parametrize("kwargs,expected",
                         [pytest.param(kw, name, id=case) for case, kw, name in TABLE])
@workflow(purpose="A session's starter notebook is named for what it opened, "
                  "spelled like a draft string: <module>.<method>[@<sample>] "
                  "for a wired session (no env), <env>[@<a>+<b>] for an "
                  "env-only one with its samples sorted and named once; a "
                  "character a file name cannot hold is written %XX",
          inputs="One row of the decision table: the env, module, method and "
                 "samples a session opened",
          outputs="Exactly the row's literal file name")
def test_the_notebook_name_decision_table(kwargs, expected):
    assert layout.notebook_filename(**kwargs) == expected


@workflow(purpose="Past NOTEBOOK_NAME_MAX_CHARS the name takes its long form, "
                  "<env>@<n>-samples-<short hash>.ipynb: the same set in any "
                  "order gives one name, two different sets give two",
          inputs="Two long sample sets that differ in one name",
          outputs="Two long-form names, each within the limit")
def test_a_long_sample_list_takes_the_short_form():
    many = [f"sample-{i:03d}" for i in range(12)]
    other = many[:-1] + ["sample-999"]
    name = layout.notebook_filename(env="image-io", samples=many)
    match = _LONG_FORM.match(name)
    assert match and match.group(1) == "12"
    assert len(name) <= layout.NOTEBOOK_NAME_MAX_CHARS
    assert layout.notebook_filename(env="image-io", samples=list(reversed(many))) == name
    other_name = layout.notebook_filename(env="image-io", samples=other)
    assert _LONG_FORM.match(other_name)
    assert other_name != name
    # Just under the limit, the name is spelled out.
    short = layout.notebook_filename(env="image-io", samples=["s" * 80])
    assert short == f"image-io@{'s' * 80}.ipynb"


def test_a_notebook_needs_a_method_or_an_env():
    """With neither a module and method nor an env there is nothing to name it for."""
    with pytest.raises(ValueError, match="neither was given"):
        layout.notebook_filename(samples=["s1"])
    with pytest.raises(ValueError, match="neither was given"):
        layout.notebook_filename(method="segment")
