# Security policy

## Threat model

`agent-context-mcp` reads local AI-agent session data. That data can contain sensitive project context even after sanitization. Treat every MCP client connected to this server as trusted.

## Safe defaults

- Local `stdio` is the default transport.
- Source stores are opened read-only.
- No telemetry, analytics, session sync, or background upload is implemented.
- HTTP is disabled unless the user explicitly sets `AGENT_CONTEXT_ALLOW_HTTP=1`.

## Remote deployment

Do **not** expose the server directly to the public internet. If you deploy remote HTTP for a cloud client, put it behind authenticated HTTPS, apply rate limits, and restrict access to users you trust.

## Reporting a vulnerability

Please open a private GitHub security advisory for this repository. Do not include credentials, real session transcripts, or private project data in public issues.
