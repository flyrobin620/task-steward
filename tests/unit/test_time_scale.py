"""The wait headroom of the tests: CI values in GitHub Actions, several times them elsewhere (T393,
docs/development/testing-layers.md)."""

from __future__ import annotations

import pytest

from tests.support import LOCAL_TIME_SCALE, TIME_SCALE_ENV, slack, time_scale


def test_ci_keeps_the_values_and_a_local_run_scales_them(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TIME_SCALE_ENV, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert time_scale() == 1 and slack(120) == 120
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert LOCAL_TIME_SCALE >= 5
    assert time_scale() == LOCAL_TIME_SCALE and slack(120) == 120 * LOCAL_TIME_SCALE


def test_the_variable_sets_the_scale_anywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv(TIME_SCALE_ENV, "3")
    assert slack(10) == 30
    monkeypatch.delenv("GITHUB_ACTIONS")
    monkeypatch.setenv(TIME_SCALE_ENV, "1")
    assert slack(10) == 10


@pytest.mark.parametrize("raw", ["0.5", "0", "-2", "nan", "inf", "many"])
def test_a_scale_below_one_or_not_a_number_is_refused(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(TIME_SCALE_ENV, raw)
    with pytest.raises(ValueError):
        time_scale()
