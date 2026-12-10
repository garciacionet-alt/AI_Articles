"""test_cli_setup.py — test the interactive setup wizard.

The wizard is the first thing a new reader runs, and it has to answer
every configuration a reader can actually have: no appliances, one, two
or more; a local server with no appliance; a cloud provider on its own;
or any mix. Each of those is a test here, because a wizard that only
handles the author's own arrangement is a wizard that cannot be handed
to anyone else.

The prompt order is fixed, which is what makes these tests possible:

    1. how many appliances
    2. for each: name, then address
    3. which local servers
    4. which cloud providers - one or more, comma-separated
    5. for each cloud: the model id, and the name of the env var holding
       the key
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _package_root() -> str:
    """The directory that holds the uncommon_agency package.

    The two layouts nest it differently: in the source tree the package
    sits beside this file, and in the published tree it sits one level
    up. Rather than assume either, the directory that actually contains
    the package is the one the command is run from.
    """
    here = Path(__file__).resolve().parent
    for candidate in (here, *here.parents):
        if (candidate / "uncommon_agency" / "__init__.py").exists():
            return str(candidate)
    return str(here)


def _run_wizard(inputs: str, cfg_path: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["python3", "-m", "uncommon_agency.cli", "--setup", "--config", cfg_path],
        input=inputs,
        text=True,
        capture_output=True,
        cwd=_package_root(),
    )
    assert proc.returncode == 0, proc.stderr
    return proc


def _wizard(inputs: str) -> dict:
    """Drive the wizard and hand back the config it wrote."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as fh:
        cfg_tmp = fh.name
    try:
        _run_wizard(inputs, cfg_tmp)
        with open(cfg_tmp) as fh:
            return json.load(fh)
    finally:
        os.unlink(cfg_tmp)


def test_setup_wizard_openrouter():
    """One appliance, one cloud provider: the everyday arrangement."""
    cfg = _wizard("1\nbox-a\n192.0.2.50\n\n1\nmeta-llama/llama-3.3-70b-instruct\nMY_ROUTER_KEY\n")
    assert cfg["targets"]["box-a"]["enabled"] is True
    assert cfg["targets"]["box-a"]["base_url"] == "http://192.0.2.50/v1"
    assert cfg["targets"]["box-a"]["key_env"] == "TIINY_API_KEY"
    assert cfg["targets"]["openrouter"]["enabled"] is True
    assert cfg["targets"]["minimax"]["enabled"] is False
    assert cfg["policy"]["chat"]["primary"] == "box-a"
    assert cfg["policy"]["chat"]["secondary"] == "openrouter/meta-llama/llama-3.3-70b-instruct"
    assert cfg["defaults"]["chat"] == "box-a"


def test_setup_wizard_two_cloud_providers():
    """More than one cloud provider is a normal configuration."""
    cfg = _wizard("1\nbox-a\n192.0.2.50\nnone\n1,2\n"
                  "meta-llama/llama-3.3-70b-instruct\nROUTER_KEY\n"
                  "MiniMax-M3.1-Flash\nMINIMAX_KEY\n")
    assert cfg["targets"]["openrouter"]["enabled"] is True
    assert cfg["targets"]["minimax"]["enabled"] is True
    assert cfg["targets"]["openrouter"]["models"] == ["meta-llama/llama-3.3-70b-instruct"]
    assert cfg["targets"]["minimax"]["models"] == ["MiniMax-M3.1-Flash"]
    assert cfg["targets"]["openrouter"]["key_env"] == "ROUTER_KEY"
    assert cfg["targets"]["minimax"]["key_env"] == "MINIMAX_KEY"
    # The first provider chosen is the automatic fallback, and the two
    # are not the same target.
    assert cfg["policy"]["chat"]["secondary"] == "openrouter/meta-llama/llama-3.3-70b-instruct"
    assert cfg["targets"]["openrouter"]["priority"] < cfg["targets"]["minimax"]["priority"]


def test_setup_wizard_none_wins_over_a_provider():
    """"None" is not a combination: it means no cloud target at all."""
    cfg = _wizard("0\nnone\n1,6\nsome/model\nA_KEY\n")
    assert cfg["targets"]["openrouter"]["enabled"] is False
    assert cfg["policy"]["chat"]["secondary"] == ""


def test_setup_wizard_custom_router():
    """A reader's own OpenAI-compatible endpoint is a first-class target."""
    cfg = _wizard("0\n\n5\nhttp://192.0.2.100/v1\ncustom-frontier-model\nMY_ROUTER_KEY\n")
    assert cfg["targets"]["custom"]["base_url"] == "http://192.0.2.100/v1"
    assert cfg["targets"]["custom"]["models"] == ["custom-frontier-model"]
    assert cfg["targets"]["custom"]["key_env"] == "MY_ROUTER_KEY"
    assert cfg["policy"]["chat"]["secondary"] == "custom/custom-frontier-model"


def test_setup_wizard_no_appliance_no_cloud():
    """Nothing configured at all is still a valid mesh: it just has no targets."""
    cfg = _wizard("0\nnone\n6\n")
    assert cfg["policy"]["chat"]["primary"] == ""
    assert cfg["policy"]["chat"]["secondary"] == ""
    for name, spec in cfg["targets"].items():
        assert spec.get("enabled", True) is False, name


def test_setup_wizard_local_server_only():
    """A laptop with Ollama and no appliance is a working mesh."""
    cfg = _wizard("0\nollama\n6\n")
    assert cfg["targets"]["ollama"]["enabled"] is True
    assert cfg["targets"]["ollama"]["base_url"] == "http://127.0.0.1:11434/v1"
    assert cfg["targets"]["tiiny-a"]["enabled"] is False
    assert cfg["policy"]["chat"]["primary"] == "ollama"


def test_setup_wizard_two_appliances():
    """Two boxes get two targets and two credentials."""
    cfg = _wizard("2\nbox-a\n192.0.2.50\nbox-b\n192.0.2.51\nnone\n6\n")
    assert cfg["targets"]["box-a"]["key_env"] == "TIINY_API_KEY"
    assert cfg["targets"]["box-b"]["key_env"] == "TIINY_API_KEY_2"
    assert cfg["targets"]["box-b"]["base_url"] == "http://192.0.2.51/v1"
    assert cfg["targets"]["box-a"]["priority"] < cfg["targets"]["box-b"]["priority"]
    # An appliance the reader did not name stays switched off.
    assert cfg["targets"]["tiiny-b"]["enabled"] is False


def test_setup_wizard_mix():
    """An appliance, a local server and a cloud provider, all at once."""
    cfg = _wizard("1\nbox-a\n192.0.2.50\nollama\n2\nMiniMax-M3.1-Flash\nMINIMAX_KEY\n")
    assert cfg["targets"]["box-a"]["enabled"] is True
    assert cfg["targets"]["ollama"]["enabled"] is True
    assert cfg["targets"]["minimax"]["enabled"] is True
    assert cfg["targets"]["openrouter"]["enabled"] is False
    assert cfg["policy"]["chat"]["primary"] == "box-a"
    assert cfg["policy"]["chat"]["secondary"] == "minimax/MiniMax-M3.1-Flash"


def test_setup_wizard_writes_a_config_that_validates():
    """The config the wizard writes has to load: that is the whole promise."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as fh:
        cfg_tmp = fh.name
    try:
        _run_wizard("1\nbox-a\n192.0.2.50\n\n1\nsome/model\nA_KEY\n", cfg_tmp)
        proc = subprocess.run(
            ["python3", "-m", "uncommon_agency.cli", "--config", cfg_tmp, "--check"],
            text=True, capture_output=True, cwd=_package_root())
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "targets:" in proc.stdout
        # A key value is never written into the config - only its name.
        with open(cfg_tmp) as fh:
            assert "A_KEY=" not in fh.read()
    finally:
        os.unlink(cfg_tmp)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"{name}: PASS")
    print("All CLI setup tests passed.")
