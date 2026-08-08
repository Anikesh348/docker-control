# Docker Control

Docker Control is a small, self-hosted dashboard for inspecting and operating containers on one Docker Engine. It shows live status, CPU and memory usage, ports, logs, and common lifecycle actions without requiring a full container-management platform.

## Features

- Start, stop, restart, and delete containers.
- Pull the current image reference.
- Rebuild a container while preserving its running state, port bindings, mounts, restart policy, environment, and network aliases.
- Rebuild and restart an individual container or its connected Compose dependency group.
- Stream container stats and logs with timestamps rendered in the browser's locale.
- Reject overlapping actions on the same container with HTTP `409` instead of racing two destructive operations.
- Roll back to the original container if recreation fails.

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

The Docker socket grants administrative control over the Docker host. Docker Control has no built-in multi-user authentication. Keep the default localhost bindings and place a trusted authentication proxy in front of it before network exposure. See [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).
