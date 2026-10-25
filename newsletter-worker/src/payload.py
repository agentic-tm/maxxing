"""Pure payload helpers shared by the Worker email handler."""


def build_ingest_payload(
    *,
    message_id: str | None,
    envelope_from: str,
    envelope_to: str,
    subject: str | None,
    received_at: str,
    raw_size: int,
    raw_mime_b64: str,
) -> dict:
    return {
        "emails": [
            {
                "message_id": message_id,
                "envelope_from": envelope_from,
                "envelope_to": envelope_to,
                "subject": subject,
                "received_at": received_at,
                "raw_size": raw_size,
                "raw_mime_b64": raw_mime_b64,
            }
        ]
    }
