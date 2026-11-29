# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Which sandbox a machine gets, and the refusal where it has none.

These tests change what the probes see, so they run on every platform.
"""

from __future__ import annotations

import pickle
from pathlib import Path
from typing import Iterator

import pytest

from flux_engine.cli import main
from flux_engine.core.errors import FluxError
from flux_engine.generators import sandbox
from flux_engine.generators.sandbox import AllowedGenerators, _host

from ..conftest import plugin_bundle

#: The probes as the module defines them, before any test replaces one.
_PROBES = (_host.seatbelt_problem, _host.bubblewrap_problem, _host.landlock_problem)


@pytest.fixture(autouse=True)
def _fresh_probes() -> Iterator[None]:
    for probe in _PROBES:
        probe.cache_clear()
    yield
    for probe in _PROBES:
        probe.cache_clear()


def test_windows_is_refused_naming_the_opt_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_host.sys, "platform", "win32")
    with pytest.raises(FluxError) as refused:
        _host.choose(["learned"])
    assert refused.value.code.code == "FLX-3126"
    message = str(refused.value)
    assert "win32" in message and "--generator-sandbox none" in message
    assert "an agent never adds it" in message


def test_macos_without_sandbox_exec_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(_host.sys, "platform", "darwin")
    monkeypatch.setattr(_host, "_SANDBOX_EXEC", str(tmp_path / "sandbox-exec"))
    with pytest.raises(FluxError) as refused:
        _host.choose(["learned"])
    assert refused.value.code.code == "FLX-3126"
    assert "sandbox-exec is not on this machine" in str(refused.value)


def test_macos_with_a_sandbox_exec_that_fails_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    broken = tmp_path / "sandbox-exec"
    broken.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    broken.chmod(0o755)
    monkeypatch.setattr(_host.sys, "platform", "darwin")
    monkeypatch.setattr(_host, "_SANDBOX_EXEC", str(broken))
    with pytest.raises(FluxError) as refused:
        _host.choose(["learned"])
    assert "does not run: a probe run ended with exit status 3" in str(refused.value)


def test_linux_prefers_bubblewrap_then_landlock_then_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_host.sys, "platform", "linux")
    monkeypatch.setattr(_host, "bubblewrap_problem", lambda: None)
    assert _host.choose(["learned"]) == _host.BUBBLEWRAP
    monkeypatch.setattr(_host, "bubblewrap_problem", lambda: "bubblewrap (bwrap) is not installed")
    monkeypatch.setattr(_host, "landlock_problem", lambda: None)
    assert _host.choose(["learned"]) == _host.LANDLOCK
    monkeypatch.setattr(_host, "landlock_problem", lambda: "the kernel offers no Landlock")
    with pytest.raises(FluxError) as refused:
        _host.choose(["learned"])
    assert "bwrap) is not installed, and the kernel offers no Landlock" in str(refused.value)


@pytest.mark.parametrize(
    ("shown", "found"),
    [("bubblewrap 0.13.1\n", (0, 13, 1)), ("bubblewrap 0.11.2", (0, 11, 2)), ("bwrap", None)],
)
def test_the_bubblewrap_version_is_read(shown: str, found: object) -> None:
    assert _host._version_of(shown) == found


def test_an_old_bubblewrap_is_not_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = tmp_path / "bwrap"
    fake.write_text("#!/bin/sh\necho bubblewrap 0.11.0\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setattr(_host.shutil, "which", lambda name: str(fake))
    assert "older than 0.12.0" in str(_host.bubblewrap_problem())


def test_none_loads_in_this_process_where_no_sandbox_exists(
    installed: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Windows has no sandbox: ``none`` still runs the plugin there, and ``auto`` is refused."""
    monkeypatch.setattr(sandbox, "DEFAULT_MODE", sandbox.AUTO)
    monkeypatch.setattr(_host.sys, "platform", "win32")
    bundle = str(plugin_bundle(tmp_path))
    state = ["--state-dir", str(tmp_path / "state")]
    assert main(["plan", bundle, *state, "--allow-generator", "learned"]) != 0
    assert "FLX-3126" in capsys.readouterr().err
    assert not list((tmp_path / "state").glob("runs/*"))
    flags = ["--allow-generator", "learned", "--generator-sandbox", "none"]
    assert main(["plan", bundle, *state, *flags]) == 0


def test_the_allowed_names_carry_the_mode_through_a_copy() -> None:
    allowed = AllowedGenerators(("a", "b"), sandbox="none")
    assert allowed == ("a", "b") and sandbox.mode_of(allowed) == "none"
    assert sandbox.mode_of(pickle.loads(pickle.dumps(allowed))) == "none"
    assert sandbox.mode_of(("a",)) == sandbox.DEFAULT_MODE
    assert sandbox.mode_of(AllowedGenerators(("a",))) == sandbox.DEFAULT_MODE
    with pytest.raises(ValueError):
        AllowedGenerators(("a",), sandbox="docker")


@pytest.mark.parametrize("command", ["plan", "run", "apply", "replay"])
def test_every_command_that_allows_a_plugin_takes_the_flag(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as shown:
        main([command, "--help"])
    assert shown.value.code == 0
    assert "--generator-sandbox {auto,seatbelt,bubblewrap,landlock,none}" in capsys.readouterr().out


def test_no_environment_variable_turns_the_sandbox_off(
    installed: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Only the command line says ``none``: a variable that looks like the flag changes nothing."""
    monkeypatch.setattr(sandbox, "DEFAULT_MODE", sandbox.AUTO)
    monkeypatch.setattr(_host.sys, "platform", "win32")
    for name in ("FLUX_GENERATOR_SANDBOX", "FLUXSIM_GENERATOR_SANDBOX", "GENERATOR_SANDBOX"):
        monkeypatch.setenv(name, "none")
    bundle = str(plugin_bundle(tmp_path))
    state = ["--state-dir", str(tmp_path / "state")]
    assert main(["plan", bundle, *state, "--allow-generator", "learned"]) != 0
    assert "FLX-3126" in capsys.readouterr().err


@pytest.mark.parametrize("named", ["seatbelt", "bubblewrap", "landlock"])
def test_a_named_sandbox_that_cannot_work_here_is_refused(
    named: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_host.sys, "platform", "win32")
    with pytest.raises(FluxError) as refused:
        _host.choose(["learned"], named)
    assert refused.value.code.code == "FLX-3126"
    assert f"the {named} sandbox the command names cannot be used here" in str(refused.value)


def test_a_named_sandbox_that_works_is_the_one_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_host.sys, "platform", "linux")
    monkeypatch.setattr(_host, "bubblewrap_problem", lambda: None)
    monkeypatch.setattr(_host, "landlock_problem", lambda: None)
    assert _host.choose(["learned"], "landlock") == _host.LANDLOCK
