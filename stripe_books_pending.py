"""Stripe clears whose books post waits on Stripe's real fee.

Path: <books_root>/_SYSTEM/stripe-books-pending.json
Lock: stripe-books-pending.lock

A card or ACH clear is not posted to GnuCash until Stripe's balance
transaction shows the fee. When the fee is still missing after the
clear-time retry, the clear is listed here. charge.updated, or
``tools/stripe_books_settle.py --pending --apply``, posts it at the real
fee and takes it off the list. Only clears deferred by this code are
listed. Older drafts are settled by invoice number with the same tool.
This module never reads or writes a GnuCash file or the invoice book.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from json_file import replace_json, with_file_lock

EASTERN = ZoneInfo("America/New_York")
FILE_NAME = "stripe-books-pending.json"
LOCK_NAME = "stripe-books-pending.lock"


def _paths(root) -> tuple[Path, Path]:
    system = Path(root) / "_SYSTEM"
    return system / FILE_NAME, system / LOCK_NAME


def _read(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        return {"pending": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"pending": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("pending"), dict):
        return {"pending": {}}
    return raw


def list_deferred(root) -> list[dict]:
    """Every deferred clear, oldest first. Each has payment_intent and invoice."""
    path, _lock = _paths(root)
    items = []
    for pi, item in (_read(path).get("pending") or {}).items():
        if not isinstance(item, dict):
            continue
        row = dict(item)
        row["payment_intent"] = str(pi)
        items.append(row)
    items.sort(key=lambda row: str(row.get("deferred_at") or ""))
    return items


def note_deferred(root, payment_intent: str, *, invoice: object, method: str, funding: str = "") -> dict:
    """List one clear as waiting on Stripe's fee. A second call keeps the first time."""
    pi = str(payment_intent or "").strip()
    if not pi:
        return {}
    path, lock = _paths(root)
    path.parent.mkdir(parents=True, exist_ok=True)

    def save() -> dict:
        data = _read(path)
        pending = data.setdefault("pending", {})
        current = pending.get(pi) if isinstance(pending.get(pi), dict) else {}
        item = {
            "invoice": str(invoice or current.get("invoice") or ""),
            "method": str(method or current.get("method") or ""),
            "funding": str(funding or current.get("funding") or ""),
            "deferred_at": str(
                current.get("deferred_at")
                or datetime.now(EASTERN).replace(microsecond=0).isoformat()
            ),
        }
        if current != item:
            pending[pi] = item
            replace_json(path, data)
        return item

    return with_file_lock(lock, save, timeout=10.0, busy="The pending books list is busy.")


def clear_deferred(root, payment_intent: str) -> bool:
    """Take one clear off the list. True when it was listed."""
    pi = str(payment_intent or "").strip()
    path, lock = _paths(root)
    if not pi or not path.is_file():
        return False

    def drop() -> bool:
        data = _read(path)
        pending = data.get("pending") or {}
        if pi not in pending:
            return False
        pending.pop(pi, None)
        data["pending"] = pending
        replace_json(path, data)
        return True

    return with_file_lock(lock, drop, timeout=10.0, busy="The pending books list is busy.")
