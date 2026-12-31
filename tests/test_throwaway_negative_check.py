"""Throwaway: fails on purpose to show that CI goes red. Never merge."""


def test_fails_on_purpose():
    assert False, "fails on purpose (negative check for the sharded CI)"
