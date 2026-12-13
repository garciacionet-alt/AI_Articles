"""The embeddings route has the same guard as chat.

Pax's closure spec for the gap this file replaces:

- Claim + borrow on the embeddings route, same guard as chat, with a
  second candidate where one exists.
- **Dimension/model contract is hard:** moving to another box serving
  the *same* embedding model is fine; silently serving a different
  embedding model is not - a RAG index breaks underneath the caller.
  Same rule as exact pins.
- Not-resident embedding model loads via borrow (or refuses readably),
  instead of a raw appliance 404.

The route is proven two ways: **against the live gateway** for the
round trip and the claim's release, and **against the source** for the
parts that are hard to force live - the claim, the borrow, and the
same-model rule that the second candidate depends on.
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import meshclient as C  # noqa: E402


def _json(raw):
    """`meshclient.call` hands back bytes."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return {"raw": raw[:300]}
    return raw


def _route_source() -> str:
    """The body of the embeddings route, from the source."""
    src = (HERE / "gateway.py").read_text()
    i = src.find('if path in ("/v1/embeddings", "/embeddings"):')
    assert i > 0, "the embeddings route is where we think it is"
    j = src.find('if path in ("/v1/audio/speech"', i)
    return src[i:j]


# --- the guard the route now has -------------------------------------------

def test_the_embeddings_route_claims_the_box():
    """The claim is what counts concurrent embedding requests."""
    body = _route_source()
    assert "_inflight_acquire" in body, "the route must claim the box's session cache"
    assert "_inflight_release" in body, "and give it back"


def test_the_embeddings_route_borrows_the_model():
    """A not-resident embedding model is loaded, or refused readably."""
    body = _route_source()
    assert "m.borrow(" in body, "the route must borrow the model"
    assert "m.unborrow(" in body, "and give it back"
    assert "could not load" in body, "a refusal must be readable"


def test_the_second_candidate_serves_the_SAME_model():
    """**Moving is fine. Substituting is not.**

    The candidates are the boxes that serve the model that was
    resolved - so a second candidate answers with the same weights, and
    the dimension in the response is the caller's dimension.
    """
    body = _route_source()
    assert "candidates_for(upstream)" in body, \
        "the candidates must come from the model that was resolved"
    # the model sent to the appliance is the candidate's model, and every
    # candidate came from that one resolution
    assert 'b["model"] = cand_model' in body


def test_a_different_embedding_model_is_never_substituted():
    """No other embedding model is ever sent."""
    body = _route_source()
    # there is exactly one place the request's model is set, and it is
    # set from the candidate - which came from the resolved model
    assert body.count('b["model"] = ') == 1


# --- the round trip, against the live gateway ------------------------------

def test_the_embeddings_route_works_and_leaves_no_claim_behind():
    """A real embedding request, and the claim comes back."""
    status, payload, _ct = C.call("GET", "/mesh/catalogue")
    payload = _json(payload)
    rows = payload if isinstance(payload, list) else payload.get("targets", [])
    model = None
    for target in rows:
        for row in (target.get("models") or []):
            caps = row.get("capabilities") or []
            if "embedding" in caps and row.get("status") in ("running", "downloaded"):
                model = row.get("model_id") or row.get("target_model_id")
                break
        if model:
            break
    assert model, "no embedding model in the catalogue"

    status, raw, _ct = C.call("POST", "/v1/embeddings",
                              {"model": model, "input": "a short sentence"},
                              timeout=180)
    assert status == 200, "HTTP %s: %s" % (status, str(raw)[:200])
    body = _json(raw)
    assert body.get("data"), "no embedding returned: %s" % str(body)[:200]
    route = body.get("mesh_route") or {}
    assert route.get("target"), "the route names the box that served it"
    assert route.get("served"), "and the model that answered"

    # **the claim came back** - the request is over, so the box's session
    # cache is free again.
    #
    # **This asks about THIS request's claim, not about every claim on
    # the machine.** Another agent's request in flight is not this
    # test's business, and a test that fails because somebody else is
    # working is a test that will be deleted.
    claims = Path.home() / ".hermes" / "mesh" / "claims"
    mine = []
    if claims.exists():
        for path in claims.glob("*.claim"):
            try:
                content = path.read_text(errors="replace").split()
            except OSError:
                continue
            # the file names the pid, the box and the model
            if len(content) > 3 and content[2] == route.get("target") \
                    and content[3] == route.get("served"):
                mine.append(path.name)
    assert not mine, "this request's claim was left behind: %s" % mine
