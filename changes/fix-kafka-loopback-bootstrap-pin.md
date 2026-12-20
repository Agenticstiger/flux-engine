### Fixed

- A Kafka login that must stay on this machine (a password over `SASL_PLAINTEXT`) is now given, by each client when it is
  built, the loopback addresses its target's names resolve to. Before, the client library resolved the names again when
  it connected, so a name that answered differently the second time took the login to another address; a name that
  resolves anywhere else is now refused (`FLX-3504`). The check of the brokers a cluster advertises is unchanged: it
  reads the cluster's metadata when a client opens, after the client library has begun to log in to the brokers that
  metadata names, so it stops the run and cannot stop the first exchange with a broker it refuses, and it does not look
  again at brokers the cluster names later. Its message and the how-to now say so, and name `SASL_SSL` for a cluster
  you do not run yourself.
