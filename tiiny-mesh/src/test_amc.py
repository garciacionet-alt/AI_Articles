#!/usr/bin/env python3
"""AMC health witnessing tests — offline, temp-dir based."""

import os
import sys
import tempfile
import time
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mesh_amc

def t(name, fn):
    try:
        fn()
        print("  ok   ", name)
        return 0
    except AssertionError as e:
        print("  FAIL ", name, "-", e)
        return 1

fails = 0

def test_engraphis_probe():
    with tempfile.TemporaryDirectory() as td:
        db_file = os.path.join(td, "engraphis.db")
        # Missing DB -> down
        res = mesh_amc.probe_engraphis(db_file)
        assert res["state"] == "down", res

        # Fresh DB -> up
        with open(db_file, "w") as f:
            f.write("sqlite format 3\0")
        res = mesh_amc.probe_engraphis(db_file)
        assert res["state"] == "up", res
        assert res["detail"]["size_mb"] >= 0

        # Old DB (>24h) -> degraded
        old_time = time.time() - 100000
        os.utime(db_file, (old_time, old_time))
        res = mesh_amc.probe_engraphis(db_file)
        assert res["state"] == "degraded", res

def test_obsidian_probe():
    with tempfile.TemporaryDirectory() as td:
        # Non-existent vault -> down
        res = mesh_amc.probe_obsidian(os.path.join(td, "missing_vault"))
        assert res["state"] == "down", res

        # Vault with fresh md file
        vault = os.path.join(td, "vault")
        os.makedirs(vault)
        md = os.path.join(vault, "note.md")
        with open(md, "w") as f:
            f.write("# Hello\n")

        res = mesh_amc.probe_obsidian(vault)
        # State will be up if Obsidian process is running, or degraded if not running but note is fresh
        assert res["state"] in ("up", "degraded"), res
        assert res["detail"]["files_scanned"] >= 1
        assert res["detail"]["latest_note"] == "note.md"

def test_idrive_probe():
    # Empty paths -> not-configured
    res = mesh_amc.probe_idrive([])
    assert res["state"] == "not-configured", res
    assert res["error"] is None

    # Bogus path -> down
    res = mesh_amc.probe_idrive(["/nonexistent/path/for/idrive/test"])
    assert res["state"] == "down", res
    assert res["error"] is not None

def test_idrive_present_path_is_not_a_missing_mount():
    """A path that exists is available, whether or not it is a mount.

    The original rule was "a configured path that is not mounted is
    down". iCloud Drive is a folder the file provider manages and is
    never a mount point, so that rule reported a perfectly healthy
    shared filesystem as broken.
    """
    with tempfile.TemporaryDirectory() as td:
        real = pathlib.Path(td) / "shared"
        real.mkdir()
        (real / "note.md").write_text("hello", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(real)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        assert "mount" in res["summary"] or "path" in res["summary"] or "local" in res["summary"].lower(), res["summary"]

def test_idrive_missing_among_present_is_degraded():
    """One good path and one bad path is degraded, not down."""
    with tempfile.TemporaryDirectory() as td:
        real = pathlib.Path(td) / "shared"
        real.mkdir()
        res = mesh_amc.probe_idrive([str(real), "/nonexistent/path/for/idrive/test"])
        assert res["state"] == "degraded", res
        assert res["error"] is not None, res

def test_collect():
    res = mesh_amc.collect({"force": True})
    assert res["object"] == "list"
    assert len(res["subsystems"]) == 3
    ids = [s["id"] for s in res["subsystems"]]
    assert ids == ["engraphis", "obsidian", "idrive"]


# ---------------------------------------------------------------------------
# New tests for multi-provider detection (iCloud, OneDrive, Google Drive)
# ---------------------------------------------------------------------------

def test_detect_provider():
    """_detect_provider correctly classifies paths for all four types."""
    home = str(pathlib.Path.home())

    # iCloud
    p = pathlib.Path(home) / "Library" / "Mobile Documents" / "clouddocs" / "Foo"
    assert mesh_amc._detect_provider(p) == "iCloud"

    # OneDrive (direct ~/OneDrive)
    p = pathlib.Path(home) / "OneDrive" / "Documents"
    assert mesh_amc._detect_provider(p) == "OneDrive"

    # OneDrive (CloudStorage path)
    p = pathlib.Path(home) / "Library" / "CloudStorage" / "OneDrive - Personal" / "Docs"
    assert mesh_amc._detect_provider(p) == "OneDrive"

    # Google Drive (CloudStorage path)
    p = pathlib.Path(home) / "Library" / "CloudStorage" / "GDDirectSync" / "My Drive"
    assert mesh_amc._detect_provider(p) == "GoogleDrive"

    # OneDrive Business variant
    p = pathlib.Path(home) / "Library" / "CloudStorage" / "OneDriveBusiness" / "shared"
    assert mesh_amc._detect_provider(p) == "OneDrive"

    # Local — use a known temp directory
    with tempfile.TemporaryDirectory() as td:
        p = pathlib.Path(td) / "foo"
        assert mesh_amc._detect_provider(p) == "local"


def test_onedrive_probe():
    """OneDrive paths are identified, summarised, and scanned for placeholders."""
    with tempfile.TemporaryDirectory() as td:
        # Create a fake OneDrive path under a directory named OneDrive
        fake_od = pathlib.Path(td) / "OneDrive" / "Shared"
        fake_od.mkdir(parents=True)
        (fake_od / "doc.txt").write_text("hello", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(fake_od)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        # Summary must mention OneDrive
        assert "OneDrive" in res["summary"], res["summary"]
        # Provider list must include OneDrive
        assert "providers" in res["detail"], res["detail"]
        assert "OneDrive" in res["detail"]["providers"], res["detail"]["providers"]


def test_googledrive_probe():
    """Google Drive paths are identified, summarised, and scanned for placeholders."""
    with tempfile.TemporaryDirectory() as td:
        # Create a fake Google Drive path under a directory named Google Drive
        fake_gd = pathlib.Path(td) / "Google Drive" / "My Files"
        fake_gd.mkdir(parents=True)
        (fake_gd / "sheet.csv").write_text("a,b,c\n1,2,3", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(fake_gd)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        # Summary must mention Google Drive
        assert "Google Drive" in res["summary"], res["summary"]
        assert "providers" in res["detail"], res["detail"]
        assert "GoogleDrive" in res["detail"]["providers"], res["detail"]["providers"]


def test_local_probe():
    """A plain temp directory reports as local, not a cloud provider."""
    with tempfile.TemporaryDirectory() as td:
        real = pathlib.Path(td) / "local_shared"
        real.mkdir()
        (real / "file.txt").write_text("data", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(real)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        # Summary should mention the provider label or 'local'
        summary_lower = res["summary"].lower()
        assert "local" in summary_lower or "idrive" in summary_lower, res["summary"]
        # Provider should be in the detail
        assert "providers" in res["detail"], res["detail"]
        assert "local" in res["detail"]["providers"], res["detail"]["providers"]


if __name__ == "__main__":
    fails += t("engraphis probe states", test_engraphis_probe)
    fails += t("obsidian probe states", test_obsidian_probe)
    fails += t("idrive probe states", test_idrive_probe)
    fails += t("idrive present path is not a missing mount", test_idrive_present_path_is_not_a_missing_mount)
    fails += t("idrive missing among present is degraded", test_idrive_missing_among_present_is_degraded)
    fails += t("collect aggregation", test_collect)
    fails += t("detect provider returns correct type", test_detect_provider)
    fails += t("OneDrive path identification and summary", test_onedrive_probe)
    fails += t("Google Drive path identification and summary", test_googledrive_probe)
    fails += t("local path identification and summary", test_local_probe)

    print("FAILURES:", fails)
    sys.exit(1 if fails else 0)
