# Docker Control

Docker Control is a small, self-hosted dashboard for inspecting containers and Linux service logs. It works as a focused single-engine dashboard by default and can optionally run as a fleet hub with authenticated agents on multiple hosts.

## Features

- Start, stop, restart, and delete containers.
- Pull the current image reference.
- Rebuild a container while preserving its running state, port bindings, mounts, restart policy, environment, and network aliases.
- Rebuild and restart an individual container or its connected Compose dependency group.
- Stream container stats and logs with timestamps rendered in the browser's locale.
- Reject overlapping actions on the same container with HTTP `409` instead of racing two destructive operations.
- Roll back to the original container if recreation fails.
- Discover containers from multiple Docker hosts in one fleet view.
- Stream allowlisted systemd journal units from hosts that do not run Docker.
- Keep Docker sockets on their own hosts instead of mounting remote host paths into the hub.

## Quick start

```bash
docker compose up -d --build
```

Open `http://localhost:3003`. The backend API is available at `http://localhost:3002`. Both bind to localhost by default.

Optional port overrides can be placed in `.env`:

```dotenv
BACKEND_HOST_PORT=3002
FRONTEND_HOST_PORT=3003
```

## Fleet mode

Fleet mode separates the browser-facing hub from small per-host agents. Agents can expose Docker containers, allowlisted systemd journal units, or both. Every hub-to-agent request uses a per-agent bearer token.

1. Copy `fleet-agents.example.json` to `fleet-agents.json`.
2. Create one random token file per agent under `secrets/` and make the directory readable only by the deployment account.
3. Point each inventory entry at its token file and private agent URL.
4. Start the hub and its local Docker agent:

```bash
docker compose -f compose.fleet.yml up -d --build
```

The fleet UI binds to `127.0.0.1:3013` by default. Configure a trusted authentication proxy before making it reachable by other users.

### Remote Docker agent

On another Docker host, provide an agent token file and run:

```bash
AGENT_ID=server-two \
AGENT_NAME="Server Two" \
AGENT_BIND_ADDRESS=192.0.2.10 \
docker compose -f compose.agent.yml up -d --build
```

`AGENT_CONTAINER_CONTROL` defaults to `false`. Set it to `true` only on hosts where lifecycle controls are intended.

### Native systemd agent

Hosts without Docker can run the same Python application as a hardened systemd service. The example unit and environment file are under `deploy/systemd/`. Install the source and a virtual environment at `/opt/docker-control-agent`, create an unprivileged `docker-control-agent` account, and add only that account to the `systemd-journal` group.

On Debian or Ubuntu, a minimal installation looks like this:

```bash
sudo apt-get install python3-venv
sudo useradd --system --home /nonexistent --shell /usr/sbin/nologin docker-control-agent
sudo usermod -a -G systemd-journal docker-control-agent
sudo install -d -o root -g root -m 0755 /opt/docker-control-agent
sudo cp -R app requirements.txt /opt/docker-control-agent/
sudo chown -R root:root /opt/docker-control-agent
sudo chmod -R a+rX /opt/docker-control-agent
sudo python3 -m venv /opt/docker-control-agent/.venv
sudo /opt/docker-control-agent/.venv/bin/pip install -r /opt/docker-control-agent/requirements.txt
sudo install -m 0644 deploy/systemd/docker-control-agent.service /etc/systemd/system/
sudo install -m 0644 deploy/systemd/docker-control-agent.env.example /etc/docker-control-agent.env
```

Edit the environment file, create `/etc/docker-control-agent.token` owned and readable only by `docker-control-agent`, then run `sudo systemctl enable --now docker-control-agent`.

`JOURNAL_UNITS` is a required comma-separated allowlist. The browser cannot submit arbitrary units or filesystem paths. Keep the agent listener on a private LAN or overlay address and protect `/etc/docker-control-agent.token` with mode `0600`.

### Docker agent host journals

A Docker agent can also stream allowlisted host units, but `journalctl --follow` must run in the host namespaces. Set `AGENT_JOURNAL_ENABLED=true`, `JOURNAL_NSENTER=true`, and `JOURNAL_UNITS`, then add `pid: host` and `privileged: true` to that agent service. Snapshot log reads and the live SSE stream both use the same `nsenter` wrapper; calling `journalctl` inside the container leaves the UI on **Live logs • Disconnected**.

### Agent settings

| Variable | Purpose | Default |
|---|---|---|
| `DOCKER_CONTROL_MODE` | `standalone`, `hub`, or `agent` | `standalone` |
| `AGENT_ID` | Stable URL-safe host identifier | `local` |
| `AGENT_TOKEN` / `AGENT_TOKEN_FILE` | Agent bearer credential | required for agent API |
| `AGENT_DOCKER_ENABLED` | Discover Docker containers | enabled only in standalone mode |
| `AGENT_JOURNAL_ENABLED` | Discover allowlisted journal units | `false` |
| `JOURNAL_NSENTER` | Run `journalctl`/`systemctl` in the host namespaces | `false` |
| `AGENT_CONTAINER_CONTROL` | Permit Docker lifecycle actions | enabled only in standalone mode |
| `JOURNAL_UNITS` | Comma-separated systemd unit allowlist | empty |
| `FLEET_CONFIG_PATH` | Hub agent inventory | `/config/agents.json` |

## Development

Backend:

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
pytest -q
```

Frontend:

```bash
cd frontend
npm ci
npm run build
```

## Security

The Docker socket grants administrative control over its host. Fleet bearer tokens authenticate agents but do not authenticate browser users. Keep UI and agent listeners on private addresses, retain the default localhost binding when possible, and place a trusted authentication proxy in front of the UI before network exposure. See [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).
