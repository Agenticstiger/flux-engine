# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``EVIDENCE.md`` says how each plugin ran, and a run with no sandbox says so before anything else."""

from __future__ import annotations

from typing import Optional

import pytest

from flux_engine.api.verdict import Reproducibility
from flux_engine.evidence.report import StoredGenerator, render_reproducibility_section

_DIGEST = "sha256:" + "ab" * 32

#: The words each mechanism's sentence carries, and the ones no other mechanism's does.
_SENTENCES = {
    "seatbelt": "under macOS's Seatbelt sandbox",
    "bubblewrap": "under bubblewrap, in namespaces of its own",
    "landlock": "confined by Landlock and seccomp",
    "none": "in an unconfined worker process of its own, never in the engine's process",
}


def _stored(
    mechanism: Optional[str], expose: str = "moments", *, limits: bool = True
) -> StoredGenerator:
    return StoredGenerator(
        expose_id=expose,
        plugin="learned",
        distribution="fxgen-plugin",
        version="1.0",
        editable=False,
        reproducibility="bytes",
        environment_digest=_DIGEST,
        sandbox=mechanism,
        sandbox_policy=_DIGEST if mechanism is not None else None,
        sandbox_limits=(
            {"wallSeconds": 3600, "cpuSeconds": 3600, "memoryBytes": None}
            if mechanism is not None and limits
            else None
        ),
    )


@pytest.mark.parametrize("mechanism", sorted(_SENTENCES))
def test_the_report_writes_the_sentence_of_the_mechanism_a_plugin_ran_under(
    mechanism: str,
) -> None:
    section = render_reproducibility_section(Reproducibility.NOT_CHECKED, [_stored(mechanism)])
    assert _SENTENCES[mechanism] in section
    for other, sentence in _SENTENCES.items():
        if other != mechanism:
            assert sentence not in section, other
    assert f"Mechanism `{mechanism}`" in section
    assert f"policy digest `{_DIGEST}`" in section
    assert "3600 seconds of wall clock, 3600 seconds of CPU, no limit of memory" in section


def test_the_report_says_when_the_plan_records_no_sandbox() -> None:
    section = render_reproducibility_section(Reproducibility.NOT_CHECKED, [_stored(None)])
    assert "The plan does not record whether it ran in a sandbox." in section
    assert "Mechanism" not in section and "Unsandboxed" not in section


@pytest.mark.parametrize("mechanism", ["seatbelt", "bubblewrap", "landlock"])
def test_a_sandboxed_run_has_no_unsandboxed_paragraph(mechanism: str) -> None:
    section = render_reproducibility_section(Reproducibility.NOT_CHECKED, [_stored(mechanism)])
    assert "Unsandboxed" not in section and "--generator-sandbox none" not in section


def test_a_run_under_none_puts_the_no_sandbox_paragraph_before_everything_else() -> None:
    section = render_reproducibility_section(
        Reproducibility.NOT_CHECKED, [_stored("seatbelt", "first"), _stored("none", "second")]
    )
    paragraphs = section.split("\n\n")
    assert paragraphs[0] == "reproducibility: not-checked"
    assert paragraphs[1].startswith("Unsandboxed: the generator plugin of `second` ran in an")
    assert "`--generator-sandbox none`" in paragraphs[1]
    assert paragraphs[2].startswith("Stored, not regenerated")
    assert section.index("Unsandboxed") < section.index("Stored, not regenerated")
    assert section.index("Unsandboxed") < section.index("`first`")
    # Only the plugin that ran with no sandbox is named in that paragraph.
    assert "`first`" not in paragraphs[1]


def test_every_plugin_that_ran_with_no_sandbox_is_named_in_the_first_paragraph() -> None:
    section = render_reproducibility_section(
        Reproducibility.NOT_CHECKED, [_stored("none", "alpha"), _stored("none", "beta")]
    )
    first = section.split("\n\n")[1]
    assert first.startswith("Unsandboxed:") and "`alpha`" in first and "`beta`" in first
