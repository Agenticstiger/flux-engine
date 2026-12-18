### Changed

- A run does less work before and around its first row. The FLUX schema that a bundle is validated against, which the
  pinned specification ships, is no longer checked against its own metaschema on every run (about 80 ms); a test checks
  it once. The canonical bytes of a document of plain strings, integers within the JCS range, booleans, nulls, lists and
  dicts with string keys, whose text is ASCII, are written by the standard library's JSON encoder, which writes what
  RFC 8785 does for such a document, in place of the pure Python writer; any other document, and a contract's number
  form, is still written by `rfc8785`. A run's seed path ledger works each path's canonical line out once, for its
  sorted view and for its file together, in place of twice. One job of the related-star fixture at scale 1 takes about
  0.13 s less of about 1.0 s. No run, plan or digest changes.
