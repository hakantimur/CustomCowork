import json
import os
import tempfile
import textwrap
from pathlib import Path

import pytest


def pytest_configure(config):
    """execution_hub.server loads CONFIG at *module import time* (by design —
    see Task 7 brief), so a valid config.yaml must exist before pytest even
    starts collecting test modules. Point EXECUTION_HUB_CONFIG at a throwaway
    config with empty registries (no accounts/workspaces/orgs configured means
    no environment variables are required) so `import execution_hub.server`
    succeeds during collection without requiring real secrets.
    """
    if os.environ.get("EXECUTION_HUB_CONFIG"):
        return
    tmp_dir = Path(tempfile.mkdtemp(prefix="execution_hub_test_config_"))
    config_path = tmp_dir / "config.yaml"
    config_path.write_text(
        textwrap.dedent(
            f"""\
            slack:
              workspaces: []
            gmail:
              accounts: []
            github:
              orgs: []
            cache:
              directory: {(tmp_dir / ".cache").as_posix()}
            """
        )
    )
    os.environ["EXECUTION_HUB_CONFIG"] = str(config_path)


@pytest.fixture
def write_config(tmp_path):
    def _write(yaml_text: str):
        path = tmp_path / "config.yaml"
        path.write_text(textwrap.dedent(yaml_text))
        return path

    return _write


@pytest.fixture
def make_env(monkeypatch):
    def _set(**env_vars):
        for key, value in env_vars.items():
            if not isinstance(value, str):
                value = json.dumps(value)
            monkeypatch.setenv(key, value)

    return _set
