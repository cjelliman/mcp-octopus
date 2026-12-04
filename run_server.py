#!/usr/bin/env python3
"""Convenience launcher for the Octopus Energy MCP stdio server."""

import os
import sys

# Ensure the repository root is importable regardless of current working directory.
_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from octopus_energy_mcp.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
