# CycloneDX 1.7 JSON schemas

The tests validate the ML-BOM that `fluxsim models bom` builds against the CycloneDX 1.7 JSON schema, offline, with
these files. They are copied unchanged from the CycloneDX specification repository and are licensed under
Apache-2.0, as that repository states.

- Source: https://github.com/CycloneDX/specification, directory `schema`, at the tag `1.7`
  (commit 4b3f59453366e27c8073fd24e98bf21ef8892c8e).
- Fetched once; nothing in the test suite fetches them.

| File | sha256 |
|---|---|
| `bom-1.7.schema.json` | `df472ef4aaf593904c479293723a1a5c191d6672715c93b3c0b5c318f3914221` |
| `cryptography-defs.schema.json` | `018ea7f78b5208ec647cfd10f669cc9c26aba6aceb79c4da7f9c0ef4c99b60de` |
| `jsf-0.82.schema.json` | `8bae002c25e723db7ee1f26afde680ae1a2b1a8f6b4b4b0fd65dc3becb090aae` |
| `spdx.schema.json` | `54a6288292bc6c90b0d3952f5f939f17436fa76704ffe68a46e5b78539c7cc1b` |

`bom-1.7.schema.json` refers to the other three by their `$id`, which the tests load into a `referencing` registry.
