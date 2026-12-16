"""Run the offline conversion checks from the repository root."""

import sys
import unittest


def block_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise AssertionError(f"Unexpected network access during offline tests ({event})")


if __name__ == "__main__":
    sys.addaudithook(block_network)
    suite = unittest.defaultTestLoader.discover("tests/quality", top_level_dir=".")
    result = unittest.TextTestRunner(verbosity=2, buffer=True).run(suite)
    if not result.testsRun or result.skipped:
        sys.exit("Incomplete quality run. All checks must run without skips.")
    sys.exit(not result.wasSuccessful())
