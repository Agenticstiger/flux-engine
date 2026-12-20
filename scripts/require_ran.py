#!/usr/bin/env python3
# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Fail unless a pytest run, given its JUnit file, ran tests and skipped none.

The real-broker suites skip themselves when Docker is missing, so a green run without Docker
proves nothing. The ``kafka-*`` targets of the Makefile end with this check, which makes a skipped
test, or no test, a failure.

Usage: ``require_ran.py JUNIT_XML LABEL``
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    path, label = argv[1], argv[2]
    cases = list(ET.parse(path).iter("testcase"))
    skipped = [case.get("name") or "?" for case in cases if case.find("skipped") is not None]
    if skipped:
        print(f"{label}: tests skipped: {', '.join(skipped)}", file=sys.stderr)
        return 1
    if not cases:
        print(f"{label}: no test ran", file=sys.stderr)
        return 1
    print(f"{label}: {len(cases)} tests ran, none skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
