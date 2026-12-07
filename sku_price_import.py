"""Paste or upload supplier prices into sku_book.json.

Dry run unless you pass --apply or click Apply. No network. Unknown SKUs
are listed and never added. A backup is written before any apply.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

DEFAULT_BOOK = Path(__file__).resolve().parent / "sample_sku_book.json"
STALE_DAYS = 60
EMPTY_PREVIEW = (
    "Paste the price file, or upload one, then preview. Nothing was changed."
)
BAD_PREVIEW = (
    "That is not a price file yet. Paste the JSON list of prices, or upload the file. "
    "Nothing was changed."
)


def preview_input_message(text: str) -> str:
    """A friendly note when the preview box is empty. Blank when there is text."""
    if str(text or "").strip():
        return ""
    return EMPTY_PREVIEW


def friendly_price_error(exc: BaseException) -> str:
    """Hide the raw parser line. The price file was not changed."""
    if isinstance(exc, json.JSONDecodeError) or "Expecting value" in str(exc):
        return BAD_PREVIEW
    return "That price file could not be read. Check it and try the preview again. Nothing was changed."


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _as_date(value: object) -> Optional[date]:
    if isinstance(value, date):
        return value
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _has_price(item: dict) -> bool:
    val = item.get("last_price")
    if val is None or val == "":
        return False
    try:
        float(val)
    except (TypeError, ValueError):
        return False
    return True


def _sku_label(item: dict) -> str:
    internet = str(item.get("internet") or "").strip()
    if internet:
        return internet
    return str(item.get("id") or "").strip()


def load_book(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("sku_book.json needs an items list.")
    return data


def stale_items(book_path: Path, *, today: Optional[date] = None, days: int = STALE_DAYS) -> list[dict]:
    """SKUs with no price, no date, or a date older than ``days``. Reads only."""
    day = today or date.today()
    cutoff = day - timedelta(days=int(days))
    data = load_book(book_path)
    out: list[dict] = []
    for item in data["items"]:
        if not isinstance(item, dict):
            continue
        priced = _has_price(item)
        as_of = _as_date(item.get("last_price_as_of"))
        if not priced:
            why = "no price"
        elif as_of is None:
            why = "no date"
        elif as_of < cutoff:
            why = f"older than {int(days)} days"
        else:
            continue
        price = item.get("last_price") if priced else None
        out.append(
            {
                "sku": _sku_label(item),
                "id": str(item.get("id") or ""),
                "name": str(item.get("name") or ""),
                "price": price,
                "as_of": as_of.isoformat() if as_of else "",
                "why": why,
            }
        )
    return out


def parse_price_rows(payload: object) -> list[dict]:
    """Accept a list of {sku, price, as_of, source}. Reject anything else."""
    if isinstance(payload, str):
        payload = json.loads(payload)
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        payload = payload["items"]
    if not isinstance(payload, list):
        raise ValueError("Price file must be a JSON list.")
    rows: list[dict] = []
    errors: list[str] = []
    for i, raw in enumerate(payload, start=1):
        if not isinstance(raw, dict):
            errors.append(f"Row {i} is not an object.")
            continue
        sku = str(raw.get("sku") or "").strip()
        if not sku:
            errors.append(f"Row {i} has no sku.")
            continue
        try:
            price = round(float(raw.get("price")), 2)
        except (TypeError, ValueError):
            errors.append(f"Row {i} ({sku}) has no price.")
            continue
        if price < 0:
            errors.append(f"Row {i} ({sku}) price is negative.")
            continue
        as_of = _as_date(raw.get("as_of"))
        if as_of is None:
            errors.append(f"Row {i} ({sku}) needs as_of as YYYY-MM-DD.")
            continue
        source = " ".join(str(raw.get("source") or "").split())
        rows.append(
            {
                "sku": sku,
                "price": price,
                "as_of": as_of.isoformat(),
                "source": source,
            }
        )
    if errors:
        raise ValueError(" ".join(errors))
    return rows


def _index(items: list) -> tuple[dict[str, int], dict[str, list[int]]]:
    by_id: dict[str, int] = {}
    by_net: dict[str, list[int]] = {}
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        ident = str(item.get("id") or "").strip().casefold()
        if ident and ident not in by_id:
            by_id[ident] = i
        net = str(item.get("internet") or "").strip()
        if net:
            by_net.setdefault(net, []).append(i)
    return by_id, by_net


def _find_item(items: list, sku: str) -> Optional[int]:
    by_id, by_net = _index(items)
    key = str(sku or "").strip()
    if not key:
        return None
    hit = by_id.get(key.casefold())
    if hit is not None:
        return hit
    nets = by_net.get(key) or []
    if len(nets) == 1:
        return nets[0]
    return None


def preview(rows: list[dict], book_path: Path) -> dict:
    """Old-to-new diff. Does not write the book or open a network connection."""
    data = load_book(book_path)
    items = data["items"]
    updates: list[dict] = []
    unchanged: list[dict] = []
    unknown: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        sku = row["sku"]
        if sku in seen:
            continue
        seen.add(sku)
        idx = _find_item(items, sku)
        if idx is None:
            unknown.append(dict(row))
            continue
        item = items[idx]
        old_price = item.get("last_price") if _has_price(item) else None
        old_as_of = str(item.get("last_price_as_of") or "")
        old_source = str(item.get("last_price_source") or "")
        new_price = row["price"]
        same_price = old_price is not None and round(float(old_price), 2) == round(float(new_price), 2)
        same = same_price and old_as_of[:10] == row["as_of"] and old_source == row["source"]
        entry = {
            "sku": sku,
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or ""),
            "old_price": old_price,
            "new_price": new_price,
            "old_as_of": old_as_of[:10],
            "new_as_of": row["as_of"],
            "old_source": old_source,
            "new_source": row["source"],
        }
        if same:
            unchanged.append(entry)
        else:
            updates.append(entry)
    return {
        "updates": updates,
        "unchanged": unchanged,
        "unknown": unknown,
        "applied": False,
    }


def _backup_path(book_path: Path, day: date) -> Path:
    stamp = day.strftime("%Y%m%d")
    base = Path(str(book_path) + f".bak-pre-{stamp}-skuimport")
    if not base.exists():
        return base
    n = 2
    while True:
        candidate = Path(str(base) + f"-{n}")
        if not candidate.exists():
            return candidate
        n += 1


def apply_prices(rows: list[dict], book_path: Path, *, today: Optional[date] = None) -> dict:
    """Write matched prices only. Unknown SKUs are not added. Backup first."""
    import app_users

    app_users.gate_as("sku_book", ValueError)          #: SKU book prices
    book_path = Path(book_path)
    diff = preview(rows, book_path)
    sha_before = file_sha256(book_path)
    if not diff["updates"]:
        diff["sha_before"] = sha_before
        diff["sha_after"] = sha_before
        diff["backup"] = None
        diff["applied"] = False
        return diff
    day = today or date.today()
    backup = _backup_path(book_path, day)
    shutil.copy2(book_path, backup)
    data = load_book(book_path)
    items = data["items"]
    before_count = len(items)
    for entry in diff["updates"]:
        idx = _find_item(items, entry["sku"])
        if idx is None:
            continue
        item = items[idx]
        item["last_price"] = entry["new_price"]
        item["last_price_as_of"] = entry["new_as_of"]
        item["last_price_source"] = entry["new_source"]
    if len(items) != before_count:
        raise RuntimeError("Apply tried to add or drop a SKU. Nothing was saved.")
    text = json.dumps(data, indent=2) + "\n"
    tmp = book_path.with_suffix(book_path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(book_path)
    diff["applied"] = True
    diff["backup"] = str(backup)
    diff["sha_before"] = sha_before
    diff["sha_after"] = file_sha256(book_path)
    return diff


def format_preview(diff: dict) -> str:
    lines = ["Dry run. Nothing was written.", ""]
    updates = diff.get("updates") or []
    if not updates:
        lines.append("No price changes.")
    else:
        lines.append("Old → new")
        for row in updates:
            old = "—" if row.get("old_price") in (None, "") else f"${float(row['old_price']):,.2f}"
            lines.append(
                f"  {row['sku']}  {old} ({row.get('old_as_of') or 'no date'})"
                f"  →  ${float(row['new_price']):,.2f} ({row['new_as_of']})"
                f"  {row.get('new_source') or ''}".rstrip()
            )
    unknown = diff.get("unknown") or []
    if unknown:
        lines.append("")
        lines.append("Unknown SKUs (not added)")
        for row in unknown:
            lines.append(f"  {row['sku']}")
    unchanged = diff.get("unchanged") or []
    if unchanged:
        lines.append("")
        lines.append(f"Unchanged: {len(unchanged)}")
    return "\n".join(lines) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dry-run supplier prices into sku_book.json. Pass --apply to write."
    )
    parser.add_argument("json_path", nargs="?", help="JSON file of [{sku, price, as_of, source}]")
    parser.add_argument("--apply", action="store_true", help="Write matched prices after a backup")
    parser.add_argument("--book", default=str(DEFAULT_BOOK), help="sku_book.json path")
    args = parser.parse_args(argv)
    if not args.json_path:
        parser.error("Give a JSON file.")
    raw = json.loads(Path(args.json_path).read_text(encoding="utf-8"))
    rows = parse_price_rows(raw)
    book = Path(args.book)
    if args.apply:
        diff = apply_prices(rows, book)
    else:
        diff = preview(rows, book)
    sys.stdout.write(format_preview(diff))
    if args.apply and diff.get("applied"):
        sys.stdout.write(f"Backup: {diff.get('backup')}\n")
        sys.stdout.write(f"sha before: {diff.get('sha_before')}\n")
        sys.stdout.write(f"sha after:  {diff.get('sha_after')}\n")
    elif args.apply:
        sys.stdout.write("Apply made no changes.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
