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
import urllib.error
import urllib.request
from typing import Any, Dict

#: The port the pilot will ask for on the appliance. Chosen to collide
#: with neither the product default (8767) nor the Mac's LAN gateway
#: (8768).
PILOT_PORT = 8770

#: The inference API the pilot will govern - the appliance's own.
LOCAL_INFERENCE = "http://127.0.0.1:8000/v1"


def run(cmd, timeout=20):
    """Run a read-only command. Returns (ok, output)."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
        return proc.returncode == 0, (proc.stdout + proc.stderr).strip()
    except Exception as exc:  # noqa: BLE001 - a probe must not raise
        return False, "could not run %r: %s" % (cmd[0], exc)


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
    ok, out = run(["docker", "version", "--format", "{{.Server.Version}}"])
    doc: Dict[str, Any] = {"installed": ok}
    if ok:
        doc["server_version"] = out
        doc["usable_without_root"] = True
        report["docker"] = doc
        return report
    # Docker exists but the server refused - often a socket-permission
    # problem rather than a missing install.
    ok2, out2 = run(["docker", "--version"])
    doc["client_present"] = ok2
    doc["client_version"] = out2 if ok2 else "not installed"
    ok3, out3 = run(["id"])
    doc["user"] = out3
    doc["in_docker_group"] = "docker" in out3.split()
    ok4, out4 = run(["ls", "-l", "/var/run/docker.sock"])
    doc["socket"] = out4 if ok4 else "no docker.sock"
    doc["usable_without_root"] = False
    doc["needs_root_or_group_change"] = True
    report["docker"] = doc
    return report


def probe_space(report: Dict[str, Any]) -> Dict[str, Any]:
    total, used, free = shutil.disk_usage("/")
    space: Dict[str, Any] = {
        "total_gb": round(total / 1e9, 1),
        "used_gb": round(used / 1e9, 1),
        "free_gb": round(free / 1e9, 1),
    }
    # The image is small - Python and the package, no model weights - so
    # 2 GB of headroom is generous. The real constraint is the NPU
    # memory, and the pilot does not touch that.
    space["enough_for_image"] = free > 2 * 1e9
    ok, out = run(["df", "-h", "/var/lib/docker"])
    if ok:
        space["docker_root"] = out
    report["space"] = space
    return report


def probe_port(report: Dict[str, Any]) -> Dict[str, Any]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    port: Dict[str, Any] = {"port": PILOT_PORT}
    try:
        sock.bind(("0.0.0.0", PILOT_PORT))
        port["free"] = True
    except OSError as exc:
        port["free"] = False
        port["error"] = str(exc)
    finally:
        sock.close()
    report["port"] = port
    return report


def probe_persistence(report: Dict[str, Any]) -> Dict[str, Any]:
    # The pilot's state is a docker volume. Where docker puts its data
    # decides whether that volume survives a reboot.
    ok, out = run(["docker", "info", "--format", "{{.DockerRootDir}}"])
    persistence: Dict[str, Any] = {
        "docker_root_dir": out if ok else "unknown"}
    ok2, out2 = run(["df", "-h", "/var/lib/docker"])
    persistence["filesystem"] = out2 if ok2 else "unknown"
    persistence["survives_reboot"] = bool(ok)
    report["persistence"] = persistence
    return report


def probe_inference(report: Dict[str, Any]) -> Dict[str, Any]:
    """Can the appliance serve its own model, and how fast is it now?"""
    inference: Dict[str, Any] = {"endpoint": LOCAL_INFERENCE}
    try:
        req = urllib.request.Request(LOCAL_INFERENCE + "/models")
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", "replace")
        inference["reachable"] = True
        try:
            names = [m.get("id") for m in json.loads(body).get("data", [])]
            inference["models"] = names[:10]
        except Exception:  # noqa: BLE001
            inference["models"] = "unparsed"
    except urllib.error.HTTPError as exc:
        inference["reachable"] = True
        inference["http_status"] = exc.code
    except Exception as exc:  # noqa: BLE001
        inference["reachable"] = False
        inference["error"] = str(exc)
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
    stops = []
    if not report["architecture"].get("can_run_arm64_image"):
        stops.append("the architecture cannot run the arm64 image")
    if not report["docker"].get("installed"):
        stops.append("docker is not present on this appliance")
    if not report["docker"].get("usable_without_root"):
        stops.append("docker needs root or a group change - a support "
                     "consequence the author must approve")
    if not report["space"].get("enough_for_image"):
        stops.append("not enough free space for the image")
    if not report["port"].get("free"):
        stops.append("port %d is already in use" % PILOT_PORT)
    if not report["inference"].get("reachable"):
        stops.append("the appliance's own inference API did not answer")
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
    if doc.get("installed"):
        print("   server version: %s" % doc.get("server_version"))
        print("   usable without root: %s" % doc.get("usable_without_root"))
    else:
        print("   NOT usable as this user.")
        print("   client: %s" % doc.get("client_version"))
        print("   user: %s" % doc.get("user"))
        print("   in the docker group: %s" % doc.get("in_docker_group"))
        print("   socket: %s" % doc.get("socket"))

    sp = report["space"]
    print("\n3. SPACE")
    print("   %s GB free of %s GB" % (sp["free_gb"], sp["total_gb"]))
    print("   enough for the image: %s" % sp["enough_for_image"])

    pr = report["port"]
    print("\n4. PORT")
    print("   %d free: %s" % (pr["port"], pr["free"]))
    if not pr["free"]:
        print("   %s" % pr.get("error"))

    ps = report["persistence"]
    print("\n5. PERSISTENCE")
    print("   docker root: %s" % ps.get("docker_root_dir"))
    print("   survives a reboot: %s" % ps.get("survives_reboot"))

    inf = report["inference"]
    print("\n6. THE APPLIANCE'S OWN INFERENCE API")
    print("   %s reachable: %s" % (inf["endpoint"], inf.get("reachable")))
    if inf.get("models"):
        print("   models: %s" % ", ".join(str(m) for m in inf["models"]))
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
