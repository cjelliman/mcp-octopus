"""MCP static resources providing Octopus Energy reference data."""

import json
from typing import Any, Dict, List

from .constants import DEFAULT_BASE_URL, DEFAULT_GRAPHQL_URL, UK_GSP_REGIONS

API_GUIDE_MARKDOWN = f"""# Octopus Energy Public REST & GraphQL API Quick Reference

- **REST Base URL:** `{DEFAULT_BASE_URL}/`
- **GraphQL URL:** `{DEFAULT_GRAPHQL_URL}`
- **Public REST endpoints (no API key):** Products, regional tariff structures, unit rates, standing charges, and UK Grid Supply Points (GSPs).
- **Private REST endpoints (HTTP Basic Auth with `OCTOPUS_API_KEY`):** Account details, electricity meter points, and historical electricity/gas smart-meter consumption.
- **GraphQL endpoints (Kraken JWT exchanged automatically from `OCTOPUS_API_KEY`):** Live Home Mini smart-meter telemetry (`smartMeterTelemetry`), smart device IDs, account balance/ledgers, recent bills, and custom read-only Kraken queries.

## Tariff Code Anatomy

Octopus Energy tariff codes follow the format:

`<FUEL>-<REGISTERS>-<PRODUCT_CODE>-<GSP_LETTER>`

- `E-1R-AGILE-24-10-01-C` → Single-register (`1R`) Electricity (`E`) for product `AGILE-24-10-01` in London (`_C`).
- `E-2R-VAR-22-11-01-H` → Dual-register / Economy 7 (`2R`) Electricity (`E`) for `VAR-22-11-01` in Southern England (`_H`).
- `G-1R-VAR-22-11-01-C` → Single-register Gas (`G`) for `VAR-22-11-01` in London (`_C`).

## Timestamps & Units

- Always pass timestamps in ISO-8601 UTC format (e.g., `2026-06-01T00:00:00Z`).
- Unit rates are returned in **pence per kWh** (`value_exc_vat` and `value_inc_vat`).
- Standing charges are returned in **pence per day** (`value_exc_vat` and `value_inc_vat`).
- A `null` `valid_to` value means the rate is currently open-ended/active.
- Historical REST consumption is returned in **kWh** for electricity and SMETS1 gas meters, and in **cubic meters (m³)** for SMETS2 gas meters.
- Live GraphQL telemetry (`smartMeterTelemetry`) returns `demand` in **Watts (W)** and `consumption` / `consumptionDelta` in **Watt-hours (Wh)** (requires an Octopus Home Mini; rate-limited to roughly 100 calls/hour).
"""

RESOURCES: List[Dict[str, Any]] = [
    {
        "uri": "octopus://regions",
        "name": "UK Grid Supply Point (GSP) Regions",
        "description": (
            "All 14 Great Britain Grid Supply Point region codes (_A to _P) with "
            "region names and Distribution Network Operators (DNOs)."
        ),
        "mimeType": "application/json",
    },
    {
        "uri": "octopus://api-guide",
        "name": "Octopus Energy REST API Guide",
        "description": (
            "Quick reference for Octopus Energy tariff code formats, units, "
            "ISO-8601 timestamps, and public vs authenticated endpoints."
        ),
        "mimeType": "text/markdown",
    },
]


def list_resources() -> List[Dict[str, Any]]:
    return RESOURCES


def read_resource(uri: str) -> Dict[str, Any]:
    if uri == "octopus://regions":
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(list(UK_GSP_REGIONS.values()), indent=2),
                }
            ]
        }
    if uri == "octopus://api-guide":
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "text/markdown",
                    "text": API_GUIDE_MARKDOWN,
                }
            ]
        }
    raise KeyError(f"Unknown resource URI: {uri}")
