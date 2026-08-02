"""Secret-safe outbound-only Telegram Bot API adapter."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Awaitable, Callable

import httpx


TELEGRAM_ORIGIN = "https://api.telegram.org"


@dataclass(frozen=True)
class TelegramDeliveryResult:
    outcome: str
    duration_ms: int
    http_status: int | None = None
    error_code: str | None = None
    provider_message_id: str | None = None


Transport = Callable[[str, str, str], Awaitable[httpx.Response]]


class TelegramAdapter:
    def __init__(
        self,
        *,
        token: str,
        chat_id: str,
        transport: Transport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._token = (token or "").strip()
        self._chat_id = (chat_id or "").strip()
        if not self._token or not self._chat_id:
            raise ValueError("Telegram token and chat ID are required")
        self._transport = transport
        self._timeout = timeout

    async def _send(self, text: str) -> httpx.Response:
        if self._transport:
            return await self._transport(self._token, self._chat_id, text)
        # The token is used only to construct the provider request and is never
        # returned, persisted, or included in application log fields.
        async with httpx.AsyncClient(
            base_url=TELEGRAM_ORIGIN,
            timeout=httpx.Timeout(self._timeout),
            follow_redirects=False,
            trust_env=False,
            verify=True,
        ) as client:
            return await client.post(
                f"/bot{self._token}/sendMessage",
                json={
                    "chat_id": self._chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                },
            )

    async def deliver(self, text: str) -> TelegramDeliveryResult:
        started = time.monotonic()
        try:
            response = await self._send(text)
        except httpx.ConnectError:
            return TelegramDeliveryResult(
                "definitive_transient_failure",
                max(0, int((time.monotonic() - started) * 1000)),
                error_code="connect_error",
            )
        except httpx.ConnectTimeout:
            return TelegramDeliveryResult(
                "definitive_transient_failure",
                max(0, int((time.monotonic() - started) * 1000)),
                error_code="connect_timeout",
            )
        except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError):
            return TelegramDeliveryResult(
                "delivery_unknown",
                max(0, int((time.monotonic() - started) * 1000)),
                error_code="ambiguous_transport_failure",
            )
        except httpx.HTTPError:
            return TelegramDeliveryResult(
                "definitive_transient_failure",
                max(0, int((time.monotonic() - started) * 1000)),
                error_code="transport_error",
            )

        duration = max(0, int((time.monotonic() - started) * 1000))
        status = int(response.status_code)
        if 200 <= status < 300:
            message_id = None
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("ok") is True:
                    result = payload.get("result")
                    if isinstance(result, dict) and result.get("message_id") is not None:
                        message_id = str(result["message_id"])
                else:
                    return TelegramDeliveryResult(
                        "permanent_failure", duration, http_status=status,
                        error_code="provider_rejected_response",
                    )
            except (ValueError, TypeError):
                return TelegramDeliveryResult(
                    "delivery_unknown", duration, http_status=status,
                    error_code="invalid_success_response",
                )
            return TelegramDeliveryResult(
                "succeeded", duration, http_status=status,
                provider_message_id=message_id,
            )
        if status == 429 or status >= 500 or status in {408, 425}:
            return TelegramDeliveryResult(
                "definitive_transient_failure", duration,
                http_status=status, error_code=f"telegram_http_{status}",
            )
        return TelegramDeliveryResult(
            "permanent_failure", duration,
            http_status=status, error_code=f"telegram_http_{status}",
        )
