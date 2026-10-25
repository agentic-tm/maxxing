"""Test helpers."""

from __future__ import annotations

import base64


def make_raw_email(
    body: str,
    *,
    subject: str = "Test newsletter",
    sender: str = "newsletter@example.com",
    recipient: str = "news@local.test",
    message_id: str = "<test@example.com>",
) -> bytes:
    return (
        f"From: {sender}\n"
        f"To: {recipient}\n"
        f"Subject: {subject}\n"
        f"Message-ID: {message_id}\n"
        "MIME-Version: 1.0\n"
        "Content-Type: text/plain; charset=UTF-8\n"
        "\n"
        f"{body}\n"
    ).encode("utf-8")


def make_payload(
    raw: bytes,
    *,
    message_id: str | None = None,
    sender: str = "newsletter@example.com",
    recipient: str = "news@local.test",
    subject: str | None = None,
) -> dict:
    email = {
        "envelope_from": sender,
        "envelope_to": recipient,
        "raw_mime_b64": base64.b64encode(raw).decode("ascii"),
    }
    if message_id is not None:
        email["message_id"] = message_id
    if subject is not None:
        email["subject"] = subject
    return {"emails": [email]}
