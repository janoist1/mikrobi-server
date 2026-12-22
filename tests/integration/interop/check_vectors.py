"""Every frozen vector in the C++ implementation, by the programs of the pinned firmware.

The stage runs the Python side in the same pytest (__main__.py), and firmware.py has compared the
vector files of the two repositories byte for byte.
"""

import re
import subprocess

import pytest

from tests.integration.interop.firmware import Build, environment

RESULT = re.compile(r"test cases:\s+(\d+) \|\s+(\d+) passed \| 0 failed")


def test_cpp_vectors(sim: Build, subtests: pytest.Subtests) -> None:
    for program, chosen, count in sim.vector_tests:
        with subtests.test(program=program.name):
            done = subprocess.run(
                [str(program), f"--test-case={chosen}"],
                env=environment(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            found = RESULT.search(done.stdout)
            assert done.returncode == 0 and found, done.stdout[-2000:]
            assert int(found[1]) == int(found[2]) == count, "a vector test is missing"
