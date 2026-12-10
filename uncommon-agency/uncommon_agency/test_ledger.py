#!/usr/bin/env python3
"""The ledger's own tests.

The behaviour worth testing here is not "does it sum" — summing is easy.
It is the two promises the module makes that a reader would otherwise
have to take on trust:

* traffic that arrived without an agent name is visible as its own
  bucket, and is never folded into somebody's total;
* a request whose token count is unknown is counted as a request and
  NOT counted as zero tokens.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from . import config_paths
import ledger


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Point the ledger at a scratch directory."""
    directory = tmp_path / "ledger"
    monkeypatch.setattr(ledger, "ledger_dir", lambda: directory)
    monkeypatch.setattr(ledger, "_LAST_PRUNE", 0.0)
    return directory


def _entry(**kwargs):
    row = {
        "agent": "friendly",
        "source": "tiiny",
        "target": "tiiny-a",
        "model": "Qwen/Qwen3.6-35B-A3B",
        "prompt": 100,
        "completion": 20,
        "total": 120,
        "counted": True,
    }
    row.update(kwargs)
    return row


def test_a_record_is_written_and_read_back(home):
    assert ledger.record(_entry()) is True
    rows = list(ledger.entries())
    assert len(rows) == 1
    assert rows[0]["agent"] == "friendly"
    assert rows[0]["total"] == 120


def test_the_file_is_one_json_object_per_line(home):
    ledger.record(_entry(total=1))
    ledger.record(_entry(total=2))
    path = next(home.glob("*.jsonl"))
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    for line in lines:
        assert isinstance(json.loads(line), dict)


def test_the_summary_totals_by_day_agent_and_source(home):
    ledger.record(_entry(agent="friendly", source="tiiny", total=100))
    ledger.record(_entry(agent="friendly", source="cloud", total=300))
    ledger.record(_entry(agent="pax", source="local", total=50))
    summary = ledger.summarize(7)
    assert summary["entries"] == 3
    assert summary["totals"]["total"] == 450
    assert summary["totals"]["requests"] == 3
    names = {row["name"]: row["total"] for row in summary["by_agent"]}
    assert names == {"friendly": 400, "pax": 50}
    sources = {row["name"]: row["total"] for row in summary["by_source"]}
    assert sources == {"tiiny": 100, "cloud": 300, "local": 50}
    assert len(summary["by_day"]) == 1


def test_unattributed_traffic_is_a_bucket_and_is_not_folded_into_anybody(home):
    """A request with no agent name must not disappear, and must not be
    charged to somebody else."""
    ledger.record(_entry(agent="friendly", total=100))
    ledger.record(_entry(agent="", total=900))
    summary = ledger.summarize(7)
    names = {row["name"]: row["total"] for row in summary["by_agent"]}
    assert names == {"friendly": 100, "unattributed": 900}
    assert summary["totals"]["total"] == 1000
    # and it is marked as not attributed, so a reader can tell the
    # difference between "nobody claimed this" and "this is the total"
    rows = {row["name"]: row for row in summary["by_agent"]}
    assert rows["unattributed"]["attributed"] is False
    assert rows["friendly"]["attributed"] is True


def test_a_request_with_no_usage_counts_as_a_request_but_not_as_tokens(home):
    """Zero tokens would be a lie. Unknown is not zero.

    The row without a usage block carries no token fields at all -
    which is exactly what the gateway writes, because an upstream that
    sends no usage block tells us nothing about what it cost.
    """
    unknown = {"agent": "friendly", "source": "tiiny", "target": "tiiny-a",
               "model": "m", "counted": False}
    ledger.record(unknown)
    ledger.record(_entry(counted=True, total=40))
    summary = ledger.summarize(7)
    assert summary["totals"]["requests"] == 2
    assert summary["totals"]["counted"] == 1
    assert summary["totals"]["total"] == 40


def test_the_retention_window_deletes_old_day_files(home):
    home.mkdir(parents=True, exist_ok=True)
    old = home / "2001-01-01.jsonl"
    old.write_text(json.dumps({"ts": 1, "agent": "x", "total": 1}) + "\n",
                   encoding="utf-8")
    ledger.record(_entry())
    assert not old.exists(), "a day file older than the window must be deleted"
    assert list(home.glob("*.jsonl")), "today's file must survive"


def test_a_damaged_line_is_skipped_and_not_raised(home):
    ledger.record(_entry())
    path = next(home.glob("*.jsonl"))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("{not json at all\n")
        fh.write("[1,2,3]\n")
    rows = list(ledger.entries())
    assert len(rows) == 1, "the good line survives and the bad ones are skipped"


def test_recording_never_raises(home):
    """A ledger that can take the gateway down is worse than a ledger
    that misses an entry."""
    monkey = {"ts": object()}  # not a number: the row is unusable
    assert ledger.record(monkey) is False


def test_the_ledger_lives_beside_the_configuration():
    """It has to be somewhere the operator can find and back up."""
    assert ledger.ledger_dir() == config_paths.config_home() / "ledger"


def test_the_retention_window_is_a_month():
    assert ledger.RETENTION_DAYS == 31


def test_the_day_file_is_the_local_day(home):
    """A report that says "Tuesday" has to mean the reader's Tuesday."""
    now = time.time()
    expected = time.strftime("%Y-%m-%d", time.localtime(now))
    ledger.record(_entry(ts=now))
    assert [p.name for p in home.glob("*.jsonl")] == [expected + ".jsonl"]
