"""Least-privilege clipboard permissions in the Electron desktop shell."""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_desktop_clipboard_permissions():
    node = shutil.which("node")
    if not node:
        pytest.skip("Run the desktop permission test in the Node.js CI environment")
    result = subprocess.run([node, "tests/desktop_clipboard_permissions.js"], capture_output=True, text=True,
                            cwd=ROOT, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
