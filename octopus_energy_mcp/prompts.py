"""MCP prompt templates for common Octopus Energy workflows."""

from typing import Any, Dict, List, Optional

PROMPTS: List[Dict[str, Any]] = [
    {
        "name": "cheapest_energy_slots",
        "description": (
            "Find the cheapest upcoming half-hourly Agile Octopus electricity windows "
            "for a UK postcode and desired duration."
        ),
        "arguments": [
            {
                "name": "postcode",
                "description": "UK postcode (e.g. 'SW1A 1AA').",
                "required": True,
            },
            {
                "name": "duration_hours",
                "description": "Contiguous window length in hours (default '2').",
                "required": False,
            },
        ],
    },
    {
        "name": "compare_tariffs_for_postcode",
        "description": (
            "List currently available domestic Octopus Energy products and compare "
            "electricity & gas rates for a UK postcode."
        ),
        "arguments": [
            {
                "name": "postcode",
                "description": "UK postcode (e.g. 'SW1A 1AA').",
                "required": True,
            },
        ],
    },
    {
        "name": "live_energy_and_account_summary",
        "description": (
            "Check live Octopus Home Mini power draw, account balance, and recent bills "
            "(requires OCTOPUS_API_KEY)."
        ),
        "arguments": [
            {
                "name": "account_number",
                "description": "Optional Octopus account number (defaults to OCTOPUS_ACCOUNT_NUMBER).",
                "required": False,
            },
        ],
    },
]


def list_prompts() -> List[Dict[str, Any]]:
    return PROMPTS


def get_prompt(name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    args = arguments or {}
    if name == "cheapest_energy_slots":
        postcode = args.get("postcode")
        if not postcode:
            raise ValueError("Missing required prompt argument: 'postcode'")
        duration = args.get("duration_hours", "2")
        return {
            "description": f"Find cheapest {duration}-hour Agile Octopus slots for {postcode}",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Find the cheapest {duration}-hour contiguous electricity windows on "
                            f"the current Agile Octopus tariff for UK postcode {postcode}. "
                            "First call list_products(is_variable=true, is_business=false) to "
                            "identify the latest active Agile Octopus product code, then call "
                            "find_cheapest_agile_windows with that product_code, postcode="
                            f"'{postcode}', and duration_hours={duration}. Present the top windows "
                            "in local UK time with average pence/kWh (inc. VAT)."
                        ),
                    },
                }
            ],
        }
    if name == "compare_tariffs_for_postcode":
        postcode = args.get("postcode")
        if not postcode:
            raise ValueError("Missing required prompt argument: 'postcode'")
        return {
            "description": f"Compare available Octopus Energy tariffs for {postcode}",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Look up the UK Grid Supply Point for postcode {postcode} using "
                            "get_grid_supply_point, list currently available domestic Octopus "
                            "Energy products with list_products(is_business=false, "
                            "brand='OCTOPUS_ENERGY'), and call get_regional_tariff_summary for "
                            "the main variable, fixed, and smart tariffs (e.g., Flexible, Fixed, "
                            "Agile, Tracker). Summarize electricity and gas unit rates (p/kWh) "
                            "and standing charges (p/day) in a clear comparison table."
                        ),
                    },
                }
            ],
        }
    if name == "live_energy_and_account_summary":
        acct = args.get("account_number")
        acct_clause = f" for account {acct}" if acct else ""
        return {
            "description": f"Live Home Mini demand, balance, and recent bills{acct_clause}",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Give me a concise Octopus Energy account overview{acct_clause}: "
                            "1) Call get_account_balance to show my current balance in GBP and ledgers, "
                            "2) Call get_account_bills(first=3) to list my 3 most recent bills, and "
                            "3) Call get_live_telemetry(fuel='electricity', grouping='ONE_MINUTE') to "
                            "report my latest live power demand in Watts (and kW) from my Home Mini."
                        ),
                    },
                }
            ],
        }
    raise KeyError(f"Unknown prompt: {name}")
