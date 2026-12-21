### Added

- `fluxsim clone up --local` starts one Apache Kafka broker in Docker for the run, sends the clone's ticks to it as
  `--to kafka:HOST:PORT` does, and removes it when the run ends. It checks that Docker answers, shows the commands and
  asks first (`--yes` agrees, and with no terminal and no `--yes` nothing starts). The broker publishes one port on
  `127.0.0.1`, runs an image pinned by digest on a network made for the run (removed with it), mounts nothing and may not
  gain privileges; it takes plaintext with no login, and Docker lets a container on another network connect to the
  published port by the broker's container address. The audience gate
  is the Kafka target's: the built-in demo world is refused with `FLX-3512` before any container starts, so a bundle
  whose Simulation pins a profile is needed. `--local` and `--to` together are a usage error, and `clone resume --local`
  is refused because the broker is gone with the run.
