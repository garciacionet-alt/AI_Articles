#!/usr/bin/env python3
"""Checkpoint 0 — the READ-ONLY feasibility check for the Tiiny pilot.

**Nothing here changes the appliance.** Every command is a read. No
container is started, no image is pulled, no port is bound, no file is
written outside /tmp, no TiinyOS service is touched. The point is to
answer, before anything is built:

  1. What architecture is this box, and can it run the image?
  2. Is Docker present, and may the current user use it?
  3. How much space is free, for the image and the state volume?
  4. Which port is free for the pilot?
  5. Where does the state live, so it can survive a restart?
  6. Can the container reach the appliance's own inference API?
  7. What is the inference baseline, so the pilot's impact can be
     measured rather than guessed?

**Run it as the appliance's normal user over SSH.** Read the output
before deciding anything. If any line says "STOP", that is the answer
for today, and it goes to the author before any change is made.

Usage:  ./checkpoint0.py            (on the appliance)
        ./checkpoint0.py --json     (machine-readable)
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Tuple

#: The port the pilot will ask for on the appliance. Chosen to collide
#: with neither the product default (8767) nor the Mac's LAN gateway
#: (8768).
PILOT_PORT = 8770

#: The inference API the pilot will govern - the appliance's own.
LOCAL_INFERENCE = "http://127.0.0.1:8000/v1"

#: Endpoints the appliance may actually serve, probed in order. The old probe
#: asked only about 127.0.0.1:8000, a port that does not exist on TiinyAnt,
#: and emitted a STOP when it did not answer - a STOP the probe invented. On
#: that box the real answers are port 80 (serves, needs the device bearer) and
#: 127.0.0.1:1234 (llama.cpp, no auth). 8000 stays in the list so the report
#: still shows it was checked and absent.
INFERENCE_CANDIDATES: List[Tuple[str, str]] = [
    ("governed (device bearer)", "http://127.0.0.1:80/v1"),
    ("local llama.cpp (no auth)", "http://127.0.0.1:1234/v1"),
    ("legacy default (absent on TiinyAnt)", LOCAL_INFERENCE),
]


def run(cmd, timeout=20):
    """Run a read-only command. Returns (ok, output)."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
        return proc.returncode == 0, (proc.stdout + proc.stderr).strip()
    except Exception as exc:  # noqa: BLE001 - a probe must not raise
        return False, "could not run %r: %s" % (cmd[0], exc)


def run_split(cmd, timeout=20):
    """``(ok, stdout, stderr)`` — stdout and stderr kept APART.

    ``run()`` joins them, which is what made a failed command look like a
    successful one: ``docker info --format {{.DockerRootDir}}`` exits 0 while
    printing "permission denied" on stderr, so the joined text was stored as
    the Docker root and the gate reported PASS from a command that never
    answered. Anything whose value is a PATH or a NUMBER must use this, so the
    caller can reject an error string that happens to carry exit code 0.
    """
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
        return proc.returncode == 0, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:  # noqa: BLE001 - a probe must not raise
        return False, "", "could not run %r: %s" % (cmd[0], exc)


def probe_architecture(report: Dict[str, Any]) -> Dict[str, Any]:
    machine = platform.machine()
    arch: Dict[str, Any] = {
        "machine": machine,
        "system": platform.system(),
        "release": platform.release(),
        "python": platform.python_version(),
    }
    ok, out = run(["uname", "-a"])
    arch["uname"] = out if ok else "unavailable"
    # The image is python:3.12-alpine. An arm64 box runs it natively; an
    # armv7 box needs an arm32 base, and x86_64 is a different story
    # entirely.
    if machine in ("aarch64", "arm64"):
        arch["can_run_arm64_image"] = True
    elif machine.startswith("armv7"):
        arch["can_run_arm64_image"] = False
        arch["note"] = (
            "armv7 cannot run the arm64 image; it needs an arm32 base")
    else:
        arch["can_run_arm64_image"] = False
    report["architecture"] = arch
    return report


def probe_docker(report: Dict[str, Any]) -> Dict[str, Any]:
    """Is Docker PRESENT, and may THIS USER drive it? Two different questions.

    The old probe derived ``installed`` from ``docker version --format
    {{.Server.Version}}``, which fails on a SOCKET PERMISSION problem, not on
    absence. A box with the client and a running daemon but no group
    membership therefore reported "docker is not present" AND "docker needs
    root" — two stop lines for one cause, one of them simply false.
    """
    ok, out = run(["docker", "version", "--format", "{{.Server.Version}}"])
    doc: Dict[str, Any] = {}
    if ok and out:
        doc["installed"] = True
        doc["server_version"] = out
        doc["usable_without_root"] = True
        report["docker"] = doc
        return report

    # The server did not answer. The CLIENT is a separate fact.
    ok2, client_out = run(["docker", "--version"])
    doc["client_present"] = bool(ok2 and client_out)
    doc["client_version"] = client_out if ok2 else "not installed"
    doc["installed"] = doc["client_present"]
    ok3, out3 = run(["id"])
    doc["user"] = out3
    doc["in_docker_group"] = "docker" in out3.split()
    ok4, out4 = run(["ls", "-l", "/var/run/docker.sock"])
    doc["socket"] = out4 if ok4 else "no docker.sock"
    # Present but undrivable is the real finding; absent is a different one.
    doc["usable_without_root"] = False
    if doc["client_present"]:
        doc["needs_root_or_group_change"] = True
        doc["why"] = ("the docker client is installed but this user cannot "
                      "reach the daemon socket")
    else:
        doc["why"] = "the docker client is not installed"
    report["docker"] = doc
    return report


def _docker_root_dir() -> str:
    """The Docker data-root, or "" when it cannot be established.

    ``docker info`` exits 0 while writing "permission denied" to stderr, so
    the exit code alone proves nothing. A data-root is an absolute path; an
    error sentence is not.
    """
    ok, out, err = run_split(
        ["docker", "info", "--format", "{{.DockerRootDir}}"])
    if not ok or not out.startswith("/"):
        return ""
    if "permission denied" in err.lower() or "permission denied" in out.lower():
        return ""
    return out


def probe_space(report: Dict[str, Any]) -> Dict[str, Any]:
    """Free space where the IMAGE AND VOLUME ACTUALLY LAND.

    The old probe measured ``/``. On TiinyAnt the Docker data-root is
    ``/data/docker`` — a separate mount with 340 GB free against 4 GB on
    ``/``. The PASS was right; the number printed was not the operative one.
    """
    root = _docker_root_dir() or "/"
    if root != "/" and not os.path.isdir(root):
        # docker reported a data-root this box does not have (a stale or
        # root-owned path). Fall back to / rather than crashing the probe -
        # a probe that raises cannot report anything at all.
        root = "/"
    total, used, free = shutil.disk_usage(root)
    space: Dict[str, Any] = {
        "measured_path": root,
        "measured_on_docker_root": bool(root != "/"),
        "total_gb": round(total / 1e9, 1),
        "used_gb": round(used / 1e9, 1),
        "free_gb": round(free / 1e9, 1),
    }
    # The image is small - Python and the package, no model weights - so
    # 2 GB of headroom is generous. The real constraint is the NPU
    # memory, and the pilot does not touch that.
    space["enough_for_image"] = free > 2 * 1e9
    if root != "/":
        ok, out = run(["df", "-h", root])
        if ok:
            space["docker_root_df"] = out
    report["space"] = space
    return report


def probe_port(report: Dict[str, Any]) -> Dict[str, Any]:
    """Is PILOT_PORT free — WITHOUT binding it.

    The old probe called ``bind()`` on 0.0.0.0:8770 and closed, which is a
    transient bind: a small but real deviation from "no port bound", and on a
    box the pilot is meant to prove it can share, an avoidable one.
    """
    port: Dict[str, Any] = {"port": PILOT_PORT, "method": "listen-table"}
    ok, out = run(["ss", "-ltn"])
    if ok and out:
        listening = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 4:
                listening.append(parts[3])
        port["listeners"] = listening[:40]
        port["free"] = not any(
            l.rsplit(":", 1)[-1] == str(PILOT_PORT) for l in listening)
    else:
        # No ss: fall back to a connect attempt, which binds nothing.
        port["method"] = "connect-probe"
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(2)
            s.connect(("127.0.0.1", PILOT_PORT))
            s.close()
            port["free"] = False
        except Exception:  # noqa: BLE001 - refused means nothing is listening
            port["free"] = True
    report["port"] = port
    return report


def probe_persistence(report: Dict[str, Any]) -> Dict[str, Any]:
    """Does the state volume survive a reboot?

    The old probe set ``survives_reboot = bool(ok)`` from ``docker info``,
    which exits 0 while failing — so an unreadable data-root produced a PASS.
    A PASS this gate does not earn is worse than no answer.
    """
    persistence: Dict[str, Any] = {}
    root = _docker_root_dir()
    persistence["docker_root_dir"] = root or "unreadable without docker access"
    if root:
        ok, out, err = run_split(["df", "-h", root])
        persistence["filesystem"] = out if ok and out else "unknown"
        if err:
            persistence["filesystem_error"] = err
        persistence["survives_reboot"] = True
        persistence["basis"] = "docker data-root is a real path on a mounted filesystem"
    else:
        persistence["filesystem"] = "unknown"
        # Established is not the same as true: say which one this is.
        persistence["survives_reboot"] = None
        persistence["basis"] = (
            "NOT ESTABLISHED - the docker data-root could not be read by this "
            "user; this is not a PASS and must not be treated as one")
    report["persistence"] = persistence
    return report


def probe_inference(report: Dict[str, Any]) -> Dict[str, Any]:
    """Which inference endpoints does the appliance ACTUALLY offer, and how fast?

    The old probe asked about ``127.0.0.1:8000``, a port that does not exist
    on this appliance, and reported STOP when it did not answer — a STOP
    invented by the probe. It also recorded ``uptime`` (a load average) as the
    latency baseline, which measures nothing the gate asks for.

    This probes the endpoints the box really serves and reports HTTP
    round-trip, explicitly labelled as NOT token-generation latency: a real
    completion can load or evict models on the NPU, which is a state change
    Checkpoint 0 is forbidden to make.
    """
    inference: Dict[str, Any] = {"probed": []}
    answered = []
    for label, base in INFERENCE_CANDIDATES:
        entry: Dict[str, Any] = {"label": label, "endpoint": base}
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(base + "/models")
            with urllib.request.urlopen(req, timeout=10) as resp:
                entry["http_status"] = resp.status
                entry["reachable"] = True
                body = resp.read().decode("utf-8", "replace")
                try:
                    entry["models"] = [
                        m.get("id") for m in json.loads(body).get("data", [])
                    ][:10]
                except Exception:  # noqa: BLE001
                    entry["models"] = "unparsed"
            answered.append(entry)
        except urllib.error.HTTPError as exc:
            # An HTTP answer IS an answer: 401 means "serves, needs a token".
            entry["http_status"] = exc.code
            entry["reachable"] = True
            entry["note"] = "serves; a bearer token is required"
            answered.append(entry)
        except Exception as exc:  # noqa: BLE001
            entry["reachable"] = False
            entry["error"] = str(exc)
        entry["http_round_trip_ms"] = round((time.monotonic() - t0) * 1000, 2)
        inference["probed"].append(entry)

    inference["any_reachable"] = bool(answered)
    inference["reachable_endpoints"] = [e["endpoint"] for e in answered]
    inference["latency_basis"] = (
        "HTTP round-trip to /v1/models only - NOT token-generation latency, "
        "which would require a completion that can load or evict NPU models")
    ok, out = run(["uptime"])
    inference["load_before"] = out if ok else "unknown"
    report["inference"] = inference
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true",
                    help="machine-readable output")
    args = ap.parse_args()

    report = {"checkpoint": 0, "read_only": True}
    probe_architecture(report)
    probe_docker(report)
    probe_space(report)
    probe_port(report)
    probe_persistence(report)
    probe_inference(report)

    # ---- the verdict, stated plainly -------------------------------------
    # Each stop names ONE cause. The old verdict could print "docker is not
    # present" for a box where docker WAS present and the user merely could
    # not reach the socket - a false stop next to a true one, which reads as
    # two problems and is one.
    stops = []
    if not report["architecture"].get("can_run_arm64_image"):
        stops.append("the architecture cannot run the arm64 image")
    docker = report["docker"]
    if not docker.get("installed"):
        stops.append("the docker client is not installed on this appliance")
    elif not docker.get("usable_without_root"):
        stops.append(
            "docker is installed but this user cannot reach the daemon socket "
            "- root or a docker-group change is needed, and that is a support "
            "consequence the author must approve")
    if not report["space"].get("enough_for_image"):
        stops.append("not enough free space for the image on %s"
                     % report["space"].get("measured_path", "/"))
    if not report["port"].get("free"):
        stops.append("port %d is already in use" % PILOT_PORT)
    if not report["inference"].get("any_reachable"):
        stops.append(
            "no inference endpoint answered on this appliance - the pilot "
            "would have nothing to govern")
    else:
        # Answering is not the same as being reachable FROM A CONTAINER. A
        # bridge container's 127.0.0.1 is its own loopback, so a loopback-only
        # endpoint is unreachable by default. That is a topology decision for
        # the author, not a probe failure, so it is reported without being a stop.
        report["inference"]["container_topology_note"] = (
            "a bridge-network container cannot reach a loopback-only endpoint; "
            "the pilot needs host networking, an explicit host address, or the "
            "bridge gateway - see docker/docker-compose.yml")
    if report["persistence"].get("survives_reboot") is None:
        report["persistence"]["note"] = (
            "not established by this probe; do not read this as a pass")
    report["stops"] = stops
    report["ready_to_build"] = not stops

    if args.json:
        print(json.dumps(report, indent=2))
        return 0 if not stops else 1

    print("=" * 66)
    print("Checkpoint 0 - READ-ONLY. Nothing on this appliance was changed.")
    print("=" * 66)
    arch = report["architecture"]
    print("\n1. ARCHITECTURE")
    print("   %s %s, python %s" % (arch["system"], arch["machine"],
                                   arch["python"]))
    print("   can run the arm64 image: %s"
          % arch.get("can_run_arm64_image"))
    if arch.get("note"):
        print("   note: %s" % arch["note"])

    doc = report["docker"]
    print("\n2. DOCKER")
    if doc.get("usable_without_root"):
        print("   server version: %s" % doc.get("server_version"))
        print("   usable without root: True")
    else:
        print("   installed: %s" % doc.get("installed"))
        print("   client: %s" % doc.get("client_version"))
        print("   user: %s" % doc.get("user"))
        print("   in the docker group: %s" % doc.get("in_docker_group"))
        print("   socket: %s" % doc.get("socket"))
        if doc.get("why"):
            print("   why: %s" % doc["why"])

    sp = report["space"]
    print("\n3. SPACE")
    print("   measured on: %s%s"
          % (sp.get("measured_path"),
             "  (the docker data-root)" if sp.get("measured_on_docker_root") else ""))
    print("   %s GB free of %s GB" % (sp["free_gb"], sp["total_gb"]))
    print("   enough for the image: %s" % sp["enough_for_image"])

    pr = report["port"]
    print("\n4. PORT")
    print("   %d free: %s  (method: %s)"
          % (pr["port"], pr["free"], pr.get("method")))
    if pr.get("listeners"):
        print("   listening: %s" % ", ".join(pr["listeners"][:8]))

    ps = report["persistence"]
    print("\n5. PERSISTENCE")
    print("   docker root: %s" % ps.get("docker_root_dir"))
    print("   survives a reboot: %s" % ps.get("survives_reboot"))
    if ps.get("basis"):
        print("   basis: %s" % ps["basis"])

    inf = report["inference"]
    print("\n6. THE APPLIANCE'S OWN INFERENCE API")
    for e in inf.get("probed", []):
        print("   %-34s %-28s reachable=%s %s"
              % (e["label"], e["endpoint"], e.get("reachable"),
                 ("http %s" % e["http_status"]) if e.get("http_status") else ""))
        if e.get("models") and e["models"] != "unparsed":
            print("      models: %s" % ", ".join(str(m) for m in e["models"]))
        if e.get("error"):
            print("      error: %s" % e["error"])
    print("   latency: %s" % inf.get("latency_basis"))
    if inf.get("container_topology_note"):
        print("   container topology: %s" % inf["container_topology_note"])
    print("   load before the pilot: %s" % inf.get("load_before"))

    print("\n" + "=" * 66)
    if stops:
        print("NOT READY. The reasons, each of which is a decision for the author:")
        for s in stops:
            print("   - %s" % s)
        print("=" * 66)
        return 1
    print("READY TO BUILD. The next step creates exactly four UA objects:")
    print("   one image, one container, one volume, one port.")
    print("It touches nothing else on the appliance.")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
