"""The C backend must not import the legacy pylibobs runtime adapter."""

import subprocess
import sys


def test_native_runtime_import_does_not_load_pylibobs():
    script = (
        "import sys; "
        "import pulse.engine.native_runtime; "
        "assert 'pylibobs' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
