"""Constants and static reference data for Octopus Energy public REST APIs."""

from typing import Dict

DEFAULT_BASE_URL = "https://api.octopus.energy/v1"
DEFAULT_GRAPHQL_URL = "https://api.octopus.energy/v1/graphql/"
DEFAULT_TIMEOUT_SECONDS = 20.0
KRAKEN_TOKEN_TTL_SECONDS = 3000.0  # Refresh ~50 min (Kraken JWTs expire after 60 min)

SUPPORTED_MCP_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_MCP_PROTOCOL_VERSION = "2025-03-26"

# Great Britain's 14 Grid Supply Point (GSP) group regions (letters I and O are skipped).
UK_GSP_REGIONS: Dict[str, Dict[str, str]] = {
    "_A": {
        "group_id": "_A",
        "letter": "A",
        "region": "Eastern England",
        "dno": "Eastern Power Networks (UK Power Networks)",
    },
    "_B": {
        "group_id": "_B",
        "letter": "B",
        "region": "East Midlands",
        "dno": "National Grid Electricity Distribution (East Midlands)",
    },
    "_C": {
        "group_id": "_C",
        "letter": "C",
        "region": "London",
        "dno": "London Power Networks (UK Power Networks)",
    },
    "_D": {
        "group_id": "_D",
        "letter": "D",
        "region": "Merseyside and North Wales",
        "dno": "SP Manweb (SP Energy Networks)",
    },
    "_E": {
        "group_id": "_E",
        "letter": "E",
        "region": "West Midlands",
        "dno": "National Grid Electricity Distribution (West Midlands)",
    },
    "_F": {
        "group_id": "_F",
        "letter": "F",
        "region": "North East England",
        "dno": "Northern Powergrid (Northeast)",
    },
    "_G": {
        "group_id": "_G",
        "letter": "G",
        "region": "North West England",
        "dno": "Electricity North West (ENWL)",
    },
    "_H": {
        "group_id": "_H",
        "letter": "H",
        "region": "Southern England",
        "dno": "Southern Electric Power Distribution (SSEN)",
    },
    "_J": {
        "group_id": "_J",
        "letter": "J",
        "region": "South Eastern England",
        "dno": "South Eastern Power Networks (UK Power Networks)",
    },
    "_K": {
        "group_id": "_K",
        "letter": "K",
        "region": "South Wales",
        "dno": "National Grid Electricity Distribution (South Wales)",
    },
    "_L": {
        "group_id": "_L",
        "letter": "L",
        "region": "South Western England",
        "dno": "National Grid Electricity Distribution (South West)",
    },
    "_M": {
        "group_id": "_M",
        "letter": "M",
        "region": "Yorkshire",
        "dno": "Northern Powergrid (Yorkshire)",
    },
    "_N": {
        "group_id": "_N",
        "letter": "N",
        "region": "Southern Scotland",
        "dno": "SP Distribution (SP Energy Networks)",
    },
    "_P": {
        "group_id": "_P",
        "letter": "P",
        "region": "Northern Scotland",
        "dno": "Scottish Hydro Electric Power Distribution (SSEN)",
    },
}

ELECTRICITY_RATE_TYPES = (
    "standard-unit-rates",
    "day-unit-rates",
    "night-unit-rates",
    "standing-charges",
)

GAS_RATE_TYPES = (
    "standard-unit-rates",
    "standing-charges",
)

CONSUMPTION_GROUP_BY_VALUES = (
    "hour",
    "day",
    "week",
    "month",
    "quarter",
)

TELEMETRY_GROUPINGS = (
    "TEN_SECONDS",
    "ONE_MINUTE",
    "FIVE_MINUTES",
    "HALF_HOURLY",
)


def normalize_gsp_region(region: str) -> str:
    """Normalize a GSP region code such as 'C', '_c', or '_C' to '_C'."""
    cleaned = region.strip().upper()
    if not cleaned:
        raise ValueError("GSP region cannot be empty.")
    if not cleaned.startswith("_"):
        cleaned = f"_{cleaned}"
    if cleaned not in UK_GSP_REGIONS:
        valid = ", ".join(sorted(UK_GSP_REGIONS.keys()))
        raise ValueError(
            f"Unknown GSP region '{region}'. Expected one of: {valid}"
        )
    return cleaned
