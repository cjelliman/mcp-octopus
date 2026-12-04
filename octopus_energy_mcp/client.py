"""HTTP client for the Octopus Energy public REST API (stdlib-only)."""

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from . import SERVER_NAME, __version__
from .constants import (
    CONSUMPTION_GROUP_BY_VALUES,
    DEFAULT_BASE_URL,
    DEFAULT_GRAPHQL_URL,
    DEFAULT_TIMEOUT_SECONDS,
    ELECTRICITY_RATE_TYPES,
    GAS_RATE_TYPES,
    KRAKEN_TOKEN_TTL_SECONDS,
    TELEMETRY_GROUPINGS,
)

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MUTATION_RE = re.compile(r"(^|[\s{])mutation\b", re.IGNORECASE)

_OBTAIN_KRAKEN_TOKEN_MUTATION = """
mutation ObtainKrakenToken($apiKey: String!) {
  obtainKrakenToken(input: { APIKey: $apiKey }) {
    token
    refreshToken
    refreshExpiresIn
  }
}
""".strip()

_SMART_DEVICES_QUERY = """
query GetSmartDevices($accountNumber: String!) {
  account(accountNumber: $accountNumber) {
    number
    electricityAgreements(active: true) {
      meterPoint {
        mpan
        meters(includeInactive: false) {
          serialNumber
          smartDevices {
            deviceId
          }
        }
      }
    }
    gasAgreements(active: true) {
      meterPoint {
        mprn
        meters(includeInactive: false) {
          serialNumber
          smartDevices {
            deviceId
          }
        }
      }
    }
  }
}
""".strip()

_SMART_METER_TELEMETRY_QUERY = """
query GetSmartMeterTelemetry(
  $deviceId: String!
  $start: DateTime
  $end: DateTime
  $grouping: TelemetryGrouping
) {
  smartMeterTelemetry(
    deviceId: $deviceId
    start: $start
    end: $end
    grouping: $grouping
  ) {
    readAt
    consumption
    consumptionDelta
    demand
  }
}
""".strip()

_ACCOUNT_BALANCE_QUERY = """
query GetAccountBalance($accountNumber: String!) {
  account(accountNumber: $accountNumber) {
    number
    balance
    status
    ledgers {
      number
      balance
      ledgerType
    }
  }
}
""".strip()

_ACCOUNT_BILLS_QUERY = """
query GetAccountBills($accountNumber: String!, $first: Int!) {
  account(accountNumber: $accountNumber) {
    number
    bills(first: $first) {
      edges {
        node {
          __typename
          id
          issuedDate
          fromDate
          toDate
          temporaryUrl
        }
      }
    }
  }
}
""".strip()

_ACCOUNT_BILLS_FALLBACK_QUERY = """
query GetAccountBillsBasic($accountNumber: String!, $first: Int!) {
  account(accountNumber: $accountNumber) {
    number
    bills(first: $first) {
      edges {
        node {
          __typename
          id
          issuedDate
          fromDate
          toDate
        }
      }
    }
  }
}
""".strip()


class OctopusAPIError(Exception):
    """Error raised when calling the Octopus Energy REST API fails."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response_body: Optional[str] = None,
        url: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body
        self.url = url


class OctopusAuthRequiredError(OctopusAPIError):
    """Raised when an authenticated endpoint is called without an API key."""


def _validate_path_segment(value: str, field_name: str) -> str:
    """Validate and URL-encode a single path segment to prevent traversal."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"'{field_name}' must be a non-empty string.")
    cleaned = value.strip()
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned or not _SAFE_SEGMENT_RE.match(cleaned):
        raise ValueError(
            f"Invalid {field_name} '{value}': must contain only letters, digits, '.', '_', or '-'."
        )
    return urllib.parse.quote(cleaned, safe="")


def _bool_param(value: Optional[bool]) -> Optional[str]:
    if value is None:
        return None
    return "true" if value else "false"


class OctopusEnergyClient:
    """Lightweight client for Octopus Energy's REST and GraphQL APIs."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        graphql_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: Optional[float] = None,
        opener: Optional[Any] = None,
    ) -> None:
        resolved_base = (
            base_url
            or os.environ.get("OCTOPUS_API_BASE_URL")
            or DEFAULT_BASE_URL
        ).rstrip("/")
        self.base_url = resolved_base
        resolved_graphql = (
            graphql_url
            or os.environ.get("OCTOPUS_GRAPHQL_URL")
            or (f"{resolved_base}/graphql/" if base_url or os.environ.get("OCTOPUS_API_BASE_URL") else DEFAULT_GRAPHQL_URL)
        )
        self.graphql_url = resolved_graphql
        self.api_key = (
            api_key
            if api_key is not None
            else os.environ.get("OCTOPUS_API_KEY", "").strip() or None
        )
        if timeout is not None:
            self.timeout = float(timeout)
        else:
            env_timeout = os.environ.get("OCTOPUS_API_TIMEOUT")
            self.timeout = float(env_timeout) if env_timeout else DEFAULT_TIMEOUT_SECONDS
        self._opener = opener  # Optional injectable opener for testing
        self._kraken_token: Optional[str] = None
        self._kraken_token_expires_at: float = 0.0
        self._kraken_token_lock = threading.Lock()

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)

    def _build_url(self, path: str, params: Optional[Dict[str, Any]] = None) -> str:
        clean_path = path.lstrip("/")
        url = f"{self.base_url}/{clean_path}"
        if params:
            filtered = {
                k: str(v)
                for k, v in params.items()
                if v is not None and str(v) != ""
            }
            if filtered:
                url = f"{url}?{urllib.parse.urlencode(filtered)}"
        return url

    def _request_json(
        self,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        require_auth: bool = False,
    ) -> Dict[str, Any]:
        if require_auth and not self.api_key:
            raise OctopusAuthRequiredError(
                "This endpoint requires an Octopus Energy API key. "
                "Set the OCTOPUS_API_KEY environment variable (found in your "
                "Octopus Energy online dashboard under Developer settings)."
            )

        url = self._build_url(path, params)
        headers = {
            "Accept": "application/json",
            "User-Agent": f"{SERVER_NAME}/{__version__}",
        }
        if require_auth and self.api_key:
            # Octopus Energy uses HTTP Basic Auth with API key as username and blank password.
            token = base64.b64encode(f"{self.api_key}:".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {token}"

        request = urllib.request.Request(url, headers=headers, method="GET")
        open_fn = self._opener if self._opener is not None else urllib.request.urlopen

        try:
            with open_fn(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            body_text = ""
            try:
                body_text = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            detail = self._extract_error_detail(body_text)
            msg = f"Octopus Energy API returned HTTP {exc.code}"
            if detail:
                msg = f"{msg}: {detail}"
            elif exc.reason:
                msg = f"{msg} ({exc.reason})"
            raise OctopusAPIError(
                msg,
                status_code=exc.code,
                response_body=body_text,
                url=url,
            ) from exc
        except urllib.error.URLError as exc:
            raise OctopusAPIError(
                f"Failed to reach Octopus Energy API at {url}: {exc.reason}",
                url=url,
            ) from exc
        except TimeoutError as exc:
            raise OctopusAPIError(
                f"Request to Octopus Energy API timed out after {self.timeout}s: {url}",
                url=url,
            ) from exc
        except json.JSONDecodeError as exc:
            raise OctopusAPIError(
                f"Invalid JSON response from Octopus Energy API ({url}): {exc}",
                url=url,
            ) from exc

    @staticmethod
    def _extract_error_detail(body_text: str) -> str:
        if not body_text:
            return ""
        try:
            parsed = json.loads(body_text)
            if isinstance(parsed, dict):
                if "detail" in parsed:
                    return str(parsed["detail"])
                return json.dumps(parsed)
        except json.JSONDecodeError:
            pass
        return body_text.strip()[:300]

    # ------------------------------------------------------------------
    # Public (Unauthenticated) Endpoints
    # ------------------------------------------------------------------

    def list_products(
        self,
        is_variable: Optional[bool] = None,
        is_green: Optional[bool] = None,
        is_tracker: Optional[bool] = None,
        is_prepay: Optional[bool] = None,
        is_business: Optional[bool] = None,
        brand: Optional[str] = None,
        available_at: Optional[str] = None,
        page: Optional[int] = None,
    ) -> Dict[str, Any]:
        """GET /v1/products/"""
        params: Dict[str, Any] = {
            "is_variable": _bool_param(is_variable),
            "is_green": _bool_param(is_green),
            "is_tracker": _bool_param(is_tracker),
            "is_prepay": _bool_param(is_prepay),
            "is_business": _bool_param(is_business),
            "brand": brand,
            "available_at": available_at,
            "page": page,
        }
        return self._request_json("products/", params=params, require_auth=False)

    def get_product(
        self,
        product_code: str,
        tariffs_active_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """GET /v1/products/{product_code}/"""
        code = _validate_path_segment(product_code, "product_code")
        params = {"tariffs_active_at": tariffs_active_at} if tariffs_active_at else None
        return self._request_json(f"products/{code}/", params=params, require_auth=False)

    def get_electricity_tariff_rates(
        self,
        product_code: str,
        tariff_code: str,
        rate_type: str = "standard-unit-rates",
        period_from: Optional[str] = None,
        period_to: Optional[str] = None,
        page_size: Optional[int] = None,
        page: Optional[int] = None,
    ) -> Dict[str, Any]:
        """GET /v1/products/{product_code}/electricity-tariffs/{tariff_code}/{rate_type}/"""
        if rate_type not in ELECTRICITY_RATE_TYPES:
            raise ValueError(
                f"Invalid electricity rate_type '{rate_type}'. "
                f"Expected one of: {', '.join(ELECTRICITY_RATE_TYPES)}"
            )
        p_code = _validate_path_segment(product_code, "product_code")
        t_code = _validate_path_segment(tariff_code, "tariff_code")
        params: Dict[str, Any] = {
            "period_from": period_from,
            "period_to": period_to,
            "page_size": page_size,
            "page": page,
        }
        return self._request_json(
            f"products/{p_code}/electricity-tariffs/{t_code}/{rate_type}/",
            params=params,
            require_auth=False,
        )

    def get_gas_tariff_rates(
        self,
        product_code: str,
        tariff_code: str,
        rate_type: str = "standard-unit-rates",
        period_from: Optional[str] = None,
        period_to: Optional[str] = None,
        page_size: Optional[int] = None,
        page: Optional[int] = None,
    ) -> Dict[str, Any]:
        """GET /v1/products/{product_code}/gas-tariffs/{tariff_code}/{rate_type}/"""
        if rate_type not in GAS_RATE_TYPES:
            raise ValueError(
                f"Invalid gas rate_type '{rate_type}'. "
                f"Expected one of: {', '.join(GAS_RATE_TYPES)}"
            )
        p_code = _validate_path_segment(product_code, "product_code")
        t_code = _validate_path_segment(tariff_code, "tariff_code")
        params: Dict[str, Any] = {
            "period_from": period_from,
            "period_to": period_to,
            "page_size": page_size,
            "page": page,
        }
        return self._request_json(
            f"products/{p_code}/gas-tariffs/{t_code}/{rate_type}/",
            params=params,
            require_auth=False,
        )

    def list_grid_supply_points(
        self,
        postcode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """GET /v1/industry/grid-supply-points/"""
        params: Dict[str, Any] = {}
        if postcode is not None and postcode.strip():
            # Strip whitespace for consistent postcode lookups (e.g. "SW1A 1AA" -> "SW1A1AA")
            params["postcode"] = "".join(postcode.upper().split())
        return self._request_json(
            "industry/grid-supply-points/",
            params=params,
            require_auth=False,
        )

    # ------------------------------------------------------------------
    # Authenticated Endpoints (require OCTOPUS_API_KEY)
    # ------------------------------------------------------------------

    def get_account(self, account_number: str) -> Dict[str, Any]:
        """GET /v1/accounts/{account_number}/"""
        acct = _validate_path_segment(account_number, "account_number")
        return self._request_json(f"accounts/{acct}/", require_auth=True)

    def get_electricity_meter_point(self, mpan: str) -> Dict[str, Any]:
        """GET /v1/electricity-meter-points/{mpan}/"""
        clean_mpan = _validate_path_segment(mpan, "mpan")
        return self._request_json(
            f"electricity-meter-points/{clean_mpan}/",
            require_auth=True,
        )

    def get_electricity_consumption(
        self,
        mpan: str,
        serial_number: str,
        period_from: Optional[str] = None,
        period_to: Optional[str] = None,
        page_size: Optional[int] = None,
        order_by: Optional[str] = None,
        group_by: Optional[str] = None,
        page: Optional[int] = None,
    ) -> Dict[str, Any]:
        """GET /v1/electricity-meter-points/{mpan}/meters/{serial_number}/consumption/"""
        if group_by is not None and group_by not in CONSUMPTION_GROUP_BY_VALUES:
            raise ValueError(
                f"Invalid group_by '{group_by}'. "
                f"Expected one of: {', '.join(CONSUMPTION_GROUP_BY_VALUES)}"
            )
        clean_mpan = _validate_path_segment(mpan, "mpan")
        clean_serial = _validate_path_segment(serial_number, "serial_number")
        params: Dict[str, Any] = {
            "period_from": period_from,
            "period_to": period_to,
            "page_size": page_size,
            "order_by": order_by,
            "group_by": group_by,
            "page": page,
        }
        return self._request_json(
            f"electricity-meter-points/{clean_mpan}/meters/{clean_serial}/consumption/",
            params=params,
            require_auth=True,
        )

    def get_gas_consumption(
        self,
        mprn: str,
        serial_number: str,
        period_from: Optional[str] = None,
        period_to: Optional[str] = None,
        page_size: Optional[int] = None,
        order_by: Optional[str] = None,
        group_by: Optional[str] = None,
        page: Optional[int] = None,
    ) -> Dict[str, Any]:
        """GET /v1/gas-meter-points/{mprn}/meters/{serial_number}/consumption/"""
        if group_by is not None and group_by not in CONSUMPTION_GROUP_BY_VALUES:
            raise ValueError(
                f"Invalid group_by '{group_by}'. "
                f"Expected one of: {', '.join(CONSUMPTION_GROUP_BY_VALUES)}"
            )
        clean_mprn = _validate_path_segment(mprn, "mprn")
        clean_serial = _validate_path_segment(serial_number, "serial_number")
        params: Dict[str, Any] = {
            "period_from": period_from,
            "period_to": period_to,
            "page_size": page_size,
            "order_by": order_by,
            "group_by": group_by,
            "page": page,
        }
        return self._request_json(
            f"gas-meter-points/{clean_mprn}/meters/{clean_serial}/consumption/",
            params=params,
            require_auth=True,
        )

    # ------------------------------------------------------------------
    # GraphQL API (`/v1/graphql/`) — Home Mini Telemetry, Balance & Bills
    # ------------------------------------------------------------------

    def _post_graphql_raw(
        self,
        query: str,
        variables: Optional[Dict[str, Any]] = None,
        operation_name: Optional[str] = None,
        token: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"query": query}
        if variables is not None:
            payload["variables"] = variables
        if operation_name:
            payload["operationName"] = operation_name

        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": f"{SERVER_NAME}/{__version__}",
        }
        if token:
            headers["Authorization"] = f"JWT {token}"

        request = urllib.request.Request(
            self.graphql_url,
            data=body,
            headers=headers,
            method="POST",
        )
        open_fn = self._opener if self._opener is not None else urllib.request.urlopen

        try:
            with open_fn(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            body_text = ""
            try:
                body_text = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            detail = self._extract_error_detail(body_text)
            msg = f"Octopus Energy GraphQL API returned HTTP {exc.code}"
            if detail:
                msg = f"{msg}: {detail}"
            elif exc.reason:
                msg = f"{msg} ({exc.reason})"
            raise OctopusAPIError(
                msg,
                status_code=exc.code,
                response_body=body_text,
                url=self.graphql_url,
            ) from exc
        except urllib.error.URLError as exc:
            raise OctopusAPIError(
                f"Failed to reach Octopus Energy GraphQL API at {self.graphql_url}: {exc.reason}",
                url=self.graphql_url,
            ) from exc
        except TimeoutError as exc:
            raise OctopusAPIError(
                f"Request to Octopus Energy GraphQL API timed out after {self.timeout}s: {self.graphql_url}",
                url=self.graphql_url,
            ) from exc
        except json.JSONDecodeError as exc:
            raise OctopusAPIError(
                f"Invalid JSON response from Octopus Energy GraphQL API ({self.graphql_url}): {exc}",
                url=self.graphql_url,
            ) from exc

    @staticmethod
    def _is_auth_graphql_error(errors: List[Dict[str, Any]]) -> bool:
        for err in errors:
            ext = err.get("extensions") or {}
            code = str(ext.get("errorCode") or "")
            msg = str(err.get("message") or "").lower()
            if code in ("KT-CT-1124", "KT-CT-1143", "KT-CT-1135") or "signature has expired" in msg or "authorization" in msg:
                return True
        return False

    @staticmethod
    def _format_graphql_errors(errors: List[Dict[str, Any]]) -> str:
        parts = []
        for err in errors:
            msg = str(err.get("message") or "GraphQL error")
            ext = err.get("extensions") or {}
            code = ext.get("errorCode")
            if code:
                parts.append(f"[{code}] {msg}")
            else:
                parts.append(msg)
        return "; ".join(parts)

    def _get_kraken_token(self, force_refresh: bool = False) -> str:
        if not self.api_key:
            raise OctopusAuthRequiredError(
                "This GraphQL endpoint requires an Octopus Energy API key. "
                "Set the OCTOPUS_API_KEY environment variable (found in your "
                "Octopus Energy online dashboard under Developer settings)."
            )

        with self._kraken_token_lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._kraken_token
                and now < self._kraken_token_expires_at
            ):
                return self._kraken_token

            resp = self._post_graphql_raw(
                query=_OBTAIN_KRAKEN_TOKEN_MUTATION,
                variables={"apiKey": self.api_key},
                operation_name="ObtainKrakenToken",
                token=None,
            )
            errors = resp.get("errors")
            if errors:
                raise OctopusAPIError(
                    f"Failed to obtain Kraken JWT token: {self._format_graphql_errors(errors)}",
                    url=self.graphql_url,
                )
            token_data = (resp.get("data") or {}).get("obtainKrakenToken") or {}
            token = token_data.get("token")
            if not token:
                raise OctopusAPIError(
                    "Kraken token mutation succeeded but returned no token.",
                    url=self.graphql_url,
                )

            self._kraken_token = str(token)
            self._kraken_token_expires_at = now + KRAKEN_TOKEN_TTL_SECONDS
            return self._kraken_token

    def execute_graphql(
        self,
        query: str,
        variables: Optional[Dict[str, Any]] = None,
        operation_name: Optional[str] = None,
        require_auth: bool = True,
        allow_mutations: bool = False,
    ) -> Dict[str, Any]:
        """Execute a GraphQL query against Octopus Energy's Kraken GraphQL endpoint."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("'query' must be a non-empty GraphQL query string.")
        if not allow_mutations and _MUTATION_RE.search(query):
            raise ValueError(
                "GraphQL mutations are not permitted through this read-only MCP interface."
            )

        token = self._get_kraken_token() if require_auth else None

        try:
            resp = self._post_graphql_raw(
                query=query,
                variables=variables,
                operation_name=operation_name,
                token=token,
            )
        except OctopusAPIError as exc:
            # Refresh token once on HTTP 401/403 and retry
            if require_auth and exc.status_code in (401, 403):
                token = self._get_kraken_token(force_refresh=True)
                resp = self._post_graphql_raw(
                    query=query,
                    variables=variables,
                    operation_name=operation_name,
                    token=token,
                )
            else:
                raise

        errors = resp.get("errors")
        if errors and require_auth and self._is_auth_graphql_error(errors):
            token = self._get_kraken_token(force_refresh=True)
            resp = self._post_graphql_raw(
                query=query,
                variables=variables,
                operation_name=operation_name,
                token=token,
            )
            errors = resp.get("errors")

        if errors:
            raise OctopusAPIError(
                f"Octopus Energy GraphQL error: {self._format_graphql_errors(errors)}",
                url=self.graphql_url,
            )
        return resp.get("data") or {}

    def get_smart_devices(self, account_number: str) -> Dict[str, Any]:
        """Retrieve active electricity & gas smart meter device IDs (e.g. Home Mini) via GraphQL."""
        acct = _validate_path_segment(account_number, "account_number")
        data = self.execute_graphql(
            query=_SMART_DEVICES_QUERY,
            variables={"accountNumber": acct},
            operation_name="GetSmartDevices",
            require_auth=True,
        )
        account = data.get("account") or {}
        devices: List[Dict[str, Any]] = []

        for agreement in account.get("electricityAgreements") or []:
            mp = agreement.get("meterPoint") or {}
            mpan = mp.get("mpan")
            for meter in mp.get("meters") or []:
                serial = meter.get("serialNumber")
                for dev in meter.get("smartDevices") or []:
                    dev_id = dev.get("deviceId")
                    if dev_id:
                        devices.append(
                            {
                                "fuel": "electricity",
                                "mpan": mpan,
                                "serial_number": serial,
                                "device_id": dev_id,
                            }
                        )

        for agreement in account.get("gasAgreements") or []:
            mp = agreement.get("meterPoint") or {}
            mprn = mp.get("mprn")
            for meter in mp.get("meters") or []:
                serial = meter.get("serialNumber")
                for dev in meter.get("smartDevices") or []:
                    dev_id = dev.get("deviceId")
                    if dev_id:
                        devices.append(
                            {
                                "fuel": "gas",
                                "mprn": mprn,
                                "serial_number": serial,
                                "device_id": dev_id,
                            }
                        )

        return {
            "account_number": account.get("number", acct),
            "smart_devices": devices,
            "raw_account": account,
        }

    def get_live_telemetry(
        self,
        device_id: str,
        start: Optional[str] = None,
        end: Optional[str] = None,
        grouping: str = "ONE_MINUTE",
    ) -> Dict[str, Any]:
        """Fetch near real-time smart meter telemetry (Home Mini) via GraphQL smartMeterTelemetry."""
        if not isinstance(device_id, str) or not device_id.strip():
            raise ValueError("'device_id' must be a non-empty string.")
        if grouping not in TELEMETRY_GROUPINGS:
            raise ValueError(
                f"Invalid grouping '{grouping}'. Expected one of: {', '.join(TELEMETRY_GROUPINGS)}"
            )

        variables: Dict[str, Any] = {
            "deviceId": device_id.strip(),
            "grouping": grouping,
        }
        if start:
            variables["start"] = start
        if end:
            variables["end"] = end

        data = self.execute_graphql(
            query=_SMART_METER_TELEMETRY_QUERY,
            variables=variables,
            operation_name="GetSmartMeterTelemetry",
            require_auth=True,
        )
        readings = data.get("smartMeterTelemetry") or []
        return {
            "device_id": device_id.strip(),
            "grouping": grouping,
            "count": len(readings),
            "readings": readings,
        }

    def get_account_balance(self, account_number: str) -> Dict[str, Any]:
        """Fetch account balance, status, and ledgers via GraphQL."""
        acct = _validate_path_segment(account_number, "account_number")
        data = self.execute_graphql(
            query=_ACCOUNT_BALANCE_QUERY,
            variables={"accountNumber": acct},
            operation_name="GetAccountBalance",
            require_auth=True,
        )
        account = data.get("account") or {}
        balance_pence = account.get("balance")
        result: Dict[str, Any] = {
            "account_number": account.get("number", acct),
            "status": account.get("status"),
            "balance_pence": balance_pence,
            "balance_gbp": round(balance_pence / 100.0, 2) if isinstance(balance_pence, (int, float)) else None,
            "ledgers": [],
        }
        for ledger in account.get("ledgers") or []:
            l_bal = ledger.get("balance")
            result["ledgers"].append(
                {
                    "number": ledger.get("number"),
                    "ledger_type": ledger.get("ledgerType"),
                    "balance_pence": l_bal,
                    "balance_gbp": round(l_bal / 100.0, 2) if isinstance(l_bal, (int, float)) else None,
                }
            )
        return result

    def get_account_bills(self, account_number: str, first: int = 10) -> Dict[str, Any]:
        """Fetch recent account bills/statements via GraphQL."""
        acct = _validate_path_segment(account_number, "account_number")
        if first < 1 or first > 100:
            raise ValueError("'first' must be between 1 and 100.")
        try:
            data = self.execute_graphql(
                query=_ACCOUNT_BILLS_QUERY,
                variables={"accountNumber": acct, "first": first},
                operation_name="GetAccountBills",
                require_auth=True,
            )
        except OctopusAPIError as exc:
            # Fallback if a regional Kraken schema omits temporaryUrl on bill nodes
            if "temporaryUrl" in str(exc):
                data = self.execute_graphql(
                    query=_ACCOUNT_BILLS_FALLBACK_QUERY,
                    variables={"accountNumber": acct, "first": first},
                    operation_name="GetAccountBillsBasic",
                    require_auth=True,
                )
            else:
                raise

        account = data.get("account") or {}
        edges = ((account.get("bills") or {}).get("edges")) or []
        bills = [edge["node"] for edge in edges if isinstance(edge, dict) and edge.get("node")]
        return {
            "account_number": account.get("number", acct),
            "count": len(bills),
            "bills": bills,
        }
