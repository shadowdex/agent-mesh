import sys

from swarm import requirements as req


def test_parses_real_version_strings():
    assert req.parse_version("2.1.358 (Claude Code)") == (2, 1, 358)
    assert req.parse_version("codex-cli 0.160.0") == (0, 160, 0)
    assert req.parse_version("Docker Compose version v2.39.2-desktop.1") == (
        2,
        39,
        2,
    )
    assert req.parse_version("no version here") is None


def test_compares_numerically_not_as_text():
    assert req.compare((0, 9, 0), (0, 74, 1)) == "0.9.0 is older than 0.74.1"
    assert req.compare((0, 100, 0), (0, 74, 1)) is None


def test_reports_missing_and_old_commands():
    assert "not found" in req.check_command(
        ["no-such-cli-xyz", "--version"], (1, 0, 0)
    )
    assert "older than" in req.check_command(
        [sys.executable, "--version"], (99, 0, 0)
    )
