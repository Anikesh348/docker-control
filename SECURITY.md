# Security policy

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting. Do not publish vulnerability details in an issue.

## Deployment boundary

This application can issue write requests through the Docker socket. Anyone who can reach a control-enabled UI should be treated as a Docker host administrator. Bind it to localhost, add authentication at a trusted reverse proxy before network exposure, and avoid mounting additional host paths into the application.

Fleet agents require a unique bearer token. Bind them to private LAN or overlay addresses, store tokens in mode-`0600` files, and rotate a token if it may have been exposed. Agent authentication does not replace browser authentication on the hub.

Native journal agents expose only the units listed in `JOURNAL_UNITS`. Service logs may still contain credentials or personal data, so allowlist narrowly and avoid public exposure. The supplied systemd service runs without root and receives read-only journal access through the `systemd-journal` group.
