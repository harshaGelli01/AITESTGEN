"""The worker's own environment (database URL, Vault token, cloud and gateway
keys) must not be readable by the tests it runs: they run as the same user, so
the worker marks itself non-dumpable at start (Linux hides /proc/<pid>/environ
of a non-dumpable process from processes without CAP_SYS_PTRACE).
Verified 2026-11-30 in python:3.14-slim with --cap-drop ALL: readable before,
PermissionError after."""

import subprocess
import sys

import pytest
from execution_worker.worker import hide_worker_environment


@pytest.mark.skipif(sys.platform != "linux", reason="/proc and prctl are Linux-only")
def test_tests_cannot_read_the_workers_environment() -> None:
    code = (
        "import os, subprocess, sys\n"
        "from execution_worker.worker import hide_worker_environment\n"
        "hide_worker_environment()\n"
        "probe = f\"open('/proc/{os.getpid()}/environ','rb').read()\"\n"
        "r = subprocess.run([sys.executable, '-c', probe],"
        " env={'PATH': os.environ['PATH']}, capture_output=True, text=True)\n"
        "print('denied' if 'PermissionError' in r.stderr else 'readable')\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "denied"


def test_is_a_no_op_off_linux() -> None:
    hide_worker_environment()  # never raises, on any platform
