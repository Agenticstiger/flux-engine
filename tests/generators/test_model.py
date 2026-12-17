# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A generator plugin is handed its model's bytes from a store the person names.

ADR 0040 and ADR 0042 section 4 step 3. A declaration that names its model by a full descriptor
(``digest``, ``size`` and ``mediaType``) has the engine read the blob from the store that
``--generator-store`` names, by its size and then its digest, before any plugin code runs. After
the plugin's statement is checked, the bytes cross the worker's pipe as one payload frame and the
plugin's ``load_model(data)`` takes them inside its sandbox. The plugin never opens the store and
never sees a path. A declaration that names its model by ``digest`` alone is handed nothing, as
before, and keeps every byte.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.cli import main
from flux_engine.core.errors import FluxError
from flux_engine.generators.sandbox import AllowedGenerators, _host
from flux_engine.seam.generators import read_generators_block
from flux_engine.seam.resolve import FLX_3105
from flux_engine.stages import pipeline
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import plan
from flux_engine.store import MEDIA_TYPES, read_document, write_blob
from flux_engine.store.media import MODEL_WEIGHTS

from .conftest import EXPOSE, GENERATING_PLUGIN, edit_emit, make_distribution, plugin_bundle

pytestmark = pytest.mark.integration

#: The generating test plugin, with a model: it states the digest its options name, takes its
#: model as JSON (``{"market": <level>}``) and writes that level into every row of ``market``. It
#: refuses to generate before it has taken exactly one model, so a row proves the hand-over.
MODEL_PLUGIN = GENERATING_PLUGIN + """
import json as _json


class ModelGenerator(Generator):
    def __init__(self, options):
        super().__init__(options)
        self.model = None
        self.loads = 0

    def statement(self, request):
        stated = super().statement(request)
        stated["model"] = {"digest": self.options["digest"]}
        return stated

    def load_model(self, data):
        if self.options.get("load") == "raise":
            raise ValueError("the weights in sha256 do not read")
        self.loads += 1
        self.model = _json.loads(bytes(data).decode("utf-8"))

    def generate(self, request, start, stop):
        if self.model is None or self.loads != 1:
            raise RuntimeError("no model")
        out = super().generate(request, start, stop)
        for index, column in enumerate(request.columns):
            if column.name == "market":
                out[index] = [self.model["market"]] * (stop - start)
        return out


def factory(options):
    return ModelGenerator(options)
"""

#: A plugin that states its model's digest and has no ``load_model``.
NO_HOOK_PLUGIN = GENERATING_PLUGIN + """

class Stating(Generator):
    def statement(self, request):
        stated = super().statement(request)
        stated["model"] = {"digest": self.options["digest"]}
        return stated


def factory(options):
    return Stating(options)
"""

MODEL = json.dumps({"market": "FR"}).encode("utf-8")
LABEL = "learned (fxgen-plugin 1.0)"


def _store(tmp_path: Path, data: bytes = MODEL) -> Dict[str, Any]:
    """A store holding *data* as a model, and the model block a declaration names it by."""
    descriptor = write_blob(tmp_path / "models", MODEL_WEIGHTS, data)
    return {"digest": descriptor.digest, "size": descriptor.size, "mediaType": MODEL_WEIGHTS}


def _bundle(tmp_path: Path, model: Dict[str, Any], **options: str) -> Path:
    return plugin_bundle(tmp_path, model=model, options={"digest": model["digest"], **options})


def _run(bundle: Path, store: Any = None, **options: Any) -> pipeline.PipelineResult:
    allowed = AllowedGenerators(["learned"], store=store)
    return pipeline.execute(
        bundle, allow_generators=allowed, generator_path=bundle.parent / "site", **options
    )


def _recorded(bundle: Path, tmp_path: Path, store: Any = None) -> Dict[str, Any]:
    """The ``generators`` entry ``plan.json`` records for the plugin expose."""
    outcome = plan(
        bundle,
        state_dir=tmp_path / "state",
        allow_generators=AllowedGenerators(["learned"], store=store),
        generator_path=bundle.parent / "site",
    )
    assert outcome.exit_code == 0, outcome.stderr
    layout = RunLayout.for_state_dir(tmp_path / "state", str(outcome.artifacts["run_id"]))
    document = json.loads(layout.plan_path.read_text(encoding="utf-8"))
    return document["generators"][EXPOSE]  # type: ignore[no-any-return]


def _markets(result: pipeline.PipelineResult) -> List[str]:
    lines = result.emit(EXPOSE).writer.stream_bytes().decode("utf-8").splitlines()
    return [json.loads(line)[-1] for line in lines]


def _blob(tmp_path: Path, model: Dict[str, Any]) -> Path:
    return tmp_path / "models" / "blobs" / "sha256" / model["digest"][len("sha256:") :]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """The plugins whose worker was started, so a test sees whether any plugin code ran."""
    found: List[str] = []
    original = _host.start

    def counted(resolved: Any, **options: Any) -> Any:
        found.append(resolved.name)
        return original(resolved, **options)

    monkeypatch.setattr(_host, "start", counted)
    return found


# ---------------------------------------------------------------------------
# the hand-over
# ---------------------------------------------------------------------------


def test_a_plugin_reads_its_model_from_the_store_inside_the_sandbox(
    site: Path, tmp_path: Path
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    result = _run(_bundle(tmp_path, model), store=tmp_path / "models")
    markets = _markets(result)
    assert len(markets) == 64 and set(markets) == {"FR"}


def test_the_bytes_are_the_same_under_jobs_1_and_jobs_4(site: Path, tmp_path: Path) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    bundle = _bundle(tmp_path, model)
    one = _run(bundle, store=tmp_path / "models", jobs=1)
    four = _run(bundle, store=tmp_path / "models", jobs=4)
    assert one.emit(EXPOSE).writer.stream_bytes() == four.emit(EXPOSE).writer.stream_bytes()


def test_the_plan_records_the_model_the_engine_handed_over(site: Path, tmp_path: Path) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    entry = _recorded(_bundle(tmp_path, model), tmp_path, store=tmp_path / "models")
    assert entry["model"] == model
    assert entry["modelDigest"] == model["digest"]


def test_the_evidence_names_the_bytes_the_engine_handed_the_plugin(
    site: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    bundle = _bundle(tmp_path, model)
    edit_emit(bundle, lambda emit: emit.pop("fidelity"))  # ship needs a slice for a fidelity block
    code = main(
        [
            "run",
            str(bundle),
            "--state-dir",
            str(tmp_path / "state"),
            "--allow-generator",
            "learned",
            "--generator-path",
            str(site),
            "--generator-store",
            str(tmp_path / "models"),
            "--ship",
            "-o",
            str(tmp_path / "out"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err + captured.out
    (report,) = (tmp_path / "state").glob("runs/*/EVIDENCE.md")
    section = report.read_text(encoding="utf-8").split("## Reproducibility", 1)[1]
    section = section.split("## Fidelity", 1)[0]
    assert "the bytes the engine handed the plugin" in section
    assert f"`{model['digest']}`" in section and f"`{model['size']}` bytes" in section
    assert str(tmp_path / "models") not in section


def test_a_command_line_store_reaches_the_plugin(
    site: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    bundle = str(_bundle(tmp_path, model))
    flags = ["--allow-generator", "learned", "--generator-path", str(site)]
    state = ["--state-dir", str(tmp_path / "state")]
    assert main(["run", bundle, *state, *flags, "--generator-store", str(tmp_path / "models")]) == 0
    capsys.readouterr()
    assert main(["run", bundle, *state, *flags]) == 1
    assert "FLX-3128" in capsys.readouterr().err


def test_a_replay_hands_the_model_again_and_matches(
    site: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    bundle = str(_bundle(tmp_path, model))
    state = ["--state-dir", str(tmp_path / "state")]
    flags = ["--allow-generator", "learned", "--generator-path", str(site)]
    store = ["--generator-store", str(tmp_path / "models")]
    assert main(["--json", "plan", bundle, *state, *flags, *store]) == 0
    run_id = json.loads(capsys.readouterr().out)["artifacts"]["run_id"]
    assert main(["--json", "apply", bundle, *state, "--run-id", run_id]) == 0
    digest = json.loads(capsys.readouterr().out)["artifacts"]["run_digest"]
    replay = ["replay", bundle, *state, "--run-id", run_id, "--assert-digest", digest, *flags]
    assert main([*replay, *store]) == 0
    assert "matches asserted digest" in capsys.readouterr().out
    assert main(replay) == 1
    assert "FLX-3128" in capsys.readouterr().err


def test_an_apply_of_a_staged_run_reads_no_model_and_starts_no_worker(
    site: Path, tmp_path: Path, started: List[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Apply commits what plan staged: it needs no store and runs no plugin code."""
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    bundle = str(_bundle(tmp_path, model))
    state = ["--state-dir", str(tmp_path / "state")]
    flags = ["--allow-generator", "learned", "--generator-path", str(site)]
    store = ["--generator-store", str(tmp_path / "models")]
    assert main(["--json", "plan", bundle, *state, *flags, *store]) == 0
    run_id = json.loads(capsys.readouterr().out)["artifacts"]["run_id"]
    before = list(started)
    assert main(["--json", "apply", bundle, *state, "--run-id", run_id]) == 0
    assert started == before


# ---------------------------------------------------------------------------
# refusals, each before a row is drawn
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("damage", ["flip", "truncate", "append", "remove"])
def test_a_changed_model_is_refused_before_any_plugin_code_runs(
    site: Path, tmp_path: Path, started: List[str], damage: str
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    blob = _blob(tmp_path, model)
    data = bytearray(blob.read_bytes())
    blob.chmod(0o600)
    if damage == "flip":
        data[3] ^= 0x01
        blob.write_bytes(bytes(data))
    elif damage == "truncate":
        blob.write_bytes(bytes(data[:-1]))
    elif damage == "append":
        blob.write_bytes(bytes(data) + b" ")
    else:
        blob.unlink()
    with pytest.raises(FluxError) as refused:
        _run(_bundle(tmp_path, model), store=tmp_path / "models")
    assert refused.value.code.code == "FLX-3801"
    assert model["digest"] in str(refused.value)
    assert '"FR"' not in str(refused.value) and "market" not in str(refused.value)
    assert started == []


def test_a_model_and_no_store_named_is_refused_before_any_plugin_code_runs(
    site: Path, tmp_path: Path, started: List[str]
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    with pytest.raises(FluxError) as refused:
        _run(_bundle(tmp_path, model))
    assert refused.value.code.code == "FLX-3128"
    assert EXPOSE in str(refused.value) and "--generator-store" in str(refused.value)
    assert started == []


@pytest.mark.parametrize("where", ["state", "inside"])
def test_a_store_in_the_state_directory_is_refused_before_any_plugin_code_runs(
    site: Path, tmp_path: Path, started: List[str], where: str
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    state = tmp_path / "state"
    kept = state if where == "state" else state / "runs" / "models"
    state.mkdir()
    if where == "inside":
        kept.parent.mkdir(parents=True)
        (tmp_path / "models").rename(kept)
    else:
        for item in (tmp_path / "models").iterdir():
            item.rename(state / item.name)
    with pytest.raises(FluxError) as refused:
        _run(_bundle(tmp_path, model), store=kept, state_dir=state)
    assert refused.value.code.code == "FLX-3128"
    assert "state directory" in str(refused.value)
    assert started == []


def test_a_plugin_without_load_model_is_refused(site: Path, tmp_path: Path) -> None:
    make_distribution(site, plugin_source=NO_HOOK_PLUGIN)
    model = _store(tmp_path)
    with pytest.raises(FluxError) as refused:
        _run(_bundle(tmp_path, model), store=tmp_path / "models")
    assert refused.value.code.code == "FLX-3129"
    assert LABEL in str(refused.value) and "load_model" in str(refused.value)


def test_a_plugin_that_raises_taking_its_model_is_refused_by_the_error_s_class(
    site: Path, tmp_path: Path
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    with pytest.raises(FluxError) as refused:
        _run(_bundle(tmp_path, model, load="raise"), store=tmp_path / "models")
    assert refused.value.code.code == "FLX-3129"
    assert "ValueError" in str(refused.value)
    assert "do not read" not in str(refused.value)


def test_a_statement_with_another_digest_is_refused_before_the_bytes_cross(
    site: Path, tmp_path: Path
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = _store(tmp_path)
    bundle = plugin_bundle(tmp_path, model=model, options={"digest": "sha256:" + "0" * 64})
    with pytest.raises(FluxError) as refused:
        _run(bundle, store=tmp_path / "models")
    assert refused.value.code.code == "FLX-3120"


@pytest.mark.parametrize(
    "damage",
    [
        {"mediaType": "application/vnd.agentics.flux.record.v1+json"},
        {"mediaType": "application/x-pickle"},
        {"size": (1 << 30) + 1},
    ],
)
def test_a_descriptor_that_is_not_a_model_of_allowed_size_never_reaches_a_worker(
    site: Path, tmp_path: Path, started: List[str], damage: Dict[str, Any]
) -> None:
    make_distribution(site, plugin_source=MODEL_PLUGIN)
    model = {**_store(tmp_path), **damage}
    with pytest.raises(FluxError) as refused:
        _run(_bundle(tmp_path, model), store=tmp_path / "models")
    assert refused.value.code.code == "FLX-3105"
    assert started == []


# ---------------------------------------------------------------------------
# a digest alone, as before
# ---------------------------------------------------------------------------


def test_a_digest_alone_hands_nothing_and_needs_no_store(site: Path, tmp_path: Path) -> None:
    make_distribution(site, plugin_source=NO_HOOK_PLUGIN)
    digest = "sha256:" + "ab" * 32
    bundle = plugin_bundle(tmp_path, model={"digest": digest}, options={"digest": digest})
    assert len(_markets(_run(bundle))) == 64
    entry = _recorded(bundle, tmp_path)
    assert entry["modelDigest"] == digest
    assert "model" not in entry


# ---------------------------------------------------------------------------
# the declaration
# ---------------------------------------------------------------------------

_DIGEST = "sha256:" + "cd" * 32


def _declared(model: Any) -> Any:
    entry = {
        "plugin": "learned",
        "distribution": "fxgen-plugin",
        "version": "1.0",
        "grade": "P5",
        "reproducibility": "bytes",
        "model": model,
    }
    return read_generators_block({"e": entry}, emits=frozenset({"e"}), where="w", code=FLX_3105)


def test_a_full_model_block_is_read_as_its_descriptor() -> None:
    (declared,) = _declared({"digest": _DIGEST, "size": 7, "mediaType": MODEL_WEIGHTS})
    assert declared.model_digest == _DIGEST
    assert declared.model is not None and declared.model.size == 7
    assert declared.to_document()["model"] == {
        "digest": _DIGEST,
        "size": 7,
        "mediaType": MODEL_WEIGHTS,
    }


def test_a_digest_alone_is_read_as_before() -> None:
    (declared,) = _declared({"digest": _DIGEST})
    assert declared.model is None
    assert declared.to_document()["model"] == {"digest": _DIGEST}


@pytest.mark.parametrize(
    "model",
    [
        {"digest": _DIGEST, "size": 7},
        {"digest": _DIGEST, "mediaType": MODEL_WEIGHTS},
        {"digest": _DIGEST, "size": 7, "mediaType": "application/vnd.agentics.flux.record.v1+json"},
        {"digest": _DIGEST, "size": 7, "mediaType": "application/x-pickle"},
        {"digest": _DIGEST, "size": (1 << 30) + 1, "mediaType": MODEL_WEIGHTS},
        {"digest": _DIGEST, "size": -1, "mediaType": MODEL_WEIGHTS},
        {"digest": _DIGEST, "size": True, "mediaType": MODEL_WEIGHTS},
        {"digest": _DIGEST, "size": "7", "mediaType": MODEL_WEIGHTS},
        {"digest": _DIGEST, "size": 7, "mediaType": MODEL_WEIGHTS, "urls": ["https://x"]},
        {"size": 7, "mediaType": MODEL_WEIGHTS},
    ],
)
def test_a_model_block_that_is_not_a_model_descriptor_is_refused(model: Any) -> None:
    with pytest.raises(FluxError) as refused:
        _declared(model)
    assert refused.value.code.code == "FLX-3105"


# ---------------------------------------------------------------------------
# the media type
# ---------------------------------------------------------------------------


def test_the_model_media_type_is_in_the_closed_table_at_one_gib() -> None:
    assert MODEL_WEIGHTS == "application/vnd.cncf.model.weight.v1.raw"
    assert MEDIA_TYPES[MODEL_WEIGHTS].cap == 1 << 30


def test_no_reader_in_the_engine_parses_a_model(tmp_path: Path) -> None:
    descriptor = write_blob(tmp_path / "models", MODEL_WEIGHTS, MODEL)
    with pytest.raises(FluxError) as refused:
        read_document(tmp_path / "models", descriptor)
    assert refused.value.code.code == "FLX-3803"
    assert "FR" not in str(refused.value)


def _declared_with_a_model(model: Dict[str, Any], expose: str = "one") -> Any:
    from flux_engine.core.grades import Pattern
    from flux_engine.seam.generators import GeneratorDeclaration
    from flux_engine.store.descriptor import parse_descriptor

    return GeneratorDeclaration(
        expose_id=expose,
        plugin="learned",
        distribution="learned-dist",
        version="1.0.0",
        grade=Pattern.P5,
        reproducibility="exact",
        model=parse_descriptor(model),
    )


def test_the_state_directory_rule_holds_for_a_replays_scratch_directory(tmp_path: Path) -> None:
    """A replay works in ``<state>/.replay-xxxx``; a store in the state directory is still refused."""
    from flux_engine.generators.loading import REPLAY_SCRATCH_PREFIX, _require_store

    state = tmp_path / "state"
    scratch = state / f"{REPLAY_SCRATCH_PREFIX}abc123"
    scratch.mkdir(parents=True)
    kept = state / "models"
    kept.mkdir()
    declaration = _declared_with_a_model(_store(tmp_path))
    with pytest.raises(FluxError) as refused:
        _require_store([declaration], kept, scratch)
    assert refused.value.code.code == "FLX-3128"
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _require_store([declaration], outside, scratch)


def test_a_model_two_exposes_name_is_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.generators import loading
    from flux_engine.store import blobs

    reads: List[str] = []
    real = blobs.read_blob_buffer

    def counting(root: Any, descriptor: Any) -> Any:
        reads.append(descriptor.digest)
        return real(root, descriptor)

    monkeypatch.setattr(blobs, "read_blob_buffer", counting)
    model = _store(tmp_path)
    declared = [_declared_with_a_model(model, "one"), _declared_with_a_model(model, "two")]
    held = loading._read_models(declared, [object(), object()], tmp_path / "models")  # type: ignore[arg-type]
    assert reads == [model["digest"]]
    assert set(held) == {"one", "two"}
    assert held["one"].take() == held["two"].take() == MODEL


def test_two_exposes_that_share_a_digest_are_each_held_to_their_own_size(tmp_path: Path) -> None:
    """A read for one declaration is not taken for another that cites the same digest."""
    from flux_engine.generators import loading

    model = _store(tmp_path)
    wrong = {**model, "size": model["size"] + 1}
    declared = [_declared_with_a_model(model, "one"), _declared_with_a_model(wrong, "two")]
    with pytest.raises(FluxError) as refused:
        loading._read_models(declared, [_Named(), _Named()], tmp_path / "models")  # type: ignore[arg-type]
    assert refused.value.code.code == "FLX-3801"


class _Named:
    distribution = "learned-dist"
    version = "1.0.0"
