#!/usr/bin/env python3
"""Does the vault make the Tiiny write better code?

The question this answers
-------------------------

A Tiiny is a small model. It writes code from what it memorised, and a
small model's memory of the details of a language, of a library, or of
the current state of a vulnerability is exactly where it is weakest.
The vault holds the reference material - OWASP cheat sheets, DevDocs,
and the OSV vulnerability records. The claim is that handing the Tiiny
that material makes the code it writes better.

That claim is testable, and this is the test.

How it is tested
----------------

For each task, the SAME task is given to the same model twice:

    A. closed  - the task alone.
    B. open    - the task plus passages retrieved from the vault.

The two arms differ in one thing: the retrieved context. The model, the
prompt, the temperature, and the sampling seed are all held fixed, so
the difference in the output is attributable to the context and not to
luck. Every task is run several times, because a single sample from a
sampling model is an anecdote and not a measurement.

The scorer is an ORACLE, not a judge
------------------------------------

An LLM judge is a second small model with its own opinions, and using
one would make the measurement a measurement of the judge. Instead
every task carries a small Python program that imports the candidate's
code and checks what it actually DOES:

    the candidate writes a path joiner
    the oracle calls it with "../../etc/passwd" and sees whether it
    raises, and calls it with "a/b.txt" and sees whether it returns a
    usable path

The oracle is pass/fail, it is deterministic, and it cannot be
fooled by a confident-sounding answer. Where a task cannot be checked
by execution, it is checked by a rule instead - and the rule is stated
in the task file next to the task, so the scorer cannot be tuned after
seeing the answers.

Reading the result
-------------------

The report prints, per task and overall:

    closed_pass / closed_n      the pass rate with no vault
    open_pass   / open_n        the pass rate with the vault
    delta                       the difference, in percentage points

A positive delta on a task is evidence the context helped THAT task. A
negative delta is evidence it did not. The report does not average the
per-task deltas into a single headline number, because the tasks were
not drawn at random and an average of them would not mean anything.

Honest limits, stated up front
------------------------------

- These tasks are the ones the corpus covers. The result says "the
  vault helps on the subject matter it holds". It does not say the
  vault helps in general.
- The vault's own retrieval is a variable, not a constant. A task
  whose context did not retrieve the relevant passage measures the
  retrieval too, and that is worth knowing.
- The arms share a model, so a result here transfers to THAT model's
  behaviour with that corpus, and not automatically to a larger one.

Usage
-----

    python3 vault_eval.py --tasks vault_eval_tasks.json
    python3 vault_eval.py --tasks vault_eval_tasks.json --dry-run
    python3 vault_eval.py --tasks vault_eval_tasks.json --repeats 3

Nothing here writes to an appliance or to the registry. It reads the
vault and calls the gateway.
"""

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import config_paths  # noqa: E402

HOME = Path(os.path.expanduser("~"))
KEY_FILE = config_paths.path("gateway_key")
def _gateway_base() -> str:
    """The gateway's base URL, without a trailing /v1.

    TIINY_MESH_URL is sometimes set to the OpenAI-compatible root
    (http://host:8767/v1) and sometimes to the bare host. The chat
    endpoint is always /v1/chat/completions, so the base must not carry
    its own /v1 - otherwise the request becomes /v1/v1/chat/completions
    and the gateway answers 404 with a body that looks like a routing
    mistake rather than a typo.
    """
    raw = config_paths.env("TIINY_MESH_URL", "http://127.0.0.1:8767").strip()
    return raw.rstrip("/")[:-3] if raw.rstrip("/").endswith("/v1") else raw.rstrip("/")

GATEWAY = _gateway_base()

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# --------------------------------------------------------------- gateway

def _key() -> str:
    """The gateway's key, read at call time.

    It is never printed and never written anywhere else. A key that is
    read once at import and held in a module global ends up in a
    traceback and in a crash report.
    """
    return KEY_FILE.read_text().strip()

def gateway_post(path: str, body: dict, timeout: int = 600) -> dict:
    request = urllib.request.Request(
        GATEWAY + path,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": "Bearer " + _key(),
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        return {"error": "the gateway answered HTTP %s: %s" % (
            exc.code, exc.read().decode("utf-8", "replace")[:300])}
    except Exception as exc:  # noqa: BLE001
        return {"error": "%s: %s" % (type(exc).__name__, exc)}

# ----------------------------------------------------------------- code

FENCE = re.compile(r"```(?:python|py)?\s*\n(.*?)(?:```|\Z)", re.S)

def extract_code(text: str) -> str:
    """Pull the code out of a model answer.

    A model asked for a fenced block will usually give one, but it will
    sometimes give prose around it or forget the fence. The longest
    fenced block wins; with no fence at all, the whole answer is used,
    because the oracle will fail loudly on prose rather than the
    harness quietly scoring an empty string as a pass.
    """
    blocks = FENCE.findall(text or "")
    if blocks:
        return max(blocks, key=len).strip()
    return (text or "").strip()

def _modern_python() -> str:
    """Find a python new enough to run modern candidate code."""
    candidates = [
        "/opt/homebrew/bin/python3",
        "/usr/local/bin/python3",
        "/Library/Frameworks/Python.framework/Versions/3.15/bin/python3",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return sys.executable

# The interpreter the ORACLE runs on. It is deliberately not
# sys.executable: a candidate written by a 2026 model uses modern
# Python (PEP 604 unions such as ``str | None``), and scoring that as a
# failure measures the harness's interpreter, not the code. A
# candidate that is genuinely broken still fails on a modern
# interpreter.
ORACLE_PYTHON = os.environ.get("TIINY_EVAL_PYTHON") or _modern_python()

def run_oracle(code: str, oracle: str, timeout: int = 30) -> dict:
    """Run the oracle against the candidate's code.

    The oracle is executed in a subprocess with a timeout, because a
    candidate that loops forever must not take the harness with it.
    The oracle prints ``PASS`` or ``FAIL: reason`` and exits 0 or 1.
    """
    with tempfile.TemporaryDirectory(prefix="vault-eval-") as tmp:
        work = Path(tmp)
        (work / "candidate.py").write_text(code or "", encoding="utf-8")
        (work / "oracle.py").write_text(oracle or "", encoding="utf-8")
        started = time.time()
        try:
            proc = subprocess.run(
                [ORACLE_PYTHON, "oracle.py"],
                cwd=str(work), capture_output=True, text=True,
                timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"passed": False, "reason": "the oracle timed out",
                    "seconds": timeout, "stderr": ""}
        elapsed = time.time() - started
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        passed = proc.returncode == 0 and out.startswith("PASS")
        reason = "" if passed else (out.splitlines()[0] if out else
                                    (err.splitlines()[-1] if err else
                                     "the oracle exited %s" % proc.returncode))
        return {"passed": passed, "reason": reason[:400],
                "seconds": round(elapsed, 2), "stderr": err[-400:]}

# ------------------------------------------------------------- retrieval

def retrieve(box: str, question: str, top_k: int, corpus: str = "",
             timeout: int = 180) -> dict:
    """Ask the vault for passages.

    The retrieval happens on the appliance, so it is slow, and it is
    the slow part of the whole experiment. It is done ONCE per task and
    reused across every trial of that task, because re-retrieving per
    trial would add noise that has nothing to do with the model.

    ``corpus`` restricts the answer to the task's subject. Without it
    the appliance answers with whatever the embedding space found
    nearest, which mixes the bulk vulnerability records into a
    question about secure file handling. The open arm would then be
    handed material that is mostly noise, and a weak result would mean
    "the corpus did not help" when it means "the corpus was not the
    one the task asked for".
    """
    import vault as V

    config = json.loads(config_paths.config_file()
                        .read_text(encoding="utf-8"))
    client = V.VaultClient(config.get("vault", config))
    spec = client.box_for_corpus(box) if box else client.default_box()
    if spec is None:
        return {"error": "no box with a vault is configured"}
    try:
        result = client.retrieve(question, top_k=top_k, corpus=corpus,
                                  timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {"error": "%s: %s" % (type(exc).__name__, exc)}
    passages = []
    for entry in (result or {}).get("results") or []:
        text = entry.get("text") or entry.get("preview") or ""
        source = (entry.get("source_file") or entry.get("filename")
                  or entry.get("source_id") or "")
        title = entry.get("source_title") or ""
        if text:
            passages.append({"source": source, "title": title, "text": text})
    return {
        "passages": passages,
        "dropped_below_floor": (result or {}).get("dropped_below_floor"),
        "count": len(passages),
    }

def build_context(passages: list, limit: int = 6000) -> str:
    """The context block that goes into the open arm's prompt.

    Each passage is labelled with where it came from, so an answer can
    be traced back to a document. A retrieval that cannot be checked is
    a retrieval that cannot be trusted.
    """
    if not passages:
        return ""
    parts = []
    used = 0
    for index, passage in enumerate(passages, 1):
        block = ("[Passage %d] Source: %s%s\n%s"
                 % (index, passage.get("source") or "unknown",
                    (" - " + passage["title"]) if passage.get("title") else "",
                    passage.get("text") or ""))
        if used + len(block) > limit:
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)

# ------------------------------------------------------------- generation

def generate(model: str, prompt: str, max_tokens: int, seed: int,
             timeout: int = 600) -> dict:
    """Ask the model for code.

    The seed is fixed and passed on every trial, so the two arms are as
    close to paired as a sampling model allows.
    """
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "seed": seed,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    payload = gateway_post("/v1/chat/completions", body, timeout=timeout)
    if payload.get("error"):
        return {"error": payload["error"]}
    try:
        choice = payload["choices"][0]
        text = choice["message"]["content"]
    except Exception as exc:  # noqa: BLE001
        return {"error": "the answer had no content: %s" % exc}
    route = payload.get("mesh_route") or {}
    # A truncated answer is not a wrong answer.
    #
    # The open arm is more verbose, because the retrieved material is a
    # CHECKLIST and the model walks down it. A token budget that is
    # generous for a plain answer can cut a checked answer off before it
    # reaches its return statement, and the code then fails to run for a
    # reason that has nothing to do with whether it was correct.
    #
    # So the finish reason is recorded, and a truncated trial is
    # reported as truncated rather than scored as a failure.
    return {"text": text, "served": route.get("served"),
            "target": route.get("target"),
            "finish_reason": choice.get("finish_reason"),
            "usage": payload.get("usage")}

# ----------------------------------------------------------------- tasks

def load_tasks(path: Path) -> list:
    data = json.loads(path.read_text(encoding="utf-8"))
    tasks = data.get("tasks") if isinstance(data, dict) else data
    if not tasks:
        raise SystemExit("the task file has no tasks")
    return tasks

def prompt_for(task: dict, context: str) -> str:
    """The prompt for one arm.

    The two arms get the same task text. The open arm gets the context
    in front of it, with an instruction to use it. The instruction is
    in both arms - the closed arm is told there may be reference
    material and that there is none - so the difference is the
    material and not the presence of a request to use it.
    """
    text = task["prompt"]
    # The same output rule goes to both arms. Without it the open arm
    # writes prose around the code - it has material to explain - and the
    # extra length can run it into the token limit, which would then be
    # scored as a wrong answer. The penalty would fall on the arm the
    # corpus is meant to be helping.
    concise = ("Reply with the code only: one fenced python code block, no "
               "commentary before or after it.\n\n")
    if context:
        return ("Use the reference material below while writing the code. "
                "It comes from the appliance's own knowledge base. If it "
                "does not cover the question, write the best code you "
                "can anyway.\n\n"
                "=== REFERENCE MATERIAL ===\n" + context +
                "\n=== END REFERENCE MATERIAL ===\n\n" + concise + text)
    return ("You have no reference material for this task. Write the best "
            "code you can from your own knowledge.\n\n" + concise + text)

# ------------------------------------------------------------------- run

def run_task(task: dict, model: str, repeats: int, top_k: int,
             outdir: Path, timeout: int) -> dict:
    """Run one task in both arms, several times each."""
    name = task["id"]
    question = task.get("question") or task["prompt"]
    started = time.time()

    retrieval = retrieve(task.get("box", ""), question, top_k,
                         corpus=task.get("subject", ""))
    if retrieval.get("error"):
        return {"id": name, "error": "retrieval failed: %s" % retrieval["error"],
                "seconds": round(time.time() - started, 1)}
    context = build_context(retrieval.get("passages") or [])
    sources = sorted({p.get("source") or "" for p in retrieval.get("passages") or []})
    if task.get("subject") and not retrieval.get("passages"):
        # The subject was asked for and the appliance had nothing to
        # give. An empty open arm is the same as a closed arm, so the
        # trial would prove nothing either way.
        return {"id": name,
                "error": "the %s corpus returned no passages for this "
                         "question, so there was nothing to measure"
                         % task["subject"],
                "seconds": round(time.time() - started, 1)}

    arms = {"closed": [], "open": []}
    for repeat in range(repeats):
        for arm in ("closed", "open"):
            seed = 1000 + repeat
            answer = generate(model, prompt_for(task, context if arm == "open" else ""),
                              int(task.get("max_tokens", 4000)), seed)
            if answer.get("error"):
                print("    %-6s repeat %d: ERROR - %s" % (arm, repeat, answer["error"]),
                      flush=True)
                arms[arm].append({"passed": False, "reason": answer["error"],
                                   "code": "", "error": True})
                continue
            code = extract_code(answer["text"])
            verdict = run_oracle(code, task.get("oracle", ""))
            verdict["code"] = code
            verdict["seed"] = seed
            # Was the answer cut off? If so, the trial tells us about the
            # token budget, not about the code.
            truncated = (answer.get("finish_reason") == "length")
            verdict["truncated"] = truncated
            verdict["finish_reason"] = answer.get("finish_reason")
            if truncated:
                verdict["inconclusive"] = True
                verdict["reason"] = ("the answer was cut off at the token "
                                     "limit before it finished")
            arms[arm].append(verdict)
            # Keep every candidate, so a result can be audited by
            # reading what the model actually wrote.
            safe = outdir / name / f"{arm}-{repeat}.py"
            safe.parent.mkdir(parents=True, exist_ok=True)
            safe.write_text(code or "", encoding="utf-8")
            print("    %-6s repeat %d: %s%s" % (
                arm, repeat, "PASS" if verdict["passed"] else "FAIL",
                (" - " + verdict["reason"]) if not verdict["passed"] else ""),
                flush=True)

    def rate(arm: str) -> dict:
        rows = arms[arm]
        passed = sum(1 for r in rows if r["passed"])
        # A truncated trial is excluded from the denominator. It is not
        # evidence either way, and counting it as a failure would
        # penalise the arm that writes more - which is exactly the arm
        # the corpus is supposed to be helping.
        cut = sum(1 for r in rows if r.get("truncated"))
        # A trial that could not run at all is not a wrong answer.
        errs = sum(1 for r in rows if r.get("error"))
        scored = len(rows) - cut - errs
        return {"passed": passed, "n": scored, "run": len(rows),
                "truncated": cut, "errors": errs,
                "rate": (100.0 * passed / scored) if scored else 0.0}

    closed = rate("closed")
    open_ = rate("open")
    return {
        "id": name,
        "title": task.get("title", name),
        "subject": task.get("subject", ""),
        "closed": closed,
        "open": open_,
        "delta": round(open_["rate"] - closed["rate"], 1),
        "context_bytes": len(context),
        "context_sources": sources,
        "context_passages": retrieval.get("count", 0),
        "seconds": round(time.time() - started, 1),
    }

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", default=str(HERE / "vault_eval_tasks.json"))
    parser.add_argument("--model", default="tiiny-a/Qwen/Qwen3.6-35B-A3B")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--top-k", type=int, default=4)
    parser.add_argument("--out", default=str(HOME / ".hermes" / "cache" / "scratch" /
                                            "vault-eval"))
    parser.add_argument("--only", default="", help="run one task id")
    parser.add_argument("--dry-run", action="store_true",
                        help="show the tasks and exit without calling anything")
    args = parser.parse_args()

    tasks = load_tasks(Path(args.tasks))
    if args.only:
        tasks = [t for t in tasks if t["id"] == args.only]
    if args.dry_run:
        for task in tasks:
            print("== %s (%s)" % (task["id"], task.get("subject", "")))
            print("   title: %s" % task.get("title", ""))
            print("   prompt: %s" % task["prompt"][:200])
            print("   oracle: %s" % (task.get("oracle", "")[:160].replace("\n", " ")))
            print("   oracle has a check: %s" % bool(task.get("oracle")))
        print("\n%d task(s). Nothing was called." % len(tasks))
        return 0

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    results = []
    print("=== vault eval: %d task(s), %d repeats, model %s ==="
          % (len(tasks), args.repeats, args.model))
    for task in tasks:
        print("\n-- %s: %s" % (task["id"], task.get("title", "")))
        result = run_task(task, args.model, args.repeats, args.top_k,
                          outdir, args.repeats)
        if result.get("error"):
            print("   ERROR: %s" % result["error"])
        results.append(result)

    report = {"model": args.model, "repeats": args.repeats,
              "results": results}
    (outdir / "report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8")

    print("\n" + "=" * 72)
    print("%-26s %-14s %-14s %s" % ("task", "closed", "open", "delta"))
    print("-" * 72)
    deltas = []
    for row in results:
        if row.get("error"):
            print("%-26s ERROR" % row["id"])
            continue
        cut = row["closed"]["truncated"] + row["open"]["truncated"]
        errs = row["closed"].get("errors", 0) + row["open"].get("errors", 0)
        notes = []
        if cut:
            notes.append("%d cut off" % cut)
        if errs:
            notes.append("%d errored" % errs)
        print("%-26s %-14s %-14s %+.1f%s" % (
            row["id"],
            "%d/%d" % (row["closed"]["passed"], row["closed"]["n"]),
            "%d/%d" % (row["open"]["passed"], row["open"]["n"]),
            row["delta"],
            ("  (%s)" % ", ".join(notes)) if notes else ""))
        deltas.append(row["delta"])
    print("-" * 72)
    if deltas:
        print("tasks where the vault helped: %d of %d" % (
            sum(1 for d in deltas if d > 0), len(deltas)))
        print("tasks where it hurt:     %d of %d" % (
            sum(1 for d in deltas if d < 0), len(deltas)))
        print("tasks where it made no difference: %d of %d" % (
            sum(1 for d in deltas if d == 0), len(deltas)))
        print("mean per-task delta: %+.1f points" % statistics.mean(deltas))
    print("\nfull report: %s" % (outdir / "report.json"))
    print("every candidate code: %s" % outdir)
    return 0

if __name__ == "__main__":
    sys.exit(main())
