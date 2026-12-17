"""The memory seam's own lookups (ascender.seams.memory), in-process.

`looked_at` must find a case on a pool the case only names in `also_pools`,
not only on its own pool. `read_fact` reads one knowledge fact file and
returns None for a file that is not one, instead of raising.
"""
from __future__ import annotations

from pathlib import Path

from ascender.cases import store
from ascender.seams import memory


def _case(ws: Path, case_id: str, pool: str, *, also=(), fps=(), label="slow-start",
          closed=False) -> None:
    c = store.new_case(case_id=case_id, cluster_id="c1", pool_id=pool, namespace="ns",
                       title=f"case {case_id}", cause_label=label, baseline={},
                       goal={"goal_id": "g1", "priority": 1, "why": "test"},
                       opened_by="Avery", opened_from="signals",
                       at="2026-01-02T03:04:05Z")
    c["also_pools"] = list(also)
    for fp in fps:
        store.add_signal(c, {"fingerprint": fp, "key": {"k": fp},
                             "snapshot_id": "2026-01-02", "level": "warn"})
    if closed:
        c["status"], c["stage"] = "closed", "closed"
        c["closed"] = {"as": "nothing-to-do", "reason": "r", "who": "Avery",
                       "source": "t", "at": "2026-01-03T00:00:00Z"}
        c["verdict"] = {"level": "nothing-to-do"}
    store.LocalWorkQueue(ws).save(c)


# -- looked_at --------------------------------------------------------------- #


def test_looked_at_finds_a_case_on_a_pool_it_only_names_in_also_pools(tmp_path):
    _case(tmp_path, "c-a", "oak", also=["elm"], fps=["fp1"])
    _case(tmp_path, "c-b", "pine", fps=["fp1"])
    rows = memory.local(tmp_path).looked_at("elm", fingerprints=["fp1"])
    assert [r["case_id"] for r in rows] == ["c-a"]
    assert rows[0]["matched"] == ["fp1"]


def test_looked_at_matches_by_label_and_says_how_a_closed_case_ended(tmp_path):
    _case(tmp_path, "c-a", "oak", label="slow-start", closed=True)
    _case(tmp_path, "c-b", "oak", label="other")
    rows = memory.local(tmp_path).looked_at("oak", label="slow-start")
    assert rows == [{"case_id": "c-a", "status": "closed", "stage": "closed",
                     "closed": rows[0]["closed"], "verdict": "nothing-to-do",
                     "matched": ["cause label"]}]
    assert rows[0]["closed"]["as"] == "nothing-to-do"


def test_looked_at_with_no_fingerprint_and_no_label_finds_nothing(tmp_path):
    _case(tmp_path, "c-a", "oak", fps=["fp1"])
    assert memory.local(tmp_path).looked_at("oak") == []


def test_looked_at_on_an_empty_workspace_finds_nothing(tmp_path):
    assert memory.local(tmp_path).looked_at("oak", fingerprints=["fp1"], label="x") == []


# -- read_fact --------------------------------------------------------------- #


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "fact.md"
    p.write_text(text, encoding="utf-8")
    return p


def test_read_fact_returns_the_front_matter_with_the_body_and_path(tmp_path):
    p = _write(tmp_path, "---\ntitle: Warm pods first\nstate: approved\n"
                         "tags: [generic]\n---\n\n  The body.  \n")
    assert memory.read_fact(p) == {"title": "Warm pods first", "state": "approved",
                                   "tags": ["generic"], "body": "The body.",
                                   "path": str(p)}


def test_read_fact_with_empty_front_matter_keeps_only_body_and_path(tmp_path):
    p = _write(tmp_path, "---\n---\nbody\n")
    assert memory.read_fact(p) == {"body": "body", "path": str(p)}


def test_read_fact_without_front_matter_is_none(tmp_path):
    assert memory.read_fact(_write(tmp_path, "title: x\n---\nbody\n")) is None


def test_read_fact_with_unclosed_front_matter_is_none(tmp_path):
    assert memory.read_fact(_write(tmp_path, "---\ntitle: x\n")) is None


def test_read_fact_with_bad_yaml_is_none(tmp_path):
    assert memory.read_fact(_write(tmp_path, "---\ntitle: [x\n---\nbody\n")) is None


def test_read_fact_whose_front_matter_is_not_a_mapping_is_none(tmp_path):
    assert memory.read_fact(_write(tmp_path, "---\n- a\n- b\n---\nbody\n")) is None
