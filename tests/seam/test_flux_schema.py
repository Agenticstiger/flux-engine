# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The FLUX schema the engine validates a bundle against is itself a valid schema.

A run builds its validator from the schema the pinned ``flux_spec`` ships and does not check that
schema against the metaschema, which costs about 80 ms. This test is where it is checked, so a
pin that moved to a schema the validator cannot use fails here and not on a user's first run.
"""

from __future__ import annotations

import pytest

from flux_engine.seam.resolve import flux_schema_validator

pytestmark = pytest.mark.unit


def test_the_schema_a_bundle_is_validated_against_is_a_valid_schema() -> None:
    validator = flux_schema_validator()
    type(validator).check_schema(validator.schema)
