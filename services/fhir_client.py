"""
VitalOptima HL7 FHIR R4 Client Service
Reusable HTTP client for communicating with an external HAPI FHIR R4 server.
Uses httpx for resilient HTTP transport and fhir.resources.R4B for typed validation.
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Any, Dict, List, Optional

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

if TYPE_CHECKING:
    import httpx as _httpx_types

try:
    from fhir.resources.R4B.bundle import Bundle
    from fhir.resources.R4B.capabilitystatement import CapabilityStatement
    from fhir.resources.R4B.encounter import Encounter
    from fhir.resources.R4B.location import Location
    from fhir.resources.R4B.patient import Patient

    _MODEL_MAP = {
        "Patient": Patient,
        "Encounter": Encounter,
        "Location": Location,
        "Bundle": Bundle,
        "CapabilityStatement": CapabilityStatement,
    }
except ImportError:
    _MODEL_MAP = None  # type: ignore[assignment]

import config


class FhirClientError(Exception):
    """Base error for FHIR client failures."""


class FhirRecoverableError(FhirClientError):
    """Transient network, timeout, rate-limit, or 5xx server failure suitable for retry."""


class FhirPermanentError(FhirClientError):
    """Permanent validation, schema, or 4xx client/mapping failure that must not retry."""


_SUPPORTED_TYPES = {"Patient", "Encounter", "Location", "Bundle", "CapabilityStatement"}
_LOCAL_HTTP_HOSTS = {"localhost", "127.0.0.1", "::1", "hapi-fhir"}


def _validate_fhir_base_url(url: str, has_bearer: bool = False) -> str:
    """Ensure FHIR base URL uses HTTP(S), has a valid host, and protects bearer tokens."""
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        raise FhirPermanentError(
            f"Invalid FHIR_BASE_URL '{cleaned}': expected http:// or https:// URL with hostname."
        )
    host = (parsed.hostname or "").lower()
    if (
        has_bearer
        and scheme == "http"
        and host not in _LOCAL_HTTP_HOSTS
        and os.getenv("FHIR_ALLOW_INSECURE_HTTP", "false").lower() != "true"
    ):
        raise FhirPermanentError(
            f"Refusing to send FHIR_AUTH_TOKEN over insecure http:// to remote host '{host}'."
        )
    return cleaned


def _validate_resource_id(resource_type: str, resource_id: str) -> str:
    """Validate FHIR resource identifier to prevent path traversal or query injection."""
    rid = str(resource_id or "").strip()
    if not rid or any(ch in rid for ch in ("/", "\\", "..", "?", "#")) or any(c.isspace() for c in rid):
        raise FhirPermanentError(f"Invalid {resource_type} resource ID: '{resource_id}'.")
    return rid


def get_fhir_base_url(override_url: Optional[str] = None) -> str:
    """Resolve and validate the configured HAPI FHIR base URL from override or environment."""
    raw = override_url or os.getenv("FHIR_BASE_URL") or config.FHIR_BASE_URL
    return _validate_fhir_base_url(str(raw), has_bearer=bool(os.getenv("FHIR_AUTH_TOKEN", "").strip()))


def _fallback_validate_fhir_resource(resource_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Structural FHIR R4 validator used when optional fhir.resources package is absent."""
    declared = payload.get("resourceType")
    if declared is not None and declared != resource_type:
        raise FhirPermanentError(
            f"Invalid FHIR {resource_type} resource: resourceType '{declared}' does not match '{resource_type}'."
        )
    normalized = json.loads(json.dumps(payload, default=str))
    normalized["resourceType"] = resource_type
    if resource_type == "Encounter":
        if not normalized.get("status"):
            raise FhirPermanentError("Invalid FHIR Encounter resource: missing 'status'.")
        if not isinstance(normalized.get("class"), dict):
            raise FhirPermanentError("Invalid FHIR Encounter resource: missing 'class' coding object.")
    elif resource_type == "Bundle" and not normalized.get("type"):
        raise FhirPermanentError("Invalid FHIR Bundle resource: missing 'type'.")
    elif resource_type == "CapabilityStatement" and not normalized.get("status"):
        raise FhirPermanentError("Invalid FHIR CapabilityStatement resource: missing 'status'.")
    return normalized


def validate_fhir_resource(resource_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate a FHIR resource dict using fhir.resources.R4B models (or structural fallback).
    Returns the normalized JSON-compatible dict on success or raises FhirPermanentError.
    """
    if not isinstance(payload, dict):
        raise FhirPermanentError(f"Expected dict payload for {resource_type}, got {type(payload).__name__}.")
    if resource_type not in _SUPPORTED_TYPES:
        raise FhirPermanentError(f"Unsupported FHIR resource type: {resource_type}")
    if _MODEL_MAP is None:
        return _fallback_validate_fhir_resource(resource_type, payload)
    model_cls = _MODEL_MAP[resource_type]
    try:
        model = model_cls(**payload)
        return model.model_dump(mode="json", exclude_none=True)
    except Exception as exc:
        raise FhirPermanentError(f"Invalid FHIR {resource_type} resource: {exc}") from exc


class FhirClient:
    """Reusable HL7 FHIR R4 client with typed validation and error classification."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        transport: Optional["_httpx_types.BaseTransport"] = None,
    ):
        self.base_url = get_fhir_base_url(base_url)
        self.timeout_seconds = float(
            timeout_seconds if timeout_seconds is not None else os.getenv("FHIR_TIMEOUT_SECONDS", config.FHIR_TIMEOUT_SECONDS)
        )
        self._transport = transport
        self._headers = {
            "Accept": "application/fhir+json, application/json",
            "Content-Type": "application/fhir+json",
            "Cache-Control": "no-cache",
        }
        bearer = os.getenv("FHIR_AUTH_TOKEN", "").strip()
        if bearer:
            self._headers["Authorization"] = f"Bearer {bearer}"
        self._http_client: Optional["_httpx_types.Client"] = None

    def close(self) -> None:
        """Close pooled HTTP transport resources when initialized."""
        if self._http_client is not None:
            try:
                self._http_client.close()
            finally:
                self._http_client = None

    def _get_httpx_client(self) -> "_httpx_types.Client":
        """Lazily initialize a reusable pooled httpx.Client."""
        if self._http_client is None:
            self._http_client = httpx.Client(
                timeout=self.timeout_seconds,
                transport=self._transport,
            )
        return self._http_client

    def _request_urllib(
        self,
        method: str,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> tuple[int, str]:
        """Stdlib HTTP transport used when optional httpx package is unavailable."""
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme.lower() not in ("http", "https"):
            raise FhirPermanentError(f"Blocked non-HTTP URL scheme: '{parsed.scheme}'")
        if params:
            qs = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{qs}"
        data_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else None
        req = urllib.request.Request(url=url, data=data_bytes, method=method.upper(), headers=self._headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:  # noqa: S310  # nosec B310
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as exc:
            raise FhirRecoverableError(f"FHIR server unreachable or timed out ({type(exc).__name__}): {exc}") from exc

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        if httpx is not None:
            try:
                client = self._get_httpx_client()
                resp = client.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_body,
                    headers=self._headers,
                )
                status_code = resp.status_code
                body_text = resp.text
            except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                raise FhirRecoverableError(f"FHIR server unreachable or timed out ({type(exc).__name__}): {exc}") from exc
            except httpx.HTTPError as exc:
                raise FhirRecoverableError(f"FHIR HTTP transport error: {exc}") from exc
        else:
            if self._transport is not None:
                raise FhirRecoverableError("Custom httpx transport provided but httpx is not installed.")
            status_code, body_text = self._request_urllib(method=method, url=url, params=params, json_body=json_body)

        if status_code in (408, 429) or status_code >= 500:
            raise FhirRecoverableError(f"FHIR server returned transient HTTP {status_code}: {body_text[:300]}")
        if status_code >= 400:
            raise FhirPermanentError(f"FHIR server rejected {method} {path} with HTTP {status_code}: {body_text[:300]}")

        try:
            data = json.loads(body_text)
        except Exception as exc:
            raise FhirPermanentError(f"Invalid JSON returned by FHIR server for {method} {path}: {exc}") from exc

        if not isinstance(data, dict):
            raise FhirPermanentError(f"Unexpected non-object FHIR response for {method} {path}")
        if data.get("resourceType") == "OperationOutcome":
            issues = data.get("issue") or []
            fatal = [i for i in issues if i.get("severity") in ("fatal", "error")]
            if fatal:
                raise FhirPermanentError(f"FHIR OperationOutcome error: {fatal[0].get('diagnostics', fatal[0])}")
        return data

    def check_connectivity(self) -> Dict[str, Any]:
        """Verify HAPI FHIR server availability and FHIR R4 CapabilityStatement."""
        t0 = time.monotonic()
        try:
            cap = self._request("GET", "/metadata")
            latency_ms = round((time.monotonic() - t0) * 1000, 1)
            if cap.get("resourceType") != "CapabilityStatement":
                return {
                    "connected": False,
                    "base_url": self.base_url,
                    "fhir_version": None,
                    "server_name": None,
                    "latency_ms": latency_ms,
                    "error": f"Unexpected metadata resourceType: {cap.get('resourceType')}",
                }
            fhir_ver = str(cap.get("fhirVersion") or "")
            software = (cap.get("software") or {}).get("name") or "HAPI FHIR Server"
            is_r4 = fhir_ver.startswith("4.0")
            return {
                "connected": True,
                "base_url": self.base_url,
                "fhir_version": fhir_ver or "4.0.1",
                "r4_compatible": is_r4,
                "server_name": software,
                "latency_ms": latency_ms,
                "error": None if is_r4 else f"Server reports FHIR {fhir_ver}; R4 (4.0.x) preferred.",
            }
        except FhirClientError as exc:
            latency_ms = round((time.monotonic() - t0) * 1000, 1)
            return {
                "connected": False,
                "base_url": self.base_url,
                "fhir_version": None,
                "r4_compatible": False,
                "server_name": None,
                "latency_ms": latency_ms,
                "error": str(exc),
            }

    def create_resource(self, resource_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and POST a FHIR resource to the server."""
        validated = validate_fhir_resource(resource_type, payload)
        created = self._request("POST", f"/{resource_type}", json_body=validated)
        if created.get("resourceType") != resource_type:
            raise FhirPermanentError(f"Expected {resource_type} in create response, got {created.get('resourceType')}")
        return created

    def read_resource(self, resource_type: str, resource_id: str) -> Dict[str, Any]:
        """GET a single FHIR resource by type and ID."""
        rid = _validate_resource_id(resource_type, resource_id)
        res = self._request("GET", f"/{resource_type}/{rid}")
        if res.get("resourceType") != resource_type:
            raise FhirPermanentError(f"Expected {resource_type}, got {res.get('resourceType')}")
        return res

    def update_resource(self, resource_type: str, resource_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and PUT an updated FHIR resource."""
        rid = _validate_resource_id(resource_type, resource_id)
        body = dict(payload)
        body["id"] = rid
        validated = validate_fhir_resource(resource_type, body)
        updated = self._request("PUT", f"/{resource_type}/{body['id']}", json_body=validated)
        if updated.get("resourceType") != resource_type:
            raise FhirPermanentError(f"Expected {resource_type} in update response, got {updated.get('resourceType')}")
        return updated

    def search_resources(self, resource_type: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Search FHIR resources and extract matching entries from the returned Bundle."""
        bundle = self._request("GET", f"/{resource_type}", params=params or {})
        if bundle.get("resourceType") != "Bundle":
            raise FhirPermanentError(f"Expected Bundle from search, got {bundle.get('resourceType')}")
        entries = bundle.get("entry") or []
        results: List[Dict[str, Any]] = []
        for entry in entries:
            res = entry.get("resource") if isinstance(entry, dict) else None
            if isinstance(res, dict) and res.get("resourceType") == resource_type:
                results.append(res)
        return results
