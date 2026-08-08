# Security policy

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting. Do not publish vulnerability details in an issue.

## Deployment boundary

This application can issue write requests through the Docker socket. Anyone who can reach it should be treated as a Docker host administrator. Bind it to localhost, add authentication at a trusted reverse proxy before network exposure, and avoid mounting additional host paths into the application.
