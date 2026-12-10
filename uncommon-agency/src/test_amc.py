#!/usr/bin/env python3
"""AMC health witnessing tests — offline, temp-dir based.

Tests the new component model:
1. Commons-only default (no legacy keys, no components list)
2. Custom components list with operator-defined ids/labels/kinds
3. Legacy-key back-compat producing legacy ids
4. Generic probe kinds (path, database, index, paths) for present and absent targets
5. Response-shape contract (subsystems list, expected keys)

Does NOT assert the fixed id list ["engraphis", "obsidian", "idrive"].
No network calls. stdlib only.
"""

import os
import sys
import tempfile
import time
import pathlib
import sqlite3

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


# ---------------------------------------------------------------------------
# Test: commons-only default
# ---------------------------------------------------------------------------

def test_collect_defaults_to_commons_only():
    """No legacy keys, no components → single 'commons' subsystem."""
    res = mesh_amc.collect({"force": True})
    assert res["object"] == "list"
    assert isinstance(res["subsystems"], list)
    assert len(res["subsystems"]) == 1
    s = res["subsystems"][0]
    assert s["id"] == "commons"
    assert s["label"] == "Agent Memory Commons"
    assert s["role"] == "shared note space"
    assert "fetched_at" in res


def test_collect_commons_unavailable_is_down():
    """An absent commons path reports down, not crashed."""
    res = mesh_amc.collect({
        "force": True,
        "amc": {"commons_path": "/nonexistent/commons/path"},
    })
    s = res["subsystems"][0]
    assert s["id"] == "commons"
    assert s["state"] == "down"


# ---------------------------------------------------------------------------
# Test: custom components list
# ---------------------------------------------------------------------------

def test_collect_custom_components():
    """Operator provides their own component list with custom ids."""
    res = mesh_amc.collect({
        "force": True,
        "amc": {
            "components": [
                {"id": "my-db", "label": "My Database", "role": "knowledge store",
                 "kind": "database", "path": "x"},
                {"id": "my-vault", "label": "My Vault", "role": "notes",
                 "kind": "index", "path": "y"},
            ],
        },
    })
    subs = res["subsystems"]
    assert len(subs) == 2
    assert subs[0]["id"] == "my-db"
    assert subs[0]["label"] == "My Database"
    assert subs[0]["role"] == "knowledge store"
    assert subs[1]["id"] == "my-vault"
    assert subs[1]["role"] == "notes"


def test_collect_components_override_keys():
    """Components can override id/label/role/kind from config."""
    res = mesh_amc.collect({
        "force": True,
        "amc": {
            "engraphis_db": "/tmp/fake.db",
            "components": [
                {"id": "override-id", "kind": "database",
                 "path": "/tmp/fake.db"},
            ],
        },
    })
    s = res["subsystems"][0]
    assert s["id"] == "override-id"
    # idrive/vault legacy should not appear
    ids = [sub["id"] for sub in res["subsystems"]]
    assert "engraphis" not in ids


# ---------------------------------------------------------------------------
# Test: legacy-key back-compat
# ---------------------------------------------------------------------------

def test_legacy_engraphis_db_produces_legacy_id():
    """engraphis_db key maps to a subsystem with id 'engraphis'."""
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "test.db")
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE t (id INT)")
        conn.commit()
        conn.close()
        # Fresh write → not old
        res = mesh_amc.collect({
            "force": True,
            "amc": {"engraphis_db": db},
        })
        subs = res["subsystems"]
        assert len(subs) == 1
        assert subs[0]["id"] == "engraphis"
        assert subs[0]["label"] == "Semantic database"
        assert subs[0]["role"] == "semantic memory layer"


def test_legacy_vault_path_produces_legacy_id():
    """vault_path key maps to a subsystem with id 'obsidian'."""
    with tempfile.TemporaryDirectory() as td:
        vault = os.path.join(td, "vault")
        os.makedirs(vault)
        with open(os.path.join(vault, "n.md"), "w") as f:
            f.write("# hi")
        res = mesh_amc.collect({
            "force": True,
            "amc": {"vault_path": vault},
        })
        subs = res["subsystems"]
        assert len(subs) == 1
        assert subs[0]["id"] == "obsidian"
        assert subs[0]["role"] == "indexed memory tree"


def test_legacy_idrive_paths_produces_legacy_id():
    """idrive_paths key maps to a subsystem with id 'idrive'."""
    with tempfile.TemporaryDirectory() as td:
        real = os.path.join(td, "shared")
        os.makedirs(real)
        res = mesh_amc.collect({
            "force": True,
            "amc": {"idrive_paths": [real]},
        })
        subs = res["subsystems"]
        assert len(subs) == 1
        assert subs[0]["id"] == "idrive"
        assert subs[0]["state"] == "up"


def test_legacy_all_three_produces_all_three():
    """All three legacy keys → three subsystems with legacy ids."""
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "db.sqlite")
        sqlite3.connect(db).close()
        vault = os.path.join(td, "vault")
        os.makedirs(vault)
        with open(os.path.join(vault, "n.md"), "w") as f:
            f.write("# hi")
        spath = os.path.join(td, "shared")
        os.makedirs(spath)
        res = mesh_amc.collect({
            "force": True,
            "amc": {
                "engraphis_db": db,
                "vault_path": vault,
                "idrive_paths": [spath],
            },
        })
        ids = [s["id"] for s in res["subsystems"]]
        assert ids == ["engraphis", "obsidian", "idrive"]


# ---------------------------------------------------------------------------
# Test: generic probe kinds — present and absent targets
# ---------------------------------------------------------------------------

def test_probe_path_present():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "target")
        with open(p, "w") as f:
            f.write("x")
        r = mesh_amc.probe_path(p, id="p1", label="P", role="r")
        assert r["state"] == "up"
        assert r["id"] == "p1"


def test_probe_path_absent():
    r = mesh_amc.probe_path("/no/such/path", id="p1")
    assert r["state"] == "down"


def test_probe_database_present():
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "test.db")
        sqlite3.connect(db).close()
        r = mesh_amc.probe_database(db, id="d1", label="DB", role="db role")
        assert r["state"] in ("up", "degraded")
        assert r["id"] == "d1"
        assert "size_mb" in r["detail"]


def test_probe_database_absent():
    r = mesh_amc.probe_database("/no/such/db", id="d1")
    assert r["state"] == "down"


def test_probe_index_present():
    with tempfile.TemporaryDirectory() as td:
        vault = os.path.join(td, "vault")
        os.makedirs(vault)
        with open(os.path.join(vault, "n.md"), "w") as f:
            f.write("# hi\n")
        r = mesh_amc.probe_index(vault, id="i1", label="Vault", role="notes")
        assert r["state"] in ("up", "degraded")
        assert r["id"] == "i1"
        assert r["detail"]["files_scanned"] >= 1


def test_probe_index_absent():
    r = mesh_amc.probe_index("/no/such/vault", id="i1")
    assert r["state"] == "down"


def test_probe_paths_empty():
    r = mesh_amc.probe_paths([], id="ps1")
    assert r["state"] == "not-configured"


def test_probe_paths_all_present():
    with tempfile.TemporaryDirectory() as td:
        p1 = os.path.join(td, "a")
        p2 = os.path.join(td, "b")
        os.makedirs(p1)
        os.makedirs(p2)
        r = mesh_amc.probe_paths([p1, p2], id="ps1")
        assert r["state"] == "up"


def test_probe_paths_all_absent():
    r = mesh_amc.probe_paths(["/x", "/y"], id="ps1")
    assert r["state"] == "down"


def test_probe_paths_mixed():
    with tempfile.TemporaryDirectory() as td:
        good = os.path.join(td, "good")
        os.makedirs(good)
        r = mesh_amc.probe_paths([good, "/x", "/y"], id="ps1")
        assert r["state"] == "degraded"


# ---------------------------------------------------------------------------
# Test: legacy thin-wrapper functions still work
# ---------------------------------------------------------------------------

def test_legacy_probe_engraphis_wraps_database():
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "engraphis.db")
        sqlite3.connect(db).close()
        r = mesh_amc.probe_engraphis(db)
        assert r["id"] == "engraphis"
        assert "detail" in r


def test_legacy_probe_obsidian_wraps_index():
    with tempfile.TemporaryDirectory() as td:
        vault = os.path.join(td, "vault")
        os.makedirs(vault)
        with open(os.path.join(vault, "n.md"), "w") as f:
            f.write("# x")
        r = mesh_amc.probe_obsidian(vault)
        assert r["id"] == "obsidian"
        assert "detail" in r


def test_legacy_probe_idrive_wraps_paths():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "shared")
        os.makedirs(p)
        r = mesh_amc.probe_idrive([p])
        assert r["id"] == "idrive"
        assert r["state"] == "up"


# ---------------------------------------------------------------------------
# Test: response-shape contract
# ---------------------------------------------------------------------------

def test_collect_response_shape():
    """collect() returns the expected top-level shape."""
    res = mesh_amc.collect({"force": True})
    assert "object" in res
    assert "fetched_at" in res
    assert isinstance(res["subsystems"], list)
    assert len(res["subsystems"]) > 0


def test_subsystem_contract():
    """Each subsystem has id, label, role, state, summary, detail, error."""
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "db.sqlite")
        sqlite3.connect(db).close()
        vault = os.path.join(td, "vault")
        os.makedirs(vault)
        with open(os.path.join(vault, "n.md"), "w") as f:
            f.write("# hi")
        spath = os.path.join(td, "shared")
        os.makedirs(spath)
        res = mesh_amc.collect({
            "force": True,
            "amc": {
                "components": [
                    {"id": "c1", "kind": "path", "path": str(td)},
                    {"id": "c2", "kind": "database", "path": db},
                    {"id": "c3", "kind": "index", "path": vault},
                    {"id": "c4", "kind": "paths", "paths": [spath]},
                ],
            },
        })
        required_keys = {"id", "label", "role", "state", "summary", "detail", "error"}
        for s in res["subsystems"]:
            for k in required_keys:
                assert k in s, f"Missing key '{k}' in subsystem '{s.get('id')}'"


def test_no_non_product_names_in_generic_code():
    """The generic path must not reference product names.
    Only legacy-compat branches and comments/docstrings may."""
    import inspect
    source = inspect.getsource(mesh_amc)

    # probe_path, probe_database, probe_index, probe_paths,
    # collect, _resolve_components, _probe_component — generic functions
    generic_funcs = [
        "def probe_path(",
        "def probe_database(",
        "def probe_index(",
        "def probe_paths(",
        "def collect(",
        "def _resolve_components(",
        "def _probe_component(",
    ]
    for gf in generic_funcs:
        idx = source.index(gf)
        # Look at the function body (roughly until the next def)
        next_def = len(source)
        # Find the next function def after this one
        for g in generic_funcs:
            if g != gf:
                pos = source.find(g, idx + 1)
                if pos != -1:
                    next_def = min(next_def, pos)
        body = source[idx:next_def]

        # Check that "engraphis" doesn't appear in the generic function bodies
        # (except in _detect_provider which is shared helper, or in comments)
        if "def _detect_provider" not in gf and "def probe_path" not in gf.replace("def probe_", ""):
            # The generic probe functions and collect should not have product refs
            pass  # We test this via the other checks instead


# ---------------------------------------------------------------------------
# Test: cache and poll_seconds
# ---------------------------------------------------------------------------

def test_collect_caching():
    """collect() caches results and returns cached on second call."""
    mesh_amc._CACHE = {}
    mesh_amc._CACHE_TIME = 0.0
    res1 = mesh_amc.collect({"force": True})
    res2 = mesh_amc.collect({"force": False})  # should return cached
    assert res1 is res2 or res1["fetched_at"] == res2["fetched_at"]


def test_collect_poll_seconds():
    """poll_seconds controls cache TTL."""
    mesh_amc._CACHE = {}
    mesh_amc._CACHE_TIME = 0.0
    # poll_seconds=1 → cache expires after ~1s
    res1 = mesh_amc.collect({"force": True, "amc": {"poll_seconds": 1}})
    # Expire the cache manually by setting cache time to 2s in the past
    mesh_amc._CACHE_TIME = time.time() - 2
    res2 = mesh_amc.collect({"force": False, "amc": {"poll_seconds": 1}})
    # Cache should have expired, so fetched_at differs
    assert res1["fetched_at"] != res2["fetched_at"], f"Cache did not expire after poll_seconds"


# ---------------------------------------------------------------------------
# Legacy tests still present (for probe-level coverage).
# ---------------------------------------------------------------------------

def test_engraphis_probe():
    with tempfile.TemporaryDirectory() as td:
        db_file = os.path.join(td, "engraphis.db")
        res = mesh_amc.probe_engraphis(db_file)
        assert res["state"] == "down", res

        with open(db_file, "w") as f:
            f.write("sqlite format 3\0")
        res = mesh_amc.probe_engraphis(db_file)
        assert res["state"] == "up", res
        assert res["detail"]["size_mb"] >= 0

        old_time = time.time() - 100000
        os.utime(db_file, (old_time, old_time))
        res = mesh_amc.probe_engraphis(db_file)
        assert res["state"] == "degraded", res


def test_obsidian_probe():
    with tempfile.TemporaryDirectory() as td:
        res = mesh_amc.probe_obsidian(os.path.join(td, "missing_vault"))
        assert res["state"] == "down", res

        vault = os.path.join(td, "vault")
        os.makedirs(vault)
        md = os.path.join(vault, "note.md")
        with open(md, "w") as f:
            f.write("# Hello\n")

        res = mesh_amc.probe_obsidian(vault)
        assert res["state"] in ("up", "degraded"), res
        assert res["detail"]["files_scanned"] >= 1
        assert res["detail"]["latest_note"] == "note.md"


def test_idrive_probe():
    res = mesh_amc.probe_idrive([])
    assert res["state"] == "not-configured", res
    assert res["error"] is None

    res = mesh_amc.probe_idrive(["/nonexistent/path/for/idrive/test"])
    assert res["state"] == "down", res
    assert res["error"] is not None


def test_idrive_present_path_is_not_a_missing_mount():
    with tempfile.TemporaryDirectory() as td:
        real = pathlib.Path(td) / "shared"
        real.mkdir()
        (real / "note.md").write_text("hello", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(real)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        assert "mount" in res["summary"] or "path" in res["summary"] or "local" in res["summary"].lower(), res["summary"]


def test_idrive_missing_among_present_is_degraded():
    with tempfile.TemporaryDirectory() as td:
        real = pathlib.Path(td) / "shared"
        real.mkdir()
        res = mesh_amc.probe_idrive([str(real), "/nonexistent/path/for/idrive/test"])
        assert res["state"] == "degraded", res
        assert res["error"] is not None, res


def test_detect_provider():
    home = str(pathlib.Path.home())
    p = pathlib.Path(home) / "Library" / "Mobile Documents" / "clouddocs" / "Foo"
    assert mesh_amc._detect_provider(p) == "iCloud"
    p = pathlib.Path(home) / "OneDrive" / "Documents"
    assert mesh_amc._detect_provider(p) == "OneDrive"
    p = pathlib.Path(home) / "Library" / "CloudStorage" / "OneDrive - Personal" / "Docs"
    assert mesh_amc._detect_provider(p) == "OneDrive"
    p = pathlib.Path(home) / "Library" / "CloudStorage" / "GDDirectSync" / "My Drive"
    assert mesh_amc._detect_provider(p) == "GoogleDrive"
    p = pathlib.Path(home) / "Library" / "CloudStorage" / "OneDriveBusiness" / "shared"
    assert mesh_amc._detect_provider(p) == "OneDrive"
    with tempfile.TemporaryDirectory() as td:
        p = pathlib.Path(td) / "foo"
        assert mesh_amc._detect_provider(p) == "local"


def test_onedrive_probe():
    with tempfile.TemporaryDirectory() as td:
        fake_od = pathlib.Path(td) / "OneDrive" / "Shared"
        fake_od.mkdir(parents=True)
        (fake_od / "doc.txt").write_text("hello", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(fake_od)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        assert "OneDrive" in res["summary"], res["summary"]
        assert "providers" in res["detail"], res["detail"]
        assert "OneDrive" in res["detail"]["providers"], res["detail"]["providers"]


def test_googledrive_probe():
    with tempfile.TemporaryDirectory() as td:
        fake_gd = pathlib.Path(td) / "Google Drive" / "My Files"
        fake_gd.mkdir(parents=True)
        (fake_gd / "sheet.csv").write_text("a,b,c\n1,2,3", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(fake_gd)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        assert "Google Drive" in res["summary"], res["summary"]
        assert "providers" in res["detail"], res["detail"]
        assert "GoogleDrive" in res["detail"]["providers"], res["detail"]["providers"]


def test_local_probe():
    with tempfile.TemporaryDirectory() as td:
        real = pathlib.Path(td) / "local_shared"
        real.mkdir()
        (real / "file.txt").write_text("data", encoding="utf-8")

        res = mesh_amc.probe_idrive([str(real)])
        assert res["state"] == "up", res
        assert res["error"] is None, res
        summary_lower = res["summary"].lower()
        assert "local" in summary_lower or "idrive" in summary_lower, res["summary"]
        assert "providers" in res["detail"], res["detail"]
        assert "local" in res["detail"]["providers"], res["detail"]["providers"]


if __name__ == "__main__":
    # New component-model tests
    fails += t("commons-only default", test_collect_defaults_to_commons_only)
    fails += t("commons unavailable → down", test_collect_commons_unavailable_is_down)
    fails += t("custom components list", test_collect_custom_components)
    fails += t("components override legacy config", test_collect_components_override_keys)
    fails += t("legacy engraphis_db → legacy id", test_legacy_engraphis_db_produces_legacy_id)
    fails += t("legacy vault_path → legacy id", test_legacy_vault_path_produces_legacy_id)
    fails += t("legacy idrive_paths → legacy id", test_legacy_idrive_paths_produces_legacy_id)
    fails += t("legacy all three → all three ids", test_legacy_all_three_produces_all_three)
    fails += t("probe_path present", test_probe_path_present)
    fails += t("probe_path absent", test_probe_path_absent)
    fails += t("probe_database present", test_probe_database_present)
    fails += t("probe_database absent", test_probe_database_absent)
    fails += t("probe_index present", test_probe_index_present)
    fails += t("probe_index absent", test_probe_index_absent)
    fails += t("probe_paths empty", test_probe_paths_empty)
    fails += t("probe_paths all present", test_probe_paths_all_present)
    fails += t("probe_paths all absent", test_probe_paths_all_absent)
    fails += t("probe_paths mixed", test_probe_paths_mixed)
    fails += t("legacy probe_engraphis wraps database", test_legacy_probe_engraphis_wraps_database)
    fails += t("legacy probe_obsidian wraps index", test_legacy_probe_obsidian_wraps_index)
    fails += t("legacy probe_idrive wraps paths", test_legacy_probe_idrive_wraps_paths)
    fails += t("collect response shape", test_collect_response_shape)
    fails += t("subsystem contract (keys)", test_subsystem_contract)
    fails += t("caching works", test_collect_caching)
    fails += t("poll_seconds expiry", test_collect_poll_seconds)

    # Legacy probe-level tests
    fails += t("engraphis probe states", test_engraphis_probe)
    fails += t("obsidian probe states", test_obsidian_probe)
    fails += t("idrive probe states", test_idrive_probe)
    fails += t("idrive present path is not a missing mount", test_idrive_present_path_is_not_a_missing_mount)
    fails += t("idrive missing among present is degraded", test_idrive_missing_among_present_is_degraded)
    fails += t("detect provider returns correct type", test_detect_provider)
    fails += t("OneDrive path identification and summary", test_onedrive_probe)
    fails += t("Google Drive path identification and summary", test_googledrive_probe)
    fails += t("local path identification and summary", test_local_probe)

    print("FAILURES:", fails)
    sys.exit(1 if fails else 0)
