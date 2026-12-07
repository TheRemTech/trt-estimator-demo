"""Read-only link from a saved estimate to the co-N folders under the same house.

Does not write files, create directories, or read books/ or GnuCash.
Jobs grouping and job costing both call this so a co-N cannot be counted twice
or counted on the wrong parent.
"""

from __future__ import annotations

from pathlib import Path


def format_change_order_caption(entries: list | None) -> str:
    """CO-1 $N · CO-2 $N (lost). Unlinked rows say (not linked)."""
    parts: list[str] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "").strip()
        total = entry.get("total")
        try:
            money = f"${int(round(float(total))):,}"
        except (TypeError, ValueError):
            money = "—"
        bit = f"{label} {money}".strip()
        if not entry.get("linked"):
            bit += " (not linked)"
        elif entry.get("lost"):
            bit += " (lost)"
        if bit:
            parts.append(bit)
    return " · ".join(parts)


def _label_for(folder_name: str) -> str:
    name = str(folder_name or "").strip()
    if name.casefold().startswith("co-"):
        return "CO-" + name[3:]
    return name


def _under_jobs(house: Path) -> bool:
    """True when house is <books root>/<YYYY>/jobs/<JobKey>."""
    parent = house.parent
    year = parent.parent if parent is not None else None
    if parent.name != "jobs" or year is None:
        return False
    return len(year.name) == 4 and year.name.isdigit()


def _money_total(snap: dict):
    import job_ops

    total = job_ops.sold_total_from_snapshot(snap)
    if total is None:
        return None
    return round(float(total), 2)


def _non_co_work_dirs(house: Path) -> list[Path]:
    from job_books import SPECIAL_KEYS, _NOT_INNER, is_change_order_work

    found: list[Path] = []
    if not house.is_dir():
        return found
    for child in house.iterdir():
        if not child.is_dir():
            continue
        name = child.name
        if name.startswith(".") or name in _NOT_INNER or name in SPECIAL_KEYS:
            continue
        if is_change_order_work(name):
            continue
        found.append(child)
    return found


def _is_co_snapshot(snap: dict) -> bool:
    from job_books import is_change_order_work

    if str(snap.get("doc_kind") or "") == "change_order":
        return True
    return is_change_order_work(str(snap.get("work") or ""))


def _winner_xlsx(work_dir: Path) -> Path | None:
    """Highest _vN parent estimate in this work folder. Older revisions lose ties to the newer file."""
    import job_quote_book
    import saved_estimates

    est = work_dir / "estimates"
    if not est.is_dir():
        return None
    best: tuple[tuple, Path] | None = None
    for path in est.glob("*.xlsx"):
        if not path.is_file() or path.name.startswith("~$"):
            continue
        snap = saved_estimates.read_snapshot(path)
        if _is_co_snapshot(snap):
            continue
        rank = (job_quote_book.revision_from_filename(path.name), path.stat().st_mtime)
        if best is None or rank > best[0]:
            best = (rank, path)
    return None if best is None else best[1]


def _stamp(path: Path) -> tuple:
    import saved_estimates

    snap = saved_estimates.read_snapshot(path)
    text = str(snap.get("updated_at") or snap.get("last_opened_at") or snap.get("created_at") or "")
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0
    return (text, mtime)


def linked_change_orders(parent_xlsx) -> list[dict]:
    """Latest _vN in each co-N folder, linked to this parent estimate.

 Open and Won count. Lost is returned with counted False so the card can
 show it and the money can skip it. A blank original links only when the
 house has one non-co work folder; otherwise it is unlinked and shown on
 the newest parent row only.
 """
    import saved_estimates
    from job_books import is_change_order_work
    from test_paths import is_test_label

    path = Path(parent_xlsx)
    snap = saved_estimates.read_snapshot(path)
    if _is_co_snapshot(snap):
        return []
    if is_test_label(snap.get("job_key"), snap.get("last_name"), snap.get("customer_name"), path):
        return []
    import job_ops

    work_dir = job_ops.work_folder_from_xlsx(path)
    house = job_ops.house_folder_from_work(work_dir)
    if not _under_jobs(house):
        return []
    winner = _winner_xlsx(work_dir)
    if winner is None or winner.resolve() != path.resolve():
        return []

    parent_work = str(snap.get("work") or work_dir.name or "").strip()
    non_co = _non_co_work_dirs(house)
    winners = [item for item in (_winner_xlsx(folder) for folder in non_co) if item is not None]
    newest = max(winners, key=_stamp) if winners else None
    show_unlinked = newest is not None and newest.resolve() == path.resolve()

    import job_quote_book

    entries: list[dict] = []
    if not house.is_dir():
        return entries
    for child in sorted(house.iterdir(), key=lambda item: item.name.casefold()):
        if not child.is_dir() or not is_change_order_work(child.name):
            continue
        est = child / "estimates"
        if not est.is_dir():
            continue
        files = [
            item
            for item in est.glob("ChangeOrder_*.xlsx")
            if item.is_file() and not item.name.startswith("~$")
        ]
        if not files:
            continue
        latest = max(
            files,
            key=lambda item: (job_quote_book.revision_from_filename(item.name), item.stat().st_mtime),
        )
        co_snap = saved_estimates.read_snapshot(latest)
        of = co_snap.get("change_order_of") if isinstance(co_snap.get("change_order_of"), dict) else {}
        original_work = str(of.get("original_work") or "").strip()
        if original_work:
            if original_work.casefold() != parent_work.casefold():
                continue
            linked = True
        elif len(non_co) == 1:
            linked = True
        else:
            linked = False
            if not show_unlinked:
                continue
        status = saved_estimates.normalize_status(co_snap.get("status") or "open")
        lost = status == "lost"
        counted = bool(linked) and status in {"open", "won"}
        entries.append(
            {
                "co": child.name,
                "label": _label_for(child.name),
                "total": _money_total(co_snap),
                "xlsx": latest,
                "quote_number": str(co_snap.get("quote_number") or ""),
                "status": status,
                "revision": job_quote_book.revision_from_filename(latest.name),
                "linked": linked,
                "counted": counted,
                "lost": lost,
            }
        )
    return entries
