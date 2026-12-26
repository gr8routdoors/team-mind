"""Marks tests for things Team Mind promises but does not do yet."""

import pytest


def known_gap(gap: str) -> pytest.MarkDecorator:
    """Expect this test to fail on its assertion until ``gap`` is fixed.

    The mark is strict, so the run fails as soon as the test starts passing.
    That is the signal to remove the mark in the pull request with the fix.
    Any error other than a failed assertion still fails the run, so a broken
    test cannot hide behind the mark.
    """
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=gap)
