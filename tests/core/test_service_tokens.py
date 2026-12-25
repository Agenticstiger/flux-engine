# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The tokens of four services are read as credentials, and names that begin like one are not.

Each shape follows the gitleaks rule of its service. The keys here are made up, and written in pieces so that no
scanner reads them as real.
"""

from __future__ import annotations

from functools import partial

import pytest

from flux_engine.core.credentials import credential_value
from tests.cpu_time import least_cpu_seconds

pytestmark = pytest.mark.unit

LETTERS = "AbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGh"
MIXED = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
LONG = (MIXED + "-_") * 2
HEX = "0123456789abcdef" * 2
#: What every OpenAI key holds in its middle.
MARK = "T3Blbk" + "FJ"

TOKENS = {
    "huggingface": "hf" + "_" + LETTERS,
    "huggingface-organization": "api_org" + "_" + LETTERS,
    "openai": "sk" + "-" + MIXED[:20] + MARK + MIXED[:20],
    "openai-project": "sk" + "-proj-" + LONG[:74] + MARK + LONG[:74],
    "openai-service-account": "sk" + "-svcacct-" + LONG[:58] + MARK + LONG[:58],
    "openai-admin": "sk" + "-admin-" + LONG[:58] + MARK + LONG[:74],
    "npm": "npm" + "_" + MIXED,
    "databricks": "dapi" + HEX,
    "databricks-second": "dapi" + HEX + "-2",
}


@pytest.mark.parametrize("name", sorted(TOKENS))
def test_a_token_is_found_wherever_a_text_holds_it(name: str) -> None:
    token = TOKENS[name]
    for text in (
        token,
        f"s3://bucket/{token}/part",
        f"key {token}; next",
        f'"{token}"',
        "\u00e9" + token,
    ):
        assert credential_value(text)
        # The names of a plan made before these shapes are rebuilt without them.
        assert not credential_value(text, service_tokens=False)


@pytest.mark.parametrize("name", sorted(TOKENS))
def test_a_text_that_only_resembles_a_token_is_not_one(name: str) -> None:
    token = TOKENS[name]
    if name != "databricks-second":  # without its last character it is a first token
        assert not credential_value(token[:-1])
    assert not credential_value("x" + token)
    assert not credential_value(token.replace("_", "-", 1) if "_" in token[:8] else token[1:])


@pytest.mark.parametrize(
    "text",
    [
        "sk-learn-models",
        "sk-proj-2026-forecasts",
        "npm_cache",
        "npm_config_registry_for_the_library_builds",
        "hf_models",
        "hf_datasets_cache_for_the_library_of_the_town",
        "api_org_members",
        "dapi",
        "dapi-gateway",
        "dapi" + HEX.upper(),
        "dapi" + HEX[:16],
        HEX,
    ],
)
def test_a_name_a_person_gives_a_folder_is_no_token(text: str) -> None:
    assert not credential_value(text)
    assert not credential_value(f"s3://library-store/{text}/2026/loans")


@pytest.mark.parametrize(
    "piece", ["hf_", "sk-", "sk-proj-", "npm_a", "dapi0", "a", "sk-proj-" + "a" * 70]
)
def test_a_long_text_of_near_misses_is_read_in_linear_time(piece: str) -> None:
    texts = [piece * (size // len(piece)) for size in (80_000, 640_000)]
    short, long = least_cpu_seconds([partial(credential_value, text) for text in texts], rounds=5)
    # Eight times the text takes about eight times the time; a time that grows with the square takes 64.
    assert long < 24 * max(short, 0.01), (short, long)
