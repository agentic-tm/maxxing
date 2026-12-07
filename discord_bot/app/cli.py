from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import sys
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path

from app.ai.client import build_ai_client
from app.config import Settings, get_settings, normalize_address
from app.db import Database
from app.services.digest import DigestService
from app.services.events.service import SyncBusyError, sync_events
from app.services.posts import PostLifecycle, PostRepository
from app.services.processor import Processor


def _load_metadata(raw: bytes) -> dict[str, str]:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    return {
        "message_id": str(message.get("message-id") or "").strip(),
        "from": normalize_address(parseaddr(str(message.get("from") or ""))[1]),
        "to": normalize_address(parseaddr(str(message.get("to") or ""))[1]),
        "subject": str(message.get("subject") or "").strip(),
    }


def _print_digest(digest: dict) -> None:
    print(f"\nDigest #{digest['id']} — {digest.get('subject') or '(no subject)'}")
    print(f"From: {digest.get('envelope_from')}  Received: {digest.get('received_at')}")
    print(f"Model: {digest.get('model')}  Items: {len(digest.get('items', []))}")
    print("-" * 60)
    print(digest["overview"])
    for index, item in enumerate(digest.get("items", []), start=1):
        print(f"\n[{index}] {item['title']}")
        print(f"    {item['summary']}")
        print(f"    {item['url']}")
        if item.get("tags"):
            print(f"    tags: {', '.join(item['tags'])}")


def _build_processor(
    settings: Settings,
) -> tuple[Database, Processor, object]:
    db = Database(settings.database_url)
    db.initialize()
    post_lifecycle = PostLifecycle(PostRepository(db), settings)
    post_lifecycle.ensure_collecting_post()
    client = build_ai_client(settings)
    service = DigestService(
        client,
        max_input_chars=settings.ai_max_input_chars,
        max_chunks=settings.ai_max_chunks,
        max_items=settings.ai_max_items,
    )
    processor = Processor(db, settings, service, post_lifecycle)
    return db, processor, client


async def _process_pending(processor: Processor, client: object) -> int:
    try:
        return await processor.process_until_idle()
    finally:
        close = getattr(client, "aclose", None)
        if close is not None:
            await close()


def cmd_ingest(args: argparse.Namespace, settings: Settings) -> int:
    db, processor, client = _build_processor(settings)
    inserted: list[int] = []

    for path_value in args.paths:
        path = Path(path_value)
        if not path.exists():
            print(f"Missing file: {path}", file=sys.stderr)
            return 1

        raw = path.read_bytes()
        if len(raw) > settings.max_email_bytes:
            print(f"Email too large: {path}", file=sys.stderr)
            return 1

        metadata = _load_metadata(raw)
        envelope_from = normalize_address(args.sender or metadata["from"])
        envelope_to = normalize_address(args.recipient or metadata["to"])
        if not envelope_from or not envelope_to:
            print(
                f"Could not determine From/To for {path}; use --from/--to.",
                file=sys.stderr,
            )
            return 1
        if not settings.is_sender_allowed(envelope_from):
            print(
                f"Sender is not allowlisted: {envelope_from}",
                file=sys.stderr,
            )
            return 1

        message_id = (
            args.message_id
            if args.message_id and len(args.paths) == 1
            else metadata["message_id"]
        )
        if not message_id:
            message_id = hashlib.sha256(raw).hexdigest()

        email_id, duplicate = db.insert_email(
            message_id=message_id,
            envelope_from=envelope_from,
            envelope_to=envelope_to,
            subject=metadata["subject"] or None,
            received_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            raw_size=len(raw),
            raw_mime=raw,
        )
        print(
            f"{path}: email_id={email_id} "
            f"{'duplicate' if duplicate else 'queued'}"
        )
        if not duplicate:
            inserted.append(email_id)

    processed = asyncio.run(_process_pending(processor, client))
    print(f"Processed {processed} email(s)")

    for email_id in inserted:
        email = db.get_email(email_id)
        digest = db.get_digest_for_email(email_id)
        print(
            f"email_id={email_id} status={email['status'] if email else 'missing'}"
        )
        if digest:
            _print_digest(digest)
        elif email and email.get("error"):
            print(f"error: {email['error']}", file=sys.stderr)

    return 0


def cmd_process(args: argparse.Namespace, settings: Settings) -> int:
    db, processor, client = _build_processor(settings)
    processed = asyncio.run(_process_pending(processor, client))
    print(f"Processed {processed} email(s)")
    print(f"Queue: {db.count_by_status()}")
    return 0


def cmd_reprocess(args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.database_url)
    db.initialize()
    if db.get_email(args.email_id) is None:
        print(f"Email {args.email_id} not found.", file=sys.stderr)
        return 1

    db.reset_for_reprocess(args.email_id)
    _, processor, client = _build_processor(settings)
    processed = asyncio.run(_process_pending(processor, client))

    email = db.get_email(args.email_id)
    digest = db.get_digest_for_email(args.email_id)
    if args.json:
        print(
            json.dumps(
                {"processed": processed, "email": email, "digest": digest},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print(f"Processed {processed} email(s)")
    print(
        f"email_id={args.email_id} "
        f"status={email['status'] if email else 'missing'}"
    )
    if digest:
        _print_digest(digest)
    elif email and email.get("error"):
        print(f"error: {email['error']}", file=sys.stderr)
    return 0


def cmd_latest(args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.database_url)
    db.initialize()
    digests = db.list_digests(limit=1)
    if not digests:
        print("No digests yet.")
        return 1

    digest = db.get_digest(int(digests[0]["id"]))
    if digest is None:
        print("Digest not found.", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(digest, indent=2, ensure_ascii=False))
    else:
        _print_digest(digest)
    return 0


def cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.database_url)
    db.initialize()
    email = db.get_email(args.email_id)
    if email is None:
        print(f"Email {args.email_id} not found.", file=sys.stderr)
        return 1

    digest = db.get_digest_for_email(args.email_id)
    payload = {
        "email": email,
        "digest": digest,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(json.dumps(email, indent=2, ensure_ascii=False))
        if digest:
            _print_digest(digest)
    return 0


def cmd_list(args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.database_url)
    db.initialize()
    items = db.list_digests(limit=args.limit)
    if args.json:
        print(json.dumps(items, indent=2, ensure_ascii=False))
    else:
        if not items:
            print("No digests yet.")
            return 0
        for item in items:
            print(
                f"#{item['id']}  {item['subject'] or '(no subject)'}  "
                f"items={item['item_count']}  {item['created_at']}"
            )
    return 0


def cmd_events_sync(args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.database_url)
    db.initialize()

    try:
        result = asyncio.run(
            sync_events(
                db,
                settings,
                source_names=set(args.source) if args.source else None,
                dry_run=args.dry_run,
            )
        )
    except SyncBusyError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI reports failures
        print(f"Event sync failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        prefix = "[dry run] " if result.dry_run else ""
        print(f"{prefix}Event sync: {result.status}")
        print(
            f"Sources: {result.sources_ok} ok, "
            f"{result.sources_failed} failed"
        )
        print(
            f"Events: {result.events_found} found, "
            f"{result.events_new} new, "
            f"{result.events_updated} updated"
        )
        for error in result.errors:
            print(f"  - {error.source}: {error.error}", file=sys.stderr)

    return 0 if result.status in {"ok", "partial"} else 1


def cmd_events_list(args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.database_url)
    db.initialize()
    items, total = db.list_events(
        limit=args.limit,
        offset=args.offset,
        source=args.source,
        include_past=args.include_past,
        unposted=args.unposted,
    )

    if args.json:
        print(
            json.dumps(
                {"items": items, "total": total, "limit": args.limit, "offset": args.offset},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if not items:
        print("No events found.")
        return 0

    for item in items:
        venue = item.get("address") or item.get("location") or "Timișoara"
        posted = item.get("posted_at") or "unposted"
        print(
            f"[{item['id']}] {item['start_at']}  {item['title']}\n"
            f"    {venue}  ({item['source']})  {posted}"
        )
    print(f"\n{total} event(s) total")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Local backend CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    ingest_parser = subparsers.add_parser(
        "ingest",
        help="Ingest .eml file(s) and process them immediately",
    )
    ingest_parser.add_argument("paths", nargs="+", help="Path(s) to .eml files")
    ingest_parser.add_argument("--from", dest="sender", help="Override envelope sender")
    ingest_parser.add_argument("--to", dest="recipient", help="Override envelope recipient")
    ingest_parser.add_argument("--message-id", help="Override Message-ID (single file)")
    ingest_parser.set_defaults(func=cmd_ingest)

    process_parser = subparsers.add_parser(
        "process",
        help="Process all queued or retryable emails",
    )
    process_parser.set_defaults(func=cmd_process)

    reprocess_parser = subparsers.add_parser(
        "reprocess",
        help="Requeue one email and replace its existing digest",
    )
    reprocess_parser.add_argument("email_id", type=int)
    reprocess_parser.add_argument("--json", action="store_true")
    reprocess_parser.set_defaults(func=cmd_reprocess)

    latest_parser = subparsers.add_parser("latest", help="Show the newest digest")
    latest_parser.add_argument("--json", action="store_true")
    latest_parser.set_defaults(func=cmd_latest)

    status_parser = subparsers.add_parser("status", help="Show one email and its digest")
    status_parser.add_argument("email_id", type=int)
    status_parser.add_argument("--json", action="store_true")
    status_parser.set_defaults(func=cmd_status)

    list_parser = subparsers.add_parser("list", help="List recent digests")
    list_parser.add_argument("--limit", type=int, default=20)
    list_parser.add_argument("--json", action="store_true")
    list_parser.set_defaults(func=cmd_list)

    events_sync_parser = subparsers.add_parser(
        "events-sync",
        help="Fetch upcoming Luma events and upsert them",
    )
    events_sync_parser.add_argument(
        "--source",
        action="append",
        help="Limit to a source name; may be repeated",
    )
    events_sync_parser.add_argument("--dry-run", action="store_true")
    events_sync_parser.add_argument("--json", action="store_true")
    events_sync_parser.set_defaults(func=cmd_events_sync)

    events_list_parser = subparsers.add_parser(
        "events-list",
        help="List stored events",
    )
    events_list_parser.add_argument("--limit", type=int, default=20)
    events_list_parser.add_argument("--offset", type=int, default=0)
    events_list_parser.add_argument("--source")
    events_list_parser.add_argument("--include-past", action="store_true")
    events_list_parser.add_argument("--unposted", action="store_true")
    events_list_parser.add_argument("--json", action="store_true")
    events_list_parser.set_defaults(func=cmd_events_list)

    return parser


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args, settings))


if __name__ == "__main__":
    raise SystemExit(main())
