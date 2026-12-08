"""AGENT.md is a deliverable, so it gets tests.

Two reasons it needs them. First, it is the single copy of the calling-agent
instructions, so a drift between it and the code is a real defect. Second, the
host-agnostic requirement is a property of this file's text: the moment it
names a host product it stops being portable, and nothing but a test will
notice.
"""

from __future__ import annotations

import re

import pytest
from .conftest import PACKAGE_ROOT, RULES_DIR, TEST_CLUSTER, run_rules

AGENT_MD = PACKAGE_ROOT / "AGENT.md"
README = PACKAGE_ROOT / "README.md"


@pytest.fixture(scope="module")
def text() -> str:
    return AGENT_MD.read_text(encoding="utf-8")


def test_agent_md_exists():
    assert AGENT_MD.is_file()


def test_agent_md_has_no_frontmatter(text):
    """A host-parsed header would make this file belong to one harness."""
    assert not text.startswith("---"), "AGENT.md must not open with frontmatter"
    first = text.splitlines()[0]
    assert first == "# llm-d rule pack — instructions for the calling agent"
    for key in ("name:", "description:", "allowed-tools:", "model:", "tools:"):
        assert not re.match(rf"^{re.escape(key)}", text, re.MULTILINE), key


def test_agent_md_names_no_host_product(text):
    """The literal portability check. It addresses "the calling agent" and
    never a specific product."""
    lowered = text.lower()
    for word in ("claude", "anthropic", "gpt", "openai", "gemini", "langchain", "copilot", "cursor"):
        assert word not in lowered, f"AGENT.md mentions {word!r}"
    assert "calling agent" in lowered


def test_agent_md_addresses_something_that_might_not_be_an_llm(text):
    """The package must work with no agent present at all, so the document
    has to read sensibly to a person too."""
    assert "If you are a person" in text


def test_all_seven_hard_rules_are_present(text):
    body = text[text.index("## Hard rules") : text.index("## Commands")]
    for n in range(1, 8):
        assert re.search(rf"^{n}\.\s+\*\*", body, re.MULTILINE), f"hard rule {n} missing"
    assert len(re.findall(r"^\d+\.\s+\*\*", body, re.MULTILINE)) == 7


@pytest.mark.parametrize(
    "needle",
    [
        "READ-ONLY",
        "NEVER send inference requests",
        "You do not compute numbers",
        "It never means fine",
        "No cluster shell access",
        "failed collection, not a clean bill",
        "Scheduling is your decision",
    ],
)
def test_each_hard_rule_states_its_point(text, needle):
    assert needle in text


def test_the_no_arithmetic_rule_lists_what_is_forbidden(text):
    """"Do not compute" is too vague to follow. The forbidden operations have
    to be named, including the prose ones like "roughly double" that do not
    look like arithmetic."""
    for phrase in ("divide, multiply, add, or subtract", "roughly double", "convert units"):
        assert phrase in text
    assert "not currently measured" in text, "needs the escape hatch, or the rule is unusable"


def test_the_absent_rule_names_the_json_fields(text):
    assert "`value` is `null`" in text
    assert '`"not collected"`' in text
    assert "There is no zero to misread" in text


def test_the_absent_rule_forbids_the_three_wrong_writeups(text):
    for wrong in ('"no problem found"', '"0%"', '"clean"'):
        assert wrong in text


def test_the_no_inference_rule_explains_the_temptation(text):
    """A prohibition without its reason gets rationalized away. This one has
    a specific documented trap behind it."""
    assert "error counters only appear after a real" in text
    assert "upstream documentation suggests sending test traffic" in text


def test_the_shell_access_rule_explains_the_silent_failure(text):
    assert "empty file, not an error" in text


def test_all_three_commands_are_documented(text):
    body = text[text.index("## Commands") :]
    for sub in ("lint", "status", "run"):
        assert f"python3 -m detectors.rule_pack {sub}" in body


def test_status_is_documented_as_advisory(text):
    section = text[text.index("### `status`") : text.index("### `run`")]
    assert "runs nothing" in text[text.index("### `status`") : text.index("### `status`") + 120]
    assert "`recommend` is a hint" in section
    assert "You are free to ignore it" in section
    assert "Nothing in this package" in section
    assert "will not start a run" in section


def test_status_exit_codes_in_the_doc_match_the_code(text):
    section = text[text.index("### `status`") : text.index("### `run`")]
    for code, const in (
        (0, run_rules.EXIT_STATUS_READY),
        (20, run_rules.EXIT_STATUS_NO_NEW_DATA),
        (21, run_rules.EXIT_STATUS_UNREACHABLE),
        (22, run_rules.EXIT_STATUS_LINT),
        (23, run_rules.EXIT_STATUS_SAFETY),
    ):
        assert code == const
        assert f"`{code}`" in section
    assert "never returns `2`–`9`" in section


def test_run_exit_codes_in_the_doc_match_the_code(text):
    section = text[text.index("### `run`") : text.index("## Steps")]
    assert "`0` all clear" in section
    assert "`7` findings" in section
    assert "`6` partial" in section
    assert "`2`, `3`, `4`, `8` mean no usable output" in section
    assert run_rules.EXIT_OK == 0 and run_rules.EXIT_FINDINGS == 7
    assert run_rules.EXIT_DEGRADED == 6 and run_rules.EXIT_BUDGET == 9
    assert run_rules.EXIT_CONFIG == 2 and run_rules.EXIT_SAFETY == 3
    assert run_rules.EXIT_UNREACHABLE == 4 and run_rules.EXIT_LINT == 8


def test_the_doc_promises_no_scheduling_flag_and_the_cli_has_none(text):
    assert "no cron entry, no timer, no daemon" in text
    help_text = run_rules.build_parser().format_help()
    for flag in ("--every", "--interval", "--schedule", "--daemon", "--watch"):
        assert flag not in text or "no " in text  # the doc may name them as absent
        assert f"{flag} " not in help_text.replace("no --every, --interval, --schedule, --daemon or", "")


def test_the_seven_steps_are_present(text):
    body = text[text.index("## Steps") : text.index("## Note format")]
    numbers = re.findall(r"^(\d+)\.", body, re.MULTILINE)
    assert numbers == ["1", "2", "3", "4", "5", "6", "7"]


def test_step_five_names_the_invalidating_sanity_rule(text):
    """The old router rule was deleted in Phase 1 step 9; the traffic block
    above it in step 5 does its job."""
    body = text[text.index("## Steps") : text.index("## Note format")]
    assert "-is-the-only-router" not in body
    assert "flow-control-stale-endpoints" in body
    assert "telemetry scraping" in body, "stale endpoints must not be read as overload"


def test_step_six_forbids_computing_differences(text):
    body = text[text.index("## Steps") : text.index("## Note format")]
    assert "do **not** compute" in body
    assert '"Was ok, now warn" is allowed' in body


def test_the_note_format_is_inlined_not_cross_referenced(text):
    """AGENT.md must stand alone. A pointer at "§7 of the spec" is useless to
    a reader who only has the package."""
    assert "## Note format" in text
    for heading in (
        "## What changed since the last run",
        "## Findings",
        "## Standing known states",
        "## Coverage gaps",
        "## All rules",
        "## Rule pack gaps",
    ):
        assert heading in text
    assert "**Bottom line:**" in text
    assert "**Run:**" in text
    assert "**Scope:**" in text
    assert not re.search(r"§\s*\d", text), "no spec section cross-references"
    assert "of the spec" not in text


def test_the_prioritization_list_has_seven_tiers(text):
    body = text[text.index("## How to prioritize") : text.index("## Standing known states — mention")]
    numbers = re.findall(r"^(\d+)\.", body, re.MULTILINE)
    assert numbers == ["1", "2", "3", "4", "5", "6", "7"]


def test_drift_exceeded_is_its_own_prioritization_tier(text):
    """Drift does not change severity, so if it were not its own tier it would
    be invisible on a healthy cluster -- which is the only kind of cluster
    this pack runs against."""
    body = text[text.index("## How to prioritize") : text.index("## Standing known states — mention")]
    assert "`drift_exceeded: true`" in body
    # The doc is hard-wrapped, so compare on normalized whitespace rather than
    # on the exact line breaks.
    flat = " ".join(body.split())
    assert "most interesting category on a healthy cluster" in flat
    assert "how a static rule pack notices change at all" in flat


def test_headroom_warn_is_its_own_tier(text):
    """The downgrade floor is `warn`, so a downgraded crit lands here. If the
    doc had no headroom tier, those rules would have nowhere to be reported."""
    body = text[text.index("## How to prioritize") : text.index("## Standing known states — mention")]
    assert "`classification: headroom`" in body
    assert "`classification: incident_candidate`" in body


def test_the_six_standing_known_states_are_listed(text):
    body = text[text.index("## Standing known states — mention") : text.index("## Confidence handling")]
    bullets = [line for line in body.splitlines() if line.startswith("- `")]
    assert len(bullets) == 6
    for rule_id in (
        "mfu-metrics-structurally-dead",
        "latency-predictor-absent",
        "request-outcome-waste",
        "kv-block-histograms-prefill-only",
        "prefill-kv-imbalance",
        "nixl-kv-expired-reqs",
    ):
        assert rule_id in body


def test_every_standing_known_state_is_a_real_rule_id(rules):
    """A doc that names a rule which does not exist sends the reader looking
    for something that was renamed or dropped."""
    text = AGENT_MD.read_text(encoding="utf-8")
    body = text[text.index("## Standing known states — mention") : text.index("## Confidence handling")]
    ids = {r.id for r in rules}
    named = re.findall(r"^- `([a-z0-9-]+)`", body, re.MULTILINE)
    assert len(named) == 6
    for rule_id in named:
        assert rule_id in ids, f"AGENT.md names {rule_id}, which is not in the pack"


def test_confidence_handling_is_mandatory_not_optional(text):
    body = text[text.index("## Confidence handling") : text.index("## Tone")]
    assert "**must**" in body
    assert "confidence_note" in body


def test_every_rule_the_doc_requires_a_note_for_has_one(rules):
    for rule in rules:
        if rule.confidence in {"low", "medium"}:
            assert rule.confidence_note, rule.id


def test_the_tone_section_matches_the_house_style(text):
    body = text[text.index("## Tone") :]
    assert "Plain English" in body
    assert "Short sentences" in body
    assert "Lead with the answer" in body


def test_agent_md_contains_no_emoji(text):
    """Emoji in an operations note is noise, and it breaks plain-text diffs."""
    for char in text:
        assert ord(char) < 0x2190 or char in "—·–’“”…≥", f"non-text character {char!r}"


def test_agent_md_mentions_the_classify_helper_by_name(text):
    """Hard rule 6 offloads a judgement to the package. The helper has to be
    callable under the name the doc gives."""
    assert "classify_report_input(path)" in text
    assert callable(run_rules.classify_report_input)


def test_the_doc_says_the_scope_comes_from_cluster_yaml(text):
    """Since Phase 1 step 5 the namespace and EPP come from cluster.yaml, so
    the doc points there and names neither."""
    assert "cluster.yaml" in text and "--cluster" in text
    for name in run_rules.cluster_values(TEST_CLUSTER):
        assert name not in text, name


def test_the_rule_count_in_the_doc_matches_the_pack(text, rules):
    assert f"{len(rules)} Prometheus rules" in text


# --------------------------------------------------------------------------- #
# README
# --------------------------------------------------------------------------- #


def test_readme_exists_and_covers_install_and_invocation():
    assert README.is_file()
    text = README.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "install" in lowered
    assert "requirements.txt" in text
    assert "python3.11" in lowered or "python 3.11" in lowered
    for sub in ("run", "lint", "status"):
        assert f"-m detectors.rule_pack {sub}" in text


def test_readme_points_at_agent_md_rather_than_restating_it():
    text = README.read_text(encoding="utf-8")
    assert "AGENT.md" in text


def test_readme_names_no_host_product():
    """The package stays portable, so the prose must not assume one
    harness."""
    lowered = README.read_text(encoding="utf-8").lower()
    for word in ("claude", "anthropic", "gpt", "gemini", "copilot"):
        assert word not in lowered, f"README mentions {word!r}"
