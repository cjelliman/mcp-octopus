"""Zero-dependency MCP Streamable HTTP transport with Bearer token authentication.

Implements the Model Context Protocol (MCP) Streamable HTTP transport
(2025-03-26 / 2025-06-18) using Python's standard library ThreadingHTTPServer:
- POST /mcp   : JSON-RPC 2.0 requests, notifications (202 Accepted), batches,
                and optional SSE response streaming when requested via Accept.
- GET /mcp    : Server-Sent Events (SSE) stream with keep-alives.
- DELETE /mcp : Session termination by Mcp-Session-Id.
- GET /health : Unauthenticated health check for Docker/reverse proxies.
"""

import hmac
import json
import logging
import secrets
import signal
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import SERVER_NAME, __version__
from .constants import DEFAULT_MCP_PROTOCOL_VERSION, SUPPORTED_MCP_PROTOCOL_VERSIONS
from .server import INVALID_REQUEST, PARSE_ERROR, MCPServer

logger = logging.getLogger(SERVER_NAME)

MAX_REQUEST_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB
SESSION_IDLE_TTL_SECONDS = 24 * 60 * 60  # 24 hours
MAX_SESSIONS = 1000
DEFAULT_SSE_KEEPALIVE_SECONDS = 25.0


@dataclass
class _Session:
    session_id: str
    protocol_version: str
    created_at: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)
    sse_close_events: Set[threading.Event] = field(default_factory=set)


class SessionStore:
    """Thread-safe in-memory MCP session registry."""

    def __init__(
        self,
        ttl_seconds: float = SESSION_IDLE_TTL_SECONDS,
        max_sessions: int = MAX_SESSIONS,
    ) -> None:
        self._ttl = ttl_seconds
        self._max_sessions = max_sessions
        self._lock = threading.Lock()
        self._sessions: Dict[str, _Session] = {}

    def create(self, protocol_version: str = DEFAULT_MCP_PROTOCOL_VERSION) -> _Session:
        with self._lock:
            self._prune_locked()
            if len(self._sessions) >= self._max_sessions:
                oldest_id = min(
                    self._sessions.values(), key=lambda s: s.last_seen
                ).session_id
                self._terminate_locked(oldest_id)

            session_id = secrets.token_urlsafe(32)
            session = _Session(session_id=session_id, protocol_version=protocol_version)
            self._sessions[session_id] = session
            return session

    def get(self, session_id: str) -> Optional[_Session]:
        with self._lock:
            self._prune_locked()
            session = self._sessions.get(session_id)
            if session is not None:
                session.last_seen = time.monotonic()
            return session

    def register_sse(self, session_id: Optional[str]) -> threading.Event:
        close_event = threading.Event()
        if not session_id:
            return close_event
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                session.sse_close_events.add(close_event)
        return close_event

    def unregister_sse(self, session_id: Optional[str], close_event: threading.Event) -> None:
        if not session_id:
            return
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                session.sse_close_events.discard(close_event)

    def terminate(self, session_id: str) -> bool:
        with self._lock:
            return self._terminate_locked(session_id)

    def close_all(self) -> None:
        with self._lock:
            for session in self._sessions.values():
                for evt in session.sse_close_events:
                    evt.set()
            self._sessions.clear()

    def _terminate_locked(self, session_id: str) -> bool:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        for evt in session.sse_close_events:
            evt.set()
        return True

    def _prune_locked(self) -> None:
        cutoff = time.monotonic() - self._ttl
        expired = [sid for sid, s in self._sessions.items() if s.last_seen < cutoff]
        for sid in expired:
            self._terminate_locked(sid)


def _normalize_path(path: str) -> str:
    cleaned = "/" + path.strip("/")
    return cleaned if cleaned != "/" else "/mcp"


def _parse_accept_header(accept_header: Optional[str]) -> Tuple[bool, bool]:
    """Return (accepts_json, accepts_sse) from an HTTP Accept header."""
    if not accept_header or not accept_header.strip():
        return True, False
    accepts_json = False
    accepts_sse = False
    for raw_part in accept_header.split(","):
        media = raw_part.split(";", 1)[0].strip().lower()
        if media in ("application/json", "*/*", "application/*"):
            accepts_json = True
        if media in ("text/event-stream", "*/*", "text/*"):
            accepts_sse = True
    return accepts_json, accepts_sse


class MCPHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying MCP server state, auth config, and sessions."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: Tuple[str, int],
        mcp_server: MCPServer,
        mcp_path: str = "/mcp",
        auth_token: Optional[str] = None,
        allow_unauthenticated: bool = False,
        cors_origins: Optional[Sequence[str]] = None,
        sse_keepalive_seconds: float = DEFAULT_SSE_KEEPALIVE_SECONDS,
    ) -> None:
        cleaned_token = (auth_token or "").strip() or None
        if not cleaned_token and not allow_unauthenticated:
            raise ValueError(
                "Refusing to start Streamable HTTP transport without authentication. "
                "Set MCP_AUTH_TOKEN (recommended) or pass --allow-unauthenticated / "
                "MCP_ALLOW_UNAUTHENTICATED=true to explicitly disable inbound auth."
            )

        self.mcp_server = mcp_server
        self.mcp_path = _normalize_path(mcp_path)
        self.auth_token = cleaned_token
        self.cors_origins = [o.strip() for o in (cors_origins or []) if o.strip()]
        self.sse_keepalive_seconds = float(sse_keepalive_seconds)
        self.sessions = SessionStore()
        self.shutdown_event = threading.Event()
        super().__init__(server_address, _MCPRequestHandler)

    def shutdown(self) -> None:
        self.shutdown_event.set()
        self.sessions.close_all()
        super().shutdown()


class _MCPRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # Typed reference to the owning MCPHTTPServer
    server: MCPHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        logger.info("%s - %s", self.address_string(), format % args)

    def _clean_request_path(self) -> str:
        parsed = urllib.parse.urlsplit(self.path)
        return parsed.path.rstrip("/") or "/"

    def _is_mcp_path(self) -> bool:
        return self._clean_request_path() == self.server.mcp_path

    def _is_health_path(self) -> bool:
        return self._clean_request_path() == "/health"

    def _cors_headers(self) -> List[Tuple[str, str]]:
        origins = self.server.cors_origins
        if not origins:
            return []
        req_origin = self.headers.get("Origin", "").strip()
        if "*" in origins:
            allow_origin = "*"
        elif req_origin and req_origin in origins:
            allow_origin = req_origin
        else:
            return []
        headers = [
            ("Access-Control-Allow-Origin", allow_origin),
            ("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS"),
            (
                "Access-Control-Allow-Headers",
                "Authorization, Content-Type, Accept, Mcp-Session-Id, "
                "MCP-Protocol-Version, Last-Event-ID, X-API-Key",
            ),
            ("Access-Control-Expose-Headers", "Mcp-Session-Id, MCP-Protocol-Version"),
        ]
        if allow_origin != "*":
            headers.append(("Vary", "Origin"))
        return headers

    def _send_extra_headers(self, extra: Optional[List[Tuple[str, str]]] = None) -> None:
        for key, value in self._cors_headers():
            self.send_header(key, value)
        for key, value in extra or []:
            self.send_header(key, value)

    def _send_json(
        self,
        status: int,
        payload: Any,
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._send_extra_headers(extra_headers)
        self.end_headers()
        self.wfile.write(body)

    def _send_empty(
        self,
        status: int,
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self._send_extra_headers(extra_headers)
        self.end_headers()

    def _extract_auth_token(self) -> Optional[str]:
        auth_header = self.headers.get("Authorization", "").strip()
        if auth_header:
            parts = auth_header.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                return parts[1].strip()
        api_key = self.headers.get("X-API-Key", "").strip()
        if api_key:
            return api_key
        return None

    def _check_auth(self) -> bool:
        expected = self.server.auth_token
        if not expected:
            return True
        provided = self._extract_auth_token()
        if provided and hmac.compare_digest(provided, expected):
            return True
        self._send_json(
            HTTPStatus.UNAUTHORIZED,
            {
                "error": "unauthorized",
                "message": "Valid Authorization: Bearer <token> header required.",
            },
            extra_headers=[("WWW-Authenticate", f'Bearer realm="{SERVER_NAME}"')],
        )
        return False

    def _negotiate_protocol_header(self, session: Optional[_Session] = None) -> str:
        if session is not None:
            return session.protocol_version
        req_ver = self.headers.get("MCP-Protocol-Version", "").strip()
        if req_ver in SUPPORTED_MCP_PROTOCOL_VERSIONS:
            return req_ver
        return DEFAULT_MCP_PROTOCOL_VERSION

    def do_OPTIONS(self) -> None:
        if not (self._is_mcp_path() or self._is_health_path()):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        self._send_empty(
            HTTPStatus.NO_CONTENT,
            extra_headers=[("Allow", "GET, POST, DELETE, OPTIONS")],
        )

    def do_GET(self) -> None:
        if self._is_health_path():
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "server": SERVER_NAME,
                    "version": __version__,
                    "transport": "streamable-http",
                    "endpoint": self.server.mcp_path,
                    "auth_enabled": bool(self.server.auth_token),
                },
            )
            return

        if not self._is_mcp_path():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        if not self._check_auth():
            return

        _, accepts_sse = _parse_accept_header(self.headers.get("Accept"))
        if not accepts_sse:
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {"error": "GET /mcp requires Accept: text/event-stream"},
                extra_headers=[("Allow", "GET, POST, DELETE, OPTIONS")],
            )
            return

        session_id = self.headers.get("Mcp-Session-Id", "").strip() or None
        session: Optional[_Session] = None
        if session_id is not None:
            session = self.server.sessions.get(session_id)
            if session is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "Unknown or expired Mcp-Session-Id."},
                )
                return

        close_event = self.server.sessions.register_sse(session_id)
        # SSE response has no Content-Length; close TCP connection when stream ends
        # so clients receive clean EOF on session termination or server shutdown.
        self.close_connection = True
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            extra: List[Tuple[str, str]] = [
                ("MCP-Protocol-Version", self._negotiate_protocol_header(session))
            ]
            if session_id:
                extra.append(("Mcp-Session-Id", session_id))
            self._send_extra_headers(extra)
            self.end_headers()

            # Initial SSE comment confirms the stream is open immediately.
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()

            interval = max(0.05, self.server.sse_keepalive_seconds)
            while not self.server.shutdown_event.is_set() and not close_event.is_set():
                # Wait in small slices if shutdown_event fires separately.
                deadline = time.monotonic() + interval
                while time.monotonic() < deadline:
                    if self.server.shutdown_event.is_set() or close_event.is_set():
                        return
                    remaining = deadline - time.monotonic()
                    close_event.wait(timeout=min(0.25, max(0.0, remaining)))
                if self.server.shutdown_event.is_set() or close_event.is_set():
                    return
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            logger.debug("SSE client disconnected from %s", self.server.mcp_path)
        finally:
            self.server.sessions.unregister_sse(session_id, close_event)

    def do_DELETE(self) -> None:
        if not self._is_mcp_path():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        if not self._check_auth():
            return

        session_id = self.headers.get("Mcp-Session-Id", "").strip()
        if not session_id:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Missing Mcp-Session-Id header."},
            )
            return

        if not self.server.sessions.terminate(session_id):
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "Unknown or expired Mcp-Session-Id."},
            )
            return

        self._send_empty(HTTPStatus.NO_CONTENT)

    def do_POST(self) -> None:
        if not self._is_mcp_path():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        if not self._check_auth():
            return

        accepts_json, accepts_sse = _parse_accept_header(self.headers.get("Accept"))
        if not accepts_json and not accepts_sse:
            self._send_json(
                HTTPStatus.NOT_ACCEPTABLE,
                {"error": "Client must accept application/json or text/event-stream."},
            )
            return

        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower()
        if "chunked" in transfer_encoding:
            raw_body = self._read_chunked_body()
            if raw_body is None:
                return
        else:
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                self._send_json(
                    HTTPStatus.LENGTH_REQUIRED,
                    self.server.mcp_server._error_response(
                        None, INVALID_REQUEST, "Missing Content-Length header."
                    ),
                )
                return

            try:
                content_length = int(raw_length)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    self.server.mcp_server._error_response(
                        None, INVALID_REQUEST, "Invalid Content-Length header."
                    ),
                )
                return

            if content_length < 0 or content_length > MAX_REQUEST_BODY_BYTES:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    self.server.mcp_server._error_response(
                        None,
                        INVALID_REQUEST,
                        f"Request body exceeds maximum allowed size ({MAX_REQUEST_BODY_BYTES} bytes).",
                    ),
                )
                return

            raw_body = self.rfile.read(content_length)
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                self.server.mcp_server._error_response(
                    None, PARSE_ERROR, f"Parse error: {exc}"
                ),
            )
            return

        is_batch = isinstance(parsed, list)
        if is_batch:
            if not parsed:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    self.server.mcp_server._error_response(
                        None, INVALID_REQUEST, "JSON-RPC batch cannot be empty."
                    ),
                )
                return
            messages = parsed
        else:
            messages = [parsed]

        contains_initialize = any(
            isinstance(m, dict) and m.get("method") == "initialize" and "id" in m
            for m in messages
        )

        incoming_session_id = self.headers.get("Mcp-Session-Id", "").strip() or None
        session: Optional[_Session] = None
        if incoming_session_id and not contains_initialize:
            session = self.server.sessions.get(incoming_session_id)
            if session is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    self.server.mcp_server._error_response(
                        None,
                        -32001,
                        "Unknown or expired Mcp-Session-Id. Please re-initialize.",
                    ),
                )
                return

        responses: List[Dict[str, Any]] = []
        created_session: Optional[_Session] = None

        for msg in messages:
            resp = self.server.mcp_server.handle_message(msg)
            if resp is not None:
                responses.append(resp)
                if (
                    isinstance(msg, dict)
                    and msg.get("method") == "initialize"
                    and "result" in resp
                    and created_session is None
                ):
                    negotiated = str(
                        resp["result"].get("protocolVersion") or DEFAULT_MCP_PROTOCOL_VERSION
                    )
                    created_session = self.server.sessions.create(protocol_version=negotiated)

        active_session = created_session or session
        extra_headers: List[Tuple[str, str]] = [
            ("MCP-Protocol-Version", self._negotiate_protocol_header(active_session))
        ]
        if created_session is not None:
            extra_headers.append(("Mcp-Session-Id", created_session.session_id))
        elif incoming_session_id and session is not None:
            extra_headers.append(("Mcp-Session-Id", incoming_session_id))

        if not responses:
            self._send_empty(HTTPStatus.ACCEPTED, extra_headers=extra_headers)
            return

        # Stream as SSE when the client explicitly asks for text/event-stream without JSON.
        if accepts_sse and not accepts_json:
            self._send_sse_messages(responses, extra_headers=extra_headers)
            return

        payload: Any = responses if is_batch else responses[0]
        self._send_json(HTTPStatus.OK, payload, extra_headers=extra_headers)

    def _read_chunked_body(self) -> Optional[bytes]:
        chunks: List[bytes] = []
        total = 0
        while True:
            size_line = self.rfile.readline(64)
            if not size_line:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    self.server.mcp_server._error_response(
                        None, INVALID_REQUEST, "Malformed chunked request body."
                    ),
                )
                return None
            size_token = size_line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_token, 16)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    self.server.mcp_server._error_response(
                        None, INVALID_REQUEST, "Invalid chunk size in chunked request."
                    ),
                )
                return None
            if chunk_size < 0 or total + chunk_size > MAX_REQUEST_BODY_BYTES:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    self.server.mcp_server._error_response(
                        None,
                        INVALID_REQUEST,
                        f"Request body exceeds maximum allowed size ({MAX_REQUEST_BODY_BYTES} bytes).",
                    ),
                )
                return None
            if chunk_size == 0:
                # Consume trailing CRLF / trailer headers
                while True:
                    trailer = self.rfile.readline(1024)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            chunk = self.rfile.read(chunk_size)
            chunks.append(chunk)
            total += len(chunk)
            # Consume chunk terminator CRLF
            self.rfile.readline(2)
        return b"".join(chunks)

    def _send_sse_messages(
        self,
        messages: List[Dict[str, Any]],
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        chunks = []
        for msg in messages:
            serialized = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)
            chunks.append(f"event: message\ndata: {serialized}\n\n".encode("utf-8"))
        body = b"".join(chunks)

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self._send_extra_headers(extra_headers)
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()


def create_http_server(
    mcp_server: MCPServer,
    host: str = "127.0.0.1",
    port: int = 8000,
    path: str = "/mcp",
    auth_token: Optional[str] = None,
    allow_unauthenticated: bool = False,
    cors_origins: Optional[Sequence[str]] = None,
    sse_keepalive_seconds: float = DEFAULT_SSE_KEEPALIVE_SECONDS,
) -> MCPHTTPServer:
    """Create and bind an MCPHTTPServer ready to serve Streamable HTTP requests."""
    return MCPHTTPServer(
        server_address=(host, int(port)),
        mcp_server=mcp_server,
        mcp_path=path,
        auth_token=auth_token,
        allow_unauthenticated=allow_unauthenticated,
        cors_origins=cors_origins,
        sse_keepalive_seconds=sse_keepalive_seconds,
    )


def run_streamable_http(
    mcp_server: MCPServer,
    host: str = "127.0.0.1",
    port: int = 8000,
    path: str = "/mcp",
    auth_token: Optional[str] = None,
    allow_unauthenticated: bool = False,
    cors_origins: Optional[Sequence[str]] = None,
    sse_keepalive_seconds: float = DEFAULT_SSE_KEEPALIVE_SECONDS,
) -> None:
    """Run the MCP server over Streamable HTTP until interrupted."""
    httpd = create_http_server(
        mcp_server=mcp_server,
        host=host,
        port=port,
        path=path,
        auth_token=auth_token,
        allow_unauthenticated=allow_unauthenticated,
        cors_origins=cors_origins,
        sse_keepalive_seconds=sse_keepalive_seconds,
    )
    actual_host, actual_port = httpd.server_address[:2]
    logger.info(
        "Starting %s v%s over Streamable HTTP on http://%s:%s%s "
        "(auth_enabled=%s, api_key_configured=%s)",
        SERVER_NAME,
        __version__,
        actual_host,
        actual_port,
        httpd.mcp_path,
        bool(httpd.auth_token),
        mcp_server.client.has_api_key,
    )
    def _handle_sigterm(signum: int, frame: Any) -> None:
        logger.info("Received signal %s; shutting down %s.", signum, SERVER_NAME)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        try:
            signal.signal(signal.SIGTERM, _handle_sigterm)
        except (ValueError, OSError):
            pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Interrupted; shutting down %s.", SERVER_NAME)
    finally:
        httpd.shutdown_event.set()
        httpd.sessions.close_all()
        httpd.server_close()
