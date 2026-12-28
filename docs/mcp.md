# MCP Integrations

| Integration | Owner | Configuration | Runtime boundary |
| --- | --- | --- | --- |
| OMP MCP registry | Home Manager | `home/.omp/agent/mcp.json` | Seven servers: Atlassian, GitHub, Context7, Notion, gnomcp, UX/UI gates, Aside |
| gnomcp | Nix | `modules/mcp/gnomcp.nix` | Fixed local stdio server |
| UX/UI gates | External npm runtime | `home/.omp/agent/mcp.json` | Version-pinned npm invocation |
| Aside | Homebrew cask + Nix wrapper | `modules/aside.nix`, `home/.omp/agent/mcp.json` | OMP resolves the packaged Aside CLI wrapper |

Credentials and authentication state are always user-local. Do not add API keys, OAuth state, or
machine-specific account files to this repository or the Nix store.

Update a fixed local server through its Nix module with its version, URL, and integrity hash. Treat
hosted and npm-backed services as external runtime dependencies: generated configuration does not
prove authentication, live tool discovery, connectivity, or current browser-session exposure.
