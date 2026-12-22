# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The model a clone asks when nothing else is chosen (ADR 0044).

The default is OLMo 2 1B Instruct, the Allen Institute for AI's own GGUF at Q4_K_M, Apache-2.0. These
are the values of its entry in a model lock; a clone's own lock decides which model it asks, and
the model pin of every call it makes is the pin of the lock's entry, never this file's. The
evals of the default model read the same entry from their own lock, and a test holds the two
to be one set of values.

The constants are read by no code that sends a request. A caller that builds a driver for the
default model passes :data:`DEFAULT_MODEL_PIN` and the name its server serves it under.
"""

from __future__ import annotations

__all__ = [
    "DEFAULT_GGUF_PATH",
    "DEFAULT_GGUF_SHA256",
    "DEFAULT_GGUF_SIZE",
    "DEFAULT_MODEL_DIGEST",
    "DEFAULT_MODEL_NAME",
    "DEFAULT_MODEL_PIN",
    "DEFAULT_SOURCE_REVISION",
    "DEFAULT_SOURCE_URI",
]

DEFAULT_MODEL_NAME = "olmo-2-1b-instruct"
#: The digest of the model's entry in the lock.
DEFAULT_MODEL_DIGEST = "sha256:7138dc518d9eff705229cdab1f96587971b26356fd47b1cb3d3c12c52240281e"
#: What a call's key holds as its model: ``local/<name>@<digest>`` of the lock entry.
DEFAULT_MODEL_PIN = f"local/{DEFAULT_MODEL_NAME}@{DEFAULT_MODEL_DIGEST}"

DEFAULT_GGUF_PATH = "models/OLMo-2-0425-1B-Instruct-Q4_K_M.gguf"
DEFAULT_GGUF_SHA256 = "abd8187934a438fbf7cfff0a1de5b9d2793ce913f158794df1951dcba6c93cc6"
DEFAULT_GGUF_SIZE = 935_515_296
DEFAULT_SOURCE_URI = "https://huggingface.co/allenai/OLMo-2-0425-1B-Instruct-GGUF"
DEFAULT_SOURCE_REVISION = "62f8c199538474c3e33ed5d7e0580abd66686a27"
