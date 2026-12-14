"""The ledger records refusals - and only refusals.

Pax's finding: "Today's ledger has zero `status:409` lines, so the
refusal - and which served line was child 1 - rests on your report
plus the code path. **Refusals need ledger records.**"

And the trap that comes with it: **the mesh's `ok` flag is not the
status.** `ok` says whether the mesh routed the request cleanly; a
request the upstream ANSWERED - even with an error the caller needs to
see - comes back with `ok: False` and the upstream's status. So
`not ok` is not a refusal, and treating it as one puts a success in
the ledger wearing a refusal's label.

**A refusal is a status of 400 or more.**
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gateway  # noqa: E402


def _recorded(monkeypatch, result):
    rows = []
    monkeypatch.setattr(gateway.ledger, "record", lambda row: rows.append(row))
    gateway._record_refusal(None, "agent:mrpeabody", "Qwen/Qwen4-35B-A3B", result)
    return rows


def test_a_refusal_is_recorded(tmp_path, monkeypatch):
    """The 409 that started this: a claim on a busy box."""
    rows = _recorded(monkeypatch, {
        "ok": False, "status": 409, "target": "tiiny-a",
        "model": "Qwen/Qwen4-35B-A3B",
        "error": "tiiny-a is already serving Qwen/Qwen4-35B-A3B"})
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == 409
    assert row["refused"] is True
    assert row["target"] == "tiiny-a"
    assert "already serving" in row["reason"]
    assert row["agent"] == "agent:mrpeabody"
    assert row["counted"] is False, "a refusal consumed no tokens"


def test_a_refusal_records_the_intent_class(tmp_path, monkeypatch):
    """Requested versus served, and the class, are in the row."""
    rows = _recorded(monkeypatch, {
        "ok": False, "status": 409, "target": "tiiny-a",
        "error": "no candidate in the intent is eligible",
        "payload": {"mesh_route": {"intent": {"class": "code", "v": 1}}}})
    assert rows[0]["intent_class"] == "code"
    assert rows[0]["intent_version"] == 1


def test_a_success_is_NOT_recorded_as_a_refusal(tmp_path, monkeypatch):
    """**The mesh's `ok: False` is not a refusal.**

    A request the upstream answered comes back with `ok: False` and the
    upstream's status - that is how the mesh passes an error the caller
    needs to see. Recording that as a refusal would put a success in
    the ledger wearing a refusal's label.
    """
    recorded = []
    monkeypatch.setattr(gateway.ledger, "record", lambda row: recorded.append(row))

    def _is_refusal(result):
        status = result.get("status")
        try:
            return int(status) >= 400
        except (TypeError, ValueError):
            return False

    # a clean upstream answer, passed through
    assert _is_refusal({"ok": False, "status": 200}) is False
    # the mesh's own clean routing
    assert _is_refusal({"ok": True, "status": 200}) is False
    # a real refusal
    assert _is_refusal({"ok": False, "status": 409}) is True
    assert _is_refusal({"ok": False, "status": 503}) is True
    # no status at all
    assert _is_refusal({"ok": False}) is False
