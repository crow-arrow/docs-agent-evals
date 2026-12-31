# Installation

## Requirements

- Linux on x86-64 or ARM64. Windows and macOS are not supported as a server.
- 128 MB of memory for up to 100 checks.
- An outgoing connection to every service that you want to check.

## Install with a package

Debian and Ubuntu:

```bash
sudo apt install ./lanternfish_2.4.0_amd64.deb
sudo systemctl enable --now lanternfish
```

The page is then at `http://localhost:8480`.

## Install with a container

```bash
docker run -d --name lanternfish -p 8480:8480 \
  -v lanternfish-data:/var/lib/lanternfish \
  registry.example.com/lanternfish:2.4.0
```

The container runs as a user without root rights, so `ping` checks fail there until you add `--cap-add NET_RAW`.

## The first administrator

Run `lanternfish admin create` on the server. The command prints a password once. There is no default password.
