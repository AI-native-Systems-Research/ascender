"""The owner's words for a yes (issue #418, part 1): the helper, and the
yeses that keep the code. Made-up workspaces only."""
from __future__ import annotations

import pytest

from ascender import owner_words, standing_rule as SR
from test_standing_rule import ATTENDED, _events_bytes, _yes, ws  # noqa: F401


def test_words_need_not_hold_the_code_and_say_whether_they_do():
    assert owner_words.check("0123456789ab", "yes, go ahead") is False
    assert owner_words.check("0123456789ab", "yes 0123456789ab") is True


@pytest.mark.parametrize("quote", [None, "", "   ", "\n"])
def test_no_words_are_refused_with_the_callers_error(quote):
    class Mine(Exception):
        pass
    with pytest.raises(Mine, match="the owner's own words"):
        owner_words.check("0123456789ab", quote, Mine)


def test_the_standing_rule_still_needs_the_code_with_a_right_digest(ws):  # noqa: F811
    """The standing rule gives the agent new powers, so it keeps the code."""
    with pytest.raises(SR.RuleError, match="do not hold the short code"):
        _yes(ws, "on", quote="yes, turn it on")
    assert _events_bytes(ws) is None
