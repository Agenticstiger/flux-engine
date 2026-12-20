### Added

- The Kafka sink logs in to brokers with a token from an identity provider. `--sink-opt sasl-mechanism=OAUTHBEARER`
  with `oauth-client-id-env`, `oauth-client-secret-env` and `oauth-endpoint` (an `https` URL), and optionally
  `oauth-scope` and `oauth-ca-location`, uses the client library's OIDC login: it asks the endpoint for a token with the
  client credentials grant and asks again before the token expires. The protocol is `SASL_SSL`, on this machine too,
  because anyone who sees a bearer token can replay it. The sink never reads or logs the token.
- The Kafka sink presents a client certificate (mutual TLS): `mtls-certificate-location` and `mtls-key-location`
  (PEM files), and `mtls-key-password-env` for an encrypted key. The protocol is `SSL` when no SASL option is given.
- The registry takes a bearer token (`registry-token-env`) and a client certificate (`registry-certificate-location`,
  `registry-key-location`, `registry-key-password-env`). Each needs every registry URL to be `https`, and the token and
  `registry-auth-env` are not given together.
- Every secret is the value of an environment variable that an option names, and is scrubbed from every error and log
  line (a secret of three characters or more). A certificate file that is missing, and a private key that cannot be opened (no passphrase, a wrong one, or
  not a PEM key), is `FLX-3504` naming its option, before a client is built. A scope is names of letters, digits and
  `. _ : / -`, because the client library puts it into the token request as it is given.

### Changed

- A registry URL that holds a character that cannot be printed (a control character) is refused with `FLX-3504`; it
  was accepted before.
