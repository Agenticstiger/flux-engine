# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The research section's sources: ``docs/research/references.bib`` and its checker.

``scripts/research_refs.py`` reads the file, holds it to a strict subset of BibTeX, renders the two
generated pages and, online, compares each identifier with its source. Here the file itself is held
sound, every page that cites an entry is named in it, and each rule of the checker is shown to catch
what it is for. The online comparison runs against fake sources, so nothing here uses the network.
"""

from __future__ import annotations

import importlib.util
import json
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Dict, Optional

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"

pytestmark = pytest.mark.unit


def _load() -> ModuleType:
    path = REPO_ROOT / "scripts" / "research_refs.py"
    spec = importlib.util.spec_from_file_location("research_refs_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


refs = _load()
ENTRIES = refs.load()

GOOD = """% a comment
@article{salmon2011,
  author = {Salmon, John K. and Moraes, Mark A. and Dror, Ron O.},
  title = {Parallel random numbers: as easy as 1, 2, 3},
  journal = {Some Journal},
  year = {2011},
  doi = {10.1145/2063384.2063405},
  adr = {0001 adopts},
}
"""


def _docs(tmp_path: Path) -> Path:
    """A docs tree with one decision record and one page."""
    (tmp_path / "adr").mkdir()
    (tmp_path / "adr" / "0001-a-decision.md").write_text('---\ntitle: "ADR 0001: a"\n---\n')
    (tmp_path / "explanation").mkdir()
    (tmp_path / "explanation" / "page.md").write_text('---\ntitle: "A page"\n---\n')
    return tmp_path


def _problems(text: str, docs: Path) -> list[str]:
    found: list[str] = refs.problems(refs.parse_bib(text), docs)
    return found


# --- the file itself ---------------------------------------------------------------------


def test_the_references_file_is_sound() -> None:
    assert len(ENTRIES) > 100
    assert refs.problems(ENTRIES) == []


def test_every_page_that_cites_an_entry_is_named_by_it() -> None:
    """A link to an entry from outside the research section shows on the entry as "Cited in"."""
    by_key = {entry.key: entry for entry in ENTRIES}
    missing = []
    for page in sorted(DOCS.rglob("*.md")):
        relative = page.relative_to(DOCS).as_posix()
        if relative.startswith("research/"):
            continue
        for key in set(re.findall(r"research/references\.md#([a-z0-9]+)", page.read_text("utf-8"))):
            entry = by_key.get(key)
            if entry is None:
                missing.append(f"{relative} links to {key}, which is not an entry")
            elif relative.startswith("adr/"):
                if relative[4:8] not in {number for number, _ in entry.adrs}:
                    missing.append(f"{key} does not name ADR {relative[4:8]} in adr")
            elif relative not in entry.docs:
                missing.append(f"{key} does not name {relative} in doc")
    assert missing == []


def test_the_cite_page_agrees_with_the_citation_file() -> None:
    page = (DOCS / "research" / "cite.md").read_text(encoding="utf-8")
    block = re.search(r"```bibtex\n(.*?)```", page, re.S)
    assert block, "cite.md has no BibTeX block"
    fields = dict(re.findall(r"^\s*(\w+)\s*=\s*\{+([^}]*)\}+,", block.group(1), re.M))
    citation = yaml.safe_load((REPO_ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    assert fields["title"] == citation["title"]
    assert fields["author"] == citation["authors"][0]["name"]
    assert fields["url"] == citation["repository-code"]
    assert fields["license"] == citation["license"]


def test_checking_and_generating_make_no_network_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """``make docs-check`` and ``--check`` stay offline and deterministic: only ``--online`` and
    ``--suggest`` reach a source, and each does so through ``fetch``."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a network call from the offline path")

    monkeypatch.setattr(refs, "fetch", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(socket, "socket", refuse)
    pages = refs.research_pages(DOCS)
    assert set(pages) == {"research/references.md", "research/by-decision.md"}
    assert refs.main(["--check"]) == 0


# --- reading -----------------------------------------------------------------------------


def test_a_well_formed_entry_is_read_field_by_field() -> None:
    (entry,) = refs.parse_bib(GOOD)
    assert (entry.key, entry.kind, entry.line) == ("salmon2011", "article", 2)
    assert entry.get("title") == "Parallel random numbers: as easy as 1, 2, 3"
    assert entry.adrs == [("0001", "adopts")]


@pytest.mark.parametrize(
    "text, message",
    [
        ("stray text\n" + GOOD, "text outside an entry"),
        ("@article{a2000,\n  title = {open {inner},\n", "never closed"),
        ("@article{a2000,\n  title = {a},\n  title = {b},\n}\n", "appears twice"),
        ('@article{a2000,\n  title = "quoted",\n}\n', "not in braces"),
        ("@article{a2000,\n  title = {a},\n", "closing brace"),
    ],
)
def test_text_outside_the_subset_is_refused(text: str, message: str) -> None:
    with pytest.raises(refs.BibError, match=message):
        refs.parse_bib(text)


# --- the offline rules ---------------------------------------------------------------------


def _one(fields: str, key: str = "smith2000", kind: str = "article") -> str:
    return f"@{kind}{{{key},\n{fields}}}\n"


ARTICLE = "  author = {Smith, A.},\n  title = {T},\n  journal = {J},\n  year = {2000},\n"


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            _one(ARTICLE + "  doi = {10.1/x},\n  adr = {0001 adopts},\n", key="Smith2000"),
            "lower case",
        ),
        (_one(ARTICLE + "  doi = {10.1/x},\n  adr = {0001 adopts},\n", kind="thing"), "not one of"),
        (
            _one(ARTICLE + "  doi = {10.1/x},\n  colour = {red},\n  adr = {0001 adopts},\n"),
            "colour",
        ),
        (
            _one("  author = {Smith, A.},\n  doi = {10.1/x},\n  adr = {0001 adopts},\n"),
            "needs title",
        ),
        (
            _one(ARTICLE.replace("2000", "20") + "  doi = {10.1/x},\n  adr = {0001 adopts},\n"),
            "four digits",
        ),
        (
            _one(ARTICLE + "  doi = {https://doi.org/10.1/x},\n  adr = {0001 adopts},\n"),
            "without a URL",
        ),
        (_one(ARTICLE + "  eprint = {2004.00010},\n  adr = {0001 adopts},\n"), "archiveprefix"),
        (_one(ARTICLE + "  url = {http://example.org},\n  adr = {0001 adopts},\n"), "https"),
        (_one(ARTICLE + "  adr = {0001 adopts},\n"), "no way to find"),
        (_one(ARTICLE + "  doi = {10.1/x},\n"), "cited by nothing"),
        (_one(ARTICLE + "  doi = {10.1/x},\n  adr = {0002 adopts},\n"), "not a decision record"),
        (_one(ARTICLE + "  doi = {10.1/x},\n  adr = {0001 likes},\n"), "the relation is one of"),
        (_one(ARTICLE + "  doi = {10.1/x},\n  doc = {explanation/none.md},\n"), "is not a page"),
        (
            "@software{tool,\n  organization = {O},\n  title = {T},\n  url = {https://x.org},\n"
            "  doc = {explanation/page.md},\n}\n",
            "urldate",
        ),
    ],
)
def test_each_rule_catches_what_it_is_for(tmp_path: Path, text: str, expected: str) -> None:
    found = _problems(text, _docs(tmp_path))
    assert any(expected in problem for problem in found), found


def test_entries_out_of_key_order_are_found(tmp_path: Path) -> None:
    body = ARTICLE + "  doi = {10.1/x},\n  adr = {0001 adopts},\n"
    text = _one(body, key="zed2000") + _one(body, key="abe2000")
    assert any("key order" in problem for problem in _problems(text, _docs(tmp_path)))


def test_a_sound_file_has_no_problems(tmp_path: Path) -> None:
    assert _problems(GOOD, _docs(tmp_path)) == []


# --- what the pages show ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields, expected",
    [
        ("author = {Bun, Mark}, year = {2016}", "Bun 2016"),
        ("author = {Bun, Mark and Steinke, Thomas}, year = {2016}", "Bun and Steinke 2016"),
        ("author = {A, B and C, D and E, F}, year = {2020}", "A and others 2020"),
        ("author = {Rundgren, A.}, type = {RFC}, number = {8785}, year = {2020}", "RFC 8785"),
        (
            "organization = {Delta Lake}, title = {Delta Transaction Log Protocol: v1}",
            "Delta Transaction Log Protocol",
        ),
    ],
)
def test_a_label_is_short_and_says_who(fields: str, expected: str) -> None:
    entry = refs.Entry("x2000", "misc", {}, 1)
    for name, value in re.findall(r"(\w+) = \{([^}]*)\}", fields):
        entry.fields[name] = value
    assert refs.label(entry) == expected


def test_a_citation_neutralises_markup() -> None:
    entry = refs.Entry(
        "x2000",
        "article",
        {"author": "Smith, A.", "title": "A <b> and {{ x }}", "journal": "J", "year": "2000"},
        1,
    )
    line = refs._citation(entry)
    assert "<b>" not in line and "{{" not in line and "&lt;b&gt;" in line


def test_an_organization_is_not_read_as_a_person() -> None:
    entry = refs.Entry(
        "iso8601",
        "standard",
        {
            "organization": "International Organization for Standardization",
            "title": "ISO 8601-1:2019",
            "year": "2019",
        },
        1,
    )
    assert refs._citation(entry).startswith(
        "International Organization for Standardization (2019)."
    )


# --- the online comparison, against fake sources ---------------------------------------------


def _crossref(title: str, family: str, year: int) -> bytes:
    message = {
        "title": [title],
        "author": [{"family": family, "given": "X"}],
        "published": {"date-parts": [[year]]},
    }
    return json.dumps({"message": message}).encode()


def _arxiv(title: str, name: str, published: str) -> bytes:
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        f"<title>{title}</title><author><name>{name}</name></author>"
        f"<published>{published}T00:00:00Z</published><updated>{published}T00:00:00Z</updated>"
        "</entry></feed>"
    ).encode()


def _fake(pages: Dict[str, Optional[bytes]]):  # type: ignore[no-untyped-def]
    def get(url: str) -> Optional[bytes]:
        for prefix, body in pages.items():
            if url.startswith(prefix):
                if body == b"unreachable":
                    raise urllib.error.URLError("no route")
                return body
        return None

    return get


def test_an_entry_that_agrees_with_its_source_passes() -> None:
    (entry,) = refs.parse_bib(GOOD)
    get = _fake(
        {
            "https://api.crossref.org/works/": _crossref(
                "Parallel random numbers: as easy as 1, 2, 3", "Salmon", 2011
            )
        }
    )
    assert refs.verify_online([entry], get, pause=0) == ([], [], 1)


def test_an_identifier_that_names_another_paper_is_found() -> None:
    (entry,) = refs.parse_bib(GOOD)
    get = _fake(
        {"https://api.crossref.org/works/": _crossref("Something else entirely", "Jones", 1999)}
    )
    mismatches, unreachable, checked = refs.verify_online([entry], get, pause=0)
    assert checked == 1 and unreachable == []
    assert [line.split(":")[1].strip() for line in mismatches] == ["title", "first author", "year"]


def test_a_source_that_has_no_record_and_one_that_cannot_be_reached_are_told_apart() -> None:
    (entry,) = refs.parse_bib(GOOD)
    missing = refs.verify_online([entry], _fake({}), pause=0)
    assert missing[0] and "has no record" in missing[0][0]
    down = refs.verify_online(
        [entry], _fake({"https://api.crossref.org/": b"unreachable"}), pause=0
    )
    assert down[0] == [] and down[1] and down[2] == 0


def test_an_arxiv_entry_is_compared_with_arxiv() -> None:
    text = (
        "@article{bun2016,\n  author = {Mark Bun and Thomas Steinke},\n  title = {Concentrated Differential Privacy},\n"
        "  journal = {arXiv preprint},\n  year = {2016},\n  eprint = {1605.02065},\n  archiveprefix = {arXiv},\n"
        "  adr = {0001 adopts},\n}\n"
    )
    (entry,) = refs.parse_bib(text)
    get = _fake(
        {
            "https://export.arxiv.org/": _arxiv(
                "Concentrated Differential Privacy", "Mark Bun", "2016-05-06"
            )
        }
    )
    assert refs.verify_online([entry], get, pause=0) == ([], [], 1)


def test_an_entry_is_started_from_the_sources_record() -> None:
    get = _fake(
        {"https://api.crossref.org/works/": _crossref("Parallel random numbers", "Salmon", 2011)}
    )
    text = refs.suggest("doi:10.1145/2063384.2063405", get)
    (entry,) = refs.parse_bib(text)
    assert entry.key == "salmon2011" and entry.get("doi") == "10.1145/2063384.2063405"


def test_a_short_title_wins_and_two_labels_that_read_alike_are_told_apart() -> None:
    def entry(key: str, **fields: str) -> object:
        return refs.Entry(key, "article", dict(fields), 1)

    one = entry("li2014", author="Li, H. and Xiong, L. and Jiang, X.", year="2014")
    two = entry("li2014demo", author="Li, H. and Xiong, L. and Zhang, L.", year="2014")
    iso = entry(
        "iso8601", organization="ISO", title="ISO 8601-1:2019, Date and time", shorttitle="ISO 8601"
    )
    assert refs.labels([one, two, iso]) == {
        "li2014": "Li and others 2014a",
        "li2014demo": "Li and others 2014b",
        "iso8601": "ISO 8601",
    }


def test_a_record_with_no_title_or_author_does_not_pass() -> None:
    (entry,) = refs.parse_bib(GOOD)
    found = refs.compare(entry, refs.Record("", [""], (2011, 2011)), "Crossref")
    assert [line.split(":")[0] for line in found] == ["title", "first author"]


def test_a_body_without_the_records_envelope_is_unreachable_not_a_crash() -> None:
    (entry,) = refs.parse_bib(GOOD)
    get = _fake({"https://api.crossref.org/works/": b'{"status": "ok"}'})
    mismatches, unreachable, checked = refs.verify_online([entry], get, pause=0)
    assert (mismatches, checked) == ([], 0) and "could not read Crossref" in unreachable[0]


def test_a_print_year_after_an_online_year_is_within_the_window() -> None:
    (entry,) = refs.parse_bib(GOOD.replace("{2011}", "{2013}"))
    message = {
        "title": ["Parallel random numbers: as easy as 1, 2, 3"],
        "author": [{"family": "Salmon"}],
        "published-online": {"date-parts": [[2011]]},
        "published-print": {"date-parts": [[2013]]},
    }
    get = _fake({"https://api.crossref.org/works/": json.dumps({"message": message}).encode()})
    assert refs.verify_online([entry], get, pause=0) == ([], [], 1)
