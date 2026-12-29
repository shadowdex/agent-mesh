import tomllib

import pytest

from swarm.config import ROOT, load_dotenv

# Redis password comes from .env; everything else is controlled by the tests.
load_dotenv()


def write_config(path, roles=("developer", "reviewer"), **changes):
    """swarm.toml with only some roles, and optional `section__key=value` changes."""
    config = tomllib.loads((ROOT / "swarm.toml").read_text())
    config["workers"] = {r: c for r, c in config["workers"].items() if r in roles}
    for dotted, value in changes.items():
        *parents, key = dotted.split("__")
        section = config
        for parent in parents:
            section = section[parent]
        section[key] = value
    path.write_text(to_toml(config))
    return path


def to_toml(config: dict) -> str:
    def value(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return f'"{v}"'
        if isinstance(v, list):
            return "[" + ", ".join(value(i) for i in v) + "]"
        return str(v)

    lines = []

    def table(prefix, data):
        lines.append(f"[{prefix}]")
        lines.extend(f"{k} = {value(v)}" for k, v in data.items() if not isinstance(v, dict))
        for k, v in data.items():
            if isinstance(v, dict):
                table(f"{prefix}.{k}", v)

    for name, data in config.items():
        table(name, data)
    return "\n".join(lines) + "\n"


@pytest.fixture(autouse=True)
def base_config(tmp_path, monkeypatch):
    path = write_config(tmp_path / "base.toml")
    monkeypatch.setenv("SWARM_CONFIG", str(path))
    monkeypatch.setenv("SWARM_ENV_FILE", str(tmp_path / "no.env"))
    return path
