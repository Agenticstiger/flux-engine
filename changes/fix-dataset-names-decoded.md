### Fixed

- A dataset name in the lineage events and in `column-provenance.json` leaves out a credential that its binding location
  carries percent-encoded, as it leaves out one that is written plainly. The location is read decoded as well, and the
  expose is then named by its id. The rules are those for plain text, so an encoded `@` in the path counts, and so does a
  pair whose name ends in `key`; a text encoded more than four times over counts too. A plan whose names change by this
  says `lineageNames: "withoutEncodedCredentials"`, and its `planDigest` moves. Every other plan keeps its bytes, and a
  recorded plan replays as it was made.
  **Upgrading:** plan such a bundle again to drop the credential from its record.
