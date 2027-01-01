"""
SPEC-001 / STORY-000: Executable Packaging & Delivery
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]


def run(*command: str) -> subprocess.CompletedProcess[str]:
    """Run a command in the project's folder."""
    return subprocess.run(
        command, capture_output=True, text=True, cwd=ROOT, check=False
    )


def test_the_project_builds_into_a_package(tmp_path: Path) -> None:
    """
    AC-001: Valid Package Build
    """
    # Given the project
    # When it is built
    built = run("uv", "build", "--out-dir", str(tmp_path))

    # Then there is a wheel and a source distribution
    assert built.returncode == 0, built.stderr
    assert len(list(tmp_path.glob("team_mind_mcp-*.whl"))) == 1
    assert len(list(tmp_path.glob("team_mind_mcp-*.tar.gz"))) == 1


def test_the_package_adds_the_command() -> None:
    """
    AC-002: CLI Entry Point Execution
    """
    # Given the command that installing the package adds
    installed = shutil.which("team-mind-mcp", path=Path(sys.executable).parent)
    assert installed

    # When it is run
    done = run(installed)

    # Then it starts, and ends without an error
    assert done.returncode == 0, done.stderr
    assert "Team Mind MCP Server initializing..." in done.stdout
