"""CLI entrypoint for running the Octopus Energy MCP server over stdio or Streamable HTTP."""

import argparse
import logging
import os
import sys
from typing import List, Optional

from . import SERVER_NAME, __version__
from .client import OctopusEnergyClient
from .http_server import run_streamable_http
from .server import MCPServer


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def main(argv: Optional[List[str]] = None) -> int:
    default_transport = os.environ.get("MCP_TRANSPORT", "stdio").strip().lower() or "stdio"
    default_log_level = (
        os.environ.get("MCP_LOG_LEVEL")
        or ("INFO" if default_transport in ("streamable-http", "http") else "WARNING")
    ).strip().upper()

    parser = argparse.ArgumentParser(
        prog=SERVER_NAME,
        description="Model Context Protocol (MCP) server for Octopus Energy REST and GraphQL APIs.",
    )
    parser.add_argument(
        "--transport",
        default=default_transport,
        choices=["stdio", "streamable-http", "http"],
        help="MCP transport mode: 'stdio' (default) or 'streamable-http' (env: MCP_TRANSPORT).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MCP_HOST", "127.0.0.1"),
        help="Bind host for streamable-http transport (default: 127.0.0.1, env: MCP_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MCP_PORT", "8000")),
        help="Bind port for streamable-http transport (default: 8000, env: MCP_PORT).",
    )
    parser.add_argument(
        "--path",
        default=os.environ.get("MCP_PATH", "/mcp"),
        help="Endpoint path for streamable-http transport (default: /mcp, env: MCP_PATH).",
    )
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("MCP_AUTH_TOKEN"),
        help="Bearer token required for streamable-http requests (env: MCP_AUTH_TOKEN).",
    )
    parser.add_argument(
        "--allow-unauthenticated",
        action="store_true",
        default=_env_bool("MCP_ALLOW_UNAUTHENTICATED", False),
        help="Allow streamable-http without MCP_AUTH_TOKEN (not recommended on public hosts).",
    )
    parser.add_argument(
        "--cors-origins",
        default=os.environ.get("MCP_CORS_ORIGINS", ""),
        help="Comma-separated allowed CORS origins for streamable-http (env: MCP_CORS_ORIGINS).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Override Octopus Energy REST API base URL (default: https://api.octopus.energy/v1).",
    )
    parser.add_argument(
        "--graphql-url",
        default=None,
        help="Override Octopus Energy GraphQL API URL (default: https://api.octopus.energy/v1/graphql/).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="HTTP request timeout in seconds (default: 20).",
    )
    parser.add_argument(
        "--log-level",
        default=default_log_level,
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Log verbosity written to stderr (default: WARNING for stdio, INFO for HTTP).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{SERVER_NAME} {__version__}",
    )
    args = parser.parse_args(argv)

    # IMPORTANT: MCP stdio reserves stdout exclusively for JSON-RPC messages; log only to stderr.
    logging.basicConfig(
        stream=sys.stderr,
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    client = OctopusEnergyClient(
        base_url=args.base_url,
        graphql_url=args.graphql_url,
        timeout=args.timeout,
    )
    server = MCPServer(client=client)

    try:
        if args.transport in ("streamable-http", "http"):
            cors_list = [o.strip() for o in (args.cors_origins or "").split(",") if o.strip()]
            run_streamable_http(
                mcp_server=server,
                host=args.host,
                port=args.port,
                path=args.path,
                auth_token=args.auth_token,
                allow_unauthenticated=args.allow_unauthenticated,
                cors_origins=cors_list,
            )
        else:
            server.run_stdio()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
