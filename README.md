# InteraFlo CLI

The public command-line client for InteraFlo authentication and MCP access.
It lets people authenticate once and expose the authenticated production
InteraFlo tools to Codex or another MCP client.

The CLI is a client and bridge. It does not run the InteraFlo backend services
itself. Your selected environment must have the InteraFlo MCP services available.

## Requirements

- Python 3.11 or newer
- `pip` or [`uv`](https://docs.astral.sh/uv/)
- A browser for the InteraFlo login flow
- Codex, Claude Desktop, or another MCP client if you want AI-tool access

## Install

### Install with pip

```bash
python -m pip install "git+https://github.com/ubongpr7/interaflo-cli.git"
```

### Install as a global tool with uv

```bash
uv tool install "git+https://github.com/ubongpr7/interaflo-cli.git"
```

If `uv` reports that the command is not on your PATH, run `uv tool update-shell`
and restart your terminal.

### Install from a clone

```bash
git clone https://github.com/ubongpr7/interaflo-cli.git
cd interaflo-cli
uv tool install .
```

Verify the installation:

```bash
interaflo --version
interaflo --help
```

## First-time setup

For normal users, login means production. Login opens the InteraFlo browser
flow and stores a refresh token locally:

```bash
interaflo login
```

The selected environment becomes the default target for later commands:

```bash
interaflo status
interaflo doctor
interaflo mcp tools
```

Useful account commands:

```bash
interaflo status
interaflo refresh
interaflo logout
interaflo upgrade
```

Workspace commands:

```bash
interaflo workspace list
interaflo workspace use <workspace-or-profile-id>
```

## Verify the connection

Run the diagnostic before connecting an AI client:

```bash
interaflo doctor
interaflo doctor --json
```

The diagnostic checks stored authentication, MCP service connectivity, and
tool discovery. To inspect discovered tools directly:

```bash
interaflo mcp tools
interaflo mcp tools --json
```

## Connect Codex

### Recommended: compact agent interface

The agent interface exposes two stable operations: search the capability
catalog and run a bounded program over selected tools. The complete MCP tool
catalog stays behind the bridge, reducing context pressure and centralizing
authentication, retries, permissions, and execution context.

Register it with Codex:

```bash
codex mcp add interaflo-agent -- interaflo agent serve
```

Restart Codex after adding or changing the registration. The bridge follows
the environment selected by the last successful `interaflo login`.

### Full MCP tool interface

If you want the normal MCP catalog rather than the compact agent interface:

```bash
codex mcp add interaflo -- interaflo mcp serve
```

These are alternatives. Most agent workflows should start with
`interaflo-agent`; use the full bridge when you specifically need direct tool
discovery.

Confirm the registration with:

```bash
codex mcp list
```

Avoid hard-coding `--localhost`, `--dev`, or `--production` in the registration
unless you intentionally want that server to stay on one environment.

## Connect another local MCP client

Any MCP client that supports a local STDIO server can use the same command. For
clients with a JSON MCP configuration:

```json
{
  "mcpServers": {
    "interaflo-agent": {
      "command": "interaflo",
      "args": ["agent", "serve"]
    }
  }
}
```

For the full catalog, use `"args": ["mcp", "serve"]` instead.

If the client cannot find `interaflo`, use the absolute path returned by
`command -v interaflo`.

## Cloud and remote clients

The STDIO commands run on the same machine as the MCP client. A cloud agent
cannot start a process on your laptop, and a local STDIO bridge cannot be
reached from the cloud automatically.

For remote use, either configure a client that supports Streamable HTTP to use
the hosted InteraFlo MCP endpoint for the desired environment, or run this
CLI’s HTTP gateway on a server that can reach the services:

```bash
interaflo mcp serve-http --production --host 127.0.0.1 --port 8010
```

The normal MCP endpoint is `http://127.0.0.1:8010/mcp`; health is available at
`http://127.0.0.1:8010/health`.

For the compact agent interface over HTTP:

```bash
interaflo agent serve-http --production --host 127.0.0.1 --port 8010
```

The gateway binds to loopback by default and is intended for a user-owned
machine. Do not expose it directly to the public internet: it uses the local
CLI credentials and is not a substitute for an authenticated reverse proxy.
If deployed remotely, use TLS, authentication, a firewall or private network,
and a process manager. Never put access or refresh tokens in source control.

## Environments and endpoint overrides

Production is the public-user default. Localhost and development are advanced
options for InteraFlo contributors, maintainers, and test automation; they are
not required for ordinary users.

| Environment | Intended use |
| --- | --- |
| `localhost` | Local InteraFlo services |
| `dev` | Shared development services |
| `production` | Hosted production services |

Authorized contributors can explicitly select a non-production environment:

```bash
interaflo login --localhost
interaflo login --dev
```

Afterward, `status`, `doctor`, and MCP commands follow that selected
environment. `--production` remains available as an explicit override, but it
is normally unnecessary because `interaflo login` already defaults to
production.

Advanced users can override individual MCP URLs:

```bash
export INTERAFLO_USERS_MCP_URL="https://users-mcp.example.com/mcp"
export INTERAFLO_OS_DOMAIN_MCP_URL="https://business-mcp.example.com/mcp"
export INTERAFLO_CREATIVE_OS_MCP_URL="https://creative-mcp.example.com/mcp"
export INTERAFLO_PROJECT_MANAGEMENT_MCP_URL="https://project-management-mcp.example.com/mcp"
```

Non-local endpoints must use HTTPS unless
`INTERAFLO_ALLOW_INSECURE_ENDPOINTS=1` is explicitly set for a controlled
development environment. MCP URLs must be clean URLs ending in `/mcp`; do not
append credentials or query strings.

Other useful settings include:

```bash
export INTERAFLO_MCP_TOOL_TIMEOUT_SECONDS=900
export INTERAFLO_MCP_HEARTBEAT_SECONDS=20
export INTERAFLO_MCP_STARTUP_RETRY_SECONDS=5
export INTERAFLO_MCP_LOG_LEVEL=INFO
```

## Credentials and security

The CLI prefers the operating-system keyring. If a keyring is unavailable, it
uses a restricted credentials file under the user configuration directory.
Credentials are separated by environment, and the active environment marker is
stored separately so switching targets does not require editing MCP client
configuration.

Do not commit credential files, access tokens, refresh tokens, or private
environment files. If an environment has been exposed, run `interaflo logout`
and revoke the token through the account service.

## Troubleshooting

### `Not logged in`

```bash
interaflo login --dev
interaflo doctor
```

### Codex keeps using the wrong environment

```bash
interaflo status
codex mcp list
interaflo login --localhost
```

Restart Codex after changing the selected environment if the existing session
has cached the previous connection.

### A local service is unavailable

Run `interaflo doctor --localhost` and confirm the local services are running.
If the HTTP gateway reports that its port is occupied, choose another port:

```bash
interaflo mcp serve-http --localhost --port 8011
```

### The command is not found after a uv install

```bash
uv tool update-shell
command -v interaflo
```

Restart the shell if the PATH change is not visible yet.

## Upgrade and uninstall

```bash
uv tool upgrade interaflo-cli
```

For pip:

```bash
python -m pip install --upgrade "git+https://github.com/ubongpr7/interaflo-cli.git"
```

Uninstall with:

```bash
uv tool uninstall interaflo-cli
# or
python -m pip uninstall interaflo-cli
```

Logout is separate from uninstall and revokes the stored refresh token:

```bash
interaflo logout
```

## Development and release checks

```bash
uv sync --dev
uv run python -m unittest discover -s tests -v
uv build
```

Install the local checkout as the active CLI during development:

```bash
uv tool install --editable . --force
```

Generate TypeScript declarations from the live capability catalog:

```bash
interaflo agent types --output interaflow.generated.d.ts
```

## License

MIT. See [LICENSE](LICENSE).
