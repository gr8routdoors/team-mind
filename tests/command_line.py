"""Running the ``team-mind-mcp`` command within a test's own process."""

import sys

import pytest

from team_mind_mcp.cli import main


def run_command(*arguments: str) -> int:
    """Run the command with these arguments, and return its exit status."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(sys, "argv", ["team-mind-mcp", *arguments])
        return main()
