import json
import textwrap

import pytest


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
