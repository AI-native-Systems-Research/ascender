"""Every place that tells the owner about a new namespace says the same
thing (issue #423, "Words"): a pool in a namespace no pool is in always
asks the owner first, also under the standing rule, because watching it
widens the daily reads (A6, A7)."""

from pathlib import Path

from ascender import detect, plain, standing_rule
from ascender.changes import run
from ascender.collect import kube

ROOT = Path(__file__).resolve().parents[1]
BOTH = "A6, A7"


def test_the_standing_rule_lists_a_new_namespace_as_always_asking():
    asks = [x for x in standing_rule.STILL_ASKS if "namespace no pool is in" in x]
    assert len(asks) == 1 and BOTH in asks[0] and "daily reads" in asks[0]
    # The rule's own step says it never covers one, in the same words.
    step = standing_rule.LIST[standing_rule.CLUSTER_CHANGE]
    assert "Never a pool in a namespace no pool is in" in step and BOTH in step


def test_the_up_front_question_at_setup_names_it_among_what_still_asks():
    text = (ROOT / "skills" / "ascender-bootstrap" / "references"
            / "standing-rule.md").read_text(encoding="utf-8")
    still = text.split("It still asks you for", 1)[1].split("it never changes", 1)[0]
    assert "a pool in a\n> namespace Ascender does not read yet" in still
    page = (ROOT / "docs" / "starter" / "setup.html").read_text(encoding="utf-8")
    assert "a pool in a namespace no pool is in, and anything that changes the cluster " \
           "still ask you" in page


def test_the_card_says_a_new_namespace_is_the_owners_go_for_both_reads():
    for kind in ("possible-new-pool", "servers-undeclared-ns"):
        declare = dict(run._POOL_CHOICES[kind])["declare"]
        assert f"your go, {BOTH})" in declare, kind
    assert f"widens the daily reads ({BOTH})" in run.new_namespace_words("ns-b")
    assert f"your call ({BOTH})" in plain.KINDS["cluster-change"]["affects"]


def test_kube_detect_and_the_reference_say_the_same():
    assert f"also under the standing rule, since it widens the daily reads\n  ({BOTH})" \
        in kube.__doc__
    assert f"watching a new namespace widens the daily reads, so it\n     needs your go " \
           f"({BOTH})" in detect.__doc__
    ref = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
    assert f"daily reads ({BOTH}). Its card names the new reads" in ref
    assert f"(a new namespace means new\n  daily reads, {BOTH})" in ref
    assert "watching a new namespace needs your go,\nA6 and A7" in ref
