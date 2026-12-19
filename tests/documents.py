# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Write a set of documents into a new directory.

Tests that need a small tree of files (a bundle, a few pages) say what each file holds in a
mapping and get the directory back. This is the one place that knows how.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping


def write_documents(directory: Path, documents: Mapping[str, str]) -> Path:
    """Create *directory* and write each document into it: a relative path and its text."""
    directory.mkdir(parents=True)
    for name, text in documents.items():
        document = directory / name
        document.parent.mkdir(parents=True, exist_ok=True)
        document.write_text(text, encoding="utf-8")
    return directory
