#!/usr/bin/env python3
"""The doctor must catch a declaration that has gone stale.

**The rule these tests defend:** a model is a capability on a box only
once that box has RUN it. Downloaded means the bytes are on disk and says
nothing about whether they will start.

That rule needs a hand-written list per target - the appliance cannot
report what it can run - and a hand-written list goes stale the moment
the appliance is upgraded. A stale declaration is WORSE than no
declaration: it refuses a model the box can now run, and it can send the
keep-resident restore into a failure that repeats every start.

So the list is not trusted. The doctor cross-checks it against what the
appliances are actually doing, and these tests are what make that
cross-check a rule rather than an intention.

The appliances are faked here on purpose: the whole point of the check is
that it reads the appliance's own state - a model ``running`` here has
been started here, and a model ``downloaded`` here has not. A fake is the
only way to state the three states precisely.
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tiiny_doctor as D  # noqa: E402


def _target(target_id, **kw):
    """A minimal stand-in for a mesh Target."""
    class _T:
        def __init__(self):
            self.id = target_id
            self.kind = "tiiny"
            self.base_url = "http://198.51.100.198"
            self.keep_resident = list(kw.get("keep_resident") or [])
            self.unsupported_models = list(kw.get("unsupported_models") or [])
    return _T()


def _mesh(targets, rows):
    """A stand-in for a mesh whose catalogue is `rows`."""
    class _M:
        def __init__(self):
            self.targets = targets
            self.defaults = {}
            self.policy = {}
            self.disabled_targets = set()
            self.raw = {"targets": {t.id: {} for t in targets}}

        def catalogue(self, full=False):
            return list(rows)
    return _M()


def _row(target, model, status, npu=48):
    return {"target": target, "model_id": model, "status": status,
            "npu_usage": npu, "mesh_id": "%s/%s" % (target, model)}


# --- the three states --------------------------------------------------------

def test_a_running_model_is_proven_and_a_downloaded_one_is_unknown():
    """Running means proven. Downloaded means unknown - and the two are
    reported differently, because only one of them is a capability."""
    ant = _target("tiiny-a")
    rows = [_row("tiiny-a", "Qwen/Qwen4-35B-A3B", "running"),
            _row("tiiny-a", "Qwen/Qwen3.6-35B-A3B", "downloaded"),
            _row("tiiny-a", "Qwen/Qwen3.8-27B", "not_downloaded")]
    report = D._runnable_report(_mesh([ant], rows))
    assert len(report) == 1
    row = report[0]
    assert row["proven"] == ["Qwen/Qwen4-35B-A3B"]
    assert row["unknown"] == ["Qwen/Qwen3.6-35B-A3B"]
    assert "Qwen/Qwen3.8-27B" not in row["proven"] + row["unknown"]


def test_a_box_that_has_never_run_anything_has_no_proven_models():
    """Octo came back from a reboot empty. Everything it has on disk is
    therefore unknown - it is a candidate set, not a capability set."""
    octo = _target("tiiny-b")
    rows = [_row("tiiny-b", "Qwen/Qwen3.6-35B-A3B", "downloaded"),
            _row("tiiny-b", "Qwen/Qwen3.8-27B", "downloaded")]
    report = D._runnable_report(_mesh([octo], rows))
    assert report[0]["proven"] == []
    assert len(report[0]["unknown"]) == 2


# --- the cross-checks that make the list self-correcting ---------------------

def test_a_declaration_that_contradicts_a_running_model_is_flagged_stale():
    """The box is RUNNING the model the config says it cannot run. The
    box is the authority - it started it - so the declaration is stale."""
    ant = _target("tiiny-a", unsupported_models=["Qwen/Qwen4-35B-A3B"])
    rows = [_row("tiiny-a", "Qwen/Qwen4-35B-A3B", "running")]
    report = D._runnable_report(_mesh([ant], rows))
    kinds = [p["kind"] for p in report[0]["problems"]]
    assert "stale-declaration" in kinds
    assert report[0]["kind"] == "problem"


def test_a_declared_model_that_is_downloaded_anyway_is_reported_as_wasted_disk():
    """It is on the disk and cannot run. That is ~48 GB of a Tiiny's pool
    occupied by something the appliance cannot use."""
    octo = _target("tiiny-b", unsupported_models=["Qwen/Qwen4-35B-A3B"])
    rows = [_row("tiiny-b", "Qwen/Qwen4-35B-A3B", "downloaded", npu=48)]
    report = D._runnable_report(_mesh([octo], rows))
    problems = report[0]["problems"]
    assert any(p["kind"] == "wasted-disk" for p in problems)
    assert "48" in problems[0]["problem"] or "NPU" in problems[0]["problem"]


def test_a_keep_resident_model_the_target_cannot_run_is_flagged():
    """The restore will try to load it at every start, and it will fail
    every time. This is the exact failure of 2026-12-12: the gateway
    restarted with a keep_resident entry the box could not serve."""
    ant = _target("tiiny-a",
                  keep_resident=["Qwen/Qwen4-35B-A3B"],
                  unsupported_models=["Qwen/Qwen4-35B-A3B"])
    rows = [_row("tiiny-a", "Qwen/Qwen3.6-35B-A3B", "running")]
    report = D._runnable_report(_mesh([ant], rows))
    kinds = [p["kind"] for p in report[0]["problems"]]
    assert "keep-resident-cannot-run" in kinds


def test_a_keep_resident_model_that_was_never_started_here_is_flagged():
    """It is on disk and has never run here. The restore will try to
    load it - and on a box with no headroom, a second model is what
    produced the latched pcie_hdma_timeout on 2026-12-12."""
    ant = _target("tiiny-a", keep_resident=["Qwen/Qwen4-35B-A3B"])
    rows = [_row("tiiny-a", "Qwen/Qwen4-35B-A3B", "downloaded"),
            _row("tiiny-a", "Qwen/Qwen3.6-35B-A3B", "running")]
    report = D._runnable_report(_mesh([ant], rows))
    kinds = [p["kind"] for p in report[0]["problems"]]
    assert "keep-resident-unproven" in kinds


def test_a_healthy_target_reports_no_problems():
    """The common case must be quiet, or the check is noise."""
    ant = _target("tiiny-a", keep_resident=["Qwen/Qwen4-35B-A3B"])
    rows = [_row("tiiny-a", "Qwen/Qwen4-35B-A3B", "running")]
    report = D._runnable_report(_mesh([ant], rows))
    assert report[0]["kind"] == "ok"
    assert report[0]["problems"] == []


def test_a_catalogue_that_cannot_be_read_says_so_rather_than_claiming_all_is_well():
    """A mesh that cannot be read is not a mesh with no problems."""
    class _Broken:
        def catalogue(self, full=False):
            raise RuntimeError("the appliance is unreachable")
        targets = []
    report = D._runnable_report(_Broken())
    assert report[0]["kind"] == "unknown"
    assert "unreachable" in report[0]["problem"]


def test_the_printer_reports_a_problem_as_a_failure():
    """The doctor's exit code has to mean something, or a script that
    checks it cannot tell a clean estate from a broken one."""
    ant = _target("tiiny-a", unsupported_models=["Qwen/Qwen4-35B-A3B"])
    rows = [_row("tiiny-a", "Qwen/Qwen4-35B-A3B", "running")]
    report = D._runnable_report(_mesh([ant], rows))
    assert D._print_runnable(report) is False
    assert D._print_runnable(D._runnable_report(_mesh([ant], []))) is True
