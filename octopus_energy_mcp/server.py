"""Spec-compliant Model Context Protocol (MCP) JSON-RPC 2.0 server over stdio."""

import json
import logging
import sys
from typing import Any, Dict, Optional, TextIO

from . import SERVER_NAME, __version__
from .client import OctopusAPIError, OctopusEnergyClient
from .constants import DEFAULT_MCP_PROTOCOL_VERSION, SUPPORTED_MCP_PROTOCOL_VERSIONS
from .prompts import get_prompt, list_prompts
from .resources import list_resources, read_resource
from .tools import ToolRegistry

logger = logging.getLogger(SERVER_NAME)

# Standard JSON-RPC 2.0 error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

SERVER_INSTRUCTIONS = (
    "Access Octopus Energy UK public REST APIs (products, regional tariffs, "
    "electricity & gas unit rates, standing charges, cheapest Agile half-hourly "
    "windows, and UK postcode-to-GSP lookups) with no API key required. "
    "When OCTOPUS_API_KEY is configured, also supports authenticated REST "
    "account/meter/consumption endpoints and Kraken GraphQL endpoints for live "
    "Octopus Home Mini telemetry, smart device discovery, account balances, bills, "
    "and custom read-only GraphQL queries."
)


class MCPServer:
    """MCP JSON-RPC 2.0 request processor and stdio transport loop."""

    def __init__(self, client: Optional[OctopusEnergyClient] = None) -> None:
        self.client = client or OctopusEnergyClient()
        self.tools = ToolRegistry(self.client)
        self.initialized = False

    def handle_message(self, message: Any) -> Optional[Dict[str, Any]]:
        """Process a single parsed JSON-RPC message and return a response dict (or None for notifications)."""
        if not isinstance(message, dict):
            return self._error_response(None, INVALID_REQUEST, "JSON-RPC message must be an object.")

        has_id = "id" in message
        msg_id = message.get("id")
        method = message.get("method")
        params = message.get("params")

        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            if not has_id:
                return None
            return self._error_response(
                msg_id,
                INVALID_REQUEST,
                "Invalid JSON-RPC 2.0 request: missing 'jsonrpc': '2.0' or string 'method'.",
            )

        # Notifications (messages without an 'id') never receive a JSON-RPC response.
        if not has_id:
            if method == "notifications/initialized":
                self.initialized = True
                logger.debug("Client completed MCP initialization handshake.")
            elif method.startswith("notifications/"):
                logger.debug("Ignored notification: %s", method)
            return None

        if params is not None and not isinstance(params, dict):
            return self._error_response(
                msg_id,
                INVALID_PARAMS,
                "'params' must be a JSON object when provided.",
            )
        params_dict: Dict[str, Any] = params or {}

        try:
            result = self._dispatch_request(method, params_dict)
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except _RPCError as exc:
            return self._error_response(msg_id, exc.code, exc.message, exc.data)
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.exception("Unhandled error while handling method '%s'", method)
            return self._error_response(
                msg_id,
                INTERNAL_ERROR,
                f"Internal server error: {exc}",
            )

    def _dispatch_request(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if method == "initialize":
            return self._handle_initialize(params)
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tools.list_tools()}
        if method == "tools/call":
            return self._handle_tools_call(params)
        if method == "resources/list":
            return {"resources": list_resources()}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "resources/read":
            return self._handle_resources_read(params)
        if method == "prompts/list":
            return {"prompts": list_prompts()}
        if method == "prompts/get":
            return self._handle_prompts_get(params)
        raise _RPCError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _handle_initialize(self, params: Dict[str, Any]) -> Dict[str, Any]:
        requested = params.get("protocolVersion")
        if isinstance(requested, str) and requested in SUPPORTED_MCP_PROTOCOL_VERSIONS:
            protocol_version = requested
        else:
            protocol_version = DEFAULT_MCP_PROTOCOL_VERSION

        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {
                "name": SERVER_NAME,
                "version": __version__,
            },
            "instructions": SERVER_INSTRUCTIONS,
        }

    def _handle_tools_call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _RPCError(INVALID_PARAMS, "tools/call requires a non-empty string 'name'.")
        if not self.tools.has_tool(name):
            raise _RPCError(INVALID_PARAMS, f"Unknown tool: {name}")

        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            raise _RPCError(INVALID_PARAMS, "tools/call 'arguments' must be an object.")

        try:
            payload = self.tools.call_tool(name, arguments or {})
            text = (
                payload
                if isinstance(payload, str)
                else json.dumps(payload, indent=2, ensure_ascii=False)
            )
            return {
                "content": [{"type": "text", "text": text}],
                "isError": False,
            }
        except (ValueError, OctopusAPIError) as exc:
            return {
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            }

    def _handle_resources_read(self, params: Dict[str, Any]) -> Dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise _RPCError(INVALID_PARAMS, "resources/read requires a string 'uri'.")
        try:
            return read_resource(uri)
        except KeyError as exc:
            raise _RPCError(INVALID_PARAMS, str(exc)) from exc

    def _handle_prompts_get(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _RPCError(INVALID_PARAMS, "prompts/get requires a string 'name'.")
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            raise _RPCError(INVALID_PARAMS, "prompts/get 'arguments' must be an object.")
        try:
            return get_prompt(name, arguments)
        except (KeyError, ValueError) as exc:
            raise _RPCError(INVALID_PARAMS, str(exc)) from exc

    @staticmethod
    def _error_response(
        msg_id: Any,
        code: int,
        message: str,
        data: Optional[Any] = None,
    ) -> Dict[str, Any]:
        error_obj: Dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error_obj["data"] = data
        return {"jsonrpc": "2.0", "id": msg_id, "error": error_obj}

    def run_stdio(
        self,
        stdin: Optional[TextIO] = None,
        stdout: Optional[TextIO] = None,
    ) -> None:
        """Read newline-delimited JSON-RPC messages from stdin and write responses to stdout."""
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout

        logger.info(
            "Starting %s v%s over stdio (base_url=%s, api_key_configured=%s)",
            SERVER_NAME,
            __version__,
            self.client.base_url,
            self.client.has_api_key,
        )

        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue

            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as exc:
                response = self._error_response(None, PARSE_ERROR, f"Parse error: {exc}")
                self._write_response(out_stream, response)
                continue

            response = self.handle_message(parsed)
            if response is not None:
                self._write_response(out_stream, response)

        logger.info("stdin closed; shutting down %s.", SERVER_NAME)

    @staticmethod
    def _write_response(out_stream: TextIO, payload: Dict[str, Any]) -> None:
        # MCP stdio requires single-line JSON messages delimited by '\n' with no embedded newlines.
        serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        out_stream.write(serialized + "\n")
        out_stream.flush()


class _RPCError(Exception):
    def __init__(self, code: int, message: str, data: Optional[Any] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
