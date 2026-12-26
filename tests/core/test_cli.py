"""
BDD tests for STORY-006 and STORY-007
CLI Configuration & Environment Variables, and Bulk Ingestion Subcommand
"""

import subprocess
import os


# Provide tests for AC-001, AC-002, AC-003 (STORY-006)
# Testing AC-001
def test_cli_global_db_path_argument(tmp_path):
    """
    AC-001: Global Database Path Configuration
    """
    # Assuming the CLI correctly outputs "Ingesting targets into <DB_PATH>..."
    # when we specify a custom db path with a dry-run/fake target

    custom_db_path = str(tmp_path / "custom.sqlite")

    result = subprocess.run(
        [
            "uv",
            "run",
            "team-mind-mcp",
            "--db-path",
            custom_db_path,
            "ingest",
            "fake-target",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src"},
    )

    # Check stderr as the print is directed to sys.stderr in our cli.py
    assert custom_db_path in result.stderr


def test_cli_environment_variable_fallback(tmp_path):
    """
    AC-002: Environment Variable Fallback
    """
    custom_db_path = str(tmp_path / "env.sqlite")

    env = os.environ.copy()
    env["PYTHONPATH"] = "src"
    env["TEAM_MIND_DB_PATH"] = custom_db_path

    # Run WITHOUT --db-path explicit
    result = subprocess.run(
        ["uv", "run", "team-mind-mcp", "ingest", "fake-target"],
        capture_output=True,
        text=True,
        env=env,
    )

    assert custom_db_path in result.stderr


def test_cli_default_fallback_path(tmp_path):
    """
    AC-003: Default Fallback Path
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = "src"
    if "TEAM_MIND_DB_PATH" in env:
        del env["TEAM_MIND_DB_PATH"]
    env["HOME"] = str(tmp_path)

    result = subprocess.run(
        ["uv", "run", "team-mind-mcp", "ingest", "fake-target"],
        capture_output=True,
        text=True,
        env=env,
    )

    default_path = str(tmp_path / ".team-mind" / "database.sqlite")
    assert default_path in result.stderr
    assert (tmp_path / ".team-mind").is_dir()


# Tests for AC-001, AC-002, AC-003 (STORY-007)
def test_cli_ingest_remote_uri():
    """
    STORY-007, AC-003: Remote URI Pass-through
    """
    remote_uri = "http://127.0.0.1:9/api.md"
    env = os.environ.copy()
    env["PYTHONPATH"] = "src"

    result = subprocess.run(
        ["uv", "run", "team-mind-mcp", "ingest", remote_uri],
        capture_output=True,
        text=True,
        env=env,
    )

    # The address is passed on, and nothing answers there, which has to be said
    assert "Resolved 1 URIs" in result.stderr
    assert f"Not stored: {remote_uri}" in result.stderr
    assert result.returncode == 1


def test_cli_ingest_recursive_directory(tmp_path):
    """
    STORY-007, AC-002: Recursive Directory Resolution
    """
    # Create temp nested structure
    nested_dir = tmp_path / "subdir"
    nested_dir.mkdir()

    f1 = tmp_path / "top_level.md"
    f2 = nested_dir / "nested.md"

    f1.write_text("...")
    f2.write_text("...")

    env = os.environ.copy()
    env["PYTHONPATH"] = "src"

    result = subprocess.run(
        ["uv", "run", "team-mind-mcp", "ingest", str(tmp_path)],
        capture_output=True,
        text=True,
        env=env,
    )

    assert "Resolved 2 URIs" in result.stderr
    assert "Stored 2 items." in result.stderr
