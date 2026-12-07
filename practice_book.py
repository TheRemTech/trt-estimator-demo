"""Fake GnuCash practice book for Qwen Books.

The chart mirrors the shop accounts used by the auto-sort rules. The file is
synthetic. Reset copies it into a sandbox. The sort writes drafts beside it
and does not post transactions.

The sandbox is never the live books folder. ``TRT_BOOKS_ROOT`` and
``books_config.json`` are read through ``job_books`` and then refused as a
write target.
"""

from __future__ import annotations

import gzip
import io
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import job_books

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "practice-book"
CHART_XML_NAME = "TRT-PRACTICE.gnucash.xml"
PRACTICE_GNUCASH_NAME = "TRT-PRACTICE.gnucash"
MARKER_NAME = "PRACTICE-BOOK.txt"
MARKER_TEXT = (
    "FAKE practice book for Qwen Books.\n"
    "No real customers. No real money.\n"
    "Drafts only. Do not point this folder at the live books.\n"
)

# Full name, GnuCash type, parent full name.
# Leaf names keep the shop's wording, including the Ram dump-run account.
ACCOUNTS: tuple[tuple[str, str, Optional[str]], ...] = (
    ("Root Account", "ROOT", None),
    ("Assets", "ASSET", "Root Account"),
    ("Assets:ExampleCU Business Checking", "BANK", "Assets"),
    ("Assets:Venmo clearing", "BANK", "Assets"),
    ("Liabilities", "LIABILITY", "Root Account"),
    ("Liabilities:Example Card", "CREDIT", "Liabilities"),
    ("Liabilities:Sam's Club Card", "CREDIT", "Liabilities"),
    ("Liabilities:ExampleCU Truck Loan", "LIABILITY", "Liabilities"),
    ("Equity", "EQUITY", "Root Account"),
    ("Equity:Owner draws", "EQUITY", "Equity"),
    ("Equity:Owner contributions", "EQUITY", "Equity"),
    ("Equity:Opening Balances", "EQUITY", "Equity"),
    ("Income", "INCOME", "Root Account"),
    ("Income:Other income", "INCOME", "Income"),
    ("Income:Kitchen", "INCOME", "Income"),
    ("Income:Bathroom", "INCOME", "Income"),
    ("Income:Other jobs", "INCOME", "Income"),
    ("Materials", "EXPENSE", "Root Account"),
    ("Overhead", "EXPENSE", "Root Account"),
    ("Overhead:Advertising", "EXPENSE", "Overhead"),
    ("Overhead:GEAR-ads", "EXPENSE", "Overhead"),
    ("Overhead:Phone / software", "EXPENSE", "Overhead"),
    ("Overhead:Dodge Ram (dump runs) - actual cost", "EXPENSE", "Overhead"),
    ("Overhead:Truck loan interest", "EXPENSE", "Overhead"),
    ("Overhead:Office / storage", "EXPENSE", "Overhead"),
    ("Overhead:Truck / fuel / OVERHEAD-truck", "EXPENSE", "Overhead"),
    ("Overhead:Tolls and parking", "EXPENSE", "Overhead"),
    ("Overhead:Insurance", "EXPENSE", "Overhead"),
    ("Overhead:Tools", "EXPENSE", "Overhead"),
    ("Overhead:Bank / Venmo fees", "EXPENSE", "Overhead"),
    ("Overhead:Bank fees", "EXPENSE", "Overhead"),
)

REQUIRED_FULL_NAMES = (
    "Income",
    "Materials",
    "Overhead:Advertising",
    "Overhead:Phone / software",
    "Overhead",
    "Overhead:Dodge Ram (dump runs) - actual cost",
    "Equity:Owner draws",
    "Equity:Owner contributions",
    "Liabilities:ExampleCU Truck Loan",
)


class PracticeBookError(Exception):
    """The practice book would leave its sandbox or the chart is unusable."""


def known_accounts() -> set[str]:
    return {full for full, _type, _parent in ACCOUNTS}


def _guid(number: int) -> str:
    return f"{number:032x}"


def _xml_text(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _leaf(full: str) -> str:
    if ":" not in full:
        return full
    return full.split(":", 1)[1]


def build_gnucash_xml() -> str:
    """Synthetic GnuCash XML. One fake opening balance. No customers."""
    ids = {full: _guid(index + 1) for index, (full, _type, _parent) in enumerate(ACCOUNTS)}
    blocks: list[str] = []
    for full, act_type, parent in ACCOUNTS:
        parent_xml = ""
        if parent is not None:
            parent_xml = f'  <act:parent type="guid">{ids[parent]}</act:parent>\n'
        commodity = ""
        if act_type != "ROOT":
            commodity = (
                "  <act:commodity>\n"
                "    <cmdty:space>ISO4217</cmdty:space>\n"
                "    <cmdty:id>USD</cmdty:id>\n"
                "  </act:commodity>\n"
            )
        blocks.append(
            "<gnc:account version=\"2.0.0\">\n"
            f"  <act:name>{_xml_text(_leaf(full))}</act:name>\n"
            f'  <act:id type="guid">{ids[full]}</act:id>\n'
            f"  <act:type>{act_type}</act:type>\n"
            f"{commodity}"
            f"{parent_xml}"
            "</gnc:account>\n"
        )
    checking = ids["Assets:ExampleCU Business Checking"]
    opening = ids["Equity:Opening Balances"]
    # 1000.00 fake opening balance, in GnuCash numerator/100 form.
    transaction = (
        "<gnc:transaction version=\"2.0.0\">\n"
        f'  <trn:id type="guid">{_guid(len(ACCOUNTS) + 1)}</trn:id>\n'
        "  <trn:currency>\n"
        "    <cmdty:space>ISO4217</cmdty:space>\n"
        "    <cmdty:id>USD</cmdty:id>\n"
        "  </trn:currency>\n"
        "  <trn:date-posted>\n"
        "    <ts:date>2026-08-01 00:00:00 +0000</ts:date>\n"
        "  </trn:date-posted>\n"
        "  <trn:date-entered>\n"
        "    <ts:date>2026-08-01 00:00:00 +0000</ts:date>\n"
        "  </trn:date-entered>\n"
        "  <trn:description>FAKE opening balance — practice book only</trn:description>\n"
        "  <trn:splits>\n"
        "    <trn:split>\n"
        f'      <split:id type="guid">{_guid(len(ACCOUNTS) + 2)}</split:id>\n'
        "      <split:reconciled-state>n</split:reconciled-state>\n"
        "      <split:value>100000/100</split:value>\n"
        "      <split:quantity>100000/100</split:quantity>\n"
        f'      <split:account type="guid">{checking}</split:account>\n'
        "    </trn:split>\n"
        "    <trn:split>\n"
        f'      <split:id type="guid">{_guid(len(ACCOUNTS) + 3)}</split:id>\n'
        "      <split:reconciled-state>n</split:reconciled-state>\n"
        "      <split:value>-100000/100</split:value>\n"
        "      <split:quantity>-100000/100</split:quantity>\n"
        f'      <split:account type="guid">{opening}</split:account>\n'
        "    </trn:split>\n"
        "  </trn:splits>\n"
        "</gnc:transaction>\n"
    )
    body = "".join(blocks)
    return (
        "<?xml version=\"1.0\" encoding=\"utf-8\" ?>\n"
        "<gnc-v2\n"
        "     xmlns:gnc=\"http://www.gnucash.org/XML/gnc\"\n"
        "     xmlns:act=\"http://www.gnucash.org/XML/act\"\n"
        "     xmlns:book=\"http://www.gnucash.org/XML/book\"\n"
        "     xmlns:cd=\"http://www.gnucash.org/XML/cd\"\n"
        "     xmlns:cmdty=\"http://www.gnucash.org/XML/cmdty\"\n"
        "     xmlns:split=\"http://www.gnucash.org/XML/split\"\n"
        "     xmlns:trn=\"http://www.gnucash.org/XML/trn\"\n"
        "     xmlns:ts=\"http://www.gnucash.org/XML/ts\">\n"
        "<gnc:count-data cd:type=\"book\">1</gnc:count-data>\n"
        "<gnc:book version=\"2.0.0\">\n"
        f'<book:id type="guid">{_guid(len(ACCOUNTS) + 4)}</book:id>\n'
        f'<gnc:count-data cd:type="account">{len(ACCOUNTS)}</gnc:count-data>\n'
        f"{body}"
        "<gnc:count-data cd:type=\"transaction\">1</gnc:count-data>\n"
        f"{transaction}"
        "</gnc:book>\n"
        "</gnc-v2>\n"
    )


def gzip_chart(xml: str) -> bytes:
    """Gzip with a fixed timestamp so the practice file does not change every run."""
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0, filename="") as handle:
        handle.write(xml.encode("utf-8"))
    return buffer.getvalue()


def full_account_paths(xml: str) -> list[str]:
    """Rebuild full names from the practice chart. Regex only, no XML parser."""
    import re

    blocks = re.findall(r"<gnc:account version=\"2.0.0\">(.*?)</gnc:account>", xml, re.S)
    nodes: dict[str, tuple[str, Optional[str]]] = {}
    for block in blocks:
        name = re.search(r"<act:name>([^<]*)</act:name>", block)
        guid = re.search(r'<act:id type="guid">([^<]+)</act:id>', block)
        parent = re.search(r'<act:parent type="guid">([^<]+)</act:parent>', block)
        if not name or not guid:
            continue
        nodes[guid.group(1)] = (name.group(1), parent.group(1) if parent else None)

    def full_name(guid: str) -> str:
        leaf, parent = nodes[guid]
        if parent is None or parent not in nodes:
            return leaf
        parent_full = full_name(parent)
        if parent_full == "Root Account":
            return leaf
        return f"{parent_full}:{leaf}"

    return [full_name(guid) for guid in nodes]


def configured_books_root() -> tuple[Optional[Path], str]:
    """Current books folder from the shared resolver. Does not create it."""
    path, source = job_books.resolved_books_root()
    return path, source


def _overlaps(left: Path, right: Path) -> bool:
    a = left.expanduser().resolve()
    b = right.expanduser().resolve()
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def assert_isolated(work: Path, configured: Optional[Path]) -> None:
    """Refuse a sandbox that is the live or configured books root."""
    target = Path(work).expanduser()
    if configured is not None and _overlaps(target, configured):
        raise PracticeBookError(
            "Refusing to use the configured books folder for the practice book. "
            "Set a different sandbox. The live books stay untouched."
        )
    resolved = target.resolve()
    if resolved.name.casefold() == "remediationtech":
        raise PracticeBookError("Refusing to use the live books folder.")
    for part in resolved.parts:
        if part.casefold() == "remediationtech":
            raise PracticeBookError("Refusing to put the practice book inside the live books folder.")
    # A live-year book in the sandbox is a stop sign, including before a reset wipe.
    if target.exists():
        for found in target.rglob("*"):
            if not found.is_file():
                continue
            if found.name.casefold() == PRACTICE_GNUCASH_NAME.casefold():
                continue
            if job_books.is_gnucash_path(found):
                raise PracticeBookError(
                    f"Refusing to touch {found.name}. The practice run only writes {PRACTICE_GNUCASH_NAME}."
                )


def default_work_dir() -> Path:
    """Sandbox under the test-files topic. Not the live books root."""
    from test_paths import sandbox

    return sandbox("qwen-books") / "practice-book"


def choose_work_dir(explicit: Optional[Path], configured: Optional[Path]) -> Path:
    if explicit is not None and str(explicit).strip():
        return Path(explicit)
    candidate = default_work_dir()
    if configured is not None and _overlaps(candidate, configured):
        raise PracticeBookError(
            "The practice sandbox sits inside the configured books folder. "
            "Pass a different folder. The live books stay untouched."
        )
    return candidate


def _assert_practice_gnucash(path: Path, work: Path) -> None:
    resolved = path.resolve()
    root = work.resolve()
    if resolved.parent != root:
        raise PracticeBookError("The practice GnuCash file must sit in the sandbox.")
    if resolved.name != PRACTICE_GNUCASH_NAME:
        raise PracticeBookError("Refusing to write any GnuCash file except the practice book.")
    if not resolved.is_relative_to(root):
        raise PracticeBookError("Refusing to write a GnuCash file outside the practice book.")


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def reset_practice_book(work: Path, configured: Optional[Path] = None) -> Path:
    """Replace the sandbox with the fixture chart and the fake CSV months.

 Writes ``TRT-PRACTICE.gnucash`` only. Any other GnuCash name is refused.
 """
    if configured is None:
        configured, _source = configured_books_root()
    assert_isolated(work, configured)
    target = Path(work).expanduser().resolve()
    if target.exists():
        marker = target / MARKER_NAME
        if any(target.iterdir()) and not marker.is_file():
            raise PracticeBookError(
                "Refusing to reset a folder that is not already a practice book."
            )
        assert_isolated(target, configured)
        # Never the real ~/Documents/TEST or a topic folder in it (2026-11-16 TEST-root wipe follow-up).
        from test_paths import safe_rmtree

        safe_rmtree(target)
    target.mkdir(parents=True)
    _write_bytes(target / MARKER_NAME, MARKER_TEXT.encode("utf-8"))
    xml = build_gnucash_xml()
    _write_bytes(target / CHART_XML_NAME, xml.encode("utf-8"))
    gnucash_path = target / PRACTICE_GNUCASH_NAME
    _assert_practice_gnucash(gnucash_path, target)
    _write_bytes(gnucash_path, gzip_chart(xml))
    rules = FIXTURE_DIR / "auto-sort-rules.csv"
    csv_dir = FIXTURE_DIR / "csv"
    if not rules.is_file() or not csv_dir.is_dir():
        raise PracticeBookError(f"Practice fixtures are missing in {FIXTURE_DIR}.")
    shutil.copyfile(rules, target / rules.name)
    dest_csv = target / "csv"
    dest_csv.mkdir()
    for source in sorted(csv_dir.glob("*.csv")):
        shutil.copyfile(source, dest_csv / source.name)
    return target


@contextmanager
def use_practice_root(work: Path, configured: Optional[Path]) -> Iterator[Path]:
    """Point the shared books-root resolver at the sandbox for this block only."""
    assert_isolated(work, configured)
    root = Path(work).expanduser().resolve()
    if not root.is_dir():
        raise PracticeBookError("Reset the practice book before running the sort.")
    previous = os.environ.get("TRT_BOOKS_ROOT")
    os.environ["TRT_BOOKS_ROOT"] = str(root)
    try:
        resolved = job_books.resolve_books_root()
        if resolved.resolve() != root:
            raise PracticeBookError("The books-root resolver did not stay on the practice book.")
        if configured is not None and _overlaps(resolved, configured):
            raise PracticeBookError("The books-root resolver is still on the configured books folder.")
        if job_books.is_gnucash_path(resolved):
            raise PracticeBookError("The practice root must be a folder, not a GnuCash file.")
        yield root
    finally:
        if previous is None:
            os.environ.pop("TRT_BOOKS_ROOT", None)
        else:
            os.environ["TRT_BOOKS_ROOT"] = previous
