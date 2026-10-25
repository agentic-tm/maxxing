import asyncio
import base64
import json
from datetime import datetime, timezone

from js import Response as JSResponse
from workers import Response, WorkerEntrypoint, fetch

from payload import build_ingest_payload

MAX_EMAIL_BYTES = 25 * 1024 * 1024


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return Response("newsletter-worker ok")

    async def email(self, message, env=None, ctx=None):
        env = env or self.env
        ingest_url = getattr(env, "INGEST_URL", None)
        ingest_token = getattr(env, "INGEST_TOKEN", None)
        if not ingest_url or not ingest_token:
            raise RuntimeError(
                "INGEST_URL and INGEST_TOKEN must be configured"
            )

        raw_size = int(message.rawSize)
        if raw_size > MAX_EMAIL_BYTES:
            message.setReject("Email exceeds the 25 MiB processing limit")
            return

        raw_response = JSResponse.new(message.raw)
        raw_buffer = await raw_response.arrayBuffer()
        raw_py = raw_buffer.to_py()
        raw_bytes = raw_py if isinstance(raw_py, (bytes, bytearray)) else bytes(raw_py)
        raw_mime_b64 = base64.b64encode(raw_bytes).decode("ascii")

        payload = build_ingest_payload(
            message_id=message.headers.get("message-id"),
            envelope_from=getattr(message, "from"),
            envelope_to=message.to,
            subject=message.headers.get("subject"),
            received_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            raw_size=raw_size,
            raw_mime_b64=raw_mime_b64,
        )

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {ingest_token}",
        }
        body = json.dumps(payload)
        last_error = ""

        for attempt in range(2):
            try:
                response = await fetch(
                    ingest_url,
                    method="POST",
                    headers=headers,
                    body=body,
                )
                if response.ok:
                    print(
                        "[newsletter-worker] forwarded "
                        f"{message.headers.get('message-id')} "
                        f"({raw_size} bytes) to ingest"
                    )
                    return

                detail = await response.text()
                last_error = f"HTTP {response.status}: {detail[:500]}"
            except Exception as exc:  # noqa: BLE001 - retry once, then surface
                last_error = f"{type(exc).__name__}: {exc}"

            if attempt == 0:
                await asyncio.sleep(0.5)

        print(f"[newsletter-worker] forward failed: {last_error}")
        raise RuntimeError(f"Could not forward email to ingest: {last_error}")
