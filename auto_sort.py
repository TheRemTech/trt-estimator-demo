"""Sort imported charges with the practice-book rules.

Percents come from the rules file. Personal charges land on owner draw or
owner contribution. Unmatched, mixed-use, cash, and TBD shares stay on the
monthly review list. This module does not write GnuCash.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from money import money

_BANNED_TOKENS = ("6016", "0328", "0010")
_CARD_NUMBER = re.compile(r"\b\d{12,19}\b")
_TRAIL_PCT = re.compile(r"\s+(\d+\s*/\s*\d+|\d+(?:\.\d+)?\s*%)\s*$")
_PRICE = re.compile(r"\$\d+(?:\.\d+)?")
_FUEL = re.compile(r"\b(unlead(?:ed)?|diesel|gasoline|gas|fuel)\b", re.I)
_CASH = re.compile(r"\b(atm|zelle|cash withdrawal|withdrawal in cash|withdrawal at atm)\b", re.I)
_JOB = re.compile(r"\bjob\b", re.I)
_INTEREST = re.compile(r"finance charge|interest", re.I)

_PAID_FROM = {
    "business checking": "Assets:ExampleCU Business Checking",
    "Example Bank business checking": "Assets:ExampleCU Business Checking",
    "assets:Example Bank business checking": "Assets:ExampleCU Business Checking",
    "example card": "Liabilities:Example Card",
    "example card": "Liabilities:Example Card",
    "liabilities:example card": "Liabilities:Example Card",
    "sam's club card": "Liabilities:Sam's Club Card",
    "sams club card": "Liabilities:Sam's Club Card",
    "liabilities:sam's club card": "Liabilities:Sam's Club Card",
    "personal checking": "Personal Checking",
}

_FILE_PAID_FROM = {
    "business-checking.csv": "Business Checking",
    "example-card.csv": "Example Card",
}


class AutoSortError(Exception):
    """A rule or a charge cannot be sorted safely."""


@dataclass(frozen=True)
class SortRule:
    pattern: str
    source: str
    split: str
    accounts: str
    note: str


@dataclass(frozen=True)
class Charge:
    date: str
    memo: str
    amount: Decimal
    paid_from: str
    source_file: str


@dataclass
class SplitLine:
    account: str
    percent: str
    amount: str
    side: str
    kind: str


@dataclass
class Decision:
    date: str
    memo: str
    amount: str
    paid_from: str
    paid_from_account: str
    funding_account: str
    disposition: str
    why: str
    proposed: str
    rule: str
    personal_only: bool
    splits: list[SplitLine] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "date": self.date,
            "memo": self.memo,
            "amount": self.amount,
            "paid_from": self.paid_from,
            "paid_from_account": self.paid_from_account,
            "funding_account": self.funding_account,
            "disposition": self.disposition,
            "why": self.why,
            "proposed": self.proposed,
            "rule": self.rule,
            "personal_only": self.personal_only,
            "splits": [line.__dict__.copy() for line in self.splits],
        }


def load_rules(path: Path) -> list[SortRule]:
    raw = Path(path).read_text(encoding="utf-8")
    _reject_account_numbers(raw)
    rows = list(csv.DictReader(raw.splitlines()))
    if not rows:
        raise AutoSortError(f"No rules in {path}.")
    rules: list[SortRule] = []
    for row in rows:
        pattern = (row.get("Match pattern") or "").strip()
        if not pattern:
            raise AutoSortError("A rule is missing its match pattern.")
        rules.append(
            SortRule(
                pattern=pattern,
                source=(row.get("Source account") or "").strip(),
                split=(row.get("Split") or "").strip(),
                accounts=(row.get("GnuCash account(s)") or "").strip(),
                note=(row.get("Note") or "").strip(),
            )
        )
    return rules


def load_charges(csv_dir: Path) -> list[Charge]:
    charges: list[Charge] = []
    for path in sorted(Path(csv_dir).glob("*.csv")):
        default = _FILE_PAID_FROM.get(path.name)
        with path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                memo = (row.get("Description") or row.get("Memo") or "").strip()
                if not memo:
                    continue
                paid = (row.get("PaidFrom") or default or "").strip()
                if paid.casefold() not in _PAID_FROM:
                    raise AutoSortError(f"Unknown paid-from account on {memo!r}: {paid}")
                amount = money(row.get("Amount"))
                if amount is None or amount == 0:
                    raise AutoSortError(f"Charge {memo!r} needs a non-zero amount.")
                charges.append(
                    Charge(
                        date=_iso_date((row.get("Date") or "").strip()),
                        memo=memo,
                        amount=amount,
                        paid_from=_label(paid),
                        source_file=path.name,
                    )
                )
    charges.sort(key=lambda item: (item.date, item.memo, item.source_file))
    return charges


def sort_charges(charges: list[Charge], rules: list[SortRule], known: set[str]) -> list[Decision]:
    return [sort_charge(charge, rules, known) for charge in charges]


def sort_charge(charge: Charge, rules: list[SortRule], known: set[str]) -> Decision:
    rule = _best_rule(charge.memo, rules)
    paid_account = _PAID_FROM[charge.paid_from.casefold()]
    funding = "Equity:Owner contributions" if paid_account == "Personal Checking" else paid_account
    base = dict(
        date=charge.date,
        memo=charge.memo,
        amount=f"{charge.amount:.2f}",
        paid_from=charge.paid_from,
        paid_from_account=paid_account,
        funding_account=funding,
        rule=rule.pattern if rule else "",
    )
    if rule is None:
        why = _unmatched_why(charge.memo)
        proposed = "Ed names the account."
        if why == "cash":
            proposed = "Equity:Owner draws unless a receipt shows a business purchase."
        return Decision(
            **base,
            disposition="review",
            why=why,
            proposed=proposed,
            personal_only=False,
        )
    mode = _mode(rule)
    if mode == "review":
        return Decision(
            **base,
            disposition="review",
            why=_review_why(rule, charge.memo),
            proposed=rule.accounts,
            personal_only=False,
        )
    if _skip_personal_checking(rule) and paid_account == "Personal Checking":
        return Decision(
            **base,
            disposition="leave-out",
            why="personal — left out of the book",
            proposed="Left out. Personal money that did not go through the business.",
            personal_only=True,
        )
    personal_only = _personal_only(rule)
    if mode == "leave-out":
        if paid_account == "Personal Checking":
            return Decision(
                **base,
                disposition="leave-out",
                why="personal — left out of the book",
                proposed="Left out. Personal money that did not go through the business.",
                personal_only=True,
            )
        # A personal bill paid from a business account is an owner draw.
        pieces = [("Equity:Owner draws", "100", Decimal(1), "equity")]
        return _book(base, charge, pieces, personal_only=True, known=known)
    if mode == "loan":
        return _book_loan(base, charge, rule, known)
    if mode == "venmo":
        return _book_venmo(base, charge, rule, known)
    if mode == "direction":
        return _book_direction(base, charge, rule, known)
    if mode == "job-or-tools":
        account = "Materials" if _JOB.search(charge.memo) else "Overhead:Tools"
        if account not in known:
            raise AutoSortError(f"{account} is not in the practice book.")
        kind = _kind(account)
        return _book(base, charge, [(account, "100", Decimal(1), kind)], personal_only=False, known=known)
    if mode == "transfer":
        account = _strip_note(rule.accounts)
        if account not in known:
            raise AutoSortError(f"{account} is not in the practice book.")
        return _book(
            base,
            charge,
            [(account, "100", Decimal(1), _kind(account))],
            personal_only=False,
            known=known,
        )
    pieces = _percent_pieces(rule.accounts, known)
    return _book(base, charge, pieces, personal_only=personal_only, known=known)


def _book(
    base: dict,
    charge: Charge,
    pieces: list[tuple[str, str, Decimal, str]],
    *,
    personal_only: bool,
    known: set[str],
) -> Decision:
    weights = [piece[2] for piece in pieces]
    if abs(sum(weights) - Decimal(1)) > Decimal("0.0001"):
        raise AutoSortError(f"Shares for {charge.memo!r} do not add to 100%.")
    amounts = _allocate(abs(charge.amount), weights)
    money_out = charge.amount < 0
    splits: list[SplitLine] = []
    for (account, percent, _weight, kind), part in zip(pieces, amounts):
        if account not in known:
            raise AutoSortError(f"{account} is not in the practice book.")
        splits.append(
            SplitLine(
                account=account,
                percent=percent,
                amount=f"{part:.2f}",
                side="debit" if money_out else "credit",
                kind=kind,
            )
        )
    splits.append(
        SplitLine(
            account=base["funding_account"],
            percent="100",
            amount=f"{abs(charge.amount):.2f}",
            side="credit" if money_out else "debit",
            kind=_kind(base["funding_account"]),
        )
    )
    decision = Decision(
        **base,
        disposition="book",
        why="",
        proposed="",
        personal_only=personal_only,
        splits=splits,
    )
    _guard(decision)
    return decision


def _book_loan(base: dict, charge: Charge, rule: SortRule, known: set[str]) -> Decision:
    principal, interest, draw, expense_pct, draw_pct = _loan_parts(rule)
    if _INTEREST.search(charge.memo):
        weight_expense = Decimal(expense_pct) / Decimal(100)
        weight_draw = Decimal(draw_pct) / Decimal(100)
        pieces = [
            (interest, str(expense_pct), weight_expense, "expense"),
            (draw, str(draw_pct), weight_draw, "equity"),
        ]
    else:
        pieces = [(principal, "100", Decimal(1), "liability")]
    for account, _pct, _weight, _kind in pieces:
        if account not in known:
            raise AutoSortError(f"{account} is not in the practice book.")
    return _book(base, charge, pieces, personal_only=False, known=known)


def _book_venmo(base: dict, charge: Charge, rule: SortRule, known: set[str]) -> Decision:
    clearing = _via_account(rule.accounts)
    category = _job_category(charge.memo)
    if category is None:
        return Decision(
            **base,
            disposition="review",
            why="job category not named",
            proposed=rule.accounts,
            personal_only=False,
        )
    if category not in known or clearing not in known:
        raise AutoSortError("Venmo accounts are not in the practice book.")
    # Income through clearing, then the bank. Both legs are in the draft.
    income = _book(
        base,
        charge,
        [(category, "100", Decimal(1), "income")],
        personal_only=False,
        known=known,
    )
    income.splits.append(
        SplitLine(
            account=clearing,
            percent="100",
            amount=f"{abs(charge.amount):.2f}",
            side="debit",
            kind="asset",
        )
    )
    income.splits.append(
        SplitLine(
            account=clearing,
            percent="100",
            amount=f"{abs(charge.amount):.2f}",
            side="credit",
            kind="asset",
        )
    )
    _guard(income)
    return income


def _book_direction(base: dict, charge: Charge, rule: SortRule, known: set[str]) -> Decision:
    out_acct, in_acct = _direction_accounts(rule.accounts)
    account = out_acct if charge.amount < 0 else in_acct
    if account not in known:
        raise AutoSortError(f"{account} is not in the practice book.")
    return _book(
        base,
        charge,
        [(account, "100", Decimal(1), "equity")],
        personal_only=True,
        known=known,
    )


def _guard(decision: Decision) -> None:
    """Personal money is owner draw or owner contribution. Drafts must balance."""
    if decision.disposition != "book":
        return
    debits = Decimal("0.00")
    credits = Decimal("0.00")
    for line in decision.splits:
        amount = money(line.amount)
        if amount is None:
            raise AutoSortError("A split is missing its amount.")
        if line.side == "debit":
            debits += amount
        elif line.side == "credit":
            credits += amount
        else:
            raise AutoSortError("A split needs a debit or a credit.")
        if decision.personal_only and line.kind in {"expense", "income"}:
            raise AutoSortError(
                f"{decision.memo} is personal. It cannot be an expense or income."
            )
        if decision.personal_only and line.account.startswith("Equity:"):
            if line.account not in {"Equity:Owner draws", "Equity:Owner contributions"}:
                raise AutoSortError(f"{decision.memo} used {line.account}.")
    # Venmo adds a clearing wash, so each side counts the clearing twice.
    if debits != credits:
        raise AutoSortError(f"{decision.memo} does not balance ({debits} vs {credits}).")


def _mode(rule: SortRule) -> str:
    split = rule.split.casefold()
    accounts = rule.accounts.casefold()
    note = rule.note.casefold()
    if "tbd" in split or "tbd" in accounts:
        return "review"
    if split in {"review", "mixed"} or split.startswith("review"):
        return "review"
    if "monthly review" in note:
        return "review"
    if "not in trt book" in accounts:
        return "leave-out"
    if "principal" in split and "interest" in split:
        return "loan"
    if "<job category>" in accounts and " via " in accounts:
        return "venmo"
    if "(out)" in accounts and "(in)" in accounts:
        return "direction"
    if "if job" in accounts:
        return "job-or-tools"
    if split == "transfer":
        return "transfer"
    return "split"


def _personal_only(rule: SortRule) -> bool:
    blob = f"{rule.split} {rule.accounts} {rule.note}".casefold()
    if "100% personal" in blob or "not in trt book" in blob:
        return True
    if "not business expenses" in blob or "are not business" in blob:
        return True
    names = _target_names(rule.accounts)
    return bool(names) and all(name.startswith("Equity:") for name in names)


def _skip_personal_checking(rule: SortRule) -> bool:
    blob = f"{rule.split} {rule.accounts} {rule.note}".casefold()
    if "skip if personal" in blob or "not in trt book" in blob:
        return True
    if "100% personal" in blob:
        return True
    return False


def _review_why(rule: SortRule, memo: str) -> str:
    if _cash_like(memo):
        return "cash"
    blob = f"{rule.split} {rule.accounts}".casefold()
    if "tbd" in blob:
        return "TBD share"
    if _fuel_memo(memo) and "monthly review" in rule.note.casefold():
        return "monthly review"
    loose = _loose(memo)
    if "amazon" in loose or "walmart" in loose or "sams club" in loose:
        return "mixed-use"
    return "monthly review"


def _unmatched_why(memo: str) -> str:
    if _cash_like(memo):
        return "cash"
    return "no rule matched — new vendor"


def _cash_like(memo: str) -> bool:
    return _CASH.search(memo) is not None


def _fuel_memo(memo: str) -> bool:
    return _FUEL.search(memo) is not None


def _best_rule(memo: str, rules: list[SortRule]) -> SortRule | None:
    """Longer pattern wins. The same length keeps the earlier rule."""
    best: SortRule | None = None
    best_score = -1
    for rule in rules:
        score = _score(memo, rule.pattern)
        if score > best_score:
            best = rule
            best_score = score
    return best if best_score >= 0 else None


def _score(memo: str, pattern: str) -> int:
    best_len = -1
    for alt in _alternatives(pattern):
        if not _alt_matches(alt, memo):
            continue
        raw = alt
        if raw.casefold().endswith("(non-fuel)"):
            raw = raw[: -len("(non-fuel)")].strip()
        body, _aliases = _body_and_aliases(raw)
        length = len(re.sub(r"[^a-z0-9]+", "", body.casefold()))
        if length > best_len:
            best_len = length
    return best_len


def _alternatives(pattern: str) -> list[str]:
    return [part.strip() for part in pattern.split(" / ") if part.strip()]


def _alt_matches(alt: str, memo: str) -> bool:
    raw = alt.strip()
    non_fuel = False
    if raw.casefold().endswith("(non-fuel)"):
        non_fuel = True
        raw = raw[: -len("(non-fuel)")].strip()
    require_icloud = "icloud" in raw.casefold()
    body, aliases = _body_and_aliases(raw)
    if "..." in body:
        ok = _ordered_parts(body, memo)
    else:
        ok = _text_in(body, memo) if body else False
    if not ok and aliases:
        ok = any(_text_in(alias, memo) for alias in aliases)
    if not ok:
        return False
    if require_icloud and "icloud" not in memo.casefold():
        return False
    if non_fuel and _fuel_memo(memo):
        return False
    return True


def _body_and_aliases(raw: str) -> tuple[str, list[str]]:
    aliases: list[str] = []

    def _keep(match: re.Match[str]) -> str:
        inner = match.group(1)
        words = _PRICE.sub(" ", inner)
        words = re.sub(r"[^A-Za-z0-9.+@/-]+", " ", words).strip()
        if words and words.casefold() != "icloud":
            aliases.append(words)
        return " "

    body = re.sub(r"\(([^)]*)\)", _keep, raw)
    body = _PRICE.sub(" ", body)
    body = re.sub(r"\s+", " ", body).strip()
    return body, aliases


def _ordered_parts(body: str, memo: str) -> bool:
    parts = [_loose(part) for part in body.split("...") if part.strip()]
    if not parts:
        return False
    haystack = _loose(memo)
    start = 0
    for part in parts:
        found = haystack.find(part, start)
        if found < 0:
            return False
        start = found + len(part)
    return True


def _text_in(body: str, memo: str) -> bool:
    token = body.strip()
    if not token:
        return False
    if "*" in token:
        chunks = [re.escape(chunk) for chunk in re.split(r"\*+", token)]
        expr = ".*?".join(chunks)
        return re.search(expr, memo, re.I) is not None
    if " " not in token and re.fullmatch(r"[A-Za-z0-9@./+-]{1,40}", token):
        return re.search(rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])", memo, re.I) is not None
    needed = [word for word in _loose(token).split(" ") if word]
    have = [word for word in _loose(memo).split(" ") if word]
    index = 0
    for word in have:
        if index < len(needed) and word == needed[index]:
            index += 1
    return bool(needed) and index == len(needed)


def _loose(value: str) -> str:
    text = value.casefold().replace("'", "").replace("’", "")
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9*@.-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _percent_pieces(accounts: str, known: set[str]) -> list[tuple[str, str, Decimal, str]]:
    parts = [part.strip() for part in accounts.split("|")]
    pieces: list[tuple[str, str, Decimal, str]] = []
    for part in parts:
        name, token = _clean_piece(part)
        if name not in known:
            raise AutoSortError(f"{name} is not in the practice book.")
        if token is None:
            if len(parts) != 1:
                raise AutoSortError(f"Missing a percent on {name}.")
            token = "100"
        pieces.append((name, token.replace("%", "").replace(" ", ""), _weight(token), _kind(name)))
    return pieces


def _clean_piece(part: str) -> tuple[str, str | None]:
    """Drop a trailing note, then a trailing percent. Names may contain slashes."""
    text = _strip_note(part.strip())
    return _split_pct(text)


def _split_pct(part: str) -> tuple[str, str | None]:
    match = _TRAIL_PCT.search(part.strip())
    if not match:
        return part.strip(), None
    return part[: match.start()].strip(), match.group(1).strip()


def _strip_note(name: str) -> str:
    text = name.strip()
    if text.endswith(")") and " (" in text:
        head, _sep, _tail = text.rpartition(" (")
        return head.strip()
    return text


def _weight(token: str) -> Decimal:
    cleaned = token.replace("%", "").replace(" ", "")
    if "/" in cleaned:
        num, den = cleaned.split("/", 1)
        return Decimal(num) / Decimal(den)
    return Decimal(cleaned) / Decimal(100)


def _allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    total = money(total)
    if total is None or total <= 0:
        raise AutoSortError("A booked charge needs a positive amount.")
    if len(weights) == 1:
        return [total]
    parts: list[Decimal] = []
    used = Decimal("0.00")
    for weight in weights[:-1]:
        part = money(total * weight)
        if part is None:
            raise AutoSortError("A share did not convert to cents.")
        parts.append(part)
        used += part
    last = money(total - used)
    if last is None:
        raise AutoSortError("A share did not convert to cents.")
    parts.append(last)
    if any(part < 0 for part in parts) or sum(parts, Decimal("0.00")) != total:
        raise AutoSortError("The shares did not add up to the charge.")
    return parts


def _loan_parts(rule: SortRule) -> tuple[str, str, str, int, int]:
    match = re.search(r"(\d+)\s*/\s*(\d+)\s*$", rule.split.strip())
    if not match:
        raise AutoSortError("The truck-loan rule needs an interest split like 90/10.")
    expense_pct = int(match.group(1))
    draw_pct = int(match.group(2))
    if expense_pct + draw_pct != 100:
        raise AutoSortError("The truck-loan interest split has to add to 100%.")
    principal = interest = draw = ""
    for part in rule.accounts.split("|"):
        name, _token = _clean_piece(part)
        low = part.casefold()
        if "principal" in low or name.startswith("Liabilities:"):
            principal = name
        elif "interest" in low:
            interest = name
        elif name.startswith("Equity:"):
            draw = name
    if not (principal and interest and draw):
        raise AutoSortError("The truck-loan rule needs principal, interest, and owner draw accounts.")
    return principal, interest, draw, expense_pct, draw_pct


def _via_account(accounts: str) -> str:
    match = re.search(r"\bvia\s+(Assets:[^|]+)", accounts, re.I)
    if not match:
        raise AutoSortError("The Venmo rule needs a clearing account.")
    return match.group(1).strip()


def _direction_accounts(accounts: str) -> tuple[str, str]:
    out_acct = in_acct = ""
    for part in re.split(r"\s+/\s+", accounts):
        name = _strip_note(part)
        if "(out)" in part.casefold():
            out_acct = name
        elif "(in)" in part.casefold():
            in_acct = name
    if not out_acct or not in_acct:
        raise AutoSortError("The in/out rule needs both equity accounts.")
    return out_acct, in_acct


def _job_category(memo: str) -> str | None:
    loose = _loose(memo)
    if "kitchen" in loose:
        return "Income:Kitchen"
    if "bathroom" in loose or re.search(r"\bbath\b", loose):
        return "Income:Bathroom"
    return None


def _target_names(accounts: str) -> list[str]:
    if "|" not in accounts and "(out)" in accounts.casefold():
        chunks = re.split(r"\s+/\s+", accounts)
    else:
        chunks = accounts.split("|")
    names: list[str] = []
    for chunk in chunks:
        name, _token = _clean_piece(chunk)
        if name.startswith(("Equity:", "Income:", "Overhead:", "Assets:", "Liabilities:", "Materials")):
            names.append(name)
    return names


def _kind(account: str) -> str:
    if account.startswith("Equity:"):
        return "equity"
    if account.startswith("Income:"):
        return "income"
    if account.startswith("Liabilities:"):
        return "liability"
    if account.startswith("Assets:"):
        return "asset"
    if account == "Materials" or account.startswith("Materials:") or account.startswith("Overhead:"):
        return "expense"
    raise AutoSortError(f"No account type for {account}.")


def _label(paid: str) -> str:
    key = paid.casefold()
    if key in {"business checking", "Example Bank business checking", "assets:Example Bank business checking"}:
        return "Business Checking"
    if key in {"example card", "example card", "liabilities:example card"}:
        return "Example Card"
    if key in {"sam's club card", "sams club card", "liabilities:sam's club card"}:
        return "Sam's Club Card"
    if key == "personal checking":
        return "Personal Checking"
    raise AutoSortError(f"Unknown paid-from account: {paid}")


def _iso_date(value: str) -> str:
    from datetime import datetime

    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise AutoSortError(f"Date {value!r} is not YYYY-MM-DD.")


def _reject_account_numbers(raw: str) -> None:
    if _CARD_NUMBER.search(raw):
        raise AutoSortError("The rules file has a card number. Take it out.")
    for token in _BANNED_TOKENS:
        if re.search(rf"\b{token}\b", raw):
            raise AutoSortError("The rules file has an account number. Take it out.")
