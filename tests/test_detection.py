from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "web" / "detection.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_web_detection_module_identifies_a_file() -> None:
    """The browser module must pick the right release from a manifest.

    The self-test uses synthetic byte arrays and known digests of ``abc``; no
    ROM, save or game data is involved. Running it here keeps the JavaScript
    half of the patch contract under the same ``pytest`` as the Python half.
    """
    run = subprocess.run(
        [shutil.which("node"), str(SCRIPT)],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert '"ok":true' in run.stdout.replace(" ", "")
