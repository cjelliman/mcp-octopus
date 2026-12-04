"""CLI entrypoint for running the Octopus Energy MCP server over stdio."""

import argparse
import logging
import sys
from typing import List, Optional

from . import SERVER_NAME, __version__
from .client import OctopusEnergyClient
from .server import MCPServer


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=SERVER_NAME,
        description="Model Context Protocol (MCP) server for Octopus Energy public REST APIs.",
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
        default="WARNING",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Log verbosity written to stderr (default: WARNING).",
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
        server.run_stdio()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
