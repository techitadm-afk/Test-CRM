from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from urllib import error, parse, request

from django.conf import settings


class CallingProviderError(Exception):
    pass


PROVIDER_TIMEOUT_MESSAGE = "Provider timed out. Please retry again."


@dataclass(frozen=True)
class ClickToCallResult:
    success: bool
    message: str
    ref_id: str
    raw: dict


class BaseCallingProvider:
    def place_click_to_call(self, *, agent_number: str, destination_number: str, caller_id: str) -> ClickToCallResult:
        raise NotImplementedError

    def fetch_call_record(self, *, call_id: str) -> dict:
        raise NotImplementedError


class SmartfloCallingProvider(BaseCallingProvider):
    def __init__(self, *, base_url: str | None = None, token: str | None = None, timeout: int = 15):
        self.base_url = (base_url or getattr(settings, "SMARTFLO_BASE_URL", "")).rstrip("/")
        self.token = token or str(getattr(settings, "SMARTFLO_TOKEN", ""))
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        if not self.token:
            raise CallingProviderError("SMARTFLO_TOKEN is not configured")
        return {
            "accept": "application/json",
            "content-type": "application/json",
            "Authorization": self.token,
        }

    def _request_json(self, *, url: str, method: str, body: dict | None = None) -> dict:
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
        req = request.Request(url=url, data=payload, headers=self._headers(), method=method)
        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                if not raw:
                    return {}
                return json.loads(raw)
        except error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            raise CallingProviderError(f"Smartflo HTTP {exc.code}: {raw}") from exc
        except error.URLError as exc:
            raise CallingProviderError(f"Smartflo connection error: {exc.reason}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise CallingProviderError(PROVIDER_TIMEOUT_MESSAGE) from exc
        except json.JSONDecodeError as exc:
            raise CallingProviderError("Smartflo returned invalid JSON") from exc

    def place_click_to_call(self, *, agent_number: str, destination_number: str, caller_id: str) -> ClickToCallResult:
        if not self.base_url:
            raise CallingProviderError("SMARTFLO_BASE_URL is not configured")
        data = self._request_json(
            url=f"{self.base_url}/v1/click_to_call",
            method="POST",
            body={
                "async": 1,
                "agent_number": agent_number,
                "destination_number": destination_number,
                "caller_id": caller_id,
            },
        )
        ref_id = str(data.get("ref_id") or "").strip()
        return ClickToCallResult(
            success=bool(data.get("success")),
            message=str(data.get("message") or ""),
            ref_id=ref_id,
            raw=data,
        )

    def fetch_call_record(self, *, call_id: str) -> dict:
        if not self.base_url:
            raise CallingProviderError("SMARTFLO_BASE_URL is not configured")
        query = parse.urlencode({"call_id": call_id})
        return self._request_json(
            url=f"{self.base_url}/v1/call/records?{query}",
            method="GET",
        )

    def fetch_call_record_by_ref_id(self, *, ref_id: str) -> dict | None:
        """Fetch call record by ref_id. Returns None on 404 (not yet on provider).
        Raises CallingProviderError on other HTTP errors or connection failures."""
        if not self.base_url:
            raise CallingProviderError("SMARTFLO_BASE_URL is not configured")
        query = parse.urlencode({"ref_id": ref_id})
        url = f"{self.base_url}/v1/call/records?{query}"
        payload = None
        req = request.Request(url=url, data=payload, headers=self._headers(), method="GET")
        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                if not raw:
                    return {}
                return json.loads(raw)
        except error.HTTPError as exc:
            if exc.code == 404:
                return None
            raw = exc.read().decode("utf-8", errors="replace")
            raise CallingProviderError(f"Smartflo HTTP {exc.code}: {raw}") from exc
        except error.URLError as exc:
            raise CallingProviderError(f"Smartflo connection error: {exc.reason}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise CallingProviderError(PROVIDER_TIMEOUT_MESSAGE) from exc
        except json.JSONDecodeError as exc:
            raise CallingProviderError("Smartflo returned invalid JSON") from exc


def get_calling_provider() -> BaseCallingProvider:
    provider = str(getattr(settings, "CALLING_PROVIDER", "SMARTFLO")).upper()
    if provider == "SMARTFLO":
        return SmartfloCallingProvider()
    raise CallingProviderError(f"Unsupported CALLING_PROVIDER={provider}")
