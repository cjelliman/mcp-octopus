"""Unit and end-to-end stdio tests for the Octopus Energy MCP server."""

import base64
import http.client
import io
import json
import os
import subprocess
import sys
import threading
import unittest
import urllib.error
from typing import Any, Dict, List, Tuple

from octopus_energy_mcp.client import (
    OctopusAPIError,
    OctopusAuthRequiredError,
    OctopusEnergyClient,
)
from octopus_energy_mcp.constants import UK_GSP_REGIONS, normalize_gsp_region
from octopus_energy_mcp.http_server import create_http_server
from octopus_energy_mcp.server import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    MCPServer,
)


class _FakeHTTPResponse:
    def __init__(self, payload: Any) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _RecordingOpener:
    """Mock urllib opener that records requests and returns canned responses."""

    def __init__(self, routes: Dict[str, Any]) -> None:
        self.routes = routes
        self.calls: List[Tuple[str, Dict[str, str]]] = []

    def __call__(self, request: Any, timeout: float = 20.0) -> _FakeHTTPResponse:
        url = request.full_url
        headers = dict(request.header_items())
        self.calls.append((url, headers))
        for pattern, response in self.routes.items():
            if pattern in url:
                if isinstance(response, Exception):
                    raise response
                return _FakeHTTPResponse(response)
        raise urllib.error.HTTPError(
            url=url,
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b'{"detail": "Not found."}'),
        )


SAMPLE_PRODUCT = {
    "code": "AGILE-24-10-01",
    "full_name": "Agile Octopus October 2024 v1",
    "display_name": "Agile Octopus",
    "description": "Half-hourly variable electricity tariff",
    "is_variable": True,
    "is_green": True,
    "is_tracker": False,
    "available_from": "2024-10-01T00:00:00Z",
    "available_to": None,
    "single_register_electricity_tariffs": {
        "_C": {
            "direct_debit_monthly": {
                "code": "E-1R-AGILE-24-10-01-C",
                "standing_charge_exc_vat": 52.0,
                "standing_charge_inc_vat": 54.6,
            }
        },
        "_H": {
            "direct_debit_monthly": {
                "code": "E-1R-AGILE-24-10-01-H",
                "standing_charge_exc_vat": 55.0,
                "standing_charge_inc_vat": 57.75,
            }
        },
    },
    "single_register_gas_tariffs": {},
}

SAMPLE_AGILE_RATES = {
    "count": 6,
    "next": None,
    "previous": None,
    "results": [
        # Reverse chronological order, matching real Octopus API responses
        {
            "value_exc_vat": 28.0,
            "value_inc_vat": 29.4,
            "valid_from": "2026-06-01T02:30:00Z",
            "valid_to": "2026-06-01T03:00:00Z",
        },
        {
            "value_exc_vat": 10.0,
            "value_inc_vat": 10.5,
            "valid_from": "2026-06-01T02:00:00Z",
            "valid_to": "2026-06-01T02:30:00Z",
        },
        {
            "value_exc_vat": 4.0,
            "value_inc_vat": 4.2,
            "valid_from": "2026-06-01T01:30:00Z",
            "valid_to": "2026-06-01T02:00:00Z",
        },
        {
            "value_exc_vat": -2.0,
            "value_inc_vat": -2.1,
            "valid_from": "2026-06-01T01:00:00Z",
            "valid_to": "2026-06-01T01:30:00Z",
        },
        {
            "value_exc_vat": 8.0,
            "value_inc_vat": 8.4,
            "valid_from": "2026-06-01T00:30:00Z",
            "valid_to": "2026-06-01T01:00:00Z",
        },
        {
            "value_exc_vat": 20.0,
            "value_inc_vat": 21.0,
            "valid_from": "2026-06-01T00:00:00Z",
            "valid_to": "2026-06-01T00:30:00Z",
        },
    ],
}


class TestConstants(unittest.TestCase):
    def test_regions_count_and_normalization(self) -> None:
        self.assertEqual(len(UK_GSP_REGIONS), 14)
        self.assertEqual(normalize_gsp_region("c"), "_C")
        self.assertEqual(normalize_gsp_region("_p"), "_P")
        with self.assertRaises(ValueError):
            normalize_gsp_region("_I")
        with self.assertRaises(ValueError):
            normalize_gsp_region("")


class TestOctopusEnergyClient(unittest.TestCase):
    def test_public_endpoints_do_not_send_auth_header(self) -> None:
        opener = _RecordingOpener(
            {
                "/products/?": {"count": 1, "results": [{"code": "AGILE-24-10-01"}]},
                "/industry/grid-supply-points/": {"count": 1, "results": [{"group_id": "_C"}]},
            }
        )
        client = OctopusEnergyClient(api_key="sk_test_secret", opener=opener)

        products = client.list_products(is_variable=True, is_green=True, brand="OCTOPUS_ENERGY")
        self.assertEqual(products["count"], 1)
        url, headers = opener.calls[0]
        self.assertIn("is_variable=true", url)
        self.assertIn("is_green=true", url)
        self.assertIn("brand=OCTOPUS_ENERGY", url)
        self.assertNotIn("Authorization", headers)

        gsp = client.list_grid_supply_points(postcode="sw1a 1aa")
        self.assertEqual(gsp["results"][0]["group_id"], "_C")
        self.assertIn("postcode=SW1A1AA", opener.calls[1][0])

    def test_authenticated_endpoints_require_and_send_basic_auth(self) -> None:
        opener = _RecordingOpener(
            {"/accounts/A-12345678/": {"number": "A-12345678", "properties": []}}
        )
        unauth_client = OctopusEnergyClient(api_key="", opener=opener)
        with self.assertRaises(OctopusAuthRequiredError):
            unauth_client.get_account("A-12345678")

        auth_client = OctopusEnergyClient(api_key="sk_live_abc", opener=opener)
        acct = auth_client.get_account("A-12345678")
        self.assertEqual(acct["number"], "A-12345678")
        expected_token = base64.b64encode(b"sk_live_abc:").decode("ascii")
        self.assertEqual(opener.calls[0][1]["Authorization"], f"Basic {expected_token}")

    def test_path_traversal_rejected(self) -> None:
        client = OctopusEnergyClient(opener=_RecordingOpener({}))
        with self.assertRaises(ValueError):
            client.get_product("../accounts/A-1")

    def test_http_error_extracts_detail(self) -> None:
        opener = _RecordingOpener({})
        client = OctopusEnergyClient(opener=opener)
        with self.assertRaises(OctopusAPIError) as ctx:
            client.get_product("DOES-NOT-EXIST")
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertIn("Not found.", str(ctx.exception))


class TestMCPToolsAndServer(unittest.TestCase):
    def _make_server(self, api_key: str = "") -> MCPServer:
        opener = _RecordingOpener(
            {
                "/industry/grid-supply-points/?postcode=SW1A1AA": {
                    "count": 1,
                    "results": [{"group_id": "_C"}],
                },
                "/electricity-tariffs/E-1R-AGILE-24-10-01-C/standard-unit-rates/": SAMPLE_AGILE_RATES,
                "/electricity-tariffs/E-1R-AGILE-24-10-01-C/standing-charges/": {
                    "count": 1,
                    "results": [
                        {
                            "value_exc_vat": 52.0,
                            "value_inc_vat": 54.6,
                            "valid_from": "2024-10-01T00:00:00Z",
                            "valid_to": None,
                        }
                    ],
                },
                "/products/AGILE-24-10-01/": SAMPLE_PRODUCT,
                "/products/": {"count": 1, "results": [SAMPLE_PRODUCT]},
            }
        )
        client = OctopusEnergyClient(api_key=api_key, opener=opener)
        return MCPServer(client=client)

    def test_initialize_and_capabilities(self) -> None:
        server = self._make_server()
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
            }
        )
        assert resp is not None
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", resp["result"]["capabilities"])
        self.assertIn("resources", resp["result"]["capabilities"])
        self.assertIn("prompts", resp["result"]["capabilities"])

        # Notification returns None (no response)
        notif = server.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        self.assertIsNone(notif)
        self.assertTrue(server.initialized)

    def test_tools_list_and_get_product_region_filter(self) -> None:
        server = self._make_server()
        listed = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed is not None
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        self.assertIn("list_products", tool_names)
        self.assertIn("get_regional_tariff_summary", tool_names)
        self.assertIn("find_cheapest_agile_windows", tool_names)
        self.assertIn("get_live_telemetry", tool_names)
        self.assertIn("get_account_balance", tool_names)
        self.assertIn("get_account_bills", tool_names)
        self.assertIn("query_graphql", tool_names)
        self.assertEqual(len(tool_names), 16)

        called = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "get_product",
                    "arguments": {"product_code": "AGILE-24-10-01", "gsp_region": "C"},
                },
            }
        )
        assert called is not None
        self.assertFalse(called["result"]["isError"])
        body = json.loads(called["result"]["content"][0]["text"])
        self.assertEqual(list(body["single_register_electricity_tariffs"].keys()), ["_C"])
        self.assertEqual(body["filtered_gsp_region"]["region"], "London")

    def test_get_regional_tariff_summary_by_postcode(self) -> None:
        server = self._make_server()
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "get_regional_tariff_summary",
                    "arguments": {
                        "product_code": "AGILE-24-10-01",
                        "postcode": "SW1A 1AA",
                        "rates_limit": 2,
                    },
                },
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["region"]["group_id"], "_C")
        self.assertEqual(data["electricity"]["tariff_code"], "E-1R-AGILE-24-10-01-C")
        self.assertEqual(len(data["electricity"]["latest_unit_rates"]), 2)
        self.assertEqual(len(data["electricity"]["latest_standing_charges"]), 1)

    def test_find_cheapest_agile_windows(self) -> None:
        server = self._make_server()
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "find_cheapest_agile_windows",
                    "arguments": {
                        "product_code": "AGILE-24-10-01",
                        "postcode": "SW1A 1AA",
                        "duration_hours": 1.0,
                        "top_n": 2,
                    },
                },
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        # Cheapest 1-hour (2-slot) window is 01:00Z-02:00Z: (-2.1 + 4.2) / 2 = 1.05 p/kWh
        best = data["cheapest_windows"][0]
        self.assertEqual(best["valid_from"], "2026-06-01T01:00:00Z")
        self.assertEqual(best["valid_to"], "2026-06-01T02:00:00Z")
        self.assertAlmostEqual(best["average_pence_per_kwh_inc_vat"], 1.05, places=4)
        self.assertEqual(data["overall_stats_pence_per_kwh_inc_vat"]["min"], -2.1)

    def test_missing_api_key_returns_tool_error_result(self) -> None:
        server = self._make_server(api_key="")
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "get_account",
                    "arguments": {"account_number": "A-12345678"},
                },
            }
        )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("OCTOPUS_API_KEY", resp["result"]["content"][0]["text"])

    def test_resources_prompts_and_error_codes(self) -> None:
        server = self._make_server()
        res_list = server.handle_message({"jsonrpc": "2.0", "id": 7, "method": "resources/list"})
        assert res_list is not None
        self.assertEqual(len(res_list["result"]["resources"]), 2)

        res_read = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "resources/read",
                "params": {"uri": "octopus://regions"},
            }
        )
        assert res_read is not None
        regions = json.loads(res_read["result"]["contents"][0]["text"])
        self.assertEqual(len(regions), 14)

        prompt = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "prompts/get",
                "params": {
                    "name": "cheapest_energy_slots",
                    "arguments": {"postcode": "SW1A 1AA", "duration_hours": "3"},
                },
            }
        )
        assert prompt is not None
        self.assertIn("SW1A 1AA", prompt["result"]["messages"][0]["content"]["text"])

        unknown = server.handle_message({"jsonrpc": "2.0", "id": 10, "method": "nope/method"})
        assert unknown is not None
        self.assertEqual(unknown["error"]["code"], METHOD_NOT_FOUND)

        bad_tool = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "nonexistent_tool"},
            }
        )
        assert bad_tool is not None
        self.assertEqual(bad_tool["error"]["code"], INVALID_PARAMS)

        bad_req = server.handle_message({"id": 12})
        assert bad_req is not None
        self.assertEqual(bad_req["error"]["code"], INVALID_REQUEST)

    def test_stdio_stream_parse_error_and_ping(self) -> None:
        server = self._make_server()
        stdin = io.StringIO(
            "{not valid json\n"
            + json.dumps({"jsonrpc": "2.0", "id": "p1", "method": "ping"})
            + "\n"
        )
        stdout = io.StringIO()
        server.run_stdio(stdin=stdin, stdout=stdout)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["error"]["code"], PARSE_ERROR)
        self.assertEqual(lines[1], {"jsonrpc": "2.0", "id": "p1", "result": {}})


class TestSubprocessStdioEndToEnd(unittest.TestCase):
    def test_run_server_py_over_stdio(self) -> None:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        script_path = os.path.join(repo_root, "run_server.py")

        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "resources/read",
                "params": {"uri": "octopus://api-guide"},
            },
        ]
        stdin_payload = "\n".join(json.dumps(m) for m in messages) + "\n"

        proc = subprocess.run(
            [sys.executable, script_path],
            input=stdin_payload,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr: {proc.stderr}")

        responses = [
            json.loads(line)
            for line in proc.stdout.splitlines()
            if line.strip()
        ]
        # 3 requests (the notification produces no output)
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]["id"], 1)
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "octopus-energy-mcp")
        self.assertEqual(responses[1]["id"], 2)
        self.assertEqual(len(responses[1]["result"]["tools"]), 16)
        self.assertEqual(responses[2]["id"], 3)
        self.assertIn("Octopus Energy Public REST & GraphQL API", responses[2]["result"]["contents"][0]["text"])


class _GraphQLRecordingOpener:
    """Mock urllib opener that dispatches GraphQL POST requests by operationName."""

    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: List[Tuple[str, Dict[str, str], Dict[str, Any]]] = []

    def __call__(self, request: Any, timeout: float = 20.0) -> _FakeHTTPResponse:
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        headers = dict(request.header_items())
        self.calls.append((request.full_url, headers, body))
        result = self.handler(request.full_url, headers, body, len(self.calls))
        return _FakeHTTPResponse(result)


class TestGraphQLSupport(unittest.TestCase):
    def _make_graphql_server(
        self,
        api_key: str = "sk_live_testkey",
        expire_first_query: bool = False,
        fail_temporary_url: bool = False,
    ) -> Tuple[MCPServer, _GraphQLRecordingOpener]:
        state = {"token_count": 0, "expired_once": False}

        def handler(url: str, headers: Dict[str, str], body: Dict[str, Any], call_num: int) -> Dict[str, Any]:
            op = body.get("operationName")
            if op == "ObtainKrakenToken":
                state["token_count"] += 1
                return {
                    "data": {
                        "obtainKrakenToken": {
                            "token": f"jwt-token-{state['token_count']}",
                            "refreshToken": "refresh-xyz",
                            "refreshExpiresIn": 86400,
                        }
                    }
                }

            if expire_first_query and not state["expired_once"]:
                state["expired_once"] = True
                return {
                    "errors": [
                        {
                            "message": "Signature has expired",
                            "extensions": {"errorCode": "KT-CT-1124"},
                        }
                    ]
                }

            if op == "GetSmartDevices":
                return {
                    "data": {
                        "account": {
                            "number": "A-12345678",
                            "electricityAgreements": [
                                {
                                    "meterPoint": {
                                        "mpan": "1200012345678",
                                        "meters": [
                                            {
                                                "serialNumber": "ELEC-001",
                                                "smartDevices": [{"deviceId": "FF-00-11-22-33-44-55-66"}],
                                            }
                                        ],
                                    }
                                }
                            ],
                            "gasAgreements": [
                                {
                                    "meterPoint": {
                                        "mprn": "9876543210",
                                        "meters": [
                                            {
                                                "serialNumber": "GAS-001",
                                                "smartDevices": [{"deviceId": "AA-BB-CC-DD-EE-FF-00-11"}],
                                            }
                                        ],
                                    }
                                }
                            ],
                        }
                    }
                }

            if op == "GetSmartMeterTelemetry":
                return {
                    "data": {
                        "smartMeterTelemetry": [
                            {
                                "readAt": "2026-06-01T12:00:00Z",
                                "consumption": "123456.0",
                                "consumptionDelta": "12.5",
                                "demand": "750",
                            },
                            {
                                "readAt": "2026-06-01T12:01:00Z",
                                "consumption": "123469.0",
                                "consumptionDelta": "13.0",
                                "demand": "780",
                            },
                        ]
                    }
                }

            if op == "GetAccountBalance":
                return {
                    "data": {
                        "account": {
                            "number": "A-12345678",
                            "balance": -14250,
                            "status": "ACTIVE",
                            "ledgers": [
                                {"number": "L-1", "balance": -10000, "ledgerType": "UK_ELECTRICITY_LEDGER"},
                                {"number": "L-2", "balance": -4250, "ledgerType": "UK_GAS_LEDGER"},
                            ],
                        }
                    }
                }

            if op == "GetAccountBills":
                if fail_temporary_url:
                    return {"errors": [{"message": "Cannot query field 'temporaryUrl' on type 'BillInterface'."}]}
                return {
                    "data": {
                        "account": {
                            "number": "A-12345678",
                            "bills": {
                                "edges": [
                                    {
                                        "node": {
                                            "__typename": "StatementType",
                                            "id": "bill-1",
                                            "issuedDate": "2026-05-31",
                                            "fromDate": "2026-05-01",
                                            "toDate": "2026-05-31",
                                            "temporaryUrl": "https://example.invalid/bill-1.pdf",
                                        }
                                    }
                                ]
                            },
                        }
                    }
                }

            if op == "GetAccountBillsBasic":
                return {
                    "data": {
                        "account": {
                            "number": "A-12345678",
                            "bills": {
                                "edges": [
                                    {
                                        "node": {
                                            "__typename": "StatementType",
                                            "id": "bill-fallback-1",
                                            "issuedDate": "2026-05-31",
                                            "fromDate": "2026-05-01",
                                            "toDate": "2026-05-31",
                                        }
                                    }
                                ]
                            },
                        }
                    }
                }

            return {"data": {"customField": {"ok": True}}}

        opener = _GraphQLRecordingOpener(handler)
        client = OctopusEnergyClient(api_key=api_key, opener=opener)
        return MCPServer(client=client), opener

    def test_live_telemetry_auto_discovers_home_mini_and_caches_jwt(self) -> None:
        server, opener = self._make_graphql_server()
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 100,
                "method": "tools/call",
                "params": {
                    "name": "get_live_telemetry",
                    "arguments": {
                        "account_number": "A-12345678",
                        "fuel": "electricity",
                        "grouping": "ONE_MINUTE",
                    },
                },
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["device_id"], "FF-00-11-22-33-44-55-66")
        self.assertEqual(data["discovered_device"]["serial_number"], "ELEC-001")
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["readings"][1]["demand"], "780")

        # ObtainKrakenToken called only once across both GraphQL queries (JWT cached)
        ops = [call[2].get("operationName") for call in opener.calls]
        self.assertEqual(ops, ["ObtainKrakenToken", "GetSmartDevices", "GetSmartMeterTelemetry"])
        self.assertEqual(opener.calls[1][1]["Authorization"], "JWT jwt-token-1")
        self.assertEqual(opener.calls[2][1]["Authorization"], "JWT jwt-token-1")

    def test_expired_jwt_triggers_single_refresh_and_retry(self) -> None:
        server, opener = self._make_graphql_server(expire_first_query=True)
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {
                    "name": "get_account_balance",
                    "arguments": {"account_number": "A-12345678"},
                },
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["balance_pence"], -14250)
        self.assertAlmostEqual(data["balance_gbp"], -142.5)
        self.assertEqual(len(data["ledgers"]), 2)

        ops = [call[2].get("operationName") for call in opener.calls]
        self.assertEqual(
            ops,
            ["ObtainKrakenToken", "GetAccountBalance", "ObtainKrakenToken", "GetAccountBalance"],
        )
        self.assertEqual(opener.calls[3][1]["Authorization"], "JWT jwt-token-2")

    def test_account_bills_and_schema_fallback(self) -> None:
        server, _ = self._make_graphql_server(fail_temporary_url=True)
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 102,
                "method": "tools/call",
                "params": {
                    "name": "get_account_bills",
                    "arguments": {"account_number": "A-12345678", "first": 5},
                },
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["bills"][0]["id"], "bill-fallback-1")

    def test_query_graphql_allows_read_and_blocks_mutations(self) -> None:
        server, _ = self._make_graphql_server()

        ok_resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 103,
                "method": "tools/call",
                "params": {
                    "name": "query_graphql",
                    "arguments": {"query": "query { customField { ok } }"},
                },
            }
        )
        assert ok_resp is not None
        self.assertFalse(ok_resp["result"]["isError"])
        self.assertEqual(
            json.loads(ok_resp["result"]["content"][0]["text"]),
            {"customField": {"ok": True}},
        )

        blocked_resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 104,
                "method": "tools/call",
                "params": {
                    "name": "query_graphql",
                    "arguments": {"query": "mutation { updateSomething { ok } }"},
                },
            }
        )
        assert blocked_resp is not None
        self.assertTrue(blocked_resp["result"]["isError"])
        self.assertIn("mutations are not permitted", blocked_resp["result"]["content"][0]["text"])

    def test_graphql_requires_api_key(self) -> None:
        server, _ = self._make_graphql_server(api_key="")
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 105,
                "method": "tools/call",
                "params": {
                    "name": "get_smart_devices",
                    "arguments": {"account_number": "A-12345678"},
                },
            }
        )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("OCTOPUS_API_KEY", resp["result"]["content"][0]["text"])


class TestStreamableHTTPTransport(unittest.TestCase):
    def _start_server(
        self,
        auth_token: str = "test-secret-token-123",
        allow_unauthenticated: bool = False,
        cors_origins: List[str] = None,
    ) -> Tuple[Any, threading.Thread, int]:
        client = OctopusEnergyClient(opener=_RecordingOpener({}))
        mcp = MCPServer(client=client)
        httpd = create_http_server(
            mcp_server=mcp,
            host="127.0.0.1",
            port=0,
            path="/mcp",
            auth_token=auth_token,
            allow_unauthenticated=allow_unauthenticated,
            cors_origins=cors_origins,
            sse_keepalive_seconds=0.1,
        )
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        return httpd, thread, port

    def test_refuses_start_without_auth_token_by_default(self) -> None:
        mcp = MCPServer(client=OctopusEnergyClient(opener=_RecordingOpener({})))
        with self.assertRaises(ValueError):
            create_http_server(mcp_server=mcp, host="127.0.0.1", port=0, auth_token=None)

    def test_auth_health_session_lifecycle_sse_and_delete(self) -> None:
        token = "my-strong-mcp-token"
        httpd, thread, port = self._start_server(
            auth_token=token,
            cors_origins=["https://client.example"],
        )
        try:
            # 1. Unauthenticated health check succeeds
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/health")
            health_resp = conn.getresponse()
            health_body = json.loads(health_resp.read().decode("utf-8"))
            self.assertEqual(health_resp.status, 200)
            self.assertEqual(health_body["status"], "ok")
            self.assertTrue(health_body["auth_enabled"])
            conn.close()

            # 2. Missing auth header rejected with 401
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            init_payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                }
            )
            conn.request(
                "POST",
                "/mcp",
                body=init_payload,
                headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            )
            unauth_resp = conn.getresponse()
            unauth_resp.read()
            self.assertEqual(unauth_resp.status, 401)
            self.assertIn("Bearer", unauth_resp.getheader("WWW-Authenticate", ""))
            conn.close()

            # 3. Wrong Bearer token rejected with 401
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/mcp",
                body=init_payload,
                headers={
                    "Authorization": "Bearer wrong-token",
                    "Content-Type": "application/json",
                },
            )
            bad_resp = conn.getresponse()
            bad_resp.read()
            self.assertEqual(bad_resp.status, 401)
            conn.close()

            # 4. Valid Bearer token initialize creates session and sets headers
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/mcp",
                body=init_payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Origin": "https://client.example",
                },
            )
            init_resp = conn.getresponse()
            init_body = json.loads(init_resp.read().decode("utf-8"))
            self.assertEqual(init_resp.status, 200)
            session_id = init_resp.getheader("Mcp-Session-Id")
            self.assertTrue(session_id)
            self.assertEqual(init_resp.getheader("MCP-Protocol-Version"), "2025-06-18")
            self.assertEqual(init_resp.getheader("Access-Control-Allow-Origin"), "https://client.example")
            self.assertEqual(init_body["result"]["protocolVersion"], "2025-06-18")
            conn.close()

            # 5. Notification returns 202 Accepted
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/mcp",
                body=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Mcp-Session-Id": session_id,
                },
            )
            notif_resp = conn.getresponse()
            self.assertEqual(notif_resp.status, 202)
            self.assertEqual(notif_resp.read(), b"")
            conn.close()

            # 6. POST with Accept: text/event-stream returns SSE-formatted JSON-RPC
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/mcp",
                body=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                headers={
                    "X-API-Key": token,
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                    "Mcp-Session-Id": session_id,
                },
            )
            sse_post = conn.getresponse()
            sse_raw = sse_post.read().decode("utf-8")
            self.assertEqual(sse_post.status, 200)
            self.assertIn("text/event-stream", sse_post.getheader("Content-Type", ""))
            self.assertIn("event: message\n", sse_raw)
            data_line = [ln for ln in sse_raw.splitlines() if ln.startswith("data: ")][0]
            sse_msg = json.loads(data_line[len("data: "):])
            self.assertEqual(sse_msg["id"], 2)
            self.assertGreaterEqual(len(sse_msg["result"]["tools"]), 10)
            conn.close()

            # 7. GET /mcp opens SSE stream and closes when DELETE /mcp terminates the session
            sse_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            sse_conn.request(
                "GET",
                "/mcp",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                    "Mcp-Session-Id": session_id,
                },
            )
            sse_get = sse_conn.getresponse()
            self.assertEqual(sse_get.status, 200)
            first_line = sse_get.fp.readline().decode("utf-8")
            self.assertEqual(first_line, ": connected\n")

            del_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            del_conn.request(
                "DELETE",
                "/mcp",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Mcp-Session-Id": session_id,
                },
            )
            del_resp = del_conn.getresponse()
            del_resp.read()
            self.assertEqual(del_resp.status, 204)
            del_conn.close()

            # SSE stream should close cleanly after DELETE
            sse_get.read()
            sse_conn.close()

            # 8. Terminated session returns 404 on subsequent POST
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/mcp",
                body=json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Mcp-Session-Id": session_id,
                },
            )
            expired_resp = conn.getresponse()
            expired_resp.read()
            self.assertEqual(expired_resp.status, 404)
            conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def test_chunked_post_and_cors_options(self) -> None:
        token = "chunk-token"
        httpd, thread, port = self._start_server(auth_token=token, cors_origins=["*"])
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("OPTIONS", "/mcp", headers={"Origin": "https://any.example"})
            opt = conn.getresponse()
            opt.read()
            self.assertEqual(opt.status, 204)
            self.assertEqual(opt.getheader("Access-Control-Allow-Origin"), "*")
            conn.close()

            body = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}).encode("utf-8")
            chunked_payload = f"{len(body):x}\r\n".encode("ascii") + body + b"\r\n0\r\n\r\n"
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.putrequest("POST", "/mcp")
            conn.putheader("Authorization", f"Bearer {token}")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            conn.send(chunked_payload)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual(data, {"jsonrpc": "2.0", "id": 9, "result": {}})
            conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
