#!/usr/bin/env python3
"""On-box Vault worker: plan a corpus refresh, then apply it.

This runs ON the Tiiny that holds the corpus, because the corpus is
27,000-odd vulnerability records and a few hundred cheat sheets, and
pulling all of it across an SSH link to chunk it on the laptop would be
silly. The box chunks, the box embeds, the box writes to its own KB.

Two modes, chosen by the job file:

``plan``
    List the corpus directory with a hash for each file, and report what
    the box already knows about its own ingest history - the skip list
    and the files that were finalized. The bridge needs this to tell a
    new file from a changed one from an unchanged one.

``ingest``
    Chunk the named files and write them to the KB through the loopback
    API, using the same chunking rules the December ingest used so the
    corpus stays homogeneous.

The KB bearer token arrives on stdin, on the first line. It is never
written to a file, never in an argv, and never printed. The result is
one JSON object on stdout.
"""

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

MAX_CHUNK = 2000


# ------------------------------------------------------------------ helpers


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def post(base, path, payload, token, timeout=600):
    data = json.dumps(payload).encode("utf-8")
    last = None
    for attempt in range(6):
        request = urllib.request.Request(
            base + path, data=data,
            headers={"Authorization": "Bearer " + token,
                     "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            if exc.code < 500:
                raise RuntimeError(f"{path} failed: HTTP {exc.code} {body[:200]}")
            last = exc
        except Exception as exc:  # noqa: BLE001
            last = exc
        log(f"  retry {attempt + 1} {path}: {last}")
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"{path} failed: {last}")


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


# ----------------------------------------------------------------- chunkers
#
# These are the December ingest's rules, unchanged. Deviating from them
# would leave the corpus with two kinds of chunk for the same kind of
# file, and a retrieval that returns a chunk in the old shape next to one
# in the new shape is worse than either.


def split_long(text, limit=MAX_CHUNK):
    """Split text into <=limit chunks at paragraph boundaries where possible."""
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for paragraph in re.split(r"\n\s*\n", text):
        if len(current) + len(paragraph) + 2 > limit and current:
            chunks.append(current.strip())
            current = ""
        if len(paragraph) > limit:
            for index in range(0, len(paragraph), limit):
                chunks.append(paragraph[index:index + limit].strip())
        else:
            current += paragraph + "\n\n"
    if current.strip():
        chunks.append(current.strip())
    return [chunk for chunk in chunks if chunk]


def chunk_markdown(text, title):
    """Split markdown by ## headers; prefix chunks with title + section."""
    parts = re.split(r"\n(?=## )", text)
    out = []
    for part in parts:
        match = re.match(r"## (.+)", part)
        section = match.group(1).strip() if match else ""
        prefix = f"# {title}" + (f"\n## {section}" if section else "") + "\n\n"
        body = re.sub(r"^## .+\n?", "", part, count=1) if match else part
        for chunk in split_long(body.strip()):
            out.append(prefix + chunk)
    return out


def chunk_devdocs(text):
    """Split DevDocs text on its "# path" entries."""
    entries = re.split(r"\n(?=# )", text)
    out = []
    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        match = re.match(r"# (\S+)\n?", entry)
        path = match.group(1) if match else ""
        body = re.sub(r"^# \S+\n?", "", entry, count=1) if match else entry
        for chunk in split_long(body.strip()):
            out.append((f"# {path}\n\n" if path else "") + chunk)
    return out


def chunk_osv(text):
    """Split an OSV record file on its record separator."""
    return [record.strip() for record in text.split("\n\n---\n\n") if record.strip()]


def chunk_reference(text, path):
    """Split reference documentation - API docs, manual pages - by entry.

    One entry per chunk, and every chunk carries the path it came
    from, because a reference page is not useful without knowing which
    page said it. The split is on headings at any level, because
    reference material is not one shape: an API reference nests, a
    manual page does not, and a chunker that only understood one of
    them would turn the other into a single unreadable passage.

    A document with no headings at all falls back to the general
    paragraph split, still carrying its path.
    """
    lines = text.split("\n")
    starts = [i for i, line in enumerate(lines)
              if re.match(r"^#{1,6}\s+\S", line)]
    prefix = "# " + path + "\n\n"
    if not starts:
        return [prefix + chunk for chunk in split_long(text.strip()) if chunk]
    bounds = starts + [len(lines)]
    out = []
    for n in range(len(starts)):
        head = lines[bounds[n]].strip()
        body = "\n".join(lines[bounds[n] + 1:bounds[n + 1]]).strip()
        chunk = head + ("\n\n" + body if body else "")
        out.append(prefix + chunk)
    return out


def chunk_records(text):
    """Split structured records - advisories, catalogue rows - one per chunk.

    A record is separated from the next by a blank line, by a ``---``
    rule, or by nothing at all when the file is one JSON object per
    line. Each chunk is prefixed with the record's own identifier, so a
    question about a specific record can be answered by the record
    rather than by its neighbours.

    The identifier is taken from the record when it carries one - the
    ``id`` field of an advisory is the thing an operator asks about -
    and is otherwise derived from the record's own bytes, so it is
    stable across re-ingests and differs between two records that say
    the same thing in a different order.
    """
    records = []
    for block in re.split(r"\n\s*---\s*\n", text):
        block = block.strip()
        if not block:
            continue
        # One JSON object per line, when that is what the file is.
        if block.startswith("{") and "\n{" in block:
            for line in block.splitlines():
                line = line.strip()
                if line.startswith("{"):
                    records.append(line)
            continue
        records.append(block)
    out = []
    for record in records:
        ident = ""
        try:
            parsed = json.loads(record)
            if isinstance(parsed, dict):
                for field in ("id", "cve_id", "name", "key"):
                    value = parsed.get(field)
                    if isinstance(value, str) and value.strip():
                        ident = value.strip()
                        break
        except ValueError:
            parsed = None
        if not ident:
            ident = hashlib.sha1(record.encode("utf-8")).hexdigest()[:12]
        out.append("# " + ident + "\n\n" + record)
    return out


def chunk_clause(text):
    """Split a document with citations into its clauses.

    Contracts, standards and policy documents are cited by section,
    so a passage that lost its section number cannot be cited back.
    The split is on numbered headings - "3.", "3.2", "Section 4",
    "§5" - and every chunk carries the number it was under.

    A document with no numbered headings falls back to the general
    paragraph split, because a document that has no clauses is prose
    and the paragraph rule is the right one for prose.
    """
    lines = text.split("\n")
    section_re = re.compile(
        r"^\s*(?:section\s+|article\s+|§\s*)?"
        r"(?P<num>\d+(?:\.\d+)*)[.:)]?\s+\S"
    )
    starts = []
    numbers = []
    for i, line in enumerate(lines):
        m = section_re.match(line)
        if m:
            starts.append(i)
            numbers.append(m.group("num"))
    if not starts:
        return split_long(text)
    bounds = starts + [len(lines)]
    out = []
    for n in range(len(starts)):
        head = lines[bounds[n]].strip()
        body = "\n".join(lines[bounds[n] + 1:bounds[n + 1]]).strip()
        chunk = head + ("\n\n" + body if body else "")
        out.append("# " + numbers[n] + "\n\n" + chunk)
    return out


def chunk_code_symbols(text, path):
    """Split source code on top-level symbol boundaries.

    Only lines matching top-level patterns at column 0 — def, class,
    function, func, fn, struct, interface, type, impl, module, package
    — start new chunks. Nested or indented symbols are absorbed into
    their parent's chunk so the retriever does not see a stray child
    fragment floating without its enclosing class.

    The preamble (imports, docstrings, licence headers before the first
    symbol) gets its own chunk prefixed with the file path and the
    marker "imports / preamble" so it stays attributable. Files with no
    top-level symbols fall back to split_long with the path prefix.
    """
    lines = text.split("\n")
    # Collect top-level symbol positions (0-indexed into lines).
    symbol_re = re.compile(
        r"^(def|class|function|func|fn|struct|interface|type|impl|module|package)\s"
    )
    indices = []
    for i, line in enumerate(lines):
        if symbol_re.match(line):
            indices.append(i)

    if not indices:
        # No symbols — treat as plain text with path prefix.
        chunks = split_long(text)
        prefix = "# " + path + "\n\n"
        return [prefix + chunk for chunk in chunks]

    # Build chunks. Index -1 means "preamble" (before first symbol).
    boundaries = [-1] + list(indices) + [len(lines)]
    result = []
    for seg in range(len(boundaries) - 1):
        start = boundaries[seg] + 1
        end = boundaries[seg + 1]
        if seg == 0:
            # Preamble: only emit if non-empty.
            preamble = "\n".join(lines[start:indices[0]])
            preamble = preamble.strip()
            if not preamble:
                continue
            prefix = "# " + path + "\n# imports / preamble\n\n"
            for chunk in split_long(preamble):
                result.append(prefix + chunk)
            continue

        # Symbol chunk.
        sig_line = lines[indices[seg - 1]].rstrip()
        body_start = indices[seg - 1]
        body = "\n".join(lines[body_start:boundaries[seg + 1]])
        body = re.sub(r"^\s+", "", body, count=0)  # strip leading blank lines
        prefix = "# " + path + "\n" + sig_line + "\n\n"
        for chunk in split_long(body):
            result.append(prefix + chunk)
    return result


def chunk_transcript(text):
    """Split a transcript on speaker-turn boundaries.

    A turn starts at a line matching the speaker pattern (optional
    bracket, name, optional bracket, colon or angle-bracket) or at
    a markdown heading used as a turn marker. Speaker name is the
    first token; an optional timestamp in brackets after it is
    captured too.

    Text before the first turn becomes a preamble chunk. Text with no
    turn markers falls back to split_long.
    """
    lines = text.split("\n")
    # Timestamp then name: [2026-05-01 10:22] Alice: ...
    ts_name_re = re.compile(
        r"^\s*\[(?P<ts>[^\]]+)\]\s*(?P<name>[A-Za-z0-9_.\-]+(?:\s+[A-Za-z0-9_.\-]+)*)\s*[:>]"
    )
    # Name then timestamp: [Alice] [2026-05-01 10:22]: ...
    name_ts_re = re.compile(
        r"^\s*\[(?P<name>[^\]]+)\]\s*\[(?P<ts>[^\]]+)\]\s*[:>]"
    )
    # Name in brackets: [Alice]: text
    bracket_re = re.compile(
        r"^\s*\[(?P<name>[A-Za-z0-9_.\-]+(?:\s+[A-Za-z0-9_.\-]+)*)\]\s*[:>]"
    )
    # Plain name: Alice: text
    plain_re = re.compile(
        r"^\s*(?P<name>[A-Za-z0-9_.\-]+(?:\s+[A-Za-z0-9_.\-]+)*)\s*[:>]"
    )
    # Markdown heading turn marker.
    heading_re = re.compile(r"^\s*#{1,6}\s+(.+)")

    turn_indices = []
    turn_info = []  # (speaker, timestamp_or_none, rest_of_the_marker_line)

    # The text that follows the marker on the marker line itself is
    # part of the turn, not the start of the next one. "Alice: Hello"
    # is one turn whose body is "Hello" - the body is not on the
    # following line, and dropping it leaves a turn with no content.
    for i, line in enumerate(lines):
        # Priority: timestamp+name (unbracketed name after ts)
        m = ts_name_re.match(line)
        if m:
            turn_indices.append(i)
            turn_info.append((m.group("name").strip(), m.group("ts").strip(),
                               line[m.end():]))
            continue
        # Then: name then timestamp (both bracketed)
        m = name_ts_re.match(line)
        if m:
            turn_indices.append(i)
            turn_info.append((m.group("name").strip(), m.group("ts").strip(),
                               line[m.end():]))
            continue
        # Then: [Name]: text
        m = bracket_re.match(line)
        if m:
            turn_indices.append(i)
            turn_info.append((m.group("name").strip(), None, line[m.end():]))
            continue
        # Then: Name: text
        m = plain_re.match(line)
        if m:
            turn_indices.append(i)
            turn_info.append((m.group("name").strip(), None, line[m.end():]))
            continue
        # Markdown heading
        m = heading_re.match(line)
        if m:
            turn_indices.append(i)
            # A heading IS the marker, so nothing of the line is left
            # over for the body.
            turn_info.append((m.group(1).strip(), None, ""))

    if not turn_indices:
        return split_long(text)

    boundaries = [-1] + list(turn_indices) + [len(lines)]
    result = []

    for seg in range(len(boundaries) - 1):
        start = boundaries[seg] + 1
        end = boundaries[seg + 1]
        segment_lines = lines[start:end]

        if seg == 0:
            # Preamble: only emit if non-empty.
            body = "\n".join(segment_lines).strip()
            if not body:
                continue
            result.append("[preamble]\n" + body)
            continue

        speaker, ts, same_line = turn_info[seg - 1]
        # The body is the rest of the marker's own line, then the
        # lines that follow it, up to the next turn.
        marker_idx = turn_indices[seg - 1]
        body_lines = lines[marker_idx + 1:end]
        body_text = "\n".join([same_line] + body_lines).strip()
        label = "[" + speaker + "]"
        if ts:
            label += " " + ts
        result.append(label + "\n" + body_text)

    return result


def chunk_text(text, kind, name=""):
    """Apply one chunking rule to text that is already in memory.

    ``chunk_file`` reads a file and calls this. The managed-load path
    already holds the bytes, so it calls this directly and the two
    paths cannot drift apart: a corpus loaded from a bundle and the
    same corpus refreshed on the box are chunked by the same rules.

    ``name`` is the file's basename. It is the title a markdown chunk
    is headed with, and the path prefix a code or reference chunk
    carries - the same two uses it has in ``chunk_file``.
    """
    if kind == "markdown":
        title = name.replace("_", " ").replace(".md", "")
        return chunk_markdown(text, title)
    if kind == "devdocs":
        return chunk_devdocs(text)
    if kind == "osv":
        return chunk_osv(text)
    if kind == "code-symbols":
        return chunk_code_symbols(text, name)
    if kind == "transcript":
        return chunk_transcript(text)
    if kind == "reference":
        return chunk_reference(text, name)
    if kind == "records":
        return chunk_records(text)
    if kind == "clause":
        return chunk_clause(text)
    return split_long(text)


def chunk_file(path, kind):
    text = open(path, encoding="utf-8", errors="replace").read()
    return chunk_text(text, kind, os.path.basename(path))


# -------------------------------------------------------------------- modes


def read_history(corpus_dir):
    """What the box already knows about its own ingest.

    The skip list is the set of files an earlier ingest found already
    indexed. The log is the record of what this box finalized. Together
    they say which files are already in the KB - which the KB's own
    file-source registry does not, because chunks added through
    add-batch are memories, not uploaded files, and never appear there.
    """
    root = os.path.dirname(os.path.abspath(corpus_dir))
    skip = []
    skip_path = os.path.join(root, "skip.txt")
    if os.path.exists(skip_path):
        skip = [line.strip() for line in open(skip_path) if line.strip()]

    finalized, current = [], None
    log_path = "/tmp/vault-ingest-box.log"
    if os.path.exists(log_path):
        for line in open(log_path, errors="replace"):
            match = re.search(r"\]\s+(\S+)\s+(.+): \d+ chunks -> (file-[0-9a-f]+)",
                              line)
            if match:
                current = match.group(2)
            elif "finalized:" in line and current:
                finalized.append(current)
                current = None
    return skip, finalized


def do_plan(job):
    corpus_dir = job["corpus_dir"]
    files = []
    # A corpus that was uploaded rather than staged has no directory on
    # this box. "There is no staging directory" and "the staging
    # directory is empty" are different states, and a report that
    # conflates them reads an indexed corpus as an empty one.
    staged_dir = os.path.isdir(corpus_dir)
    if staged_dir:
        for name in sorted(os.listdir(corpus_dir)):
            path = os.path.join(corpus_dir, name)
            if not os.path.isfile(path) or name.startswith("."):
                continue
            files.append({"filename": name, "size": os.path.getsize(path),
                          "sha256": sha256_of(path)})
    skip, finalized = read_history(corpus_dir)
    return {"mode": "plan", "corpus_dir": corpus_dir, "files": files,
            "staged_dir": staged_dir, "skip": skip, "finalized": finalized}


def do_ingest(job):
    corpus_dir = job["corpus_dir"]
    kind = job.get("chunker") or "markdown"
    port = int(job.get("kb_port") or 5003)
    base = f"http://127.0.0.1:{port}"
    token = job["token"]
    batch_size = int(job.get("batch_size") or 100)
    results = []
    for target in job.get("targets") or []:
        name = target["filename"]
        source_id = target["source_id"]
        path = os.path.join(corpus_dir, name)
        entry = {"filename": name, "source_id": source_id}
        try:
            chunks = chunk_file(path, kind)
            entry["chunks"] = len(chunks)
            for start in range(0, len(chunks), batch_size):
                batch = chunks[start:start + batch_size]
                post(base, "/kb/add-batch",
                     {"items": [{"speaker": name, "content": chunk}
                                for chunk in batch],
                      "source_id": source_id}, token)
            # The box loads the embedding model on request. Without
            # this flag the finalize is refused with 503 and the source
            # waits in the queue for a model somebody has to start by
            # hand - which, on an appliance nobody is sitting in front
            # of, means the corpus is indexed a long time after it was
            # uploaded. With it, the box loads the model, vectorizes,
            # and leaves its resident chat model alone.
            done = post(base, "/kb/finalize",
                        {"source_id": source_id,
                         "auto_load_embedding_model": True}, token)
            entry["entries"] = done.get("generated_entries")
            entry["error"] = None
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)[:400]
        results.append(entry)
        log(f"  {name}: {entry.get('chunks')} chunks, {entry.get('entries')} entries")
    return {"mode": "ingest", "results": results}


def main(argv):
    token = sys.stdin.readline().strip()
    if not token:
        print(json.dumps({"error": "no token on stdin"}))
        return 1
    if len(argv) < 2:
        print(json.dumps({"error": "no job file"}))
        return 1
    try:
        job = json.loads(open(argv[1], encoding="utf-8").read())
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": f"bad job file: {exc}"}))
        return 1
    job["token"] = token
    try:
        result = do_plan(job) if job.get("mode") == "plan" else do_ingest(job)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": str(exc)[:400]}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
