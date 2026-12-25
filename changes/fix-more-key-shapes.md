### Added

- A Hugging Face, OpenAI, npm or Databricks token is read as a credential, as a GitHub, GitLab, Slack or AWS key is. A
  dataset name in the lineage events, in `column-provenance.json` and in a Kafka record's lineage headers leaves it out:
  the expose is then named by its id, or an Azure location without its container. A plan whose names change by this says
  `lineageNames: "withoutCredentials3"`, and its `planDigest` moves. Every other plan keeps its bytes, and a recorded plan
  replays as it was made.
  **Upgrading:** plan a bundle with such a binding location again to drop the token from these names. A bundle whose
  generator plugin has such a token as an option value is refused, by `plan` and also by `apply`, `replay` and `verify`
  for a run planned before: take the token out of the option and plan again. A name that has exactly such a shape is read
  as a token too.
