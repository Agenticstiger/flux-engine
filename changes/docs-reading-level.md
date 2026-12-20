### Changed

- The index of the decision records, `docs/adr/README.md`, is rewritten in short sentences. Each entry now
  says what the record decided, in the words of the record's own heading, and its status, such as accepted,
  built or partly built. The index read at Flesch-Kincaid grade 13.7 and now reads at grade 6.5. The
  newest record, ADR 0047, is also listed under a topic.
- `make docs-prose` and the `Docs` workflow now warn when a page reads above Flesch-Kincaid grade 10. The
  warning covers the pages a newcomer reads first (the top-level README, the landing page, the index of each
  section and the glossary) and the tutorials, the how-to pages and the explanations. Shorter sentences and
  plainer words bring a page down. It is a warning, so it never fails a run, and `make docs-guards` shows that
  it speaks on a hard page at a path of each kind `.vale.ini` names, and stays silent at a path of each kind
  it leaves out.
