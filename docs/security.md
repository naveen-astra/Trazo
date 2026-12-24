[Documentation](README.md)

# Security model

Trazo runs in one of two modes, chosen by `TRAZO_ENVIRONMENT`.

**Development** (the default, `deploy/docker-compose.yml`) is built for one
engineer on localhost. The dashboard and read API are open, every service port
is published, and credentials are development defaults. Never expose it to a
network you do not control.

**Production** (`deploy/docker-compose.prod.yml`) is built for the public
internet:

- **HTTPS only.** Caddy terminates TLS with an automatically issued and renewed
  certificate, redirects HTTP, and sets HSTS, a strict Content-Security-Policy,
  and frame, referrer, and permissions policies.
- **Sign-in required.** Reading any run data needs either a dashboard session or
  the API key. Sessions are `HttpOnly`, `Secure`, `SameSite=Strict`, `__Host-`
  prefixed cookies that expire after 12 hours by default. Five failed sign-ins
  from one client in fifteen minutes locks that client out for the window.
- **Writes stay key-only.** Sending events and evaluating policy always require
  the API key. A browser session can read but never write.
- **Minimal exposure.** Only the reverse proxy publishes a port. PostgreSQL,
  Redis, and OPA are on an internal network with no route to the internet, and
  Redis is password-protected. API docs and `/metrics` are not served publicly.
- **Hardened containers.** The control plane runs as an unprivileged user.
  Containers drop all Linux capabilities they do not need, run with
  `no-new-privileges`, and have memory limits and log rotation.
- **Refuses weak configuration.** The control plane will not start in production
  with a missing, short, or default secret, and names every problem at once.

In both modes, every recorded event passes through a redaction pass
(configurable key patterns) before it leaves your process. It works on key names,
so a secret written inside free text, such as an exception's message, is not
caught. API keys are compared in constant time, large payloads are stored
content-addressed by SHA-256, and OPA policies are code-reviewed files mounted
read-only, with no runtime upload endpoint.

**Not multi-tenant.** Production has one shared dashboard password, not user
accounts: no per-user audit trail, no roles, no SSO. Share it only with people
who should see every run. `project_id` is threaded through every table so
per-user access is additive later rather than a schema migration.

To report a vulnerability, see [SECURITY.md](../SECURITY.md).
