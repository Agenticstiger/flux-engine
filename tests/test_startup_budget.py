# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Startup budget gate: `import flux_engine.cli` must not pull numpy.

Mirrors forge-cli's tests/perf/test_startup_budget.py idea, scoped to
the CLI module itself: it must stay numpy-free on
import so `fluxsim --help` (and every other cold invocation) stays fast --
the CLI's command bodies do their heavy imports lazily, inside the
function that needs them, never at module scope.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

_PROBE = "import flux_engine.cli; import sys; print('numpy' in sys.modules)"


@pytest.mark.unit
def test_importing_cli_does_not_load_numpy() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "False", (
        "importing flux_engine.cli must not pull numpy onto the cold path -- "
        "move whatever new import triggered this behind a function-local "
        f"import in the offending command handler.\nstdout={result.stdout!r} "
        f"stderr={result.stderr!r}"
    )


#: The optional libraries behind the sink extras. Selecting a sink imports
#: them; nothing on the cold path may.
_SINK_LIBRARIES = ("pyarrow", "adbc_driver_manager", "confluent_kafka")

_SINK_PROBE = (
    "import sys, flux_engine, flux_engine.cli, flux_engine.sinks, flux_engine.sinks.errors; "
    f"print([name for name in {_SINK_LIBRARIES!r} if name in sys.modules])"
)


@pytest.mark.unit
def test_importing_the_engine_and_its_sinks_package_loads_no_sink_library() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _SINK_PROBE],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]", (
        "the sinks' optional libraries must stay off the cold path: only a sink module "
        "imported because a sink was selected may load them.\n"
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )


#: The consumer-query libraries behind the [sql] and [calibrate] extras.
_CONSUMER_LIBRARIES = ("sqlglot", "duckdb", "cma")

_CONSUMER_PROBE = (
    "import sys, flux_engine, flux_engine.cli; "
    f"print([name for name in {_CONSUMER_LIBRARIES!r} if name in sys.modules])"
)


@pytest.mark.unit
def test_importing_the_engine_and_its_cli_loads_no_consumer_query_library() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CONSUMER_PROBE],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]", (
        "generation reads no SQL: sqlglot, duckdb and cma stay off the cold path.\n"
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )


@pytest.mark.unit
def test_the_sql_calibrate_and_text_extras_carry_exactly_these_pins() -> None:
    import tomllib
    from pathlib import Path

    from flux_engine.generator.text_cells import TABLE_FAKER

    project = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    extras = project["optional-dependencies"]
    assert extras["sql"] == ["sqlglot==30.33.0", "duckdb>=2.0.1,<2.1", "pyarrow>=18"]
    assert extras["calibrate"] == [f"{project['name']}[sql]", "cma==4.6.0"]
    assert extras["text"] == [f"faker=={TABLE_FAKER}"]
    for pin in ("duckdb>=2.0.1,<2.1", "sqlglot==30.33.0", "cma==4.6.0", *extras["text"]):
        assert pin in extras["dev"]


#: The stages a plain ``fluxsim run`` never calls: ``verify`` and ``ship`` load for a run
#: that asks for them, the stored-generator check for an ``apply`` that runs its own plan,
#: and authoring for ``fluxsim init``. Each pulls a tree of modules a run would import,
#: and build dataclasses for, only to start later. The scratch directory is a pool's, made when
#: the first table for a child is written, and a clone's. The module that moves bins without a range
#: loads with a ``--scale``.
_NOT_ON_A_PLAIN_RUN = (
    "flux_engine.stages.verify",
    "flux_engine.stages.ship",
    "flux_engine.stages.stored",
    "flux_engine.author.bundle",
    "flux_engine.stages._scratch",
    "flux_engine.stages._scaled_bins",
    "flux_engine.generator.text_cells",
    "faker",
)

#: The engine modules a one-job run of the related-star fixture may load: a ratchet above
#: the count at the time it was set (231), so a new module-level import on the run path
#: fails here rather than adding to every run's start. Raised from 235 to 236 for the module
#: of the `fluxsim models` command, which every CLI start imports as it does each command's; the
#: work of that command is in a distribution the core does not import until the command runs.
#: One more, 237, for ``stages.progress``: the progress events' sink is read by every span, so a
#: run that asks for none still loads the module that holds the lookup. One more, 238, for the module
#: of the `fluxsim mcp` command, imported by every CLI start like each command's; the server is in
#: `flux_engine.mcp`, which the command imports only when it runs. Three more, 241, for the identifiers
#: that follow a format: ``seam.identifiers`` reads the namespace's key as each key's module does,
#: ``generator.identifier_formats`` holds the layout every key's reader tells from the plain one, and
#: ``stages._identifier_era`` the plan key that every recorded plan is checked for. Two more, 243, for
#: the text cells: ``seam.text`` reads the namespace's key, and ``stages._text_era`` holds the plan key
#: that every recorded plan is checked for. What draws a text cell, and Faker, load only with one.
_MOST_ENGINE_MODULES_ON_A_RUN = 243

_RUN_PROBE = """
import json, sys
from flux_engine.cli import main
code = main(["run", sys.argv[1], "--scale", "1", "--jobs", "1", "--state-dir", sys.argv[2]])
print("probe:" + json.dumps({
    "code": code,
    "engine": sum(1 for name in sys.modules if name.split(".")[0] == "flux_engine"),
    "loaded": [name for name in sys.argv[3].split(",") if name in sys.modules],
}))
"""


@pytest.mark.integration
def test_a_plain_run_loads_no_stage_it_does_not_call_and_stays_within_its_module_budget(
    tmp_path: Path,
) -> None:
    bundle = Path(__file__).resolve().parent / "fixtures" / "related-star"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _RUN_PROBE,
            str(bundle),
            str(tmp_path / "state"),
            ",".join(_NOT_ON_A_PLAIN_RUN),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    probe = json.loads(result.stdout.rpartition("probe:")[2])
    code, count, loaded = probe["code"], probe["engine"], ", ".join(probe["loaded"])
    assert code == 0, result.stdout + result.stderr
    assert not loaded, (
        f"a plain run imported {loaded}: import it inside the function that needs it, "
        "so a run that never calls it does not pay for it"
    )
    assert count <= _MOST_ENGINE_MODULES_ON_A_RUN, (
        f"a plain run loaded {count} engine modules, above the budget of "
        f"{_MOST_ENGINE_MODULES_ON_A_RUN}: defer the new import, or raise the budget "
        "with the reason"
    )


_POOL_PROBE = (
    "import sys, flux_engine.stages._parallel as pool; "
    "print('flux_engine.stages._scratch' in sys.modules)"
)


@pytest.mark.unit
def test_importing_the_pool_does_not_load_the_scratch_directory_module() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _POOL_PROBE], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False", (
        "the pool makes its scratch directory when it writes its first table: import the "
        f"module there, not at module scope.\nstdout={result.stdout!r} stderr={result.stderr!r}"
    )


_SCRATCH_PROBE = (
    "import sys, flux_engine.stages; before = set(sys.modules); import flux_engine.stages._scratch; "
    "print(sorted(set(sys.modules) - before))"
)


@pytest.mark.unit
def test_importing_the_scratch_directory_module_loads_no_other_engine_module() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _SCRATCH_PROBE], capture_output=True, text=True, check=True
    )
    loaded = ast.literal_eval(result.stdout.strip())
    assert [name for name in loaded if name.split(".")[0] == "flux_engine"] == [
        "flux_engine.stages._scratch"
    ], f"stdout={result.stdout!r} stderr={result.stderr!r}"


#: Optional libraries that only one command each may import: a terminal user interface (`[tui]`),
#: an MCP server (`[mcp]`) and the separately installed ``flux-engine-agentic`` distribution, whose
#: import name is ``flux_engine_agentic``. None of them may load when the help is printed.
_COMMAND_ONLY_LIBRARIES = ("textual", "mcp", "mcp_types", "flux_engine_agentic")

_HELP_PROBE = (
    "import contextlib, io, sys\n"
    "from flux_engine.cli import main\n"
    "code = None\n"
    "with contextlib.redirect_stdout(io.StringIO()) as printed:\n"
    "    try:\n"
    "        main(['--help'])\n"
    "    except SystemExit as stop:\n"
    "        code = stop.code\n"
    "loaded = [name for name in {names!r} if name in sys.modules]\n"
    "print(code, 'usage:' in printed.getvalue(), loaded)"
).format(names=_COMMAND_ONLY_LIBRARIES)


@pytest.mark.unit
def test_printing_the_help_exits_0_and_loads_no_command_only_library() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _HELP_PROBE],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "0 True []", (
        "`fluxsim --help` must print its usage, exit 0 and load none of "
        f"{_COMMAND_ONLY_LIBRARIES}: import them inside the command that uses them.\n"
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
