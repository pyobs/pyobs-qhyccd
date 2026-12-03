"""Tests of the pthread_join patch with a small compiled library, no camera or SDK needed."""

import ctypes
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = """
#include <pthread.h>
static void *work(void *arg) { *(int *)arg = 42; return 0; }
int join_real(void) {
    pthread_t t; int value = 0;
    if (pthread_create(&t, 0, work, &value)) return -1;
    if (pthread_join(t, 0)) return -2;
    return value;
}
int join_garbage(void) { return pthread_join((pthread_t)0x5a5a5a5a5a5a5a5aUL, 0); }
"""

# in a process of its own, since a patch that does not work crashes it
SCRIPT = """
import ctypes, sys
from pyobs_qhyccd.sdkpatch import patch_thread_join
lib = ctypes.CDLL(sys.argv[1])
patch_thread_join(lib.join_real)
print([lib.join_real(), lib.join_garbage(), lib.join_real()])
"""


@pytest.mark.skipif(
    platform.system() != "Linux" or platform.machine() != "x86_64" or shutil.which("cc") is None,
    reason="needs Linux x86_64 and a C compiler",
)
def test_only_real_threads_are_joined(tmp_path: Path) -> None:
    source, library = tmp_path / "lib.c", tmp_path / "lib.so"
    source.write_text(SOURCE)
    subprocess.run(["cc", "-shared", "-fPIC", "-Wl,-z,lazy", "-o", str(library), str(source), "-lpthread"], check=True)
    ctypes.CDLL(str(library))  # loads at all

    result = subprocess.run([sys.executable, "-c", SCRIPT, str(library)], capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[42, 0, 42]"
