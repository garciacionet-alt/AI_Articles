"""test_cli_setup.py — test the interactive setup wizard."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def test_setup_wizard_openrouter():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        cfg_tmp = f.name

    inputs = "\n\n1\nmeta-llama/llama-3.3-70b-instruct\n"
    proc = subprocess.run(
        ["python3", "-m", "tiiny_mesh.cli", "--setup", "--config", cfg_tmp],
        input=inputs,
        text=True,
        capture_output=True,
        cwd="/Users/you/<vault>/projects/TiinyMesh",
    )
    assert proc.returncode == 0, proc.stderr

    with open(cfg_tmp) as fh:
        cfg = json.load(fh)

    os.unlink(cfg_tmp)
    secondary = cfg.get("policy", {}).get("chat", {}).get("secondary")
    assert secondary == "openrouter/meta-llama/llama-3.3-70b-instruct", secondary
    print("test_setup_wizard_openrouter: PASS")


def test_setup_wizard_custom_router():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        cfg_tmp = f.name

    # 5 = custom router, model = custom/my-model
    inputs = "http://192.0.2.100\nhttp://192.0.2.101\n5\ncustom-frontier-model\n"
    proc = subprocess.run(
        ["python3", "-m", "tiiny_mesh.cli", "--setup", "--config", cfg_tmp],
        input=inputs,
        text=True,
        capture_output=True,
        cwd="/Users/you/<vault>/projects/TiinyMesh",
    )
    assert proc.returncode == 0, proc.stderr

    with open(cfg_tmp) as fh:
        cfg = json.load(fh)

    os.unlink(cfg_tmp)
    secondary = cfg.get("policy", {}).get("chat", {}).get("secondary")
    assert secondary == "custom/custom-frontier-model", secondary
    assert cfg["targets"]["tiiny-ant"]["base_url"] == "http://192.0.2.100"
    print("test_setup_wizard_custom_router: PASS")


if __name__ == "__main__":
    test_setup_wizard_openrouter()
    test_setup_wizard_custom_router()
    print("All CLI setup tests passed.")
