"""MCP tool definitions and handlers for Octopus Energy REST & GraphQL APIs."""

import os
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from .client import OctopusEnergyClient
from .constants import (
    CONSUMPTION_GROUP_BY_VALUES,
    ELECTRICITY_RATE_TYPES,
    GAS_RATE_TYPES,
    TELEMETRY_GROUPINGS,
    UK_GSP_REGIONS,
    normalize_gsp_region,
)

READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}


def _parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string (Python 3.9 compatible)."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _select_payment_tariff(
    region_tariffs: Dict[str, Any],
    preferred_payment_method: Optional[str] = None,
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Pick a payment method entry from a region's tariff dictionary."""
    if not isinstance(region_tariffs, dict) or not region_tariffs:
        return None
    if preferred_payment_method and preferred_payment_method in region_tariffs:
        return preferred_payment_method, region_tariffs[preferred_payment_method]
    for fallback in ("direct_debit_monthly", "varying", "direct_debit_quarterly"):
        if fallback in region_tariffs:
            return fallback, region_tariffs[fallback]
    first_key = next(iter(region_tariffs))
    return first_key, region_tariffs[first_key]


def _resolve_gsp(
    client: OctopusEnergyClient,
    gsp_region: Optional[str] = None,
    postcode: Optional[str] = None,
) -> str:
    """Resolve a GSP region code either directly or via UK postcode lookup."""
    if gsp_region:
        return normalize_gsp_region(gsp_region)
    if postcode:
        data = client.list_grid_supply_points(postcode=postcode)
        results = data.get("results") or []
        if not results:
            raise ValueError(
                f"No Grid Supply Point (GSP) found for postcode '{postcode}'."
            )
        group_id = results[0].get("group_id")
        if not group_id:
            raise ValueError(
                f"Unexpected GSP response for postcode '{postcode}': missing group_id."
            )
        return normalize_gsp_region(str(group_id))
    raise ValueError("Provide either 'postcode' or 'gsp_region' (e.g. '_C' for London).")


def _build_tool_definitions() -> List[Dict[str, Any]]:
    """Return MCP Tool definitions adhering to the MCP JSON Schema spec."""
    return [
        {
            "name": "list_products",
            "description": (
                "List Octopus Energy products (e.g., Agile, Tracker, Go, Flexible, Fixed, Export) "
                "from the public REST API (/v1/products/). No API key required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "is_variable": {
                        "type": "boolean",
                        "description": "Filter by variable (true) or fixed (false) products.",
                    },
                    "is_green": {
                        "type": "boolean",
                        "description": "Filter by 100% renewable green products.",
                    },
                    "is_tracker": {
                        "type": "boolean",
                        "description": "Filter by wholesale tracker products.",
                    },
                    "is_prepay": {
                        "type": "boolean",
                        "description": "Filter by prepayment products.",
                    },
                    "is_business": {
                        "type": "boolean",
                        "description": "Filter by business (true) or domestic (false) products.",
                    },
                    "brand": {
                        "type": "string",
                        "description": "Filter by brand code, e.g. 'OCTOPUS_ENERGY'.",
                    },
                    "available_at": {
                        "type": "string",
                        "description": (
                            "ISO-8601 datetime (e.g. '2026-01-01T00:00:00Z') to show only "
                            "products available at that timestamp."
                        ),
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Page number for paginated results.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_product",
            "description": (
                "Retrieve full metadata and regional tariff codes for a specific Octopus Energy "
                "product (/v1/products/{product_code}/). Optionally filter the returned tariff "
                "tables to a single UK GSP region (e.g. '_C' for London) to keep responses compact. "
                "No API key required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "product_code": {
                        "type": "string",
                        "description": "Product code, e.g. 'AGILE-24-10-01' or 'VAR-22-11-01'.",
                    },
                    "tariffs_active_at": {
                        "type": "string",
                        "description": "ISO-8601 datetime for historical tariff charge snapshots.",
                    },
                    "gsp_region": {
                        "type": "string",
                        "description": (
                            "Optional GSP region filter (e.g. 'C' or '_C' for London) to return "
                            "only tariffs for that region instead of all 14 UK regions."
                        ),
                    },
                },
                "required": ["product_code"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_electricity_tariff_rates",
            "description": (
                "Retrieve unit rates or standing charges for an Octopus Energy electricity tariff "
                "(/v1/products/{product_code}/electricity-tariffs/{tariff_code}/{rate_type}/). "
                "No API key required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "product_code": {
                        "type": "string",
                        "description": "Product code, e.g. 'AGILE-24-10-01'.",
                    },
                    "tariff_code": {
                        "type": "string",
                        "description": "Electricity tariff code, e.g. 'E-1R-AGILE-24-10-01-C'.",
                    },
                    "rate_type": {
                        "type": "string",
                        "enum": list(ELECTRICITY_RATE_TYPES),
                        "default": "standard-unit-rates",
                        "description": (
                            "Type of charge: 'standard-unit-rates', 'day-unit-rates', "
                            "'night-unit-rates', or 'standing-charges'."
                        ),
                    },
                    "period_from": {
                        "type": "string",
                        "description": "Start of period (ISO-8601 UTC, e.g. '2026-06-01T00:00:00Z').",
                    },
                    "period_to": {
                        "type": "string",
                        "description": "End of period (ISO-8601 UTC, e.g. '2026-06-02T00:00:00Z').",
                    },
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1500,
                        "description": "Number of records per page (up to 1500).",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Page number for paginated results.",
                    },
                },
                "required": ["product_code", "tariff_code"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_gas_tariff_rates",
            "description": (
                "Retrieve unit rates or standing charges for an Octopus Energy gas tariff "
                "(/v1/products/{product_code}/gas-tariffs/{tariff_code}/{rate_type}/). "
                "No API key required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "product_code": {
                        "type": "string",
                        "description": "Product code, e.g. 'VAR-22-11-01'.",
                    },
                    "tariff_code": {
                        "type": "string",
                        "description": "Gas tariff code, e.g. 'G-1R-VAR-22-11-01-C'.",
                    },
                    "rate_type": {
                        "type": "string",
                        "enum": list(GAS_RATE_TYPES),
                        "default": "standard-unit-rates",
                        "description": "Type of charge: 'standard-unit-rates' or 'standing-charges'.",
                    },
                    "period_from": {
                        "type": "string",
                        "description": "Start of period (ISO-8601 UTC).",
                    },
                    "period_to": {
                        "type": "string",
                        "description": "End of period (ISO-8601 UTC).",
                    },
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1500,
                        "description": "Number of records per page (up to 1500).",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Page number for paginated results.",
                    },
                },
                "required": ["product_code", "tariff_code"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_grid_supply_point",
            "description": (
                "Look up the UK Grid Supply Point (GSP) group ID (e.g. '_C' for London) for a "
                "postcode, or list all UK GSPs if no postcode is provided "
                "(/v1/industry/grid-supply-points/). Enriches results with region name and DNO. "
                "No API key required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "postcode": {
                        "type": "string",
                        "description": "Optional UK postcode, e.g. 'SW1A 1AA'.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_regional_tariff_summary",
            "description": (
                "Convenience tool using Octopus Energy public APIs: resolves a UK postcode or "
                "GSP region, retrieves a product's electricity and gas tariff codes for that "
                "region, and fetches current standing charges and unit rates in a single call. "
                "No API key required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "product_code": {
                        "type": "string",
                        "description": "Product code, e.g. 'VAR-22-11-01' or 'AGILE-24-10-01'.",
                    },
                    "postcode": {
                        "type": "string",
                        "description": "UK postcode (e.g. 'SW1A 1AA'). Provide either postcode or gsp_region.",
                    },
                    "gsp_region": {
                        "type": "string",
                        "description": "UK GSP region code (e.g. '_C' or 'C'). Provide either postcode or gsp_region.",
                    },
                    "payment_method": {
                        "type": "string",
                        "description": (
                            "Optional payment method key such as 'direct_debit_monthly' or 'varying'. "
                            "Defaults to 'direct_debit_monthly' when available."
                        ),
                    },
                    "include_live_rates": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "When true, also queries the latest unit rates and standing charges "
                            "endpoints for the resolved electricity and gas tariff codes."
                        ),
                    },
                    "rates_limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 96,
                        "default": 10,
                        "description": "Maximum number of recent unit-rate entries to return per fuel.",
                    },
                },
                "required": ["product_code"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "find_cheapest_agile_windows",
            "description": (
                "Find the cheapest contiguous half-hourly electricity windows (e.g. for EV charging, "
                "dishwashers, or battery storage) on a half-hourly tariff such as Agile Octopus. "
                "Provide either tariff_code directly, or postcode/gsp_region to resolve the tariff "
                "code automatically. No API key required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "product_code": {
                        "type": "string",
                        "description": "Half-hourly electricity product code, e.g. 'AGILE-24-10-01'.",
                    },
                    "tariff_code": {
                        "type": "string",
                        "description": (
                            "Optional electricity tariff code (e.g. 'E-1R-AGILE-24-10-01-C'). "
                            "If omitted, provide postcode or gsp_region to auto-resolve."
                        ),
                    },
                    "postcode": {
                        "type": "string",
                        "description": "UK postcode used to resolve the regional tariff when tariff_code is omitted.",
                    },
                    "gsp_region": {
                        "type": "string",
                        "description": "GSP region code (e.g. '_C') used when tariff_code is omitted.",
                    },
                    "duration_hours": {
                        "type": "number",
                        "minimum": 0.5,
                        "maximum": 24,
                        "default": 2.0,
                        "description": "Contiguous window length in hours (in 0.5-hour increments, e.g. 1.5, 2, 4).",
                    },
                    "period_from": {
                        "type": "string",
                        "description": "Optional start of search window (ISO-8601 UTC).",
                    },
                    "period_to": {
                        "type": "string",
                        "description": "Optional end of search window (ISO-8601 UTC).",
                    },
                    "top_n": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 3,
                        "description": "Number of cheapest windows to return.",
                    },
                },
                "required": ["product_code"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_account",
            "description": (
                "Retrieve Octopus Energy account details including properties, active agreements, "
                "tariffs, MPANs, MPRNs, and meter serial numbers (/v1/accounts/{account_number}/). "
                "Requires OCTOPUS_API_KEY environment variable."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "account_number": {
                        "type": "string",
                        "description": (
                            "Octopus Energy account number (e.g. 'A-AAAA1111'). "
                            "Defaults to OCTOPUS_ACCOUNT_NUMBER env var if omitted."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_electricity_meter_point",
            "description": (
                "Retrieve technical details (GSP region and profile class) for an electricity "
                "Meter Point Administration Number (/v1/electricity-meter-points/{mpan}/). "
                "Requires OCTOPUS_API_KEY environment variable."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mpan": {
                        "type": "string",
                        "description": "13-digit electricity MPAN.",
                    },
                },
                "required": ["mpan"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_electricity_consumption",
            "description": (
                "Retrieve smart-meter electricity consumption readings in kWh "
                "(/v1/electricity-meter-points/{mpan}/meters/{serial_number}/consumption/). "
                "Requires OCTOPUS_API_KEY environment variable."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mpan": {
                        "type": "string",
                        "description": "Electricity MPAN.",
                    },
                    "serial_number": {
                        "type": "string",
                        "description": "Electricity meter serial number.",
                    },
                    "period_from": {
                        "type": "string",
                        "description": "Start of period (ISO-8601 UTC).",
                    },
                    "period_to": {
                        "type": "string",
                        "description": "End of period (ISO-8601 UTC).",
                    },
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 25000,
                        "description": "Results per page (default 100).",
                    },
                    "order_by": {
                        "type": "string",
                        "enum": ["period", "-period"],
                        "description": "Sort order: 'period' (oldest first) or '-period' (newest first).",
                    },
                    "group_by": {
                        "type": "string",
                        "enum": list(CONSUMPTION_GROUP_BY_VALUES),
                        "description": "Optional aggregation granularity: hour, day, week, month, quarter.",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Page number for paginated results.",
                    },
                },
                "required": ["mpan", "serial_number"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_gas_consumption",
            "description": (
                "Retrieve smart-meter gas consumption readings (kWh for SMETS1, m³ for SMETS2) "
                "(/v1/gas-meter-points/{mprn}/meters/{serial_number}/consumption/). "
                "Requires OCTOPUS_API_KEY environment variable."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mprn": {
                        "type": "string",
                        "description": "Gas MPRN.",
                    },
                    "serial_number": {
                        "type": "string",
                        "description": "Gas meter serial number.",
                    },
                    "period_from": {
                        "type": "string",
                        "description": "Start of period (ISO-8601 UTC).",
                    },
                    "period_to": {
                        "type": "string",
                        "description": "End of period (ISO-8601 UTC).",
                    },
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 25000,
                        "description": "Results per page (default 100).",
                    },
                    "order_by": {
                        "type": "string",
                        "enum": ["period", "-period"],
                        "description": "Sort order: 'period' (oldest first) or '-period' (newest first).",
                    },
                    "group_by": {
                        "type": "string",
                        "enum": list(CONSUMPTION_GROUP_BY_VALUES),
                        "description": "Optional aggregation granularity: hour, day, week, month, quarter.",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Page number for paginated results.",
                    },
                },
                "required": ["mprn", "serial_number"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_smart_devices",
            "description": (
                "Discover active electricity and gas smart meter device IDs (such as an "
                "Octopus Home Mini) linked to an account via the Kraken GraphQL API "
                "(/v1/graphql/). Requires OCTOPUS_API_KEY."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "account_number": {
                        "type": "string",
                        "description": (
                            "Octopus Energy account number (e.g. 'A-AAAA1111'). "
                            "Defaults to OCTOPUS_ACCOUNT_NUMBER env var if omitted."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_live_telemetry",
            "description": (
                "Retrieve near real-time smart meter power demand (W) and consumption "
                "telemetry (Wh) from an Octopus Home Mini via the Kraken GraphQL API "
                "(smartMeterTelemetry). Pass device_id directly, or omit it to auto-discover "
                "the device ID for your account and fuel type. Requires OCTOPUS_API_KEY."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "device_id": {
                        "type": "string",
                        "description": (
                            "Smart meter / Home Mini deviceId. If omitted, automatically "
                            "looked up from the account's active smart devices."
                        ),
                    },
                    "account_number": {
                        "type": "string",
                        "description": (
                            "Account number used when device_id is omitted. "
                            "Defaults to OCTOPUS_ACCOUNT_NUMBER env var."
                        ),
                    },
                    "fuel": {
                        "type": "string",
                        "enum": ["electricity", "gas"],
                        "default": "electricity",
                        "description": "Fuel meter to select when auto-discovering device_id (default: 'electricity').",
                    },
                    "grouping": {
                        "type": "string",
                        "enum": list(TELEMETRY_GROUPINGS),
                        "default": "ONE_MINUTE",
                        "description": (
                            "Aggregation bucket: 'TEN_SECONDS', 'ONE_MINUTE', 'FIVE_MINUTES', "
                            "or 'HALF_HOURLY'."
                        ),
                    },
                    "start": {
                        "type": "string",
                        "description": "Optional start timestamp (ISO-8601 UTC, e.g. '2026-06-01T12:00:00Z').",
                    },
                    "end": {
                        "type": "string",
                        "description": "Optional end timestamp (ISO-8601 UTC).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_account_balance",
            "description": (
                "Retrieve current account balance (in pence and GBP), account status, and "
                "fuel ledgers via the Kraken GraphQL API. Requires OCTOPUS_API_KEY."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "account_number": {
                        "type": "string",
                        "description": (
                            "Octopus Energy account number (e.g. 'A-AAAA1111'). "
                            "Defaults to OCTOPUS_ACCOUNT_NUMBER env var if omitted."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "get_account_bills",
            "description": (
                "Retrieve recent Octopus Energy bills/statements (issued dates, billing "
                "periods, and temporary PDF URLs when available) via the Kraken GraphQL API. "
                "Requires OCTOPUS_API_KEY."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "account_number": {
                        "type": "string",
                        "description": (
                            "Octopus Energy account number (e.g. 'A-AAAA1111'). "
                            "Defaults to OCTOPUS_ACCOUNT_NUMBER env var if omitted."
                        ),
                    },
                    "first": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "default": 10,
                        "description": "Maximum number of recent bills to return (1-100, default 10).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "query_graphql",
            "description": (
                "Execute a custom read-only GraphQL query against Octopus Energy's Kraken "
                "GraphQL API (/v1/graphql/) using automatic JWT authentication (e.g. for "
                "Saving Sessions, Octoplus points, or Intelligent Octopus dispatches). "
                "Mutations are blocked. Requires OCTOPUS_API_KEY."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Read-only GraphQL query document.",
                    },
                    "variables": {
                        "type": "object",
                        "description": "Optional JSON object of GraphQL query variables.",
                    },
                    "operation_name": {
                        "type": "string",
                        "description": "Optional GraphQL operation name.",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            "annotations": READ_ONLY_ANNOTATIONS,
        },
    ]


class ToolRegistry:
    """Dispatches MCP tool calls against an OctopusEnergyClient."""

    def __init__(self, client: OctopusEnergyClient) -> None:
        self.client = client
        self._definitions = _build_tool_definitions()
        self._handlers: Dict[str, Callable[[Dict[str, Any]], Any]] = {
            "list_products": self._list_products,
            "get_product": self._get_product,
            "get_electricity_tariff_rates": self._get_electricity_tariff_rates,
            "get_gas_tariff_rates": self._get_gas_tariff_rates,
            "get_grid_supply_point": self._get_grid_supply_point,
            "get_regional_tariff_summary": self._get_regional_tariff_summary,
            "find_cheapest_agile_windows": self._find_cheapest_agile_windows,
            "get_account": self._get_account,
            "get_electricity_meter_point": self._get_electricity_meter_point,
            "get_electricity_consumption": self._get_electricity_consumption,
            "get_gas_consumption": self._get_gas_consumption,
            "get_smart_devices": self._get_smart_devices,
            "get_live_telemetry": self._get_live_telemetry,
            "get_account_balance": self._get_account_balance,
            "get_account_bills": self._get_account_bills,
            "query_graphql": self._query_graphql,
        }

    def list_tools(self) -> List[Dict[str, Any]]:
        return self._definitions

    def has_tool(self, name: str) -> bool:
        return name in self._handlers

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        if name not in self._handlers:
            raise KeyError(f"Unknown tool: {name}")
        args = arguments if isinstance(arguments, dict) else {}
        return self._handlers[name](args)

    # ------------------------------------------------------------------
    # Tool Implementations
    # ------------------------------------------------------------------

    def _list_products(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return self.client.list_products(
            is_variable=args.get("is_variable"),
            is_green=args.get("is_green"),
            is_tracker=args.get("is_tracker"),
            is_prepay=args.get("is_prepay"),
            is_business=args.get("is_business"),
            brand=args.get("brand"),
            available_at=args.get("available_at"),
            page=args.get("page"),
        )

    def _get_product(self, args: Dict[str, Any]) -> Dict[str, Any]:
        product_code = args.get("product_code")
        if not product_code:
            raise ValueError("'product_code' is required.")
        gsp_filter = args.get("gsp_region")
        normalized_gsp = normalize_gsp_region(gsp_filter) if gsp_filter else None

        data = self.client.get_product(
            product_code=product_code,
            tariffs_active_at=args.get("tariffs_active_at"),
        )

        if normalized_gsp:
            filtered = dict(data)
            for key in (
                "single_register_electricity_tariffs",
                "dual_register_electricity_tariffs",
                "single_register_gas_tariffs",
            ):
                section = data.get(key)
                if isinstance(section, dict):
                    filtered[key] = (
                        {normalized_gsp: section[normalized_gsp]}
                        if normalized_gsp in section
                        else {}
                    )
            filtered["filtered_gsp_region"] = UK_GSP_REGIONS.get(
                normalized_gsp, {"group_id": normalized_gsp}
            )
            return filtered

        return data

    def _get_electricity_tariff_rates(self, args: Dict[str, Any]) -> Dict[str, Any]:
        product_code = args.get("product_code")
        tariff_code = args.get("tariff_code")
        if not product_code or not tariff_code:
            raise ValueError("'product_code' and 'tariff_code' are required.")
        return self.client.get_electricity_tariff_rates(
            product_code=product_code,
            tariff_code=tariff_code,
            rate_type=args.get("rate_type", "standard-unit-rates"),
            period_from=args.get("period_from"),
            period_to=args.get("period_to"),
            page_size=args.get("page_size"),
            page=args.get("page"),
        )

    def _get_gas_tariff_rates(self, args: Dict[str, Any]) -> Dict[str, Any]:
        product_code = args.get("product_code")
        tariff_code = args.get("tariff_code")
        if not product_code or not tariff_code:
            raise ValueError("'product_code' and 'tariff_code' are required.")
        return self.client.get_gas_tariff_rates(
            product_code=product_code,
            tariff_code=tariff_code,
            rate_type=args.get("rate_type", "standard-unit-rates"),
            period_from=args.get("period_from"),
            period_to=args.get("period_to"),
            page_size=args.get("page_size"),
            page=args.get("page"),
        )

    def _get_grid_supply_point(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = self.client.list_grid_supply_points(postcode=args.get("postcode"))
        enriched_results = []
        for entry in raw.get("results") or []:
            group_id = entry.get("group_id")
            info = UK_GSP_REGIONS.get(group_id, {})
            enriched_results.append(
                {
                    **entry,
                    "region": info.get("region"),
                    "dno": info.get("dno"),
                }
            )
        return {
            "count": raw.get("count", len(enriched_results)),
            "results": enriched_results,
        }

    def _get_regional_tariff_summary(self, args: Dict[str, Any]) -> Dict[str, Any]:
        product_code = args.get("product_code")
        if not product_code:
            raise ValueError("'product_code' is required.")
        gsp = _resolve_gsp(
            self.client,
            gsp_region=args.get("gsp_region"),
            postcode=args.get("postcode"),
        )
        payment_method = args.get("payment_method")
        include_live_rates = args.get("include_live_rates", True)
        rates_limit = int(args.get("rates_limit", 10))

        product = self.client.get_product(product_code=product_code)
        summary: Dict[str, Any] = {
            "product_code": product.get("code", product_code),
            "full_name": product.get("full_name"),
            "display_name": product.get("display_name"),
            "description": product.get("description"),
            "is_variable": product.get("is_variable"),
            "is_green": product.get("is_green"),
            "is_tracker": product.get("is_tracker"),
            "available_from": product.get("available_from"),
            "available_to": product.get("available_to"),
            "region": UK_GSP_REGIONS.get(gsp, {"group_id": gsp}),
            "electricity": None,
            "gas": None,
        }

        elec_regions = product.get("single_register_electricity_tariffs") or {}
        if gsp in elec_regions:
            picked = _select_payment_tariff(elec_regions[gsp], payment_method)
            if picked:
                pm_name, tariff_info = picked
                t_code = tariff_info.get("code")
                elec_summary: Dict[str, Any] = {
                    "payment_method": pm_name,
                    "tariff_code": t_code,
                    "product_snapshot": {
                        "standard_unit_rate_exc_vat": tariff_info.get("standard_unit_rate_exc_vat"),
                        "standard_unit_rate_inc_vat": tariff_info.get("standard_unit_rate_inc_vat"),
                        "standing_charge_exc_vat": tariff_info.get("standing_charge_exc_vat"),
                        "standing_charge_inc_vat": tariff_info.get("standing_charge_inc_vat"),
                    },
                }
                if include_live_rates and t_code:
                    unit_rates = self.client.get_electricity_tariff_rates(
                        product_code=product_code,
                        tariff_code=t_code,
                        rate_type="standard-unit-rates",
                        page_size=rates_limit,
                    )
                    standing = self.client.get_electricity_tariff_rates(
                        product_code=product_code,
                        tariff_code=t_code,
                        rate_type="standing-charges",
                        page_size=3,
                    )
                    elec_summary["latest_unit_rates"] = (unit_rates.get("results") or [])[:rates_limit]
                    elec_summary["latest_standing_charges"] = (standing.get("results") or [])[:3]
                summary["electricity"] = elec_summary

        gas_regions = product.get("single_register_gas_tariffs") or {}
        if gsp in gas_regions:
            picked = _select_payment_tariff(gas_regions[gsp], payment_method)
            if picked:
                pm_name, tariff_info = picked
                t_code = tariff_info.get("code")
                gas_summary: Dict[str, Any] = {
                    "payment_method": pm_name,
                    "tariff_code": t_code,
                    "product_snapshot": {
                        "standard_unit_rate_exc_vat": tariff_info.get("standard_unit_rate_exc_vat"),
                        "standard_unit_rate_inc_vat": tariff_info.get("standard_unit_rate_inc_vat"),
                        "standing_charge_exc_vat": tariff_info.get("standing_charge_exc_vat"),
                        "standing_charge_inc_vat": tariff_info.get("standing_charge_inc_vat"),
                    },
                }
                if include_live_rates and t_code:
                    unit_rates = self.client.get_gas_tariff_rates(
                        product_code=product_code,
                        tariff_code=t_code,
                        rate_type="standard-unit-rates",
                        page_size=rates_limit,
                    )
                    standing = self.client.get_gas_tariff_rates(
                        product_code=product_code,
                        tariff_code=t_code,
                        rate_type="standing-charges",
                        page_size=3,
                    )
                    gas_summary["latest_unit_rates"] = (unit_rates.get("results") or [])[:rates_limit]
                    gas_summary["latest_standing_charges"] = (standing.get("results") or [])[:3]
                summary["gas"] = gas_summary

        return summary

    def _find_cheapest_agile_windows(self, args: Dict[str, Any]) -> Dict[str, Any]:
        product_code = args.get("product_code")
        if not product_code:
            raise ValueError("'product_code' is required.")

        duration_hours = float(args.get("duration_hours", 2.0))
        if duration_hours < 0.5 or duration_hours > 24:
            raise ValueError("'duration_hours' must be between 0.5 and 24.")
        half_hour_slots = int(round(duration_hours * 2))
        if abs(duration_hours * 2 - half_hour_slots) > 1e-6:
            raise ValueError("'duration_hours' must be a multiple of 0.5 hours (e.g. 0.5, 1, 1.5, 2).")

        top_n = int(args.get("top_n", 3))
        if top_n < 1:
            raise ValueError("'top_n' must be at least 1.")

        tariff_code = args.get("tariff_code")
        resolved_region: Optional[Dict[str, str]] = None
        if not tariff_code:
            gsp = _resolve_gsp(
                self.client,
                gsp_region=args.get("gsp_region"),
                postcode=args.get("postcode"),
            )
            resolved_region = UK_GSP_REGIONS.get(gsp, {"group_id": gsp})
            product = self.client.get_product(product_code=product_code)
            elec_regions = product.get("single_register_electricity_tariffs") or {}
            if gsp not in elec_regions:
                raise ValueError(
                    f"Product '{product_code}' does not expose a single-register electricity "
                    f"tariff for region '{gsp}'."
                )
            picked = _select_payment_tariff(elec_regions[gsp])
            if not picked or not picked[1].get("code"):
                raise ValueError(
                    f"Could not determine electricity tariff code for '{product_code}' in '{gsp}'."
                )
            tariff_code = picked[1]["code"]

        rates_resp = self.client.get_electricity_tariff_rates(
            product_code=product_code,
            tariff_code=tariff_code,
            rate_type="standard-unit-rates",
            period_from=args.get("period_from"),
            period_to=args.get("period_to"),
            page_size=200,
        )
        raw_results = rates_resp.get("results") or []

        parsed_slots: List[Tuple[datetime, datetime, Dict[str, Any]]] = []
        for item in raw_results:
            vf = item.get("valid_from")
            vt = item.get("valid_to")
            val = item.get("value_inc_vat")
            if vf and vt and val is not None:
                parsed_slots.append((_parse_iso_datetime(vf), _parse_iso_datetime(vt), item))

        parsed_slots.sort(key=lambda entry: entry[0])

        if len(parsed_slots) < half_hour_slots:
            return {
                "product_code": product_code,
                "tariff_code": tariff_code,
                "region": resolved_region,
                "duration_hours": duration_hours,
                "slots_analyzed": len(parsed_slots),
                "cheapest_windows": [],
                "message": (
                    f"Not enough half-hourly slots ({len(parsed_slots)}) to form a "
                    f"{duration_hours}-hour ({half_hour_slots}-slot) window."
                ),
            }

        windows: List[Dict[str, Any]] = []
        for idx in range(0, len(parsed_slots) - half_hour_slots + 1):
            chunk = parsed_slots[idx : idx + half_hour_slots]
            # Verify slots are contiguous (no missing half-hour gap)
            contiguous = all(
                chunk[j][1] == chunk[j + 1][0] for j in range(len(chunk) - 1)
            )
            if not contiguous:
                continue
            inc_values = [float(slot[2]["value_inc_vat"]) for slot in chunk]
            exc_values = [
                float(slot[2]["value_exc_vat"])
                for slot in chunk
                if slot[2].get("value_exc_vat") is not None
            ]
            avg_inc = round(sum(inc_values) / len(inc_values), 4)
            avg_exc = round(sum(exc_values) / len(exc_values), 4) if exc_values else None
            windows.append(
                {
                    "valid_from": chunk[0][2]["valid_from"],
                    "valid_to": chunk[-1][2]["valid_to"],
                    "duration_hours": duration_hours,
                    "average_pence_per_kwh_inc_vat": avg_inc,
                    "average_pence_per_kwh_exc_vat": avg_exc,
                    "min_slot_pence_inc_vat": min(inc_values),
                    "max_slot_pence_inc_vat": max(inc_values),
                    "slot_count": len(chunk),
                }
            )

        windows.sort(
            key=lambda w: (w["average_pence_per_kwh_inc_vat"], w["valid_from"])
        )

        all_inc = [float(slot[2]["value_inc_vat"]) for slot in parsed_slots]
        return {
            "product_code": product_code,
            "tariff_code": tariff_code,
            "region": resolved_region,
            "duration_hours": duration_hours,
            "slots_analyzed": len(parsed_slots),
            "period_start": parsed_slots[0][2]["valid_from"],
            "period_end": parsed_slots[-1][2]["valid_to"],
            "overall_stats_pence_per_kwh_inc_vat": {
                "min": min(all_inc),
                "max": max(all_inc),
                "average": round(sum(all_inc) / len(all_inc), 4),
            },
            "cheapest_windows": windows[:top_n],
        }

    @staticmethod
    def _resolve_account_number(args: Dict[str, Any]) -> str:
        account_number = (
            args.get("account_number")
            or os.environ.get("OCTOPUS_ACCOUNT_NUMBER", "").strip()
        )
        if not account_number:
            raise ValueError(
                "'account_number' is required (or set the OCTOPUS_ACCOUNT_NUMBER environment variable)."
            )
        return str(account_number).strip()

    def _get_account(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return self.client.get_account(account_number=self._resolve_account_number(args))

    def _get_electricity_meter_point(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mpan = args.get("mpan")
        if not mpan:
            raise ValueError("'mpan' is required.")
        return self.client.get_electricity_meter_point(mpan=mpan)

    def _get_electricity_consumption(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mpan = args.get("mpan")
        serial_number = args.get("serial_number")
        if not mpan or not serial_number:
            raise ValueError("'mpan' and 'serial_number' are required.")
        return self.client.get_electricity_consumption(
            mpan=mpan,
            serial_number=serial_number,
            period_from=args.get("period_from"),
            period_to=args.get("period_to"),
            page_size=args.get("page_size"),
            order_by=args.get("order_by"),
            group_by=args.get("group_by"),
            page=args.get("page"),
        )

    def _get_gas_consumption(self, args: Dict[str, Any]) -> Dict[str, Any]:
        mprn = args.get("mprn")
        serial_number = args.get("serial_number")
        if not mprn or not serial_number:
            raise ValueError("'mprn' and 'serial_number' are required.")
        return self.client.get_gas_consumption(
            mprn=mprn,
            serial_number=serial_number,
            period_from=args.get("period_from"),
            period_to=args.get("period_to"),
            page_size=args.get("page_size"),
            order_by=args.get("order_by"),
            group_by=args.get("group_by"),
            page=args.get("page"),
        )

    def _get_smart_devices(self, args: Dict[str, Any]) -> Dict[str, Any]:
        account_number = self._resolve_account_number(args)
        result = self.client.get_smart_devices(account_number=account_number)
        return {
            "account_number": result["account_number"],
            "smart_devices": result["smart_devices"],
        }

    def _get_live_telemetry(self, args: Dict[str, Any]) -> Dict[str, Any]:
        device_id = args.get("device_id")
        discovered_device: Optional[Dict[str, Any]] = None
        if not device_id:
            fuel = str(args.get("fuel", "electricity")).strip().lower()
            if fuel not in ("electricity", "gas"):
                raise ValueError("'fuel' must be 'electricity' or 'gas'.")
            account_number = self._resolve_account_number(args)
            devices_resp = self.client.get_smart_devices(account_number=account_number)
            matching = [
                d for d in devices_resp.get("smart_devices") or [] if d.get("fuel") == fuel
            ]
            if not matching:
                raise ValueError(
                    f"No active {fuel} smart devices found on account '{account_number}'. "
                    "Live telemetry requires a smart meter paired with an Octopus Home Mini "
                    "(or supply 'device_id' explicitly)."
                )
            discovered_device = matching[0]
            device_id = discovered_device["device_id"]

        telemetry = self.client.get_live_telemetry(
            device_id=device_id,
            start=args.get("start"),
            end=args.get("end"),
            grouping=args.get("grouping", "ONE_MINUTE"),
        )
        if discovered_device is not None:
            telemetry["discovered_device"] = discovered_device
        return telemetry

    def _get_account_balance(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return self.client.get_account_balance(
            account_number=self._resolve_account_number(args)
        )

    def _get_account_bills(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return self.client.get_account_bills(
            account_number=self._resolve_account_number(args),
            first=int(args.get("first", 10)),
        )

    def _query_graphql(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = args.get("query")
        if not query:
            raise ValueError("'query' is required.")
        variables = args.get("variables")
        if variables is not None and not isinstance(variables, dict):
            raise ValueError("'variables' must be a JSON object.")
        return self.client.execute_graphql(
            query=query,
            variables=variables,
            operation_name=args.get("operation_name"),
            require_auth=True,
            allow_mutations=False,
        )
