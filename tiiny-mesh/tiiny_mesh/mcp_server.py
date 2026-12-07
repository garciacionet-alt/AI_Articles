"""An MCP server for the Tiiny Vault, in the standard library only.

The Vault is a knowledge base that runs on a Tiiny box. A Tiiny operator
names their own subjects and corpora, and the mesh routes queries to
the right box and the right corpus. This server puts it in front of
any MCP client - Hermes, Claude Desktop, an editor - as three tools.

The point of the server is that it adds no dependencies. ``tiiny-mesh``
installs with nothing but the standard library, and an MCP server that
pulled in a SDK would break that promise for everyone who never touches
the vault. So the protocol is spoken directly: newline-delimited JSON-RPC
2.0 on stdin and stdout, which is what an MCP stdio server is.

Two rules this file does not break:

* stdout is the protocol channel. Every diagnostic goes to stderr.
* the mesh key is read at call time and is never printed, logged, or
  written anywhere.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SERVER_NAME = "tiiny-vault"
SERVER_VERSION = "1.0.0"

# The protocol revisions this server can speak. The client offers one in
# its initialize request; the server answers with the same one when it
# knows it, and with a version it does know when it does not.
HANDSHAKE_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
DEFAULT_PROTOCOL_VERSION = "2025-06-18"

MESH_URL_DEFAULT = "http://127.0.0.1:8767"


# ------------------------------------------------------------------ config


def _read_dotenv(path: Path) -> dict:
    """Read the named variables out of a dotenv file.

    Only the names asked for are read, and only at call time: a key that
    is rotated in the file takes effect on the next call, with nothing
    cached and nothing written back.
    """
    wanted = ("TIINY_MESH_URL", "TIINY_MESH_KEY")
    found = {}
    try:
        text = path.read_text()
    except OSError:
        return found
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if name in wanted:
            value = value.strip().strip('"').strip("'")
            found[name] = value
    return found


def mesh_url() -> str:
    """The mesh gateway's root URL."""
    value = (os.environ.get("TIINY_MESH_URL") or "").strip()
    if not value:
        value = _read_dotenv(Path.home() / ".hermes" / ".env").get(
            "TIINY_MESH_URL", "")
    url = (value or MESH_URL_DEFAULT).strip().rstrip("/")
    for suffix in ("/chat/completions", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


def mesh_key() -> str:
    """The mesh gateway's key, if one has been issued."""
    value = (os.environ.get("TIINY_MESH_KEY") or "").strip()
    if not value:
        value = _read_dotenv(Path.home() / ".hermes" / ".env").get(
            "TIINY_MESH_KEY", "")
    if not value:
        try:
            value = (Path.home() / ".hermes" / "mesh" / "gateway_key").read_text().strip()
        except OSError:
            value = ""
    return value


def agent_identity() -> str:
    """Who this server is, for the mesh's reservation system."""
    for var in ("TIINY_AGENT", "HERMES_PROFILE", "HERMES_AGENT"):
        value = (os.environ.get(var) or "").strip()
        if value:
            return value
    return "hermes"


# ------------------------------------------------------------------ calls


def _mesh_call(method: str, path: str, body=None, timeout: int = 240):
    """Call a mesh route. Returns (status, payload)."""
    url = mesh_url() + path
    headers = {"Accept": "application/json", "X-Tiiny-Agent": agent_identity()}
    key = mesh_key()
    if key:
        headers["X-Mesh-Key"] = key
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, {"error": raw[:400]}


# ------------------------------------------------------------------ tools

TOOLS = [
    {
        "name": "vault_retrieve",
        "description": (
            "Look up reference passages in the Tiiny Vault for the subject "
            "the operator has configured. Ask one thing at a time, and name "
            "the exact identifier when you want a signature."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": (
                        "What to look up, for example 'asyncio.gather "
                        "return_exceptions' or 'prevent SQL injection in "
                        "Python'."
                    ),
                },
                "top_k": {
                    "type": "integer",
                    "description": "How many passages to return. Default 3.",
                },
                "corpus": {
                    "type": "string",
                    "description": (
                        "Optional corpus name. The operator has named their "
                        "own corpora; omit it to search everything."
                    ),
                },
            },
            "required": ["question"],
        },
    },
    {
        "name": "vault_query",
        "description": (
            "Ask the Tiiny Vault a prose question and get a written answer. "
            "Slower and less precise than vault_retrieve: use retrieve for "
            "signatures and code, query for explanations."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "The question."},
            },
            "required": ["question"],
        },
    },
    {
        "name": "vault_status",
        "description": (
            "Report what the Tiiny Vault holds on each box: how many "
            "sources are indexed, and when each corpus was last refreshed."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _format_results(payload: dict) -> str:
    """Render retrieved passages so a model can read and cite them."""
    results = payload.get("results") or []
    box = payload.get("box")
    if not results:
        dropped = payload.get("dropped_below_floor")
        floor = payload.get("score_floor")
        message = f"The vault on {box} has nothing relevant" if box else \
                  "The vault has nothing relevant"
        if dropped:
            message += (f" ({dropped} passage(s) came back below the {floor} "
                        f"relevance floor)")
        return (message + ". Say so and continue from your own knowledge - "
                "do not force a fit.")

    lines = [f"{len(results)} passage(s) from the vault on {box}:"
             if box else f"{len(results)} passage(s) from the vault:"]
    for entry in results:
        score = entry.get("semantic_score")
        score_text = (f"{score:.3f}" if isinstance(score, (int, float))
                      else "unscored")
        source = entry.get("source") or "unknown source"
        lines.append(f"- [{source}] relevance {score_text}")
        for line in str(entry.get("text") or "").splitlines():
            if line.strip():
                lines.append(f"    {line.strip()}")
    hold = payload.get("box_hold")
    if hold:
        lines.append("")
        lines.append(f"Note: {hold.get('owner') or 'another agent'} holds "
                     f"{box} for {hold.get('reserved_for')}s "
                     f"({hold.get('purpose') or 'no purpose given'}).")
    lines.append("")
    lines.append("Quote the source when you use a passage: the point of "
                 "retrieval is that the answer can be checked.")
    return "\n".join(lines)


def call_tool(name: str, arguments: dict) -> str:
    """Run one tool. Returns the text the model will see."""
    arguments = arguments or {}
    if name == "vault_retrieve":
        question = str(arguments.get("question") or "").strip()
        if not question:
            return "vault_retrieve needs a 'question'."
        try:
            top_k = int(arguments.get("top_k") or 3)
        except (TypeError, ValueError):
            top_k = 3
        status, payload = _mesh_call("POST", "/mesh/vault/retrieve", {
            "question": question,
            "top_k": top_k,
            "corpus": str(arguments.get("corpus") or "").strip(),
        })
        if status != 200:
            return f"vault_retrieve failed ({status}): {payload}"
        return _format_results(payload)

    if name == "vault_query":
        question = str(arguments.get("question") or "").strip()
        if not question:
            return "vault_query needs a 'question'."
        status, payload = _mesh_call("POST", "/mesh/vault/query",
                                     {"question": question})
        if status != 200:
            return f"vault_query failed ({status}): {payload}"
        answer = str(payload.get("answer") or "").strip()
        if not answer:
            return (f"The vault on {payload.get('box')} answered that "
                    f"question with nothing usable.")
        return f"The vault on {payload.get('box')} says:\n\n{answer}"

    if name == "vault_status":
        status, payload = _mesh_call("GET", "/mesh/vault/status")
        if status != 200:
            return f"vault_status failed ({status}): {payload}"
        boxes = payload.get("boxes") or []
        if not boxes:
            return "No Tiiny box has a vault configured."
        lines = []
        for row in boxes:
            if not isinstance(row, dict):
                continue
            if row.get("reachable"):
                state = "reachable"
            elif row.get("busy"):
                state = "BUSY - another job is using it"
            else:
                state = "UNREACHABLE"
            problem = str(row.get("error") or "")
            lines.append(f"- {row.get('box')}: {state}"
                         + (f" ({problem})" if problem else ""))
            # Each corpus is a record, not a name: how many files sit on
            # the box, how many are indexed, how many still want in.
            for entry in row.get("corpora") or []:
                if isinstance(entry, str):
                    lines.append(f"    corpus {entry}")
                    continue
                if not isinstance(entry, dict):
                    continue
                name = entry.get("corpus") or entry.get("name") or "?"
                bits = []
                disk = entry.get("files_on_disk")
                indexed = entry.get("already_indexed")
                if isinstance(disk, int):
                    bits.append(f"{disk} file(s) on the box")
                if isinstance(indexed, int):
                    bits.append(f"{indexed} indexed")
                pending = (entry.get("to_add") or 0) + (entry.get("to_replace") or 0)
                if pending:
                    bits.append(f"{pending} pending")
                lines.append(f"    corpus {name}: "
                             + (", ".join(bits) if bits else "present"))
            registered = row.get("registered_file_sources")
            if isinstance(registered, int):
                lines.append(f"    {registered} file source(s) registered "
                             "with the service")
            for source in (row.get("sources") or [])[:8]:
                if isinstance(source, dict):
                    lines.append(f"      {source.get('filename')} "
                                 f"({source.get('chunks')} chunks)")
        manifest = (payload.get("manifest") or {}).get("corpora") or {}
        if manifest:
            lines.append("Last refresh:")
            for key, entry in manifest.items():
                if isinstance(entry, dict):
                    lines.append(f"  {key}: {entry.get('last_refresh') or 'unknown'}")
        else:
            lines.append("No refresh recorded yet: the mesh has not "
                         "refreshed this vault.")
        return "\n".join(lines)

    return f"unknown tool: {name}"


# ----------------------------------------------------------------- protocol


def _result(request_id, payload) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": payload}


def _error(request_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": code, "message": message}}


def handle(request: dict) -> dict | None:
    """Handle one JSON-RPC request. None means "no reply" (a notification)."""
    method = request.get("method") or ""
    request_id = request.get("id")
    params = request.get("params") or {}

    if method == "initialize":
        requested = str(params.get("protocolVersion") or "")
        version = requested if requested in HANDSHAKE_VERSIONS \
            else DEFAULT_PROTOCOL_VERSION
        return _result(request_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })

    if method in ("notifications/initialized", "initialized",
                  "notifications/cancelled"):
        return None

    if method == "ping":
        return _result(request_id, {})

    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS})

    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if name not in {tool["name"] for tool in TOOLS}:
            return _error(request_id, -32602, f"unknown tool: {name}")
        try:
            text = call_tool(name, arguments)
        except Exception as exc:  # noqa: BLE001
            return _result(request_id, {
                "content": [{"type": "text", "text": f"{name} failed: {exc}"}],
                "isError": True,
            })
        return _result(request_id, {
            "content": [{"type": "text", "text": text}],
            "isError": False,
        })

    if request_id is None:
        return None
    return _error(request_id, -32601, f"method not found: {method}")


def serve(stdin=None, stdout=None) -> int:
    """Run the stdio loop until the client closes the pipe."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            reply = _error(None, -32700, "parse error")
        else:
            if not isinstance(request, dict):
                reply = _error(None, -32600, "invalid request")
            else:
                try:
                    reply = handle(request)
                except Exception as exc:  # noqa: BLE001
                    print(f"{SERVER_NAME}: {exc}", file=sys.stderr, flush=True)
                    reply = _error(request.get("id"), -32603, str(exc))
        if reply is None:
            continue
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()
    return 0


def main(argv=None) -> int:
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
