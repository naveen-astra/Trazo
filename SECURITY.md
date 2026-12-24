# Security Policy

## Reporting a vulnerability

Use GitHub's private vulnerability reporting on this repository
(Security tab, "Report a vulnerability"). Please do not open public issues
for suspected vulnerabilities.

## Before you deploy

Trazo is pre-1.0. The full [security model](docs/security.md) describes what is
protected in each mode. In short:

- **Development mode** (`deploy/docker-compose.yml`) leaves the dashboard and
  read API open and uses default credentials. Keep it on localhost.
- **Production mode** (`deploy/docker-compose.prod.yml`) adds HTTPS, dashboard
  sign-in, and generated secrets. Use it for anything reachable from a network.
- Neither mode is multi-tenant. Everyone who signs in shares one password and
  can see every run.
- The SDK redacts configured secret patterns from events before shipping,
  but you remain responsible for what your agents put into prompts, tool
  arguments and exception messages.

User accounts, roles, and single sign-on are planned, not current features.
