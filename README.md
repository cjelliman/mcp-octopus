# Octopus Energy MCP Server

A zero-dependency **Model Context Protocol (MCP)** server for the **Octopus Energy Public REST API** (`https://api.octopus.energy/v1/`) and **Kraken GraphQL API** (`https://api.octopus.energy/v1/graphql/`), written in pure Python 3.9+ using only the Python standard library.

## Features

- **Zero external dependencies** — runs directly on macOS/Linux/Windows with Python 3.9+ (`python3`).
- **Full MCP stdio & Streamable HTTP JSON-RPC 2.0 support** — tools, resources, prompts, capability negotiation (`2024-11-05`, `2025-03-26`, `2025-06-18`), Bearer-token inbound authentication for HTTP mode, and strict stderr-only logging.
- **Public API coverage (no API key needed):**
  - `list_products` — Browse and filter Octopus Energy products (Agile, Tracker, Go, Flexible, Fixed, Export, etc.).
  - `get_product` — Retrieve full product metadata and regional tariff codes, with an optional `gsp_region` filter to keep payloads compact.
  - `get_electricity_tariff_rates` — Fetch `standard-unit-rates`, `day-unit-rates`, `night-unit-rates`, and `standing-charges`.
  - `get_gas_tariff_rates` — Fetch gas `standard-unit-rates` and `standing-charges`.
  - `get_grid_supply_point` — Resolve a UK postcode to its Grid Supply Point (GSP) region (`_A`–`_P`), enriched with region name and DNO.
  - `get_regional_tariff_summary` — One-call lookup resolving a postcode or GSP region to active electricity & gas tariff codes, unit rates, and standing charges.
  - `find_cheapest_agile_windows` — Compute the cheapest contiguous N-hour half-hourly windows (e.g. for EV charging or battery top-ups) plus min/max/average pence/kWh.
- **Optional Authenticated REST API coverage** (requires `OCTOPUS_API_KEY`):
  - `get_account` — Retrieve account details, properties, agreements, MPANs/MPRNs, and meter serial numbers.
  - `get_electricity_meter_point` — Look up GSP region and profile class for an MPAN.
  - `get_electricity_consumption` — Query half-hourly or aggregated (`hour`/`day`/`week`/`month`/`quarter`) electricity smart-meter consumption (kWh).
  - `get_gas_consumption` — Query half-hourly or aggregated gas smart-meter consumption (kWh for SMETS1, m³ for SMETS2).
- **Optional Authenticated GraphQL API coverage** (automatic Kraken JWT exchange & caching via `OCTOPUS_API_KEY`):
  - `get_smart_devices` — Discover active electricity and gas smart meter `deviceId` values (e.g. Octopus Home Mini).
  - `get_live_telemetry` — Fetch near real-time power demand (W) and consumption (Wh) from an Octopus Home Mini (`TEN_SECONDS`, `ONE_MINUTE`, `FIVE_MINUTES`, or `HALF_HOURLY`), auto-discovering `deviceId` if omitted.
  - `get_account_balance` — Retrieve current account balance (pence & GBP), status, and fuel ledgers.
  - `get_account_bills` — Retrieve recent bills/statements with dates and temporary PDF links when available.
  - `query_graphql` — Execute custom read-only Kraken GraphQL queries (mutations are blocked).
- **MCP Resources:**
  - `octopus://regions` — All 14 UK GSP regions (`_A`–`_P`) with DNO details.
  - `octopus://api-guide` — Quick reference on Octopus tariff codes, units, REST vs GraphQL endpoints, and timestamps.
- **MCP Prompts:**
  - `cheapest_energy_slots` — Guided workflow to find the cheapest upcoming Agile slots for a UK postcode.
  - `compare_tariffs_for_postcode` — Guided workflow to compare available domestic tariffs for a UK postcode.
  - `live_energy_and_account_summary` — Guided workflow to inspect live Home Mini power draw, account balance, and recent bills.

## Quick Start

### Run directly

```bash
python3 "/Users/chrisjelliman/Desktop/MCP Octopus/run_server.py"
```

Or as a Python module from the project directory:

```bash
python3 -m octopus_energy_mcp
```

### Configure in MCP Clients (Antigravity, Claude Desktop, Cursor, etc.)

#### Public APIs only (no API key required)

```json
{
  "mcpServers": {
    "octopus-energy": {
      "command": "python3",
      "args": [
        "/Users/chrisjelliman/Desktop/MCP Octopus/run_server.py"
      ]
    }
  }
}
```

#### With optional account & consumption tools enabled

Generate your API key in your Octopus Energy online dashboard (Developer Settings) and pass it via `env`:

```json
{
  "mcpServers": {
    "octopus-energy": {
      "command": "python3",
      "args": [
        "/Users/chrisjelliman/Desktop/MCP Octopus/run_server.py"
      ],
      "env": {
        "OCTOPUS_API_KEY": "sk_live_your_api_key_here",
        "OCTOPUS_ACCOUNT_NUMBER": "A-AAAA1111"
      }
    }
  }
}
```

## Docker

### Pull from GitHub Container Registry (GHCR)

```bash
docker pull ghcr.io/cjelliman/mcp-octopus:latest
```

### Or build locally

```bash
docker build -t ghcr.io/cjelliman/mcp-octopus:latest .
```

### Run over Streamable HTTP (Docker Compose / VPS)

[docker-compose.yml](docker-compose.yml) runs the server using **MCP Streamable HTTP** on port `8000` (`/mcp`, with a `/health` check) and requires an inbound Bearer token (`MCP_AUTH_TOKEN`):

```bash
export MCP_AUTH_TOKEN="$(openssl rand -hex 32)"
docker compose up -d
```

Clients connect to `http://<your-host>:8000/mcp` (or behind HTTPS reverse proxy at `https://<your-domain>/mcp`) with header:

```text
Authorization: Bearer <MCP_AUTH_TOKEN>
```

### Run with an MCP Client (via Docker stdio)

Note: `-i` (interactive stdin) is required for MCP stdio transport, and do **not** pass `-t` (TTY), which can corrupt JSON-RPC framing.

```json
{
  "mcpServers": {
    "octopus-energy": {
      "command": "docker",
      "args": [
        "run",
        "-i",
        "--rm",
        "-e",
        "OCTOPUS_API_KEY",
        "-e",
        "OCTOPUS_ACCOUNT_NUMBER",
        "ghcr.io/cjelliman/mcp-octopus:latest"
      ],
      "env": {
        "OCTOPUS_API_KEY": "sk_live_your_api_key_here",
        "OCTOPUS_ACCOUNT_NUMBER": "A-AAAA1111"
      }
    }
  }
}
```

For public APIs only (no credentials):

```json
{
  "mcpServers": {
    "octopus-energy": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "ghcr.io/cjelliman/mcp-octopus:latest"]
    }
  }
}
```

If you are behind a corporate TLS-inspecting proxy, mount your corporate CA bundle and set `SSL_CERT_FILE`:

```bash
docker run -i --rm \
  -v /path/to/ca-bundle.pem:/certs/ca.pem:ro \
  -e SSL_CERT_FILE=/certs/ca.pem \
  ghcr.io/cjelliman/mcp-octopus:latest
```

## Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `OCTOPUS_API_KEY` | No | *(unset)* | Octopus Energy API key (only needed for account, meter point, and consumption tools). |
| `OCTOPUS_ACCOUNT_NUMBER` | No | *(unset)* | Default account number used by `get_account` when `account_number` is omitted. |
| `OCTOPUS_API_BASE_URL` | No | `https://api.octopus.energy/v1` | Override the REST API base URL (e.g., for regional Kraken deployments). |
| `OCTOPUS_GRAPHQL_URL` | No | `https://api.octopus.energy/v1/graphql/` | Override the Kraken GraphQL API URL. |
| `OCTOPUS_API_TIMEOUT` | No | `20` | HTTP request timeout in seconds. |
| `MCP_TRANSPORT` | No | `stdio` | Transport mode: `stdio` or `streamable-http` (alias `http`). |
| `MCP_HOST` | No | `127.0.0.1` | Bind host for `streamable-http` (set to `0.0.0.0` in Docker). |
| `MCP_PORT` | No | `8000` | Bind port for `streamable-http`. |
| `MCP_PATH` | No | `/mcp` | Endpoint path for `streamable-http`. |
| `MCP_AUTH_TOKEN` | Yes (HTTP) | *(unset)* | Inbound Bearer token (`Authorization: Bearer <token>` or `X-API-Key`) required in `streamable-http` mode. |
| `MCP_ALLOW_UNAUTHENTICATED` | No | `false` | Set `true` to explicitly disable `MCP_AUTH_TOKEN` requirement in `streamable-http` mode. |
| `MCP_CORS_ORIGINS` | No | *(unset)* | Optional comma-separated allowed CORS origins (or `*`) for `streamable-http`. |

## CLI Options

```text
python3 run_server.py --help
  --base-url URL       Override Octopus Energy REST API base URL
  --graphql-url URL    Override Octopus Energy GraphQL API URL
  --timeout SECONDS    HTTP request timeout in seconds
  --log-level LEVEL    Stderr log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
  --version            Show server version
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
