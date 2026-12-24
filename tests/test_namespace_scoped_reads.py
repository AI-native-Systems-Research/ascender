"""A pool's checks skip the chunk files named for another namespace
(windows.Series.scoped), and every daily check gives the same bytes as
when it read them all.

Made-up days only, under tmp_path: phase3_fakes' oak and elm sharing
`shared-serving` with pine on its own, and tier_fakes' oak in
`oak-serving` with busy, tier and stall data. The chunk files are split as
the recorder names them when a day exports several namespaces
(`<HHMM>.<namespace>.json.gz`, by `exported_namespace` for GPU metrics).
No network, no real data.
"""
from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

import pytest

import phase3_fakes as fk
import stall_fakes as sf
from ascender import busy, goals, routers, shape, stalls, tiers
from ascender import windows as wr
from test_busy import write_day as busy_day
from test_stalls import hung, peers

DAY = sf.DAY
OTHER = "elm-serving"

CHECKS = (
    ("busy.json", busy.find_day, busy.write),
    ("goals.json", goals.check_day, goals.write),
    ("shape.json", shape.check_day, shape.write),
    ("tiers.json", tiers.check_day, tiers.write),
    ("routers.json", routers.check_day, routers.write),
    ("stalls.json", stalls.check_day, stalls.write),
)


def _rows(path: Path) -> list[dict]:
    doc = json.loads(gzip.decompress(path.read_bytes()))
    return doc.get("body", doc)["data"]["result"]


def _save(path: Path, rows: list[dict]) -> None:
    body = {"status": "success", "data": {"resultType": "matrix", "result": rows}}
    path.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))


def _scope_of(metric: str, lab: dict) -> str | None:
    """The namespace the recorder would file a series under."""
    return lab.get("exported_namespace" if metric.startswith("DCGM_") else "namespace")


def split(snap: Path, copy_to: str | None = None) -> None:
    """Each <HHMM>.json.gz as one file per namespace; a series with no
    namespace stays in the plain file. copy_to: also file a copy of every
    namespaced series under that namespace (another namespace's day)."""
    for f in sorted((snap / "series").glob("*/*.json.gz")):
        metric, hhmm = f.parent.name, f.name.split(".")[0]
        by: dict[str | None, list[dict]] = {}
        for r in _rows(f):
            by.setdefault(_scope_of(metric, r["metric"]), []).append(r)
            if copy_to and _scope_of(metric, r["metric"]) is not None:
                lab = {k: (copy_to if k in ("namespace", "exported_namespace") else v)
                       for k, v in r["metric"].items()}
                by.setdefault(copy_to, []).append(dict(r, metric=lab))
        f.unlink()
        for ns, rows in by.items():
            _save(f.parent / (f"{hhmm}.json.gz" if ns is None else f"{hhmm}.{ns}.json.gz"),
                  rows)


def run(ws: Path, day: str, monkeypatch, *, scoped: bool) -> tuple[dict[str, str], list[str]]:
    """Every check's document as bytes, and the chunk files opened, in a
    copy of the workspace (so one run never reads the other's files)."""
    here = ws.parent / f"{ws.name}-{'scoped' if scoped else 'all'}"
    shutil.copytree(ws, here)
    opened: list[str] = []
    read = wr.read_chunk
    with monkeypatch.context() as m:
        m.setattr(wr, "read_chunk", lambda p: (opened.append(Path(p).name), read(p))[1])
        if not scoped:
            m.setattr(wr.Series, "scoped", lambda self, ns: self)
        out = {}
        for name, check, write in CHECKS:
            doc = check(here, day)
            write(here, doc)                   # the goal check reads busy.json
            out[name] = json.dumps(doc, sort_keys=True).replace(str(here), "<ws>")
    return out, opened


def rich_day(ws: Path) -> Path:
    """oak in oak-serving: busy periods, waiting requests, tier histograms
    and one hung server."""
    busy_day(ws, busy_spans=[(3 * 3600, 4 * 3600)], waiting=[(3 * 3600, 3 * 3600 + 900)],
             tiers_hist=True)
    sf.write_day(ws, [hung(), *peers()])
    return ws / "snapshots" / DAY


def _same(ws, day, monkeypatch):
    all_, opened_all = run(ws, day, monkeypatch, scoped=False)
    scoped, opened_scoped = run(ws, day, monkeypatch, scoped=True)
    for name in all_:
        assert scoped[name] == all_[name], name
    return opened_all, opened_scoped


def test_one_namespace_in_plain_files_reads_the_same_files(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    rich_day(ws)
    opened_all, opened_scoped = _same(ws, DAY, monkeypatch)
    assert opened_scoped == opened_all and opened_all


def test_another_namespaces_files_are_not_opened_and_change_nothing(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    split(rich_day(ws), copy_to=OTHER)
    opened_all, opened_scoped = _same(ws, DAY, monkeypatch)
    assert any(OTHER in f for f in opened_all)
    assert opened_scoped and not any(OTHER in f for f in opened_scoped)
    assert opened_scoped == [f for f in opened_all if OTHER not in f]


@pytest.mark.parametrize("files", ["plain", "split"])
def test_two_namespaces_and_two_pools_sharing_one_give_the_same_bytes(
        tmp_path, monkeypatch, files):
    ws = tmp_path / "ws"
    fk.write_workspace(ws)
    snap = fk.write_day(ws, DAY)
    if files == "split":
        split(snap)
        names = {f.name for f in (snap / "series").glob("*/*.json.gz")}
        assert any("shared-serving" in n for n in names) and any("pine-serving" in n
                                                                 for n in names)
    opened_all, opened_scoped = _same(ws, DAY, monkeypatch)
    if files == "split":
        assert len(opened_scoped) < len(opened_all)
    else:
        assert opened_scoped == opened_all


# --------------------------------------------------------------------------- #
# The reader itself
# --------------------------------------------------------------------------- #


def _write(snap: Path, metric: str, name: str, rows: list[tuple[dict, list]]) -> None:
    d = snap / "series" / metric
    d.mkdir(parents=True, exist_ok=True)
    _save(d / name, [{"metric": lab, "values": [[t, str(v)] for t, v in pts]}
                     for lab, pts in rows])


T0 = wr.day_start(DAY)
RISE = [(T0 + i * 30, float(i)) for i in range(121)]


def test_file_namespace_reads_the_recorders_names():
    assert wr.file_namespace(Path("0000.json.gz")) is None
    assert wr.file_namespace(Path("1200.oak-serving.json.gz")) == "oak-serving"
    assert wr.file_namespace(Path("0000.a.b.json.gz")) is None     # not a recorder name
    assert wr.file_namespace(Path("notes.txt")) is None


def test_a_scoped_view_reads_plain_files_and_its_own_namespaces(tmp_path, monkeypatch):
    _write(tmp_path, "c_total", "0000.json.gz", [({"pod": "plain"}, RISE)])
    _write(tmp_path, "c_total", "0000.oak.json.gz", [({"namespace": "oak", "pod": "a"}, RISE)])
    _write(tmp_path, "c_total", "0000.elm.json.gz", [({"namespace": "elm", "pod": "b"}, RISE)])
    opened: list[str] = []
    read = wr.read_chunk
    monkeypatch.setattr(wr, "read_chunk", lambda p: (opened.append(Path(p).name), read(p))[1])
    s = wr.Series(tmp_path)
    oak = s.scoped("oak")
    assert len(oak.files("c_total")) == 3                 # every file is still listed
    pods = sorted(lab["pod"] for chunk in oak.chunks("c_total") for lab, _ in chunk)
    assert pods == ["a", "plain"]
    assert sorted(opened) == ["0000.json.gz", "0000.oak.json.gz"]
    assert sorted(lab["pod"] for lab, _ in oak.get("c_total")) == ["a", "plain"]
    assert s.scoped("oak") is oak and s.scoped(None) is s and oak.scoped("oak") is oak
    with pytest.raises(ValueError):
        oak.scoped("elm")
    s._cache.clear()                                       # clears the view's reads too
    opened.clear()
    oak.get("c_total")
    assert sorted(opened) == ["0000.json.gz", "0000.oak.json.gz"]


def test_a_metric_read_whole_is_given_to_a_view_without_reading_again(tmp_path, monkeypatch):
    _write(tmp_path, "c_total", "0000.oak.json.gz", [({"namespace": "oak", "pod": "a"}, RISE)])
    _write(tmp_path, "c_total", "0000.elm.json.gz", [({"namespace": "elm", "pod": "b"}, RISE)])
    s = wr.Series(tmp_path)
    whole = s.get("c_total")
    monkeypatch.setattr(wr, "read_chunk", lambda p: pytest.fail(f"read {p} again"))
    assert list(s.scoped("oak").chunks("c_total")) == [whole]
    assert s.scoped("oak").get("c_total") is whole


def test_only_another_namespaces_files_reads_as_none_of_the_pools(tmp_path):
    _write(tmp_path, "c_total", "0000.elm.json.gz", [({"namespace": "elm", "pod": "b"}, RISE)])
    keep = wr.in_namespace("oak")
    whole = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", keep=keep)
    view = wr.counter_table(wr.Series(tmp_path).scoped("oak"), "c_total", DAY, "1h", keep=keep)
    assert (view.missing, view.why) == (whole.missing, whole.why) == (
        wr.NO_SERIES, "none of c_total's series is the pool's")
    assert wr.Series(tmp_path).scoped("oak").get("c_total") == []
    assert wr.Series(tmp_path).scoped("oak").get("other") is None
    none = wr.counter_table(wr.Series(tmp_path).scoped("oak"), "other", DAY, "1h", keep=keep)
    assert none.why == "no raw data for other in the snapshot (series/other)"
