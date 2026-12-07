"""Hosted Stripe pay links for one invoice.

The secret key is read from STRIPE_SECRET_KEY in test mode, and from
STRIPE_SECRET_KEY_LIVE when TRT_STRIPE_MODE=live. Nothing in this file is a
key. Test mode is the default: a live key leaves the feature off.
Live mode accepts a live secret or restricted key from STRIPE_SECRET_KEY_LIVE
and a livemode payment. A leftover STRIPE_SECRET_KEY cannot apply a payment.
A test-mode event is refused in live mode, and a livemode event is refused
in test mode.

Stripe cannot tell a credit card from a debit or prepaid card until the
card is known. The fee is therefore not added to any charge a debit or
prepaid card can pay. The card page shows the 3% amount before the
customer pays, then this program reads the card funding and only then
confirms the charge. A credit card is charged the invoice plus that fee.
A debit or prepaid card is charged the invoice only. The kept fee is the
smaller of the disclosed 3% and Stripe's own fee on the charge.

Create pay link makes two hosted pages:

* Card. A Checkout setup page. It shows the credit-card fee before the
 customer submits the card. It does not charge the fee. Stripe ends that
 page after 24 hours, so a saved card link past that time is replaced.
 The page is tied to a saved Stripe customer.
* Bank (ACH). The invoice balance only. No fee line.

After the customer submits the card, the webhook charges that saved
customer with the customer not present. A credit card is charged the fee
and a debit or prepaid card is not. A declined card, and a card submitted
on a void invoice, are held for review. The webhook must be running or
the card is never charged. Test mode can use the Stripe CLI forwarder,
which accepts an sk_test key only. Live mode does not run that forwarder.
Voiding turns off the test pages with the test key and the live pages
with the live key, then clears both sets of saved link fields. A test
id the live account does not have is already gone, and those fields
are cleared.
It checks STRIPE_WEBHOOK_SECRET_LIVE, the live endpoint's whsec. A leftover
test secret cannot verify a live event. A restricted key is not asked to
create webhook endpoints.

After payment, the webhook keeps a fee only when the card funding is
credit. The kept fee is the smaller of that 3% line and Stripe's own fee
on the charge. Anything collected above that is refunded. Debit, prepaid,
unknown funding, and ACH keep no fee. The invoice book is the paid record
(amount, date, method, fee). close.txt paid does not include the fee.
A draft text file is written for review. GnuCash is not opened or written.

Paid dates are America/New_York. charge.updated confirms the card fee
once Stripe posts its cost. In live mode that lookup, and a fee refund,
use STRIPE_SECRET_KEY_LIVE. charge.refunded and refund.created record a
refund on that same invoice, once per refund id. Test mode refuses a
livemode event. Live mode refuses a test-mode event.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import stripe
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Optional


class _GnuCashNotIncluded:
    """GnuCash posting is not included in this demo."""

    STRIPE_INCOME_ACCOUNT_CODE = ""
    CARD_SURCHARGE_ACCOUNT_CODE = ""
    LIVE_BOOKS_ROOT_MARKER = ""

    def __getattr__(self, name):
        def _noop(*_a, **_k):
            return None
        return _noop

    def card_surcharge_amount(self, *a, **k):
        return None, None

    def books_fee_for_clear(self, *a, **k):
        return None, None

    def books_warning_line(self, *a, **k):
        return ""

    def book_fee_for_confirm(self, *a, **k):
        return None

    def gnucash_book_for_root(self, *a, **k):
        return None

    def lab_gnucash_book_for_root(self, *a, **k):
        return None

    def sum_booked_stripe(self, *a, **k):
        return 0

    def build_stripe_clear_gnucash_plan(self, *a, **k):
        return None

    def post_stripe_clear_to_gnucash(self, *a, **k):
        return None

    def post_stripe_booking_delta(self, *a, **k):
        return None

    def post_stripe_fee_adjustment(self, *a, **k):
        return None

    def post_log_payment_to_gnucash(self, *a, **k):
        return None

    def post_card_booking_correction(self, *a, **k):
        return None

    def build_card_booking_correction_plan(self, *a, **k):
        return None

    def fee_account_code(self, *a, **k):
        return ""

    def _next_booking_sequence(self, *a, **k):
        return 0


_stripe_gnucash_post = _GnuCashNotIncluded()

_LOG = logging.getLogger("stripe_pay")

build_stripe_clear_gnucash_plan = _stripe_gnucash_post.build_stripe_clear_gnucash_plan
_lab_gnucash_book_for_root = _stripe_gnucash_post.lab_gnucash_book_for_root
post_stripe_clear_to_gnucash = _stripe_gnucash_post.post_stripe_clear_to_gnucash


def _schedule_invoice_on_clear(meta: dict, root: Path):
    """Old phone schedule links had no invoice number.

 ``phone_job.ensure_schedule_invoice_on_clear`` was removed. Missing
 means this clear cannot open an invoice. The webhook keeps going.
 """
    import phone_job

    fn = getattr(phone_job, "ensure_schedule_invoice_on_clear", None)
    if fn is None:
        return None
    try:
        return fn(meta, root=root)
    except Exception:
        return None


from money import money

FEE_RATE = Decimal("0.03")
CREDIT_CARD_FEE_NAME = "Credit card processing fee"
CREDIT_CARD_FEE_DISCLAIMER = (
    "A credit card payment includes a processing fee of 3%, shown before you pay. "
    "The fee is added only after the card is confirmed to be a credit card. "
    "Debit and prepaid cards are not charged this fee. "
    "No fee on bank transfer (ACH) or check. "
    "The fee will not exceed the card processing cost."
)
ACH_PAGE_NOTE = (
    "No processing fee on this bank payment. "
    "A credit card payment includes a separate fee and uses a different link."
)
LINKS_STILL_ON = "Pay links are still on in Stripe — turn them off"
EASTERN = ZoneInfo("America/New_York")


_LOG = logging.getLogger("stripe_pay")


class PayLinkError(Exception):
    """The pay link was not created, or the webhook was not applied."""


def stripe_mode() -> str:
    """test unless TRT_STRIPE_MODE is live. Any other value stays test."""
    raw = os.environ.get("TRT_STRIPE_MODE", "").strip().casefold()
    if raw == "live":
        return "live"
    return "test"


def uses_stripe_listen() -> bool:
    """The CLI forwarder is test mode only, and it accepts an sk_test key.

 Live mode does not run it and does not apply that key guard. Stripe
 posts to the webhook server, which checks STRIPE_WEBHOOK_SECRET_LIVE.
 """
    return stripe_mode() != "live"


def stripe_secret_key() -> str:
    """Test mode reads STRIPE_SECRET_KEY. Live mode reads STRIPE_SECRET_KEY_LIVE."""
    if stripe_mode() == "live":
        return os.environ.get("STRIPE_SECRET_KEY_LIVE", "").strip()
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def _key_is_live(key: str) -> bool:
    return key.startswith("sk_" + "live_") or key.startswith("rk_" + "live_")


def _key_is_test(key: str) -> bool:
    return key.startswith("sk_" + "test_") or key.startswith("rk_" + "test_")


def _stripe_key_status() -> dict:
    """Whether the secret key for this mode can call Stripe. The key is never returned."""
    key = stripe_secret_key()
    if stripe_mode() == "live":
        if not key:
            return {
                "enabled": False,
                "reason": "Pay links are off until STRIPE_SECRET_KEY_LIVE is set.",
            }
        if _key_is_live(key) and not _key_is_test(key):
            return {"enabled": True, "reason": ""}
        return {
            "enabled": False,
            "reason": (
                "Pay links stay off unless STRIPE_SECRET_KEY_LIVE is a Stripe live key."
            ),
        }
    if not key:
        return {
            "enabled": False,
            "reason": "Pay links are off until STRIPE_SECRET_KEY is set.",
        }
    if key.startswith("sk_" + "live_") or not key.startswith("sk_" + "test_"):
        return {
            "enabled": False,
            "reason": (
                "Pay links stay off unless STRIPE_SECRET_KEY is a Stripe test key."
            ),
        }
    return {"enabled": True, "reason": ""}


def pay_links_status() -> dict:
    """Whether Create pay link can run. The key itself is never returned.

 The customer return address is required. With no TRT_PAY_RETURN_URL the
 button stays off, and no stand-in host is used in its place.
 """
    status = _stripe_key_status()
    if not status["enabled"]:
        return status
    if not os.environ.get("TRT_PAY_RETURN_URL", "").strip():
        return {
            "enabled": False,
            "reason": "Pay links are off until TRT_PAY_RETURN_URL is set.",
        }
    return status


def credit_card_fee(amount: object, *, actual_cost: object = None) -> Decimal:
    """3% of ``amount``, half-up to cents. Never above ``actual_cost`` when set.

 ``actual_cost`` is Stripe's fee for this charge, in dollars. ACH, debit,
 and check do not use this function.
 """
    base = money(amount)
    if base is None:
        raise PayLinkError("Amount must be a number.")
    if base < 0:
        raise PayLinkError("Amount cannot be negative.")
    raw = money(base * FEE_RATE)
    if raw is None:
        raw = Decimal("0.00")
    if actual_cost is None:
        return raw
    cost = money(actual_cost)
    if cost is None:
        raise PayLinkError("Card cost must be a number.")
    if cost < 0:
        raise PayLinkError("Card cost cannot be negative.")
    if raw <= cost:
        return raw
    return cost


def fee_to_keep(
    *,
    method: str,
    funding: str,
    disclosed: object,
    stripe_cost: object = None,
) -> dict:
    """Decide the fee that belongs on the paid record, and what to refund.

 A fee is kept only for method card and funding credit. When Stripe
 reports the card cost, the kept fee is min(disclosed 3% line, that cost).
 When the cost is missing, the disclosed line is kept and marked
 unconfirmed so a review can check it. The refund is the part of the
 disclosed line that is not kept.
 """
    shown = money(disclosed)
    if shown is None:
        raise PayLinkError("Disclosed fee must be a number.")
    if shown < 0:
        raise PayLinkError("Disclosed fee cannot be negative.")
    kind = str(method or "").strip().casefold()
    fund = str(funding or "").strip().casefold()
    zero = Decimal("0.00")
    if kind != "card" or fund != "credit":
        # Do not mark the cost confirmed until Stripe's fee is in hand.
        # Confirming it here made charge.updated exit as a duplicate, so
        # checking stayed at the gross amount and 6710 was never posted.
        known = None
        if stripe_cost is not None:
            known = money(stripe_cost)
            if known is None:
                raise PayLinkError("Card cost must be a number.")
            if known < 0:
                raise PayLinkError("Card cost cannot be negative.")
        return {
            "fee": zero,
            "refund": shown,
            "cost_confirmed": known is not None,
            "reason": "fee applies to a credit card only",
        }
    if stripe_cost is None:
        return {
            "fee": shown,
            "refund": zero,
            "cost_confirmed": False,
            "reason": "Stripe did not report the card cost on this payment.",
        }
    cost = money(stripe_cost)
    if cost is None:
        raise PayLinkError("Card cost must be a number.")
    if cost < 0:
        raise PayLinkError("Card cost cannot be negative.")
    kept = shown if shown <= cost else cost
    return {
        "fee": kept,
        "refund": shown - kept,
        "cost_confirmed": True,
        "reason": "",
    }


def _books_when_stripe_fee_known(method: str, funding: str) -> bool:
    """Every card and ACH clear books only once Stripe's real fee is known.

 Credit, debit, prepaid, and ACH follow one rule. The disclosed 3% line
 is never booked as the fee. Until Stripe's balance transaction shows the
 fee, the clear is deferred, and charge.updated or the settle tool posts it.
 """
    del funding  # one rule for every funding type
    kind = str(method or "").strip().casefold()
    return kind in {"card", "ach"}


def _is_credit_clear(method: str, funding: str) -> bool:
    """A card clear that may carry the disclosed surcharge line."""
    kind = str(method or "").strip().casefold()
    fund = str(funding or "").strip().casefold()
    return kind == "card" and fund not in {"debit", "prepaid"}


def _noncredit_clear_net(applied, stripe_fee, stripe_net):
    """Checking for a debit, prepaid, or ACH clear. Surcharge is zero.

 Stripe's net is used when it is already the applied amount minus
 Stripe's fee. Otherwise that same figure is used, so a refunded
 customer surcharge is not booked as Card surcharge and the entry
 still balances.
 """
    applied_amt = money(applied)
    fee_amt = money(stripe_fee) if stripe_fee is not None else None
    if applied_amt is None or fee_amt is None or fee_amt < 0:
        return None
    expected = (applied_amt - fee_amt).quantize(Decimal("0.01"))
    if expected < 0:
        return None
    reported = money(stripe_net) if stripe_net is not None else None
    if reported is not None and reported.quantize(Decimal("0.01")) == expected:
        return reported.quantize(Decimal("0.01"))
    return expected


def _clear_book_figures(
    *,
    method: str,
    funding: str,
    applied,
    disclosed,
    decision_fee,
    refund_amt,
    stripe_fee,
    stripe_net,
) -> dict:
    """GnuCash figures for one clear.

 Every card and ACH clear uses Stripe's real fee. Until that fee is known
 the clear is not posted. A credit card books the disclosed line as Card
 surcharge; debit, prepaid, and ACH keep a $N surcharge.
 """
    wait_for_fee = _books_when_stripe_fee_known(method, funding)
    surcharge = Decimal("0.00")
    refunds: list[dict] = []
    credit = _is_credit_clear(method, funding)
    if credit:
        fee_meta = {}
        shown = money(disclosed) or Decimal("0.00")
        if shown > 0:
            fee_meta["fee_amount"] = shown
        refund = money(refund_amt) or Decimal("0.00")
        surcharge, _source = _stripe_gnucash_post.card_surcharge_amount(
            applied=applied,
            stripe_fee=stripe_fee,
            processing_fee=decision_fee,
            fee_refund=refund,
            net=stripe_net,
            metadata=fee_meta,
        )
        if refund > 0:
            refunds.append({"amount": refund, "reverses": "surcharge"})
    books_fee, source = _stripe_gnucash_post.books_fee_for_clear(
        stripe_fee=stripe_fee,
        disclosed_fee=decision_fee,
    )
    if stripe_fee is None:
        net = None
    elif credit:
        net = stripe_net if source == "stripe" else None
    else:
        net = _noncredit_clear_net(applied, books_fee, stripe_net)
    return {
        "wait": bool(wait_for_fee and stripe_fee is None),
        "surcharge": surcharge,
        "refunds": refunds,
        "fee": books_fee,
        "fee_source": source,
        "net": net,
    }


def card_fee_notice(amount: object) -> str:
    """The fee text shown before the customer pays. Debit and prepaid pay none of it."""
    fee = credit_card_fee(amount)
    return (
        f"{CREDIT_CARD_FEE_NAME}: ${fee:.2f} (3% of the invoice). "
        "This amount is shown before payment. It is added only after the card "
        "is confirmed to be a credit card, and it will not exceed the card "
        "processing cost. Debit and prepaid cards are not charged this fee."
    )


def card_charge_for_funding(amount: object, funding: str) -> dict:
    """Invoice plus a fee only when funding is already known to be credit.

 Debit, prepaid, unknown, and a blank funding add no fee. Call this only
 after Stripe has reported the card funding. It does not contact Stripe.
 """
    base = money(amount)
    if base is None:
        raise PayLinkError("Amount must be a number.")
    if base < 0:
        raise PayLinkError("Amount cannot be negative.")
    fund = str(funding or "").strip().casefold()
    if fund == "credit":
        fee = credit_card_fee(base)
    else:
        fee = Decimal("0.00")
    return {
        "funding": fund,
        "fee": fee,
        "charge": base + fee,
        "fee_charged": fund == "credit" and fee > 0,
    }


def _cents(amount: Decimal) -> int:
    return int((amount * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))


def _dollars_from_cents(cents: int) -> Decimal:
    got = money(Decimal(int(cents)) / Decimal(100))
    if got is None:
        return Decimal("0.00")
    return got


def _money_text(amount: Decimal) -> str:
    return f"{amount:.2f}"


def _client_for_key(key: str):
    """A Stripe client for one key. The key is not logged."""
    try:
        import stripe
    except ImportError as exc:
        raise PayLinkError(
            "Pay links are off (the stripe package is not installed)."
        ) from exc
    return stripe.StripeClient(key, max_network_retries=0)


def stripe_client():
    """Official Stripe client. The key matches TRT_STRIPE_MODE."""
    status = _stripe_key_status()
    if not status["enabled"]:
        raise PayLinkError(status["reason"])
    return _client_for_key(stripe_secret_key())


def _lookup_client(client):
    """Client for a balance-transaction read or a fee refund.

 Live mode uses STRIPE_SECRET_KEY_LIVE. Test mode uses STRIPE_SECRET_KEY.
 A client the caller already built is used as it is.
 """
    if client is not None:
        return client
    return stripe_client()


def _client_for_mode(mode: str):
    """Test ids use the test key. Live ids use the live key."""
    if mode == "live":
        key = os.environ.get("STRIPE_SECRET_KEY_LIVE", "").strip()
        if not key:
            raise PayLinkError("Pay links are off until STRIPE_SECRET_KEY_LIVE is set.")
        if not _key_is_live(key) or _key_is_test(key):
            raise PayLinkError(
                "Pay links stay off unless STRIPE_SECRET_KEY_LIVE is a Stripe live key."
            )
        return _client_for_key(key)
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not key:
        raise PayLinkError("Pay links are off until STRIPE_SECRET_KEY is set.")
    if _key_is_live(key) or not key.startswith("sk_" + "test_"):
        raise PayLinkError(
            "Pay links stay off unless STRIPE_SECRET_KEY is a Stripe test key."
        )
    return _client_for_key(key)


def _get(obj, key: str, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    try:
        value = obj[key]
    except Exception:
        value = getattr(obj, key, default)
    return default if value is None else value


def _as_dict(obj) -> dict:
    if isinstance(obj, dict):
        return obj
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        raw = to_dict()
        if isinstance(raw, dict):
            return raw
    raise PayLinkError("Unexpected Stripe payload.")


def pay_return_base() -> str:
    """Shop address the customer lands on after a pay link.

 Read only from ``TRT_PAY_RETURN_URL``. A trailing slash is dropped so
 ``/paid`` and ``/cancelled`` join cleanly. Unset is an error. There is
 no built-in host.
 """
    raw = os.environ.get("TRT_PAY_RETURN_URL", "").strip().rstrip("/")
    if not raw:
        raise PayLinkError("Pay links are off until TRT_PAY_RETURN_URL is set.")
    return raw


def _return_urls() -> tuple[str, str]:
    base = pay_return_base()
    success = base + "/paid?session_id={CHECKOUT_SESSION_ID}"
    cancel = base + "/cancelled"
    return success, cancel


def _after_completion() -> dict:
    """ACH Payment Link redirect. Checkout uses success_url instead."""
    success, _cancel = _return_urls()
    return {"type": "redirect", "redirect": {"url": success}}


def _line(name: str, cents: int, description: str) -> dict:
    return {
        "quantity": 1,
        "price_data": {
            "currency": "usd",
            "unit_amount": int(cents),
            "product_data": {
                "name": name,
                "description": description,
            },
        },
    }


_PHONE_META_KEYS = ("phone_client_id", "job_key", "work", "year", "purpose")


def _phone_checkout_meta(extra: Optional[dict]) -> dict:
    """Tap and job ids that belong on a checkout session. Blank keys are left off."""
    out = {}
    for key in _PHONE_META_KEYS:
        val = str((extra or {}).get(key) or "").strip()
        if val:
            out[key] = val
    return out


def _link_params(
    *,
    number: int,
    pay_amount: Decimal,
    method: str,
    phone_meta: Optional[dict] = None,
) -> dict:
    """Hosted charge params. The fee is never a line on this charge."""
    invoice_cents = _cents(pay_amount)
    lines = [
        _line(
            f"Invoice #{number}",
            invoice_cents,
            "Amount due on this invoice.",
        )
    ]
    note = card_fee_notice(pay_amount) if method == "card" else ACH_PAGE_NOTE
    meta = {
        "invoice_number": str(number),
        "payment_amount": _money_text(pay_amount),
        "fee_amount": "0.00",
        "pay_method": method,
    }
    meta.update(_phone_checkout_meta(phone_meta))
    # Payment Links still accept payment_method_types. Checkout does not.
    types = ["card"] if method == "card" else ["us_bank_account"]
    return {
        "line_items": lines,
        "payment_method_types": types,
        "metadata": meta,
        "payment_intent_data": {"metadata": dict(meta)},
        "custom_text": {"submit": {"message": note}},
        "restrictions": {"completed_sessions": {"limit": 1}},
        "inactive_message": "This invoice link has already been used.",
        "after_completion": _after_completion(),
    }


def _setup_checkout_params(*, customer: str, metadata: dict, pay_amount: Decimal) -> dict:
    """The only setup-mode Checkout dict.

 Stripe rejects ``saved_payment_method_options`` when mode is setup.
 """
    notice = card_fee_notice(pay_amount)
    success, cancel = _return_urls()
    meta = dict(metadata)
    return {
        "mode": "setup",
        "customer": customer,
        "allowed_payment_method_types": ["card"],
        "success_url": success,
        "cancel_url": cancel,
        "custom_text": {"submit": {"message": notice}},
        "metadata": meta,
        "setup_intent_data": {"metadata": dict(meta)},
    }


def _card_setup_params(
    *,
    number: int,
    pay_amount: Decimal,
    fee: Decimal,
    customer: str,
    phone_meta: Optional[dict] = None,
) -> dict:
    """Collect the card without charging. The fee text is on the page first.

 The customer is saved now so the later charge can run with the customer
 not present. Stripe API 2026-09-30 rejects ``payment_method_types`` and
 ``setup_intent_data.usage`` on this call. The allow-list keeps the page
 to cards. SetupIntent usage defaults to off_session, so the later charge
 can still run with the customer not present.
 """
    meta = {
        "invoice_number": str(number),
        "payment_amount": _money_text(pay_amount),
        "fee_amount": "0.00",
        "disclosed_fee": _money_text(fee),
        "pay_method": "card",
    }
    meta.update(_phone_checkout_meta(phone_meta))
    return _setup_checkout_params(customer=customer, metadata=meta, pay_amount=pay_amount)


def _mode_suffix() -> str:
    """Live ids sit on ``*_live`` fields. Test mode keeps the plain names."""
    if stripe_mode() == "live":
        return "_live"
    return ""


def _stored_name(name: str) -> str:
    return f"{name}{_mode_suffix()}"


def mode_value(row: dict, name: str) -> str:
    """Value for the mode that is on now. The other mode's field is left unread."""
    return str((row or {}).get(_stored_name(name)) or "").strip()


def _stored(row: dict, name: str) -> str:
    return mode_value(row, name)


def _idempotency_key(base: str) -> str:
    """Test keys stay as they are. Live keys add ``-live`` so they do not replay a test object."""
    if stripe_mode() == "live":
        return f"{base}-live"
    return base


_ATTEMPT_LOG_LIMIT = 20
_PHONE_MEMORY: dict = {}
_PHONE_MEMORY_LOCK = threading.Lock()


def _request_hash(body: dict) -> str:
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _request_id(obj) -> str:
    if obj is None:
        return ""
    headers = getattr(obj, "headers", None)
    if isinstance(headers, dict):
        rid = str(headers.get("request-id") or headers.get("request_id") or "").strip()
        if rid:
            return rid
    rid = getattr(obj, "request_id", None)
    if rid:
        return str(rid).strip()
    last = getattr(obj, "last_response", None)
    if last is not None:
        found = getattr(last, "request_id", None)
        if found:
            return str(found).strip()
    if isinstance(obj, dict):
        return str(obj.get("request_id") or "").strip()
    return ""


def _now_et() -> str:
    now = datetime.now(ZoneInfo("America/New_York"))
    hour = now.strftime("%I").lstrip("0") or "12"
    return f"{now.strftime('%b')} {now.day} {hour}:{now.strftime('%M')} {now.strftime('%p')} ET"


def _create_key(*, scope: str, purpose: str, body: dict, attempt: str) -> str:
    return _idempotency_key(f"{scope}-{purpose}-{_request_hash(body)}-{attempt}")


def _trt_customer_key(customer_id: str) -> str:
    return _idempotency_key(f"customer-{str(customer_id).strip()}")


def _invoice_customer_key(number: int) -> str:
    return _idempotency_key(f"invoice-{int(number)}-customer")


def _slug_customer_key(slug: str) -> str:
    return _idempotency_key(f"trt-{slug}-customer")


def _log_line(entry: dict) -> str:
    rid = str(entry.get("request_id") or "").strip() or "-"
    return " · ".join(
        [
            str(entry.get("time_et") or ""),
            str(entry.get("purpose") or ""),
            str(entry.get("key") or ""),
            rid,
            str(entry.get("result") or ""),
        ]
    )


def _parse_log(raw: object) -> list:
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _attempt_names() -> dict:
    return {
        "id": _stored_name("pay_link_attempt_id"),
        "status": _stored_name("pay_link_attempt_status"),
        "hash": _stored_name("pay_link_attempt_hash"),
        "log": _stored_name("pay_link_attempt_log"),
    }


def _new_attempt_id() -> str:
    return uuid.uuid4().hex[:12]


def _saved_link_ready(row: dict, pay_amount, fee, now: int) -> bool:
    if not _stored(row, "pay_link_card") or not _stored(row, "pay_link_ach"):
        return False
    if not _amounts_match(row, pay_amount, fee):
        return False
    if _stored_expiry(row) <= int(now):
        return False
    if _card_link_used_locally(row):
        return False
    return True


def _claim_invoice_attempt(
    number: int,
    root: Optional[Path],
    body_hash: str,
    *,
    pay_amount,
    fee,
    now: int,
) -> dict:
    import invoice_book

    names = _attempt_names()
    chosen = {"id": "", "mode": "new", "row": None}

    def mutate(row: dict) -> None:
        status = str(row.get(names["status"]) or "").strip()
        attempt = str(row.get(names["id"]) or "").strip()
        saved = str(row.get(names["hash"]) or "").strip()
        if status == "open" and attempt and saved == body_hash:
            chosen["id"] = attempt
            chosen["mode"] = "reuse"
            return
        if (
            status == "ok"
            and attempt
            and saved == body_hash
            and _saved_link_ready(row, pay_amount, fee, now)
        ):
            chosen["id"] = attempt
            chosen["mode"] = "saved"
            chosen["row"] = dict(row)
            return
        attempt = _new_attempt_id()
        row[names["id"]] = attempt
        row[names["status"]] = "open"
        row[names["hash"]] = body_hash
        chosen["id"] = attempt

    invoice_book.revise_invoice(int(number), mutate, root=root)
    return chosen


def _record_invoice_attempt(
    number: int,
    root: Optional[Path],
    *,
    purpose: str,
    key: str,
    request_id: str,
    result: str,
    status: str = "",
) -> None:
    import invoice_book

    names = _attempt_names()
    entry = {
        "time_et": _now_et(),
        "purpose": purpose,
        "key": key,
        "request_id": request_id,
        "result": result,
    }

    def mutate(row: dict) -> None:
        log = _parse_log(row.get(names["log"]))
        log.append(entry)
        row[names["log"]] = json.dumps(log[-_ATTEMPT_LOG_LIMIT:])
        if status:
            row[names["status"]] = status

    invoice_book.revise_invoice(int(number), mutate, root=root)


def _set_invoice_attempt_status(number: int, root: Optional[Path], status: str) -> None:
    import invoice_book

    names = _attempt_names()

    def mutate(row: dict) -> None:
        row[names["status"]] = status

    invoice_book.revise_invoice(int(number), mutate, root=root)


def _pay_link_failure(exc: Exception) -> PayLinkError:
    if isinstance(exc, PayLinkError):
        return exc
    rid = _request_id(exc)
    detail = type(exc).__name__
    if rid:
        detail = f"{detail} {rid}"
    return PayLinkError(
        f"Stripe did not make the pay link ({detail}). Tap Create pay link again."
    )


def _stripe_create(create, params: dict, key: str):
    try:
        return create(params, {"idempotency_key": key}), None
    except Exception as exc:
        return None, exc


def attempt_log_lines(row: dict) -> list:
    return [_log_line(item) for item in _parse_log(mode_value(row or {}, "pay_link_attempt_log"))]


def _save_mode_fields(number: int, root: Optional[Path], **logical) -> dict:
    """Write the current mode's link and customer fields. The other mode stays put."""
    import invoice_book

    mapped = {_stored_name(key): value for key, value in logical.items()}
    return invoice_book.update_row(int(number), root=root, **mapped)


def _amounts_match(row: dict, pay_amount: Decimal, fee: Decimal) -> bool:
    return (
        _stored(row, "pay_link_amount") == _money_text(pay_amount)
        and _stored(row, "pay_link_fee") == _money_text(fee)
    )


def _stored_expiry(row: dict) -> int:
    raw = _stored(row, "pay_link_card_expires")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _charge_ids_started(row: dict) -> set[str]:
    return {
        str(item).strip()
        for item in ((row or {}).get("card_charges_started") or [])
        if str(item).strip()
    }


def _known_charges_when_link_saved(row: dict) -> Optional[set[str]]:
    """Charge ids already on the row when this card page was saved.

 ``None`` means an older row that never recorded them. ``set`` means
 the page was saved before any charge.
 """
    key = _stored_name("pay_link_known_charges")
    if key not in (row or {}):
        return None
    raw = str((row or {}).get(key) or "").strip()
    if raw == "" or raw == "none":
        return set()
    return {part for part in raw.split() if part}


def _known_charges_text(row: dict) -> str:
    started = _charge_ids_started(row)
    if not started:
        return "none"
    return " ".join(sorted(started))


def _card_link_used_locally(row: dict) -> bool:
    """True when this saved page's own ids already started a charge.

 The checkout session id counts. So does the SetupIntent stored for
 this page. An older row that only listed the SetupIntent in
 card_charges_started counts too, so no Stripe read is required.
 A page saved after those charges is still open until a new charge id
 appears.
 """
    started = _charge_ids_started(row)
    if not started:
        return False
    session_id = _stored(row, "pay_link_card_id")
    setup_id = _stored(row, "pay_link_setup_intent")
    tied = {item for item in (session_id, setup_id) if item}
    if tied & started:
        return True
    known = _known_charges_when_link_saved(row)
    if known is None:
        return any(item.startswith("seti_") for item in started)
    return bool(started - known - tied)


def _card_session_spent(row: dict, client=None, *, stripe_unreachable: bool = False) -> bool:
    """True when this saved checkout session cannot take another payment.

 Local charge ids are enough for a page that already started. Otherwise
 Stripe's session status is read. If Stripe cannot be reached, the page
 is treated as dead so the next tap makes a new one.
 """
    if _card_link_used_locally(row):
        return True
    session_id = _stored(row, "pay_link_card_id")
    if not session_id:
        return False
    if stripe_unreachable or client is None:
        _LOG.warning(
            "Stripe could not be reached for checkout session %s. A new card page will be made.",
            session_id,
        )
        return True
    sessions = getattr(getattr(getattr(client, "v1", None), "checkout", None), "sessions", None)
    retrieve = getattr(sessions, "retrieve", None)
    if not callable(retrieve):
        return False
    try:
        session = _as_dict(retrieve(session_id))
    except Exception:
        _LOG.warning(
            "Could not read checkout session %s. A new card page will be made.",
            session_id,
        )
        return True
    status = str(_get(session, "status") or "").strip().casefold()
    if status in {"complete", "expired"}:
        return True
    setup = _get(session, "setup_intent")
    if isinstance(setup, dict):
        setup = setup.get("id")
    setup_id = str(setup or "").strip()
    if setup_id and setup_id in _charge_ids_started(row):
        return True
    return False


def _card_link_still_good(
    row: dict,
    pay_amount: Decimal,
    fee: Decimal,
    *,
    now: int,
    client=None,
    stripe_unreachable: bool = False,
) -> bool:
    """A card Checkout page is good only while Stripe still has it open.

 A missing expiry is treated as already ended, so the next Create pay
 link writes a new page. A session that already completed, or whose
 SetupIntent is already in card_charges_started, is dead too. Live mode
 does not treat a test-mode page as open.
 """
    card = _stored(row, "pay_link_card")
    if not card or not _amounts_match(row, pay_amount, fee):
        return False
    if _stored_expiry(row) <= int(now):
        return False
    if _card_session_spent(row, client, stripe_unreachable=stripe_unreachable):
        return False
    return True


_PAY_LINK_FIELDS = (
    "pay_link_card",
    "pay_link_ach",
    "pay_link_amount",
    "pay_link_fee",
    "pay_link_card_id",
    "pay_link_ach_id",
    "pay_link_card_expires",
    "pay_link_off_failed",
    "pay_link_setup_intent",
    "pay_link_known_charges",
)


def _blank_every_pay_link(number: int, root: Optional[Path]) -> None:
    """Clear test and live pay-link fields, including amount and fee."""
    import invoice_book

    blanks = {key: "" for key in _PAY_LINK_FIELDS}
    blanks.update({f"{key}_live": "" for key in _PAY_LINK_FIELDS})
    invoice_book.update_row(int(number), root=root, **blanks)


def _retire_paid_invoice_links(number: int, root: Optional[Path], client) -> None:
    """Turn off the ACH and card pages once the invoice is paid in full."""
    row = _find_invoice(int(number), root) or {}
    for link_id in _saved_link_ids(row):
        if client is None:
            _LOG.error(
                "No Stripe client to deactivate %s on paid invoice %s",
                link_id,
                number,
            )
            continue
        leftover = _turn_off_saved_link(client, link_id)
        if leftover:
            _LOG.error(
                "Pay link %s on paid invoice %s was not deactivated",
                link_id,
                number,
            )
    try:
        _blank_every_pay_link(int(number), root)
    except Exception:
        _LOG.exception("Could not blank pay links on paid invoice %s", number)


def _clear_spent_card_link(number: int, root: Optional[Path]) -> None:
    """Drop the card page after a card clear so the next tap starts a new one.

 The ACH page is left in place. A failure here is logged. The paid
 invoice is not rolled back.
 """
    try:
        _save_mode_fields(
            int(number),
            root,
            pay_link_card="",
            pay_link_card_id="",
            pay_link_card_expires="",
            pay_link_setup_intent="",
        )
    except Exception:
        _LOG.exception("Could not clear the spent card link on invoice %s", number)


def _ach_link_still_good(row: dict, pay_amount: Decimal, fee: Decimal) -> bool:
    ach = _stored(row, "pay_link_ach")
    return bool(ach) and _amounts_match(row, pay_amount, fee)


def _session_expires_at(session, *, now: int) -> int:
    raw = _get(session, "expires_at", None)
    try:
        stamp = int(raw)
    except (TypeError, ValueError):
        stamp = 0
    if stamp <= 0:
        return int(now) + 24 * 60 * 60
    return stamp


def deactivate_link_ids(link_ids, *, client=None) -> dict:
    """Best-effort expire/deactivate Checkout sessions and Payment Links.

 Used when deleting an unused phone pay-link row that is not on an
 invoice. Failures do not raise — Stripe may already have expired the
 session. Returns ``cleared`` ids and ``failed`` ids.
 """
    cleared: list[str] = []
    failed: list[str] = []
    ids = []
    seen = set()
    for raw in link_ids or []:
        link_id = str(raw or "").strip()
        if not link_id or link_id in seen:
            continue
        seen.add(link_id)
        ids.append(link_id)
    if not ids:
        return {"deactivated": 0, "failed": [], "cleared": []}
    if client is None:
        try:
            client = stripe_client()
        except Exception:
            client = None
    for link_id in ids:
        if client is None:
            # No client: treat as gone so delete can still remove local JSON.
            cleared.append(link_id)
            continue
        leftover = _turn_off_saved_link(client, link_id)
        if leftover:
            failed.append(link_id)
        else:
            cleared.append(link_id)
    return {"deactivated": len(cleared), "failed": failed, "cleared": cleared}


def _checkout_session_finished(client, link_id: str) -> bool:
    """True when this Checkout session is already complete or expired."""
    sessions = getattr(getattr(getattr(client, "v1", None), "checkout", None), "sessions", None)
    retrieve = getattr(sessions, "retrieve", None)
    if not callable(retrieve):
        return False
    try:
        session = _as_dict(retrieve(link_id))
    except Exception:
        return False
    status = str(_get(session, "status") or "").strip().casefold()
    return status in {"complete", "expired"}


def _turn_off_saved_link(client, link_id: str) -> str:
    """Turn off a page that Create pay link is replacing.

 Returns the id when Stripe does not confirm it is off. An empty string
 means the page is off. A Checkout session that already completed is
 off. A failure does not block the new page.
 """
    link_id = str(link_id or "").strip()
    if not link_id:
        return ""
    if link_id.startswith("cs_") and _checkout_session_finished(client, link_id):
        return ""
    try:
        if link_id.startswith("cs_"):
            client.v1.checkout.sessions.expire(link_id)
        else:
            client.v1.payment_links.update(link_id, {"active": False})
    except Exception:
        if link_id.startswith("cs_") and _checkout_session_finished(client, link_id):
            return ""
        return link_id
    return ""


def _refuse_live(obj, what: str = "") -> None:
    """Test mode refuses a livemode object. Live mode refuses a test-mode object.

 A refused event is not saved, so the invoice is not marked paid.
 """
    is_live = bool(_get(obj, "livemode", False))
    if stripe_mode() == "live":
        if is_live:
            return
        if what:
            raise PayLinkError(f"Stripe returned a test-mode {what}. It was not saved.")
        raise PayLinkError("Test-mode Stripe events are refused.")
    if not is_live:
        return
    if what:
        raise PayLinkError(f"Stripe returned a live-mode {what}. It was not saved.")
    raise PayLinkError("Live-mode Stripe events are refused.")


def _customer_slug(name: str) -> str:
    return "-".join(name.casefold().split())


def _estimate_customer_name(row: dict, root: Optional[Path]) -> str:
    if root is None:
        return ""
    year = str((row or {}).get("date") or "")[:4]
    key = str((row or {}).get("job_key") or "").strip()
    work = str((row or {}).get("work") or "").strip()
    if not (len(year) == 4 and year.isdigit()) or not key:
        return ""
    folder = Path(root) / year / "jobs" / key
    if work:
        folder = folder / work
    estimates = folder / "estimates"
    if not estimates.is_dir():
        return ""
    import saved_estimates

    for path in sorted(estimates.glob("*.xlsx")):
        try:
            snap = saved_estimates.read_snapshot(path)
        except Exception:
            continue
        if isinstance(snap, dict):
            name = " ".join(str(snap.get("customer_name") or "").split())
            if name:
                return name
    return ""


def _customer_name_for_row(row: dict, root: Optional[Path]) -> str:
    import customer_store

    named = _estimate_customer_name(row, root)
    if named:
        saved = customer_store.lookup(named)
        if saved:
            return str(saved.get("name") or named)
    person = customer_store.person_for_job(str((row or {}).get("job_key") or ""))
    if person:
        return str(person.get("name") or "")
    return named


def _note_customer_create(number: int, root: Optional[Path], *, key: str, obj, result: str) -> None:
    if not number:
        return
    _record_invoice_attempt(
        int(number),
        root,
        purpose="customer",
        key=key,
        request_id=_request_id(obj),
        result=result,
    )


def _invoice_only_customer(client, row: dict, *, root: Optional[Path]) -> str:
    number = int(row.get("number") or 0)
    key = _invoice_customer_key(number) if number else _slug_customer_key("")
    try:
        created = client.v1.customers.create(
            {
                "description": f"Invoice #{number}",
                "metadata": {"invoice_number": str(number)},
            },
            {"idempotency_key": key},
        )
    except Exception as exc:
        _note_customer_create(number, root, key=key, obj=exc, result="failed")
        raise
    _note_customer_create(number, root, key=key, obj=created, result="created")
    _refuse_live(created, "customer")
    customer_id = str(_get(created, "id") or "").strip()
    if not customer_id:
        raise PayLinkError("Stripe did not return a customer.")
    if number:
        _save_mode_fields(number, root, stripe_customer_id=customer_id)
    return customer_id


def _customer_for_invoice(client, row: dict, *, root: Optional[Path]) -> str:
    import customer_store

    existing = _stored(row, "stripe_customer_id")
    if existing:
        return existing
    name = _customer_name_for_row(row, root)
    known = customer_store.lookup(name) if name else None
    if not name or known is None:
        return _invoice_only_customer(client, row, root=root)
    live = stripe_mode() == "live"
    stored = customer_store.stripe_customer_id(name, live=live)
    number = int(row.get("number") or 0)
    if stored:
        if number:
            _save_mode_fields(number, root, stripe_customer_id=stored)
        return stored
    slug = _customer_slug(name)
    cid = str(known.get("customer_id") or "").strip()
    if not cid:
        import leads_v2

        cid = str(leads_v2.ensure_customer_id(name) or "").strip()
    if cid:
        key = _trt_customer_key(cid)
    elif number:
        key = _invoice_customer_key(number)
    else:
        key = _slug_customer_key(slug)
    try:
        created = client.v1.customers.create(
            {
                "name": name,
                "metadata": {"customer_name": name},
            },
            {"idempotency_key": key},
        )
    except Exception as exc:
        _note_customer_create(number, root, key=key, obj=exc, result="failed")
        raise
    _note_customer_create(number, root, key=key, obj=created, result="created")
    _refuse_live(created, "customer")
    customer_id = str(_get(created, "id") or "").strip()
    if not customer_id:
        raise PayLinkError("Stripe did not return a customer.")
    remembered = customer_store.remember_stripe_customer(name, customer_id, live=live)
    use = remembered or customer_id
    if number:
        _save_mode_fields(number, root, stripe_customer_id=use)
    return use


def _object_customer_id(obj: object) -> str:
    """Customer id from a Stripe object field (string or expanded dict)."""
    if isinstance(obj, dict):
        raw = obj.get("customer")
    else:
        raw = None
    if isinstance(raw, dict):
        return str(raw.get("id") or "").strip()
    return str(raw or "").strip()


def _customer_for_known_card(
    client,
    row: dict,
    *,
    obj: dict,
    payment_method_id: str,
    setup_intent_id: str = "",
    meta: Optional[dict] = None,
    root: Optional[Path] = None,
) -> str:
    """Customer that already owns the saved card. Do not invent a second one.

 Order: SetupIntent/Checkout ``customer``, metadata ``stripe_customer_id``,
 invoice stored customer, then create/reuse via ``_customer_for_invoice``.
 PaymentMethod.customer is applied later inside ``confirm_card_payment``.
 """
    meta = dict(meta or {})
    preferred = (
        _object_customer_id(obj)
        or str(meta.get("stripe_customer_id") or "").strip()
        or _stored(row, "stripe_customer_id")
    )
    if preferred:
        number = int(row.get("number") or 0)
        if number and preferred != _stored(row, "stripe_customer_id"):
            _save_mode_fields(number, root, stripe_customer_id=preferred)
        return preferred
    # No setup/meta/invoice customer yet — only then create.
    _ = payment_method_id, setup_intent_id  # kept for call-site clarity
    return _customer_for_invoice(client, row, root=root)


def _link_result(
    *,
    number: int,
    pay_amount: Decimal,
    fee: Decimal,
    card_url: str,
    ach_url: str,
    reused: bool,
    links_still_on: bool = False,
    message: str = "",
    card_session_id: str = "",
) -> dict:
    return {
        "enabled": True,
        "number": int(number),
        "amount": _money_text(pay_amount),
        "fee": _money_text(fee),
        "disclaimer": CREDIT_CARD_FEE_DISCLAIMER,
        "card_url": card_url,
        "ach_url": ach_url,
        "card_session_id": str(card_session_id or "").strip(),
        "reused": reused,
        "links_still_on": bool(links_still_on),
        "message": message,
    }


def create_pay_links(
    number: int,
    *,
    root: Optional[Path] = None,
    client=None,
    amount: object = None,
    phone_meta: Optional[dict] = None,
) -> dict:
    """Create the card link and the ACH link for one open invoice.

 ``amount`` defaults to the open balance. A smaller amount is the applied
 amount: the 3% fee is added on top of the card total, and the invoice is
 credited that applied amount only. An amount above the balance is refused.

 Reuses a card page only while its Checkout expiry is still in the future.
 An expired or missing card page is replaced. The ACH link stays when the
 amount and fee still match.
 """
    import invoice_book

    status = pay_links_status()
    if not status["enabled"]:
        raise PayLinkError(status["reason"])
    row = _find_invoice(int(number), root)
    if row is None:
        raise PayLinkError(f"Invoice #{number} is not in the book.")
    if str(row.get("status") or "").casefold() == "void":
        raise PayLinkError(f"Invoice #{number} is void.")
    if str(row.get("status") or "").casefold() == "paid":
        raise PayLinkError(f"Invoice #{number} is already paid.")
    balance = money(invoice_book.remaining_balance(row))
    if balance is None or balance <= 0:
        raise PayLinkError(f"Invoice #{number} has no balance to collect.")
    if amount is None:
        pay_amount = balance
    else:
        pay_amount = money(amount)
        if pay_amount is None or pay_amount <= 0:
            raise PayLinkError("Enter the amount for this pay link.")
        if pay_amount > balance:
            raise PayLinkError(
                "That is more than this invoice. Make a second link for the next invoice."
            )
    fee = credit_card_fee(pay_amount)
    now = int(datetime.now(timezone.utc).timestamp())
    stripe_unreachable = False
    if client is None and _stored(row, "pay_link_card") and not _card_link_used_locally(row):
        try:
            client = stripe_client()
        except Exception:
            _LOG.warning(
                "Stripe could not be reached to check invoice #%s. A new card page will be made.",
                number,
            )
            stripe_unreachable = True
    card_ok = _card_link_still_good(
        row,
        pay_amount,
        fee,
        now=now,
        client=client,
        stripe_unreachable=stripe_unreachable,
    )
    ach_ok = _ach_link_still_good(row, pay_amount, fee)
    if card_ok and ach_ok:
        return _link_result(
            number=int(number),
            pay_amount=pay_amount,
            fee=fee,
            card_url=_stored(row, "pay_link_card"),
            ach_url=_stored(row, "pay_link_ach"),
            card_session_id=_stored(row, "pay_link_card_id"),
            reused=True,
        )
    if client is None:
        client = stripe_client()
    try:
        customer_id = _customer_for_invoice(client, row, root=root)
    except PayLinkError:
        raise
    except stripe.StripeError as exc:
        raise _pay_link_failure(exc) from exc
    card_url = _stored(row, "pay_link_card") if card_ok else ""
    card_id = _stored(row, "pay_link_card_id") if card_ok else ""
    card_expires = str(_stored_expiry(row)) if card_ok else ""
    ach_url = _stored(row, "pay_link_ach") if ach_ok else ""
    ach_id = _stored(row, "pay_link_ach_id") if ach_ok else ""
    failed_off = ""
    old_card_id = _stored(row, "pay_link_card_id")
    card_params = None
    ach_params = None
    if not card_ok:
        failed_off = _turn_off_saved_link(client, old_card_id)
        card_params = _card_setup_params(
            number=int(number),
            pay_amount=pay_amount,
            fee=fee,
            customer=customer_id,
            phone_meta=phone_meta,
        )
    if not ach_ok:
        ach_params = _link_params(
            number=int(number),
            pay_amount=pay_amount,
            method="ach",
            phone_meta=phone_meta,
        )
    bodies = {}
    if card_params is not None:
        bodies["card"] = card_params
    if ach_params is not None:
        bodies["ach"] = ach_params
    claimed = _claim_invoice_attempt(
        int(number),
        root,
        _request_hash(bodies),
        pay_amount=pay_amount,
        fee=fee,
        now=now,
    )
    if claimed["mode"] == "saved":
        saved_row = claimed["row"] or {}
        return _link_result(
            number=int(number),
            pay_amount=pay_amount,
            fee=fee,
            card_url=_stored(saved_row, "pay_link_card"),
            ach_url=_stored(saved_row, "pay_link_ach"),
            card_session_id=_stored(saved_row, "pay_link_card_id"),
            reused=True,
        )
    attempt = claimed["id"]
    scope = f"invoice-{int(number)}"
    if card_params is not None:
        card_key = _create_key(
            scope=scope, purpose="card-setup", body=card_params, attempt=attempt
        )
        card_session, card_err = _stripe_create(
            client.v1.checkout.sessions.create, card_params, card_key
        )
        if card_err is not None:
            _record_invoice_attempt(
                int(number),
                root,
                purpose="card-setup",
                key=card_key,
                request_id=_request_id(card_err),
                result="failed",
                status="failed",
            )
            raise _pay_link_failure(card_err) from card_err
        try:
            _refuse_live(card_session, "link")
            card_url = str(_get(card_session, "url") or "").strip()
            if not card_url:
                raise PayLinkError("Stripe did not return a pay link.")
        except Exception as exc:
            _record_invoice_attempt(
                int(number),
                root,
                purpose="card-setup",
                key=card_key,
                request_id=_request_id(card_session) or _request_id(exc),
                result="failed",
                status="failed",
            )
            raise _pay_link_failure(exc) from exc
        card_id = str(_get(card_session, "id") or "").strip()
        card_expires = str(_session_expires_at(card_session, now=now))
        _record_invoice_attempt(
            int(number),
            root,
            purpose="card-setup",
            key=card_key,
            request_id=_request_id(card_session),
            result="created",
        )
        _save_mode_fields(
            int(number),
            root,
            pay_link_card=card_url,
            pay_link_card_id=card_id,
            pay_link_card_expires=card_expires,
            pay_link_amount=_money_text(pay_amount),
            pay_link_fee=_money_text(fee),
            pay_link_setup_intent="",
            pay_link_known_charges=_known_charges_text(row),
            stripe_customer_id=customer_id,
        )
    if ach_params is not None:
        ach_key = _create_key(scope=scope, purpose="ach", body=ach_params, attempt=attempt)
        ach_link, ach_err = _stripe_create(
            client.v1.payment_links.create, ach_params, ach_key
        )
        if ach_err is not None:
            _record_invoice_attempt(
                int(number),
                root,
                purpose="ach",
                key=ach_key,
                request_id=_request_id(ach_err),
                result="failed",
                status="failed",
            )
            raise _pay_link_failure(ach_err) from ach_err
        try:
            _refuse_live(ach_link, "link")
            ach_url = str(_get(ach_link, "url") or "").strip()
            if not ach_url:
                raise PayLinkError("Stripe did not return a pay link.")
        except Exception as exc:
            _record_invoice_attempt(
                int(number),
                root,
                purpose="ach",
                key=ach_key,
                request_id=_request_id(ach_link) or _request_id(exc),
                result="failed",
                status="failed",
            )
            raise _pay_link_failure(exc) from exc
        ach_id = str(_get(ach_link, "id") or "").strip()
        _record_invoice_attempt(
            int(number),
            root,
            purpose="ach",
            key=ach_key,
            request_id=_request_id(ach_link),
            result="created",
            status="ok",
        )
    else:
        _set_invoice_attempt_status(int(number), root, "ok")
    still = [
        part
        for part in _stored(row, "pay_link_off_failed").split()
        if part and part != old_card_id
    ]
    if failed_off and failed_off not in still:
        still.append(failed_off)
    still_text = " ".join(still)
    _save_mode_fields(
        int(number),
        root,
        pay_link_card=card_url,
        pay_link_ach=ach_url,
        pay_link_card_id=card_id,
        pay_link_ach_id=ach_id,
        pay_link_card_expires=card_expires,
        pay_link_amount=_money_text(pay_amount),
        pay_link_fee=_money_text(fee),
        pay_link_off_failed=still_text,
        pay_link_setup_intent="",
        pay_link_known_charges=_known_charges_text(row),
        stripe_customer_id=customer_id,
    )
    return _link_result(
        number=int(number),
        pay_amount=pay_amount,
        fee=fee,
        card_url=card_url,
        ach_url=ach_url,
        card_session_id=card_id,
        reused=False,
        links_still_on=bool(still_text),
        message=LINKS_STILL_ON if still_text else "",
    )



def _phone_attempt_paths():
    env = os.environ.get("TRT_BOOKS_ROOT", "").strip()
    if not env:
        return None, None
    from job_books import books_root

    base = books_root(require=False)
    if base is None:
        return None, None
    folder = Path(base) / "_SYSTEM"
    return folder / "phone-pay-attempts.json", folder / "phone-pay-attempts.lock"


def _phone_slot(purpose: str, client_id: str) -> str:
    return f"{purpose}:{client_id}"


def _with_phone_attempts(mutator) -> None:
    from json_file import replace_json, with_file_lock

    path, lock = _phone_attempt_paths()
    if path is None:
        with _PHONE_MEMORY_LOCK:
            attempts = _PHONE_MEMORY.setdefault("attempts", {})
            mutator(attempts)
        return

    def _do() -> None:
        raw: dict = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                loaded = {}
            if isinstance(loaded, dict):
                raw = loaded
        attempts = raw.get("attempts")
        if not isinstance(attempts, dict):
            attempts = {}
        raw["attempts"] = attempts
        mutator(attempts)
        replace_json(path, raw)

    with_file_lock(
        lock,
        _do,
        timeout=15.0,
        busy="Pay link attempts are locked. Try again in a moment.",
    )


def _claim_phone_attempt(purpose: str, client_id: str, body_hash: str) -> str:
    chosen = {"id": ""}
    slot_key = _phone_slot(purpose, client_id)

    def mutate(attempts: dict) -> None:
        slot = attempts.get(slot_key)
        if not isinstance(slot, dict):
            slot = {}
        status = str(slot.get("status") or "").strip()
        attempt = str(slot.get("attempt_id") or "").strip()
        saved = str(slot.get("body_hash") or "").strip()
        if status == "open" and attempt and saved == body_hash:
            chosen["id"] = attempt
            attempts[slot_key] = slot
            return
        attempt = _new_attempt_id()
        slot["attempt_id"] = attempt
        slot["status"] = "open"
        slot["body_hash"] = body_hash
        attempts[slot_key] = slot
        chosen["id"] = attempt

    _with_phone_attempts(mutate)
    return chosen["id"]


def _phone_entry(*, purpose: str, key: str, request_id: str, result: str) -> dict:
    return {
        "time_et": _now_et(),
        "purpose": purpose,
        "key": key,
        "request_id": request_id,
        "result": result,
    }


def _save_phone_attempt(purpose: str, client_id: str, *, status: str, entry: dict | None = None, **fields) -> None:
    slot_key = _phone_slot(purpose, client_id)

    def mutate(attempts: dict) -> None:
        slot = attempts.get(slot_key)
        if not isinstance(slot, dict):
            slot = {}
        for name, value in fields.items():
            if value is not None:
                slot[name] = value
        slot["status"] = status
        if entry is not None:
            log = slot.get("log")
            if not isinstance(log, list):
                log = []
            log.append(entry)
            slot["log"] = [item for item in log if isinstance(item, dict)][-_ATTEMPT_LOG_LIMIT:]
        attempts[slot_key] = slot

    _with_phone_attempts(mutate)


def _saved_phone_result(purpose: str, client_id: str, body_hash: str, *, pay_amount, fee, customer_id: str) -> dict | None:
    found: dict = {}
    slot_key = _phone_slot(purpose, client_id)

    def mutate(attempts: dict) -> None:
        slot = attempts.get(slot_key)
        if not isinstance(slot, dict):
            return
        if str(slot.get("status") or "") != "ok":
            return
        if str(slot.get("body_hash") or "") != body_hash:
            return
        if not str(slot.get("card_url") or "") or not str(slot.get("ach_url") or ""):
            return
        found["slot"] = dict(slot)

    _with_phone_attempts(mutate)
    slot = found.get("slot")
    if not isinstance(slot, dict):
        return None
    return {
        "enabled": True,
        "amount": _money_text(pay_amount),
        "fee": _money_text(fee),
        "disclaimer": CREDIT_CARD_FEE_DISCLAIMER,
        "card_url": slot.get("card_url") or "",
        "ach_url": slot.get("ach_url") or "",
        "card_session_id": slot.get("card_session_id") or "",
        "ach_link_id": slot.get("ach_link_id") or "",
        "stripe_customer_id": slot.get("stripe_customer_id") or customer_id,
        "purpose": purpose,
        "phone_client_id": client_id,
        "reused": True,
    }


def recent_phone_attempt_lines(limit: int = 8) -> list:
    path, _lock = _phone_attempt_paths()
    attempts = None
    if path is None:
        attempts = _PHONE_MEMORY.get("attempts")
    elif path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raw = {}
        if isinstance(raw, dict):
            attempts = raw.get("attempts")
    if not isinstance(attempts, dict):
        return []
    lines = []
    for slot in attempts.values():
        if not isinstance(slot, dict):
            continue
        for entry in slot.get("log") or []:
            if isinstance(entry, dict):
                lines.append(_log_line(entry))
    return lines[-int(limit) :]


def create_schedule_pay_links(
    *,
    amount: object,
    purpose: str = "deposit",
    job_key: str,
    work: str,
    client_id: str,
    year: object = "",
    client=None,
) -> dict:
    """Create card + ACH pay links for a phone deposit or balance.

 Does **not** allocate an invoice or write the invoice book. Books stay
 untouched until a Stripe clear (or a trusted Log payment). Metadata
 carries phone_client_id / job / purpose so the webhook can allocate
 then when money clears.
 """
    status = pay_links_status()
    if not status["enabled"]:
        raise PayLinkError(status["reason"])
    pay_amount = money(amount)
    if pay_amount is None or pay_amount <= 0:
        raise PayLinkError("Enter a payment amount.")
    purpose_norm = str(purpose or "deposit").strip().casefold()
    if purpose_norm not in {"deposit", "balance"}:
        raise PayLinkError("Purpose must be Deposit or Balance.")
    client_id = str(client_id or "").strip()
    job_key = str(job_key or "").strip()
    work = str(work or "").strip()
    if not client_id or not job_key or not work:
        raise PayLinkError("Job and payment id are required for a pay link.")
    fee = credit_card_fee(pay_amount)
    if client is None:
        client = stripe_client()
    year_text = str(year or "").strip()
    purpose_label = "Deposit" if purpose_norm == "deposit" else "Balance"
    base_meta = {
        "phone_client_id": client_id,
        "job_key": job_key,
        "work": work,
        "year": year_text,
        "purpose": purpose_norm,
        "payment_amount": _money_text(pay_amount),
        "fee_amount": "0.00",
        "disclosed_fee": _money_text(fee),
    }
    customer_id = _customer_for_invoice(
        client,
        {
            "job_key": job_key,
            "work": work,
            "date": f"{year_text}-01-01" if len(year_text) == 4 and year_text.isdigit() else "",
            "number": 0,
        },
        root=None,
    )

    card_meta = dict(base_meta)
    card_meta["pay_method"] = "card"
    card_meta["stripe_customer_id"] = customer_id
    card_params = _setup_checkout_params(
        customer=customer_id,
        metadata=card_meta,
        pay_amount=pay_amount,
    )
    ach_meta = dict(base_meta)
    ach_meta["pay_method"] = "ach"
    ach_meta["stripe_customer_id"] = customer_id
    invoice_cents = _cents(pay_amount)
    ach_params = {
        "line_items": [
            _line(
                f"{purpose_label} - {job_key}",
                invoice_cents,
                f"Phone {purpose_label.lower()} for this job.",
            )
        ],
        "payment_method_types": ["us_bank_account"],
        "metadata": ach_meta,
        "payment_intent_data": {"metadata": dict(ach_meta)},
        "custom_text": {"submit": {"message": ACH_PAGE_NOTE}},
        "restrictions": {"completed_sessions": {"limit": 1}},
        "inactive_message": "This payment link has already been used.",
        "after_completion": _after_completion(),
    }
    body_hash = _request_hash({"card": card_params, "ach": ach_params})
    saved = _saved_phone_result(
        purpose_norm,
        client_id,
        body_hash,
        pay_amount=pay_amount,
        fee=fee,
        customer_id=customer_id,
    )
    if saved is not None:
        return saved
    attempt = _claim_phone_attempt(purpose_norm, client_id, body_hash)
    scope = f"phone-{purpose_norm}-{client_id}"
    card_key = _create_key(scope=scope, purpose="card-setup", body=card_params, attempt=attempt)
    card_session, card_err = _stripe_create(
        client.v1.checkout.sessions.create, card_params, card_key
    )
    if card_err is not None:
        _save_phone_attempt(
            purpose_norm,
            client_id,
            status="failed",
            entry=_phone_entry(
                purpose="card-setup",
                key=card_key,
                request_id=_request_id(card_err),
                result="failed",
            ),
        )
        raise _pay_link_failure(card_err) from card_err
    try:
        _refuse_live(card_session, "link")
        card_url = str(_get(card_session, "url") or "").strip()
        if not card_url:
            raise PayLinkError("Stripe did not return a pay link.")
    except Exception as exc:
        _save_phone_attempt(
            purpose_norm,
            client_id,
            status="failed",
            entry=_phone_entry(
                purpose="card-setup",
                key=card_key,
                request_id=_request_id(card_session) or _request_id(exc),
                result="failed",
            ),
        )
        raise _pay_link_failure(exc) from exc
    card_session_id = str(_get(card_session, "id") or "").strip()
    _save_phone_attempt(
        purpose_norm,
        client_id,
        status="open",
        entry=_phone_entry(
            purpose="card-setup",
            key=card_key,
            request_id=_request_id(card_session),
            result="created",
        ),
    )
    ach_key = _create_key(scope=scope, purpose="ach", body=ach_params, attempt=attempt)
    ach_link, ach_err = _stripe_create(client.v1.payment_links.create, ach_params, ach_key)
    if ach_err is not None:
        _save_phone_attempt(
            purpose_norm,
            client_id,
            status="failed",
            entry=_phone_entry(
                purpose="ach",
                key=ach_key,
                request_id=_request_id(ach_err),
                result="failed",
            ),
        )
        raise _pay_link_failure(ach_err) from ach_err
    try:
        _refuse_live(ach_link, "link")
        ach_url = str(_get(ach_link, "url") or "").strip()
        if not ach_url:
            raise PayLinkError("Stripe did not return a pay link.")
    except Exception as exc:
        _save_phone_attempt(
            purpose_norm,
            client_id,
            status="failed",
            entry=_phone_entry(
                purpose="ach",
                key=ach_key,
                request_id=_request_id(ach_link) or _request_id(exc),
                result="failed",
            ),
        )
        raise _pay_link_failure(exc) from exc
    ach_link_id = str(_get(ach_link, "id") or "").strip()
    _save_phone_attempt(
        purpose_norm,
        client_id,
        status="ok",
        entry=_phone_entry(
            purpose="ach",
            key=ach_key,
            request_id=_request_id(ach_link),
            result="created",
        ),
        card_url=card_url,
        ach_url=ach_url,
        card_session_id=card_session_id,
        ach_link_id=ach_link_id,
        stripe_customer_id=customer_id,
        body_hash=body_hash,
    )
    return {
        "enabled": True,
        "amount": _money_text(pay_amount),
        "fee": _money_text(fee),
        "disclaimer": CREDIT_CARD_FEE_DISCLAIMER,
        "card_url": card_url,
        "ach_url": ach_url,
        "card_session_id": card_session_id,
        "ach_link_id": ach_link_id,
        "stripe_customer_id": customer_id,
        "purpose": purpose_norm,
        "phone_client_id": client_id,
        "reused": False,
    }


def _type_word(value: object) -> str:
    labels = {
        "deposit": "Deposit",
        "progress": "Progress",
        "final": "Final",
        "change": "Change",
        "service": "Service",
        "extra": "Extra",
    }
    return labels.get(str(value or "").strip().casefold(), "")


def _fee_bit(value: object) -> str:
    amt = money(value) or Decimal("0.00")
    if amt == 0:
        return "$0"
    return f"${_money_text(amt)}"


def _one_fee_line(customer_fee: object, stripe_cost: object) -> str:
    return f"customer fee {_fee_bit(customer_fee)}, Stripe cost {_fee_bit(stripe_cost)}"


def _books_note_for_phone_clear(
    *,
    purpose: str,
    job_key: str,
    work: str,
    amount,
    fee,
    base_note: str,
    invoice_type: str = "",
    stripe_cost=None,
) -> str:
    """Name the invoice type and the fee in one line."""
    named = _type_word(invoice_type)
    label = named or (str(purpose or "deposit").strip().casefold() or "deposit")
    fee_line = _one_fee_line(fee, stripe_cost)
    proposed = f"Stripe {label} clear. {fee_line}"
    base = str(base_note or "").strip()
    if not base:
        return proposed
    return f"{base} {proposed}"



def _saved_link_ids(row: dict) -> list[str]:
    """Test and live page ids. A void turns both off."""
    test_ids, live_ids = _saved_ids_by_mode(row)
    found: list[str] = []
    for link_id in test_ids + live_ids:
        if link_id not in found:
            found.append(link_id)
    return found


def _saved_ids_by_mode(row: dict) -> tuple[list[str], list[str]]:
    """Plain link fields are test ids. ``*_live`` fields are live ids."""
    test_ids: list[str] = []
    live_ids: list[str] = []
    for name in ("pay_link_card_id", "pay_link_ach_id"):
        test_id = str((row or {}).get(name) or "").strip()
        live_id = str((row or {}).get(f"{name}_live") or "").strip()
        if test_id and test_id not in test_ids:
            test_ids.append(test_id)
        if live_id and live_id not in live_ids:
            live_ids.append(live_id)
    return test_ids, live_ids


def _turn_off_link(client, link_id: str) -> None:
    if link_id.startswith("cs_"):
        client.v1.checkout.sessions.expire(link_id)
    else:
        client.v1.payment_links.update(link_id, {"active": False})


def _blank_cleared_link_fields(row: dict, cleared: set[str]) -> dict:
    """Blank the url and id for each page Stripe turned off, in both modes."""
    keep: dict[str, str] = {}
    for url_name, id_name in (
        ("pay_link_card", "pay_link_card_id"),
        ("pay_link_ach", "pay_link_ach_id"),
    ):
        for suffix in ("", "_live"):
            stored = str((row or {}).get(f"{id_name}{suffix}") or "").strip()
            if stored and stored in cleared:
                keep[f"{url_name}{suffix}"] = ""
                keep[f"{id_name}{suffix}"] = ""
    return keep


def deactivate_saved_links(number: int, *, client=None, root: Optional[Path] = None) -> dict:
    """Turn off the test pages and the live pages saved on this invoice.

 A Checkout session id (``cs_``) is expired. A Payment Link id is set
 inactive. Test ids are sent to the test key and live ids to the live
 key. In live mode, a test id the live account does not have is already
 gone: the error is not a failure, and those fields can be cleared.
 A live id stays in ``failed`` when Stripe does not confirm it is off.
 """
    row = _find_invoice(int(number), root)
    if row is None:
        return {"deactivated": 0, "failed": [], "cleared": []}
    test_ids, live_ids = _saved_ids_by_mode(row)
    if not test_ids and not live_ids:
        return {"deactivated": 0, "failed": [], "cleared": []}
    test_only = [link_id for link_id in test_ids if link_id not in live_ids]
    live_only = [link_id for link_id in live_ids if link_id not in test_ids]
    shared = [link_id for link_id in test_ids if link_id in live_ids]
    live_now = stripe_mode() == "live"
    cleared: list[str] = []
    failed: list[str] = []

    def _attempt(link_id: str, one_client, *, gone_on_error: bool) -> None:
        if one_client is None:
            if gone_on_error:
                cleared.append(link_id)
            else:
                failed.append(link_id)
            return
        try:
            _turn_off_link(one_client, link_id)
        except Exception:
            if gone_on_error:
                cleared.append(link_id)
            else:
                failed.append(link_id)
        else:
            cleared.append(link_id)

    if client is not None:
        for link_id in test_only:
            _attempt(link_id, client, gone_on_error=live_now)
        for link_id in live_only + shared:
            _attempt(link_id, client, gone_on_error=False)
    else:
        try:
            test_client = _client_for_mode("test")
        except Exception:
            test_client = None
        try:
            live_client = _client_for_mode("live")
        except Exception:
            live_client = None
        for link_id in test_only:
            _attempt(link_id, test_client, gone_on_error=live_now)
        for link_id in live_only:
            _attempt(link_id, live_client, gone_on_error=False)
        for link_id in shared:
            _attempt(
                link_id,
                live_client if live_now else test_client,
                gone_on_error=False,
            )
    return {"deactivated": len(cleared), "failed": failed, "cleared": cleared}


def pay_urls_for_display(row: dict) -> tuple[str, str]:
    """Void invoices do not show a pay URL. The ids stay so they can be turned off."""
    if str(row.get("status") or "").casefold() == "void":
        return "", ""
    return (
        _stored(row, "pay_link_card"),
        _stored(row, "pay_link_ach"),
    )


def retry_turn_off_links(number: int, *, client=None, root: Optional[Path] = None) -> dict:
    """Try again to turn off the pay pages on a void invoice."""
    import invoice_book

    result = deactivate_saved_links(number, client=client, root=root)
    failed = [str(item) for item in (result.get("failed") or []) if str(item).strip()]
    cleared = {str(item) for item in (result.get("cleared") or []) if str(item).strip()}
    row = _find_invoice(int(number), root) or {}
    if not failed:
        keep = {
            "pay_link_card": "",
            "pay_link_ach": "",
            "pay_link_amount": "",
            "pay_link_fee": "",
            "pay_link_card_id": "",
            "pay_link_ach_id": "",
            "pay_link_card_expires": "",
            "pay_link_off_failed": "",
        }
        keep.update({f"{name}_live": "" for name in list(keep)})
    else:
        keep = _blank_cleared_link_fields(row, cleared)
    if keep:
        invoice_book.update_row(int(number), root=root, **keep)
    return {
        "links_still_on": bool(failed),
        "failed": failed,
        "message": LINKS_STILL_ON if failed else "",
    }


def links_still_on_note(row: dict) -> str:
    """Warning when a void invoice still has a test or live Stripe link id."""
    if str(row.get("status") or "").casefold() != "void":
        return ""
    if _saved_link_ids(row):
        return LINKS_STILL_ON
    return ""


def void_invoice(number: int, *, client=None, root: Optional[Path] = None) -> dict:
    """Void the invoice. Clear a pay-link id after Stripe turns it off.

 A leftover test id that the live client rejects is already gone, so
 that field is cleared too. A change-order invoice is refused before
 any Stripe call. Void that change order instead.
 """
    import change_order_settle
    import invoice_book

    linked = change_order_settle.linked_company_number(root, number)
    if linked is not None:
        raise PayLinkError(
            f"Invoice #{int(number)} belongs to change order #{linked}. "
            "Void that change order. A payment means a credit change order."
        )
    result = deactivate_saved_links(number, client=client, root=root)
    failed = [str(item) for item in (result.get("failed") or []) if str(item).strip()]
    cleared = {str(item) for item in (result.get("cleared") or []) if str(item).strip()}
    if not failed:
        invoice_book.mark_void(number, clear_links=True, root=root)
        return {"void": True, "links_still_on": False, "message": "", "failed": []}
    row = _find_invoice(int(number), root) or {}
    invoice_book.mark_void(number, clear_links=False, root=root)
    keep = _blank_cleared_link_fields(row, cleared)
    if keep:
        invoice_book.update_row(int(number), root=root, **keep)
    return {
        "void": True,
        "links_still_on": True,
        "message": LINKS_STILL_ON,
        "failed": failed,
    }


def _metadata(obj: dict) -> dict:
    raw = obj.get("metadata") or {}
    if isinstance(raw, dict):
        return {str(key): "" if value is None else str(value) for key, value in raw.items()}
    return {}


def _payment_intent_id(obj: dict) -> str:
    raw = obj.get("payment_intent")
    if isinstance(raw, dict):
        return str(raw.get("id") or "").strip()
    if raw:
        return str(raw).strip()
    if str(obj.get("object") or "") == "payment_intent":
        return str(obj.get("id") or "").strip()
    return ""


def _event_created_day(event: dict) -> str:
    """Calendar day in America/New_York.

 Stripe's ``created`` timestamp is UTC. After 8pm Eastern that UTC day
 is already tomorrow, so a UTC date would mark the invoice paid on the
 wrong day.
 """
    raw = event.get("created")
    try:
        stamp = int(raw)
    except (TypeError, ValueError):
        return datetime.now(EASTERN).date().isoformat()
    return datetime.fromtimestamp(stamp, EASTERN).date().isoformat()


def _balance_transaction(charge: dict, client=None) -> dict:
    """The balance transaction object. A plain id is loaded when the client can."""
    balance = charge.get("balance_transaction")
    if isinstance(balance, dict):
        return balance
    txn_id = balance.strip() if isinstance(balance, str) else ""
    if not txn_id or client is None:
        return {}
    service = getattr(getattr(client, "v1", None), "balance_transactions", None)
    retriever = getattr(service, "retrieve", None)
    if not callable(retriever):
        return {}
    loaded = _as_dict(retriever(txn_id))
    return loaded


def _stripe_books_pending():
    import stripe_books_pending

    return stripe_books_pending


def _fee_retry_delays() -> list[float]:
    """Seconds to wait before each extra charge read at clear time.

 TRT_STRIPE_FEE_RETRY_SECONDS is a comma list, default "1,2". Each
 value is clamped to 0..5 and at most four reads are made, so a webhook
 reply stays well inside Stripe's timeout. "0" reads once with no wait.
 """
    raw = str(os.environ.get("TRT_STRIPE_FEE_RETRY_SECONDS", "1,2") or "").strip()
    delays: list[float] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = float(part)
        except ValueError:
            continue
        delays.append(min(max(value, 0.0), 5.0))
    return delays[:4]


def _refetch_charge_fee(client, charge_id: str, *, delays=None) -> dict:
    """Read the charge again, with its balance transaction, until the fee shows.

 Returns {"stripe_fee", "stripe_net"} from Stripe, or {} when Stripe
 still has no fee. Nothing is guessed. A read error is the same as no fee.
 """
    import time

    ident = str(charge_id or "").strip()
    if not ident or client is None:
        return {}
    service = getattr(getattr(client, "v1", None), "charges", None)
    retriever = getattr(service, "retrieve", None)
    if not callable(retriever):
        return {}
    for delay in _fee_retry_delays() if delays is None else list(delays):
        if delay > 0:
            time.sleep(delay)
        try:
            charge = _as_dict(retriever(ident, {"expand": ["balance_transaction"]}))
        except Exception:  # noqa: BLE001 — a failed read is "fee not known yet"
            continue
        facts = _charge_facts({"latest_charge": charge}, client=client)
        if facts.get("stripe_fee") is not None:
            return {
                "stripe_fee": facts.get("stripe_fee"),
                "stripe_net": facts.get("stripe_net"),
            }
    return {}


def _charge_facts(payment_intent: dict, client=None) -> dict:
    charge = payment_intent.get("latest_charge")
    if isinstance(charge, str) or not isinstance(charge, dict):
        charge = {}
    details = charge.get("payment_method_details") or {}
    if not isinstance(details, dict):
        details = {}
    kind = str(details.get("type") or "").strip().casefold()
    card = details.get("card") or {}
    if not isinstance(card, dict):
        card = {}
    funding = str(card.get("funding") or "").strip().casefold()
    brand = str(card.get("brand") or "").strip()
    last4 = "".join(ch for ch in str(card.get("last4") or "") if ch.isdigit())[-4:]
    bank = details.get("us_bank_account") if isinstance(details.get("us_bank_account"), dict) else {}
    bank_name = str(bank.get("bank_name") or "").strip()
    bank_last4 = "".join(ch for ch in str(bank.get("last4") or "") if ch.isdigit())[-4:]
    if kind == "us_bank_account" and bank_last4:
        last4 = bank_last4
    paid_at = None
    try:
        paid_at = datetime.fromtimestamp(int(charge.get("created")), EASTERN).replace(microsecond=0)
    except (TypeError, ValueError, OSError):
        paid_at = None
    method_raw = charge.get("payment_method")
    if isinstance(method_raw, dict):
        method_raw = method_raw.get("id")
    payment_method = str(method_raw or "").strip()
    balance = _balance_transaction(charge, client)
    stripe_fee = None
    stripe_net = None
    if "fee" in balance and balance.get("fee") is not None:
        try:
            stripe_fee = _dollars_from_cents(int(balance.get("fee")))
        except (TypeError, ValueError):
            stripe_fee = None
    if balance.get("net") is not None:
        try:
            stripe_net = _dollars_from_cents(int(balance.get("net")))
        except (TypeError, ValueError):
            stripe_net = None
    charge_id = str(charge.get("id") or "").strip()
    return {
        "method_type": kind,
        "funding": funding,
        "brand": brand,
        "last4": last4,
        "bank_name": bank_name,
        "paid_at": paid_at,
        "payment_method": payment_method,
        "stripe_fee": stripe_fee,
        "stripe_net": stripe_net,
        "charge_id": charge_id,
    }


def _detail_from_facts(facts: dict, method: str):
    import payment_detail

    paid_at = facts.get("paid_at")
    if not isinstance(paid_at, datetime):
        return None
    if method == "ach":
        return payment_detail.AchDetail(
            kind="ach",
            bank_name=str(facts.get("bank_name") or ""),
            last4=str(facts.get("last4") or ""),
            cleared_at=paid_at,
        )
    if method == "card":
        return payment_detail.CardDetail(
            kind="card",
            brand=str(facts.get("brand") or ""),
            last4=str(facts.get("last4") or ""),
            funding=str(facts.get("funding") or "unknown") or "unknown",
            paid_at=paid_at,
        )
    return None


def drop_fee_preview(number: int, *, root: Optional[Path] = None) -> None:
    import invoice_book

    try:
        invoice_book.update_row(
            int(number),
            root=root,
            pay_link_fee="",
            pay_link_fee_live="",
        )
    except Exception:
        _LOG.exception("Could not clear the fee preview on invoice %s", number)
        return
    if root is None:
        return
    import json

    import phone_job

    base = Path(root)
    for path in phone_job.iter_deposit_files(base):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        if str(data.get("invoice_number") or "") != str(int(number)):
            continue
        if not str(data.get("fee") or "").strip():
            continue
        data["fee"] = ""
        try:
            phone_job._write_text(base, path, json.dumps(data, indent=2) + "\n", held=False)
        except Exception:
            _LOG.exception("Could not clear the deposit fee on %s", path)


def _detach_payment_method(client, method_id: str) -> None:
    method_id = str(method_id or "").strip()
    if not method_id or client is None:
        return
    service = getattr(getattr(getattr(client, "v1", None), "payment_methods", None), "detach", None)
    if not callable(service):
        return
    try:
        service(method_id)
    except Exception as exc:
        text = str(exc).casefold()
        code = str(getattr(exc, "code", "") or "").casefold()
        if (
            code == "resource_missing"
            or "detach" in text
            or "not attached" in text
            or "no such payment_method" in text
            or "no such paymentmethod" in text
        ):
            return
        _LOG.warning("Payment method %s was not detached: %s", method_id, exc)


def _after_recorded_charge(number: int, root: Optional[Path], client, *, method: str, payment_method_id: str) -> None:
    if method not in {"card", "ach"}:
        return
    drop_fee_preview(int(number), root=root)
    _detach_payment_method(client, payment_method_id)


def _method_and_funding(meta: dict, facts: dict) -> tuple[str, str]:
    kind = facts.get("method_type") or ""
    if kind == "us_bank_account":
        return "ach", ""
    if kind == "card":
        return "card", str(facts.get("funding") or "")
    intended = str(meta.get("pay_method") or "").strip().casefold()
    if intended == "ach":
        return "ach", ""
    if intended == "card":
        return "card", str(facts.get("funding") or "unknown")
    return "", ""


def write_payment_draft(root: Path, payload: dict) -> Path:
    """Write a review file. Header flips when lab piecash already posted."""
    from job_books import is_gnucash_path

    base = Path(root)
    if is_gnucash_path(base):
        raise PayLinkError("Refusing to write a GnuCash file.")
    folder = base / "_SYSTEM" / "stripe-drafts"
    if is_gnucash_path(folder):
        raise PayLinkError("Refusing to write a GnuCash file.")
    folder.mkdir(parents=True, exist_ok=True)
    invoice = str(payload.get("invoice") or "unknown")
    pi = str(payload.get("payment_intent") or "unknown")
    safe_pi = "".join(ch for ch in pi if ch.isalnum() or ch in {"_", "-"}) or "unknown"
    path = folder / f"invoice-{invoice}-{safe_pi}.txt"
    if path.suffix.casefold() == ".gnucash" or is_gnucash_path(path):
        raise PayLinkError("Refusing to write a GnuCash file.")
    posted = bool(
        payload.get("gnucash_posted")
        or payload.get("books_posted")
        or str(payload.get("books_status") or "").strip().upper() == "POSTED"
    )
    if posted:
        live_mode = str(os.environ.get("TRT_STRIPE_MODE") or "").strip().casefold() == "live"
        where = "live" if live_mode else "lab"
        header = [
            f"POSTED — {where} GnuCash entry written (piecash).",
            "Invoice book and deposit JSON already reflect this clear.",
        ]
    else:
        header = [
            "DRAFT — review before any books entry.",
            "This file was not posted. GnuCash was not opened or changed.",
        ]
    lines = header + [
        f"invoice: {payload.get('invoice') or ''}",
        f"date: {payload.get('date') or ''}",
        f"amount: {payload.get('amount') or ''}",
        f"method: {payload.get('method') or ''}",
        f"fee: {payload.get('fee') or ''}",
        f"card_funding: {payload.get('card_funding') or ''}",
        f"stripe_fee: {payload.get('stripe_fee') or ''}",
        f"fee_refund: {payload.get('fee_refund') or ''}",
        f"payment_intent: {payload.get('payment_intent') or ''}",
        f"note: {payload.get('note') or ''}",
        "",
    ]
    text = "\n".join(lines)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path



def _refund_disallowed_fee(client, *, charge_id: str, refund: Decimal, payment_intent: str, number: int) -> tuple[str, str]:
    """Refund the fee portion that is not a confirmed credit-card cost.

 Returns (refund_id, error). An empty charge id is an error string and
 does not call Stripe. The idempotency key makes a retry safe.
 """
    cents = _cents(refund)
    if cents <= 0:
        return "", ""
    if not charge_id:
        return "", "Fee refund was not sent because Stripe did not include a charge id."
    try:
        refund_obj = client.v1.refunds.create(
            {
                "charge": charge_id,
                "amount": cents,
                "reason": "requested_by_customer",
                "metadata": {
                    "invoice_number": str(number),
                    "why": "credit card fee only",
                },
            },
            {"idempotency_key": f"fee-refund-{payment_intent}"},
        )
    except Exception as exc:
        return "", f"Fee refund was not sent: {type(exc).__name__}"
    return str(_get(refund_obj, "id") or "").strip(), ""


def _find_invoice(number: int, root: Optional[Path] = None) -> Optional[dict]:
    import invoice_book

    for item in invoice_book.read_book(root=root).get("rows") or []:
        try:
            if int(item.get("number") or 0) == int(number):
                return dict(item)
        except (TypeError, ValueError):
            continue
    return None


def _payment_seen(row: dict, payment_intent: str) -> bool:
    wanted = str(payment_intent or "").strip()
    if not wanted:
        return False
    if str(row.get("stripe_payment_intent") or "").strip() == wanted:
        return True
    for item in row.get("stripe_payment_intents") or []:
        if str(item or "").strip() == wanted:
            return True
    for item in row.get("held_payments") or []:
        if isinstance(item, dict) and str(item.get("payment_intent") or "").strip() == wanted:
            return True
    return False


def _applied_amount_on_row(row: dict, payment_intent: str):
    """Invoice amount this charge actually posted. Missing payment is zero."""
    wanted = str(payment_intent or "").strip()
    applied = money(0)
    for item in (row or {}).get("payments") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("external_id") or "").strip() != wanted:
            continue
        part = money(item.get("amount"))
        if part is not None:
            return part
    return applied


def _excess_kept_on_folder_skip(row: dict, payment_intent: str, pay_amount) -> float:
    """Stripe amount minus the amount the book applied.

 close.txt is skipped when the job key is not a folder, but the overpayment
 note still uses this gap. A $N charge on a $N invoice stays $N over.
 """
    applied = _applied_amount_on_row(row, payment_intent)
    charged = money(pay_amount)
    if charged is None or applied is None or charged <= applied:
        return 0.0
    return float(charged - applied)


def _fallback_from_saved_row(row: dict, payment_intent: str, pay_amount) -> dict:
    """Status and reason come from the invoice row the book already saved."""
    fresh = row if isinstance(row, dict) else {}
    status = str(fresh.get("status") or "").strip()
    reason = str(fresh.get("reason") or "").strip()
    applied = _payment_seen(fresh, payment_intent) and status.casefold() == "paid"
    return {
        "applied": applied,
        "reason": reason,
        "excess": _excess_kept_on_folder_skip(fresh, payment_intent, pay_amount),
        "row": fresh,
    }


def _close_skipped_note(row: dict) -> str:
    key = str((row or {}).get("job_key") or "").strip() or "(blank)"
    return f"close.txt was not updated. Fix the job key {key}."


def _note_with_close(note: str, close_note: str) -> str:
    """Put a period before the close.txt sentence when the note has none."""
    text = str(note or "").strip()
    extra = str(close_note or "").strip()
    if not extra:
        return text
    if not text:
        return extra
    if text[-1] not in ".!?":
        text += "."
    return f"{text} {extra}"


def _warn_if_job_key_not_a_folder(exc: BaseException) -> bool:
    """Log and return True when close.txt failed because the key is not a folder.

 The invoice book is already saved when this error is raised. Stripe should
 not retry the event.
 """
    text = str(exc)
    if "Job key is not a folder name" not in text:
        return False
    _LOG.warning(
        "Payment was recorded. close.txt was not updated because the job key is not a folder name: %s",
        text,
    )
    return True


def _resync_close_if_needed(row: dict, root: Path) -> None:
    """If this paid invoice's close.txt does not match the book, write it again."""
    import invoice_book

    if str(row.get("status") or "").casefold() != "paid":
        return
    key = str(row.get("job_key") or "").strip()
    if not key:
        return
    rows = list(invoice_book.read_book(root=root).get("rows") or [])
    year = str(row.get("date") or "")[:4]
    work = str(row.get("work") or "")
    ledger = invoice_book.ledger_paid_view(rows, job_key=key, work=work, year=year)
    have, _billed = invoice_book.peek_close_paid_and_billed(
        key, work=work, year=year, root=root
    )
    want = ledger.get("amount_paid")
    parsed = money(have) if str(have or "").strip() else money(0)
    if want is not None and parsed == want and str(have or "").strip():
        return
    try:
        invoice_book.sync_close_paid(row, rows, root=root)
    except invoice_book.JobBooksError as exc:
        if not _warn_if_job_key_not_a_folder(exc):
            raise


def confirm_card_payment(
    client,
    *,
    number: int,
    pay_amount: object,
    payment_method_id: str,
    customer_id: str,
    setup_intent_id: str = "",
    reservation_id: str = "",
    extra_metadata: dict | None = None,
) -> dict:
    """Read funding, then confirm. Debit and prepaid are never charged the fee.

 ``payment_methods.retrieve`` runs before ``payment_intents.create``.
 The card is attached to the saved customer and charged with the customer
 not present. The fee text is on the charge description for a credit card.
 The charge amount does not include the fee unless funding is already
 ``credit``.
 """
    base = money(pay_amount)
    if base is None or base <= 0:
        raise PayLinkError("Amount must be a number.")
    pm_id = str(payment_method_id or "").strip()
    if not pm_id:
        raise PayLinkError("Card funding is not known yet. No fee was added.")
    customer = str(customer_id or "").strip()
    if not customer:
        raise PayLinkError(
            "A saved customer is required before charging a card the customer is not holding."
        )
    method = _as_dict(client.v1.payment_methods.retrieve(pm_id))
    card = method.get("card") or {}
    if not isinstance(card, dict):
        card = {}
    funding = str(card.get("funding") or "").strip().casefold()
    plan = card_charge_for_funding(base, funding)
    fee = plan["fee"]
    if plan["funding"] == "credit":
        description = card_fee_notice(base)
    else:
        description = (
            "No credit card fee. Debit and prepaid cards are not charged the 3% fee."
        )
    attached_to = str(method.get("customer") or "").strip()
    if attached_to:
        # Card already belongs to a customer (typical after Checkout setup).
        # Never attach across customers — Stripe rejects that and nothing charges.
        customer = attached_to
    elif customer:
        client.v1.payment_methods.attach(pm_id, {"customer": customer})
    else:
        raise PayLinkError(
            "A saved customer is required before charging a card the customer is not holding."
        )
    setup_text = str(setup_intent_id or "").strip()
    reservation = str(reservation_id or setup_text or "").strip()
    meta = {
        "invoice_number": str(int(number)),
        "payment_amount": _money_text(base),
        "fee_amount": _money_text(fee),
        "pay_method": "card",
        "card_funding": plan["funding"],
        "setup_intent": setup_text,
        "reservation": reservation,
    }
    # Carry phone/job fields from SetupIntent meta — confirm_card_payment
    # used to drop them, so PI.succeeded could not mark the deposit JSON.
    carry_keys = (
        "phone_client_id",
        "job_key",
        "work",
        "year",
        "purpose",
        "stripe_customer_id",
        "disclosed_fee",
    )
    extra = dict(extra_metadata or {})
    for key in carry_keys:
        val = str(extra.get(key) or "").strip()
        if val and not str(meta.get(key) or "").strip():
            meta[key] = val
    idem = setup_intent_id or pm_id
    created = client.v1.payment_intents.create(
        {
            "amount": _cents(plan["charge"]),
            "currency": "usd",
            "customer": customer,
            "payment_method": pm_id,
            "off_session": True,
            "confirm": True,
            "description": description,
            "metadata": meta,
            "allowed_payment_method_types": ["card"],
        },
        {"idempotency_key": f"card-charge-{int(number)}-{idem}"},
    )
    _refuse_live(created)
    return {
        "funding": plan["funding"],
        "fee": fee,
        "charge": plan["charge"],
        "amount_cents": _cents(plan["charge"]),
        "description": description,
        "payment_intent": str(_get(created, "id") or "").strip(),
        "customer_id": customer,
    }


def _setup_payment_method(obj: dict, client) -> tuple[str, str]:
    """Return (payment_method_id, setup_intent_id) without creating a charge."""
    setup_id = ""
    raw_setup = obj.get("setup_intent")
    if isinstance(raw_setup, dict):
        setup_id = str(raw_setup.get("id") or "").strip()
    elif raw_setup:
        setup_id = str(raw_setup).strip()
    if str(obj.get("object") or "") == "setup_intent":
        setup_id = str(obj.get("id") or setup_id).strip()
    pm = obj.get("payment_method")
    if isinstance(pm, dict):
        pm_id = str(pm.get("id") or "").strip()
    else:
        pm_id = str(pm or "").strip()
    if not pm_id and setup_id and str(obj.get("object") or "") != "setup_intent":
        setup = _as_dict(client.v1.setup_intents.retrieve(setup_id))
        raw_pm = setup.get("payment_method")
        if isinstance(raw_pm, dict):
            pm_id = str(raw_pm.get("id") or "").strip()
        else:
            pm_id = str(raw_pm or "").strip()
    return pm_id, setup_id


def _hold_card_event(
    *,
    root: Path,
    event: dict,
    number: int,
    pay_amount: Decimal,
    payment_id: str,
    reason: str,
    note: str,
    fee: Decimal = Decimal("0.00"),
    funding: str = "",
) -> dict:
    """Record a card event that must not be posted, and return 200-shaped status."""
    import invoice_book

    held = invoice_book.record_held_payment(
        number,
        amount=pay_amount,
        paid_date=_event_created_day(event),
        method="card",
        processing_fee=fee,
        card_funding=funding,
        stripe_payment_intent=payment_id,
        reason=reason,
        root=root,
    )
    if not held.get("duplicate"):
        write_payment_draft(
            root,
            {
                "invoice": number,
                "date": _event_created_day(event),
                "amount": pay_amount,
                "method": "card",
                "fee": fee,
                "card_funding": funding,
                "stripe_fee": "",
                "fee_refund": "0.00",
                "payment_intent": payment_id,
                "note": note,
            },
        )
    return {
        "status": "duplicate" if held.get("duplicate") else "held",
        "reason": held.get("reason") or reason,
        "invoice": number,
        "row": held.get("row") or {},
    }


def _charge_was_not_made(exc: Exception) -> bool:
    """True only when Stripe says no charge was created.

 A 500, a dropped connection, and any other unknown outcome can mean
 the card was charged and the answer was lost.
 """
    return isinstance(
        exc,
        (
            stripe.CardError,
            stripe.InvalidRequestError,
            stripe.AuthenticationError,
            stripe.PermissionError,
            stripe.RateLimitError,
        ),
    )


def _stripe_failure_reason(exc: Exception) -> str:
    """Name the Stripe error. Only a card decline is called a decline."""
    if isinstance(exc, stripe.CardError):
        return "The card was declined. Nothing was charged."
    if not _charge_was_not_made(exc):
        if isinstance(exc, stripe.APIConnectionError):
            return (
                "Stripe did not answer. The charge outcome is unknown. "
                "Stripe may have charged this card. "
                "Check the dashboard before charging again."
            )
        return (
            f"Stripe error ({type(exc).__name__}). "
            "The charge outcome is unknown. "
            "Stripe may have charged this card. "
            "Check the dashboard before charging again."
        )
    return (
        f"Stripe error ({type(exc).__name__}). Nothing was charged."
    )


def _charge_known_card(event: dict, obj: dict, *, root: Path, client) -> dict:
    """Setup finished. Confirm a charge only after funding is known.

 The setup id is saved under the invoice lock before Stripe is called.
 A second delivery does not start another charge. A decline or a void
 invoice is held for review.
 """
    import invoice_book

    if client is None:
        client = stripe_client()
    meta = dict(_metadata(obj))
    if not str(meta.get("invoice_number") or "").strip() and meta.get("phone_client_id"):
        ensured = _schedule_invoice_on_clear(meta, root)
        if ensured:
            meta["invoice_number"] = str(ensured)
    number_raw = meta.get("invoice_number") or ""
    try:
        number = int(str(number_raw).strip())
    except (TypeError, ValueError):
        return _unmatched(root, event, "Stripe event did not name an invoice.")
    known = _find_invoice(number, root)
    if known is None:
        return _unmatched(root, event, f"Invoice #{number} is not in the book.")
    if str(obj.get("object") or "") == "checkout.session":
        session_id = str(obj.get("id") or "").strip()
        if session_id:
            try:
                import invoice_book

                invoice_book.note_charge_started(number, session_id, root=root)
            except Exception:
                _LOG.exception(
                    "Could not remember spent checkout session %s on invoice %s",
                    session_id,
                    number,
                )
    pay_amount = money(meta.get("payment_amount") or "")
    pm_id, setup_id = _setup_payment_method(obj, client)
    if setup_id:
        try:
            _save_mode_fields(number, root, pay_link_setup_intent=setup_id)
        except Exception:
            _LOG.exception(
                "Could not store SetupIntent %s on invoice %s",
                setup_id,
                number,
            )
    charge_key = setup_id or pm_id or str(obj.get("id") or "").strip()
    void = str(known.get("status") or "").casefold() == "void"
    if void:
        if not charge_key:
            return _unmatched(root, event, "Stripe did not include a setup id.")
        amount = pay_amount if pay_amount is not None and pay_amount >= 0 else Decimal("0.00")
        reason = f"Invoice #{number} is void."
        return _hold_card_event(
            root=root,
            event=event,
            number=number,
            pay_amount=amount,
            payment_id=charge_key,
            reason=reason,
            note="Card saved on a void invoice. Nothing was charged. Nothing to refund.",
        )
    if not pm_id:
        if not charge_key:
            return _unmatched(root, event, "Stripe did not include a card id.")
        amount = pay_amount if pay_amount is not None and pay_amount >= 0 else Decimal("0.00")
        reason = "The card id is missing. Nothing was charged."
        return _hold_card_event(
            root=root,
            event=event,
            number=number,
            pay_amount=amount,
            payment_id=charge_key,
            reason=reason,
            note="The card id is missing. Nothing was charged. Nothing to refund.",
        )
    if not charge_key:
        return _unmatched(root, event, "Stripe did not include a setup id.")
    invoice_book.drop_held_payment(
        number,
        charge_key,
        reason_contains="card id is missing",
        root=root,
    )
    started = invoice_book.begin_card_charge(
        number,
        charge_key,
        page_amount=pay_amount,
        paid_date=_event_created_day(event),
        root=root,
    )
    if started.get("duplicate"):
        row = started.get("row") or {}
        for item in row.get("held_payments") or []:
            if isinstance(item, dict) and str(item.get("payment_intent") or "").strip() == charge_key:
                return {
                    "status": "duplicate",
                    "reason": item.get("reason") or "already recorded",
                    "invoice": number,
                    "row": row,
                }
        return {
            "status": "duplicate",
            "reason": "charge already started",
            "invoice": number,
            "row": row,
        }
    if started.get("held"):
        reason = str(started.get("reason") or "already paid — card saved, not charged")
        if "pending" in reason:
            hold_note = (
                "Review. A card charge is already in progress. "
                "This card was saved and was not charged. Nothing to refund."
            )
        else:
            hold_note = (
                "Review. The invoice was already paid. "
                "The card was saved and was not charged. Nothing to refund."
            )
        write_payment_draft(
            root,
            {
                "invoice": number,
                "date": _event_created_day(event),
                "amount": "0.00",
                "method": "card",
                "fee": "0.00",
                "card_funding": "",
                "stripe_fee": "",
                "fee_refund": "0.00",
                "payment_intent": charge_key,
                "note": hold_note,
            },
        )
        return {
            "status": "held",
            "reason": reason,
            "invoice": number,
            "row": started.get("row") or {},
        }
    charge_amount = started.get("amount")
    try:
        # Prefer the customer the SetupIntent / deposit already used. Creating
        # a second invoice customer here is what broke phone clears (PM on A,
        # charge with B). Customer create is not a charge; on timeout release.
        customer_id = _customer_for_known_card(
            client,
            known,
            obj=obj,
            payment_method_id=pm_id,
            setup_intent_id=setup_id,
            meta=meta,
            root=root,
        )
    except PayLinkError:
        raise
    except Exception:
        invoice_book.release_pending_charge(number, charge_key, root=root)
        reason = "No charge was sent."
        return _hold_card_event(
            root=root,
            event=event,
            number=number,
            pay_amount=charge_amount if charge_amount is not None else Decimal("0.00"),
            payment_id=charge_key,
            reason=reason,
            note="Review. No charge was sent. Nothing was posted to the books.",
        )
    try:
        confirmed = confirm_card_payment(
            client,
            number=number,
            pay_amount=charge_amount,
            payment_method_id=pm_id,
            setup_intent_id=setup_id,
            reservation_id=charge_key,
            customer_id=customer_id,
            extra_metadata=meta,
        )
        used = str(confirmed.get("customer_id") or customer_id or "").strip()
        if used and used != _stored(known, "stripe_customer_id"):
            _save_mode_fields(number, root, stripe_customer_id=used)
    except PayLinkError:
        raise
    except Exception as exc:
        # A timeout or a 500 may mean Stripe charged and the answer was lost.
        # Keep that reservation. Release only when Stripe says nothing was charged.
        unknown = not _charge_was_not_made(exc)
        if not unknown:
            invoice_book.release_pending_charge(number, charge_key, root=root)
        reason = _stripe_failure_reason(exc)
        if unknown:
            note = f"Review. {reason} Nothing was posted to the books."
        else:
            note = (
                f"Review. {reason} "
                "The customer submitted a card and was not charged. "
                "Nothing was posted to the books."
            )
        return _hold_card_event(
            root=root,
            event=event,
            number=number,
            pay_amount=charge_amount if charge_amount is not None else Decimal("0.00"),
            payment_id=charge_key,
            reason=reason,
            note=note,
        )
    return {
        "status": "charge_started",
        "reason": "fee added only for a confirmed credit card",
        "invoice": number,
        "funding": confirmed["funding"],
        "fee": confirmed["fee"],
        "amount_cents": confirmed["amount_cents"],
        "payment_intent": confirmed["payment_intent"],
    }


def _release_failed_card(_payload: dict, obj: dict, *, root: Path) -> dict:
    """A failed card charge did not take the money. Drop that reservation."""
    import invoice_book

    _refuse_live(obj)
    meta = _metadata(obj)
    number_raw = meta.get("invoice_number") or ""
    try:
        number = int(str(number_raw).strip())
    except (TypeError, ValueError):
        return {"status": "ignored", "reason": "event not used"}
    setup_id = str(meta.get("reservation") or meta.get("setup_intent") or "").strip()
    if not setup_id:
        return {"status": "ignored", "reason": "no reservation id"}
    removed = invoice_book.release_pending_charge(number, setup_id, root=root)
    if not removed:
        return {
            "status": "nothing to release",
            "reason": "nothing to release",
            "invoice": number,
        }
    return {
        "status": "released",
        "reason": "The card was not charged.",
        "invoice": number,
    }


def _require_succeeded_reservation(payment_intent: dict, *, number: int, reservation_id: str) -> None:
    """Refuse unless this payment succeeded and names this invoice and reservation.

 A blank invoice or reservation is a refusal. The metadata is not filled in.
 """
    import invoice_book

    if str(payment_intent.get("status") or "").strip() != "succeeded":
        raise invoice_book.JobBooksError("That payment did not succeed.")
    charge = payment_intent.get("latest_charge")
    if (
        not isinstance(charge, dict)
        or str(charge.get("status") or "").strip() != "succeeded"
        or charge.get("paid") is not True
    ):
        raise invoice_book.JobBooksError("That payment did not succeed.")
    pi_meta = _metadata(payment_intent)
    named = str(pi_meta.get("invoice_number") or "").strip()
    if named != str(number):
        raise invoice_book.JobBooksError("That payment is for a different invoice.")
    named_reservation = str(
        pi_meta.get("reservation") or pi_meta.get("setup_intent") or ""
    ).strip()
    if named_reservation != reservation_id:
        raise invoice_book.JobBooksError("That payment is for a different reservation.")


def record_reserved_card_charge(
    number: int,
    reservation_id: str,
    payment_intent_id: str,
    *,
    root: Path,
    client=None,
) -> dict:
    """Record a charge Ed saw in Stripe, on the same path as the webhook.

 The pasted payment id is the external id. A later webhook for that id
 does not add the money again. The 3% fee is decided the same way as a
 webhook. A reservation that is already gone is refused.
 """
    import invoice_book

    key = str(reservation_id or "").strip()
    pi = str(payment_intent_id or "").strip()
    if not key:
        raise invoice_book.JobBooksError("Say which reservation to record.")
    if not pi.startswith("pi_"):
        raise invoice_book.JobBooksError("Paste the Stripe payment id (pi_…).")
    n = int(number)
    known = _find_invoice(n, root)
    if known is None:
        raise invoice_book.JobBooksError(f"Invoice #{n} is not in the book.")
    pending_ids = [
        str(item.get("id") or "").strip()
        for item in (known.get("card_charges_pending") or [])
        if isinstance(item, dict)
    ]
    if key not in pending_ids:
        raise invoice_book.JobBooksError(
            "That reservation was already recorded or cleared."
        )
    if client is None:
        client = stripe_client()
    payment_intent = _as_dict(
        client.v1.payment_intents.retrieve(
            pi,
            {"expand": ["latest_charge.balance_transaction"]},
        )
    )
    _refuse_live(payment_intent)
    _require_succeeded_reservation(payment_intent, number=n, reservation_id=key)
    pi_meta = dict(_metadata(payment_intent))
    live_flag = bool(payment_intent.get("livemode")) if stripe_mode() == "live" else False
    obj = dict(payment_intent)
    obj["id"] = pi
    obj["object"] = "payment_intent"
    obj["livemode"] = live_flag
    obj["metadata"] = pi_meta
    event = {
        "id": f"evt_manual_{pi}",
        "object": "event",
        "type": "payment_intent.succeeded",
        "livemode": live_flag,
        "created": int(datetime.now(timezone.utc).timestamp()),
        "data": {"object": obj},
    }
    result = apply_verified_event(event, root=root, client=client)
    status = str(result.get("status") or "")
    if status == "duplicate":
        invoice_book.release_pending_charge(n, key, root=root)
        return result
    if status != "applied":
        raise invoice_book.JobBooksError(
            str(result.get("reason") or "That payment was not recorded.")
        )
    return result


_UNKNOWN_HOLD_NEEDLES = (
    "did not answer",
    "charge outcome is unknown",
    "stripe error (",
)


def _clear_unanswered_hold(number: int, obj: dict, *, root: Path) -> None:
    """A late success clears a hold whose charge outcome was unknown.

 That covers a timeout, a Stripe 500, and an idempotency error.
 A decline hold for another card stays.
 The paid amount is whatever the success itself recorded.
 """
    import invoice_book

    meta = _metadata(obj)
    keys: list[str] = []
    for key in (
        meta.get("reservation") or "",
        meta.get("setup_intent") or "",
        _payment_intent_id(obj),
    ):
        text = str(key or "").strip()
        if text and text not in keys:
            keys.append(text)
    for key in keys:
        for needle in _UNKNOWN_HOLD_NEEDLES:
            invoice_book.drop_held_payment(
                number,
                key,
                reason_contains=needle,
                root=root,
            )


def _amount_charged(payment_intent: dict, *, invoice_amount: Decimal, fee: Decimal) -> Decimal:
    """Dollars Stripe took. A credit card includes the 3% fee."""
    raw = payment_intent.get("amount") if isinstance(payment_intent, dict) else None
    try:
        cents = int(raw)
    except (TypeError, ValueError):
        cents = 0
    if cents > 0:
        return _dollars_from_cents(cents)
    extra = fee if fee > 0 else Decimal("0.00")
    return invoice_amount + extra


def _warn_refund_after_paid(
    number: int,
    *,
    amount,
    paid_date: str,
    method: str,
    payment_intent: str,
    root: Path,
) -> None:
    """The card money arrived after the invoice was already paid. Say so on the page."""
    import invoice_book

    invoice_book.record_held_payment(
        number,
        amount=amount,
        paid_date=paid_date,
        method=method or "card",
        stripe_payment_intent=payment_intent,
        reason=(
            "A card payment arrived after the invoice was already paid. "
            "Refund this payment."
        ),
        root=root,
    )


def _dispute_amount_text(obj: dict) -> str:
    """Dispute amount for the draft note. Not a payment and not posted."""
    raw = obj.get("amount")
    try:
        cents = int(raw)
    except (TypeError, ValueError):
        return ""
    if cents < 0:
        return ""
    return f"{(Decimal(cents) / Decimal(100)):.2f}"


def _flag_dispute(payload: dict, *, root: Path) -> dict:
    """Flag charge.dispute.created / closed. Never changes the paid amount."""
    import invoice_book

    obj = _as_dict((payload.get("data") or {}).get("object") or {})
    _refuse_live(obj)
    event_type = str(payload.get("type") or "")
    opened = event_type == "charge.dispute.created"
    dispute_id = str(_get(obj, "id") or "").strip()
    payment_id = _payment_intent_id(obj)
    meta = _metadata(obj)
    number = None
    if payment_id:
        number = invoice_book.find_invoice_number_for_stripe(payment_id, root=root)
    if number is None:
        number_raw = str(meta.get("invoice_number") or "").strip()
        if number_raw:
            try:
                number = int(number_raw)
            except (TypeError, ValueError):
                number = None
            if number is not None and _find_invoice(number, root) is None:
                number = None
    amount_text = _dispute_amount_text(obj)
    outcome = str(_get(obj, "status") or "").strip()
    note_id = dispute_id or payment_id or str(payload.get("id") or "")
    if number is None:
        write_payment_draft(
            root,
            {
                "invoice": "unmatched",
                "date": _event_created_day(payload),
                "amount": amount_text,
                "method": "card",
                "fee": "0.00",
                "card_funding": "",
                "stripe_fee": "",
                "fee_refund": "0.00",
                "payment_intent": note_id,
                "note": (
                    "Review. A card dispute arrived and no invoice matched. "
                    "The paid amount was not changed."
                ),
            },
        )
        return {"status": "unmatched", "reason": "no invoice matched the dispute"}
    before = invoice_book.amount_paid(_find_invoice(number, root) or {})
    if opened:
        row = invoice_book.flag_dispute(
            number,
            dispute_id=dispute_id or note_id,
            status="open",
            outcome=outcome or "open",
            root=root,
        )
        note = "Review. A card dispute was opened. The paid amount was not changed."
        phase = "open"
    else:
        row = invoice_book.flag_dispute(
            number,
            dispute_id=dispute_id or note_id,
            status="closed",
            outcome=outcome or "closed",
            root=root,
        )
        label = outcome or "closed"
        note = (
            f"Review. The card dispute closed ({label}). "
            "The paid amount was not changed."
        )
        phase = "closed"
    after = invoice_book.amount_paid(row)
    if after != before:
        raise PayLinkError("A dispute flag changed the paid amount.")
    write_payment_draft(
        root,
        {
            "invoice": number,
            "date": _event_created_day(payload),
            "amount": amount_text,
            "method": "card",
            "fee": "0.00",
            "card_funding": "",
            "stripe_fee": "",
            "fee_refund": "0.00",
            "payment_intent": f"{note_id}-{phase}",
            "note": note,
        },
    )
    return {
        "status": "dispute_flagged",
        "reason": note,
        "invoice": number,
        "row": row,
    }


def _confirm_fee_from_charge(payload: dict, *, root: Path, client=None) -> dict:
    """Confirm the card cost when Stripe's balance transaction shows up.

 On API 2026-09-30 the fee is often missing on payment_intent.succeeded.
 A $N invoice plus the 3 cent line is charged as 103 cents, and the
 cost arrives later on charge.updated. The paid amount is not changed.
 A balance-transaction id, and a fee refund, are loaded with the key for
 the mode that is on. Live mode uses STRIPE_SECRET_KEY_LIVE.
 """
    import invoice_book

    charge = _as_dict((payload.get("data") or {}).get("object") or {})
    _refuse_live(charge)
    balance = charge.get("balance_transaction")
    if client is None and isinstance(balance, str) and balance.strip():
        client = _lookup_client(None)
    facts = _charge_facts({"latest_charge": charge}, client=client)
    if facts.get("stripe_fee") is None:
        return {"status": "ignored", "reason": "card cost is not on this charge yet"}
    pi = _payment_intent_id(charge)
    if not pi:
        return {"status": "ignored", "reason": "charge is not on an invoice yet"}
    meta = _metadata(charge)
    number = 0
    try:
        number = int(str(meta.get("invoice_number") or "").strip())
    except (TypeError, ValueError):
        number = 0
    row = _find_invoice(number, root) if number else None
    if row is None:
        for item in invoice_book.read_book(root=root).get("rows") or []:
            if _payment_seen(item, pi):
                row = dict(item)
                try:
                    number = int(row.get("number") or 0)
                except (TypeError, ValueError):
                    number = 0
                break
    entry = invoice_book._payment_by_external_id(row or {}, pi)
    charge_id = str(facts.get("charge_id") or charge.get("id") or "")
    if entry is None:
        invoice_book.remember_pending_card_cost(
            pi,
            stripe_fee=facts.get("stripe_fee"),
            charge_id=charge_id,
            root=root,
        )
        return {
            "status": "stashed",
            "reason": "card cost saved until the payment is recorded",
            "invoice": number or None,
        }
    if bool(entry.get("fee_cost_confirmed")):
        return {
            "status": "duplicate",
            "reason": "card cost already confirmed",
            "invoice": number,
            "row": row,
        }
    disclosed = money(entry.get("processing_fee"))
    if disclosed is None:
        disclosed = money(meta.get("fee_amount"))
    if disclosed is None:
        disclosed = Decimal("0.00")
    method, funding = _method_and_funding(meta, facts)
    if method not in {"card", "ach"}:
        method = str(entry.get("method") or row.get("paid_method") or "card")
    if not funding:
        funding = str(row.get("card_funding") or "")
    decision = fee_to_keep(
        method=method,
        funding=funding or "credit",
        disclosed=disclosed,
        stripe_cost=facts.get("stripe_fee"),
    )
    gap = money(disclosed - decision["fee"])
    refund_amount = gap if gap is not None and gap > 0 else Decimal("0.00")
    if refund_amount > 0 and client is None:
        try:
            client = _lookup_client(None)
        except PayLinkError as exc:
            refund_id, refund_error = "", str(exc)
        else:
            refund_id, refund_error = _refund_disallowed_fee(
                client,
                charge_id=charge_id,
                refund=refund_amount,
                payment_intent=pi,
                number=int(number),
            )
    else:
        refund_id, refund_error = _refund_disallowed_fee(
            client,
            charge_id=charge_id,
            refund=refund_amount,
            payment_intent=pi,
            number=int(number),
        )
    saved = invoice_book.confirm_card_cost(
        int(number),
        stripe_payment_intent=pi,
        processing_fee=decision["fee"],
        stripe_fee=facts.get("stripe_fee"),
        fee_refund_cents=_cents(refund_amount),
        fee_refund_id=refund_id,
        fee_refund_error=refund_error,
        charge_id=charge_id,
        root=root,
    )
    if saved.get("missing"):
        invoice_book.remember_pending_card_cost(
            pi,
            stripe_fee=facts.get("stripe_fee"),
            charge_id=charge_id,
            root=root,
        )
        return {
            "status": "stashed",
            "reason": "card cost saved until the payment is recorded",
            "invoice": number,
        }
    fresh = saved.get("row") or {}
    paid = invoice_book._payment_by_external_id(fresh, pi) or entry
    note = refund_error or decision["reason"] or "Stripe card cost is on this payment."
    if refund_amount > 0 and refund_id:
        note = (
            f"Refunded {_money_text(refund_amount)} "
            "so the kept fee does not exceed the credit card cost."
        )
    gnucash_posted = False
    # If clear already posted disclosed fee before BT arrived, write a correcting tx.
    # Debit, prepaid, and ACH post checking at Stripe's net and 6710 at Stripe's
    # fee once this event brings the balance transaction. A $N surcharge stays.
    try:
        stripe_gnucash_post = _stripe_gnucash_post

        if _books_when_stripe_fee_known(method, funding):
            applied_amt = money(paid.get("amount") or entry.get("amount")) or Decimal("0.00")
            credit = _is_credit_clear(method, funding or "credit")
            figures = _clear_book_figures(
                method=method,
                funding=funding or "credit",
                applied=applied_amt,
                disclosed=disclosed if credit else Decimal("0.00"),
                decision_fee=decision["fee"],
                # Only a refund Stripe actually made comes off the surcharge.
                refund_amt=refund_amount if credit and refund_id else Decimal("0.00"),
                stripe_fee=facts.get("stripe_fee"),
                stripe_net=facts.get("stripe_net"),
            )
            # A clear that was already posted with a guessed fee is brought to
            # these figures by one card-booking-adj entry. A matching book is
            # "already" and posts nothing.
            posted = stripe_gnucash_post.post_stripe_clear_to_gnucash(
                root,
                payment_intent=pi,
                post_date=str(paid.get("date") or _event_created_day(payload) or ""),
                gross=applied_amt,
                fee=figures["fee"],
                surcharge=figures["surcharge"],
                net=figures["net"],
                refunds=list(figures["refunds"]),
                job_key=str((row or {}).get("job_key") or meta.get("job_key") or ""),
                work=str(meta.get("work") or (row or {}).get("work") or ""),
                purpose=str(meta.get("purpose") or "balance"),
                invoice_type=str((row or {}).get("type") or ""),
            )
            if isinstance(posted, dict) and posted.get("status") in {"posted", "already"}:
                gnucash_posted = True
                try:
                    import job_auto_close

                    tip_job = str((row or {}).get("job_key") or meta.get("job_key") or "").strip()
                    tip_work = str(meta.get("work") or (row or {}).get("work") or "").strip()
                    tip_year = str(meta.get("year") or "").strip()
                    tip_day = str(paid.get("date") or _event_created_day(payload) or "")[:10]
                    if tip_job and tip_work:
                        job_auto_close.sync_paid_close(
                            tip_job,
                            year=tip_year,
                            work=tip_work,
                            root=str(root),
                            payment_date=tip_day,
                        )
                except Exception:
                    pass
                net_amt = figures["net"] if isinstance(figures["net"], Decimal) else None
                if net_amt is None:
                    net_amt = (
                        applied_amt + figures["surcharge"] - figures["fee"]
                    ).quantize(Decimal("0.01"))
                note = (
                    f"{note} GnuCash {posted.get('status')} "
                    f"num={posted.get('num') or ('stripe:' + pi)} "
                    f"(Dr 1000 net {_money_text(net_amt)} / Dr 6710 fee "
                    f"{_money_text(figures['fee'])} / "
                    f"Cr {stripe_gnucash_post.STRIPE_INCOME_ACCOUNT_CODE} applied / "
                    f"Card surcharge {_money_text(figures['surcharge'])})."
                ).strip()
                _stripe_books_pending().clear_deferred(root, pi)
                row_notes = str((fresh or {}).get("notes") or (row or {}).get("notes") or "")
                phone_clear = row_notes.startswith("phone-") or bool(meta.get("phone_client_id"))
                _mark_phone_deposits(
                    meta,
                    root=root,
                    known=fresh if isinstance(fresh, dict) else (row or {}),
                    number=int(number or 0),
                    payment_intent=pi,
                    paid_date=str(paid.get("date") or _event_created_day(payload) or ""),
                    books_status="POSTED",
                    expect_file=phone_clear,
                )
            elif isinstance(posted, dict) and posted.get("status") == "error":
                note = f"{note} GnuCash post FAILED: {posted.get('reason')}."
            elif isinstance(posted, dict) and posted.get("status") == "skipped":
                note = f"{note} GnuCash post skipped: {posted.get('reason')}."
            old_fee = None
            new_fee = None
            refund_delta = {"status": "posted"} if gnucash_posted else None
        else:
            old_fee = money(entry.get("processing_fee"))
            if old_fee is None:
                old_fee = disclosed
            # The book expense follows Stripe's actual fee, not min(disclosed, actual).
            new_fee = stripe_gnucash_post.book_fee_for_confirm(
                posted_fee=old_fee,
                stripe_fee=facts.get("stripe_fee"),
            )
            refund_delta = None
        if (
            not _books_when_stripe_fee_known(method, funding)
            and method == "card"
            and refund_amount > 0
            and stripe_gnucash_post.gnucash_book_for_root(root) is not None
        ):
            refund_delta = stripe_gnucash_post.post_stripe_booking_delta(
                root,
                payment_intent=pi,
                post_date=str(paid.get("date") or _event_created_day(payload) or ""),
                applied=paid.get("amount") or entry.get("amount"),
                stripe_fee=facts.get("stripe_fee"),
                surcharge=disclosed,
                net=facts.get("stripe_net"),
                refunds=[{"amount": refund_amount, "reverses": "surcharge"}],
                job_key=str((row or {}).get("job_key") or meta.get("job_key") or ""),
                invoice_number=number,
            )
            if isinstance(refund_delta, dict) and refund_delta.get("status") in {"posted", "already"}:
                gnucash_posted = True
                note = (
                    f"{note} GnuCash booking {refund_delta.get('status')} "
                    f"{refund_delta.get('num') or ''}."
                ).strip()
            elif isinstance(refund_delta, dict) and refund_delta.get("status") == "error":
                note = f"{note} GnuCash booking delta FAILED: {refund_delta.get('reason')}."
        fee_already_in_delta = isinstance(refund_delta, dict) and refund_delta.get("status") in {
            "posted",
            "already",
            "error",
        }
        if (
            not fee_already_in_delta
            and old_fee is not None
            and new_fee is not None
            and old_fee.quantize(Decimal("0.01")) != new_fee.quantize(Decimal("0.01"))
            and stripe_gnucash_post.gnucash_book_for_root(root) is not None
        ):
            adj = stripe_gnucash_post.post_stripe_fee_adjustment(
                root,
                payment_intent=pi,
                post_date=str(paid.get("date") or _event_created_day(payload) or ""),
                old_fee=old_fee,
                new_fee=new_fee,
                job_key=str((row or {}).get("job_key") or meta.get("job_key") or ""),
            )
            if isinstance(adj, dict) and adj.get("status") in {"posted", "already"}:
                gnucash_posted = True
                note = (
                    f"{note} GnuCash fee adj {adj.get('status')} "
                    f"num=stripe:{pi}:fee-adj "
                    f"(old {_money_text(old_fee)} → new {_money_text(new_fee)})."
                )
            elif isinstance(adj, dict) and adj.get("status") == "error":
                note = f"{note} GnuCash fee adj FAILED: {adj.get('reason')}."
            elif isinstance(adj, dict) and adj.get("status") == "skipped":
                note = f"{note} GnuCash fee adj skipped: {adj.get('reason')}."
        if not gnucash_posted:
            # Preserve a prior POSTED draft header when fee confirm rewrites the file.
            try:
                drafts = Path(root) / "_SYSTEM" / "stripe-drafts"
                prior = drafts / (
                    f"invoice-{int(number)}-"
                    + "".join(ch for ch in pi if ch.isalnum() or ch in {"_", "-"})
                    + ".txt"
                )
                if prior.is_file():
                    head = prior.read_text(encoding="utf-8")[:240]
                    if head.startswith("POSTED") or "GnuCash posted" in head or "GnuCash already" in head:
                        gnucash_posted = True
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001
        note = f"{note} GnuCash fee adj error: {str(exc)[:200]}"
    write_payment_draft(
        root,
        {
            "invoice": number,
            "date": paid.get("date") or _event_created_day(payload),
            "amount": paid.get("amount") or "",
            "method": method,
            "fee": decision["fee"],
            "card_funding": funding,
            "stripe_fee": facts.get("stripe_fee"),
            "fee_refund": refund_amount,
            "payment_intent": pi,
            "note": note,
            "gnucash_posted": gnucash_posted,
            "books_status": "POSTED" if gnucash_posted else "",
        },
    )
    return {
        "status": "fee_confirmed" if saved.get("updated") else "duplicate",
        "reason": note,
        "invoice": number,
        "row": fresh,
        "fee": decision["fee"],
        "refund": refund_amount,
    }



def _refund_list(obj: dict) -> list[dict]:
    raw = obj.get("refunds")
    if isinstance(raw, dict):
        data = raw.get("data") or []
    elif isinstance(raw, list):
        data = raw
    else:
        data = []
    return [item for item in data if isinstance(item, dict)]


def _refund_kind(refund: dict, row: dict) -> str:
    """A fee we already sent back is not an invoice refund."""
    meta = _metadata(refund)
    if str(meta.get("why") or "").strip().casefold() == "credit card fee only":
        return "fee"
    refund_id = str(refund.get("id") or "").strip()
    saved = str((row or {}).get("fee_refund_id") or "").strip()
    if refund_id and saved and refund_id == saved:
        return "fee"
    return "invoice"


def _known_fee_refund_cents(row: dict) -> int:
    """Cents already returned as the card fee, not as invoice principal."""
    listed = 0
    ids: set[str] = set()
    for item in (row or {}).get("stripe_refunds") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").strip().casefold() != "fee":
            continue
        ident = str(item.get("id") or "").strip()
        if ident:
            ids.add(ident)
        part = money(item.get("amount"))
        if part is not None and part > 0:
            listed += _cents(part)
    try:
        stored = int((row or {}).get("fee_refund_cents") or 0)
    except (TypeError, ValueError):
        stored = 0
    fee_id = str((row or {}).get("fee_refund_id") or "").strip()
    if stored <= 0:
        return listed
    if fee_id and fee_id in ids:
        return listed
    if fee_id:
        return listed + stored
    if ids:
        return listed if listed >= stored else stored
    return stored


def _invoice_for_stripe_money(obj: dict, root: Path) -> tuple[Optional[int], str]:
    import invoice_book

    meta = _metadata(obj)
    pi = _payment_intent_id(obj)
    number = invoice_book.find_invoice_number_for_stripe(pi, root=root) if pi else None
    if number is None:
        raw = str(meta.get("invoice_number") or "").strip()
        try:
            number = int(raw)
        except (TypeError, ValueError):
            number = None
        if number is not None and _find_invoice(number, root) is None:
            number = None
    return number, pi


def _record_one_refund(
    number: int,
    refund: dict,
    row: dict,
    *,
    root: Path,
    charge_id: str,
    payment_intent: str,
) -> dict:
    import invoice_book

    status = str(refund.get("status") or "succeeded").strip().casefold()
    if status in {"failed", "canceled", "cancelled"}:
        return {"applied": False, "duplicate": True, "row": row}
    refund_id = str(refund.get("id") or "").strip()
    if not refund_id:
        return {"applied": False, "duplicate": True, "row": row}
    try:
        cents = int(refund.get("amount") or 0)
    except (TypeError, ValueError):
        cents = 0
    if cents <= 0:
        return {"applied": False, "duplicate": True, "row": row}
    pi = _payment_intent_id(refund) or payment_intent
    if not pi:
        pi = str((row or {}).get("stripe_payment_intent") or "").strip()
    if not pi:
        return {"applied": False, "duplicate": True, "row": row}
    try:
        saved = invoice_book.record_stripe_refund(
            number,
            refund_id=refund_id,
            amount=_dollars_from_cents(cents),
            payment_intent=pi,
            charge_id=str(refund.get("charge") or charge_id or "").strip(),
            kind=_refund_kind(refund, row),
            root=root,
        )
    except invoice_book.JobBooksError as exc:
        if not _warn_if_job_key_not_a_folder(exc):
            raise
        saved = {
            "applied": True,
            "duplicate": False,
            "row": _find_invoice(number, root) or row,
            "reason": str(exc),
        }
    return saved


def _sync_refund_to_book(number: int, row: dict, payload: dict, root: Path) -> None:
    """One delta when a refund lands after the PaymentIntent was posted."""
    stripe_gnucash_post = _stripe_gnucash_post

    if stripe_gnucash_post.gnucash_book_for_root(root) is None:
        return
    pi = str(row.get("stripe_payment_intent") or "").strip()
    entry = {}
    try:
        import invoice_book

        found = invoice_book._payment_by_external_id(row, pi) if pi else None
        if isinstance(found, dict):
            entry = found
            if not pi:
                pi = str(found.get("external_id") or "").strip()
    except Exception:
        entry = {}
    if not pi:
        return
    stripe_fee = entry.get("stripe_fee")
    if stripe_fee is None:
        stripe_fee = row.get("stripe_fee")
    if stripe_fee is None:
        return
    refunds = []
    for item in row.get("stripe_refunds") or []:
        if not isinstance(item, dict):
            continue
        item_pi = str(item.get("payment_intent") or "").strip()
        if item_pi and item_pi != pi:
            continue
        if str(item.get("id") or "").startswith("charge:"):
            continue
        kind = str(item.get("kind") or "").strip().casefold()
        if kind == "fee":
            reverses = "surcharge"
        elif kind == "invoice":
            reverses = "income"
        else:
            reverses = ""
        refunds.append({"amount": item.get("amount"), "reverses": reverses})
    if not refunds and entry.get("fee_refund_cents"):
        try:
            cents = int(entry.get("fee_refund_cents") or 0)
        except (TypeError, ValueError):
            cents = 0
        if cents > 0:
            refunds.append(
                {"amount": _dollars_from_cents(cents), "reverses": "surcharge"}
            )
    if not refunds:
        return
    fee_refund = Decimal("0.00")
    for item in refunds:
        if item.get("reverses") == "surcharge":
            part = money(item.get("amount"))
            if part is not None:
                fee_refund += part
    surcharge, _source = stripe_gnucash_post.card_surcharge_amount(
        applied=entry.get("amount") or row.get("amount_paid"),
        stripe_fee=stripe_fee,
        processing_fee=entry.get("processing_fee") if entry else row.get("processing_fee"),
        fee_refund=fee_refund,
    )
    try:
        stripe_gnucash_post.post_stripe_booking_delta(
            root,
            payment_intent=pi,
            post_date=str(entry.get("date") or _event_created_day(payload) or ""),
            applied=entry.get("amount") or row.get("amount_paid"),
            stripe_fee=stripe_fee,
            surcharge=surcharge,
            refunds=refunds,
            job_key=str(row.get("job_key") or ""),
            invoice_number=number,
        )
    except Exception:
        _LOG.exception("Could not post the refund delta for %s", pi)


def _refund_result(number: int, saved: dict, payload: dict, root: Path) -> dict:
    row = saved.get("row") or _find_invoice(number, root) or {}
    status_name = str(row.get("status") or "")
    if saved.get("applied"):
        _sync_refund_to_book(number, row, payload, root)
        write_payment_draft(
            root,
            {
                "invoice": number,
                "date": _event_created_day(payload),
                "amount": row.get("amount_paid") if row.get("amount_paid") is not None else "",
                "method": row.get("paid_method") or "",
                "fee": row.get("processing_fee") if row.get("processing_fee") is not None else "",
                "card_funding": row.get("card_funding") or "",
                "stripe_fee": "",
                "fee_refund": "",
                "payment_intent": str(payload.get("id") or "refund"),
                "note": f"Refund recorded. Invoice is {status_name}.",
            },
        )
        return {
            "status": "applied",
            "reason": status_name,
            "invoice": number,
            "row": row,
        }
    return {
        "status": "duplicate",
        "reason": "refund already recorded",
        "invoice": number,
        "row": row,
    }


def _record_refund_event(payload: dict, *, root: Path) -> dict:
    """Record charge.refunded or refund.created on the invoice.

 The same refund id, and the same charge total, do not apply twice.
 A fee refund this program already sent does not change paid to refunded.
 A livemode refund is refused in test mode. A test-mode refund is refused
 in live mode.
 """
    import invoice_book

    obj = _as_dict((payload.get("data") or {}).get("object") or {})
    _refuse_live(obj)
    event_type = str(payload.get("type") or "")
    number, pi = _invoice_for_stripe_money(obj, root)
    if number is None:
        return _unmatched(
            root,
            payload,
            "Stripe refund did not match an invoice.",
            payment_intent=pi or str(obj.get("id") or ""),
        )
    row = _find_invoice(number, root) or {}
    if not pi:
        pi = str(row.get("stripe_payment_intent") or "").strip()
    if event_type == "refund.created":
        saved = _record_one_refund(
            number,
            obj,
            row,
            root=root,
            charge_id=str(obj.get("charge") or "").strip(),
            payment_intent=pi,
        )
        return _refund_result(number, saved, payload, root)
    charge_id = str(obj.get("id") or "").strip()
    applied_any = False
    last: dict = {"applied": False, "duplicate": True, "row": row}
    for refund in _refund_list(obj):
        fresh = _find_invoice(number, root) or row
        one = _record_one_refund(
            number,
            refund,
            fresh,
            root=root,
            charge_id=charge_id,
            payment_intent=pi,
        )
        last = one
        applied_any = applied_any or bool(one.get("applied"))
    fresh = _find_invoice(number, root) or last.get("row") or row
    try:
        amount_refunded = int(obj.get("amount_refunded") or 0)
    except (TypeError, ValueError):
        amount_refunded = 0
    invoice_cents = amount_refunded - _known_fee_refund_cents(fresh)
    if invoice_cents < 0:
        invoice_cents = 0
    if invoice_cents > 0 and charge_id and pi:
        try:
            marked = invoice_book.record_stripe_refund(
                number,
                refund_id=f"charge:{charge_id}",
                amount=_dollars_from_cents(invoice_cents),
                payment_intent=pi,
                charge_id=charge_id,
                kind="invoice",
                root=root,
            )
        except invoice_book.JobBooksError as exc:
            if not _warn_if_job_key_not_a_folder(exc):
                raise
            marked = {
                "applied": True,
                "duplicate": False,
                "row": _find_invoice(number, root) or fresh,
                "reason": str(exc),
            }
        last = marked
        applied_any = applied_any or bool(marked.get("applied"))
    if applied_any:
        last = dict(last)
        last["applied"] = True
        if not last.get("row"):
            last["row"] = _find_invoice(number, root) or fresh
    return _refund_result(number, last, payload, root)


def _mark_phone_deposits(
    meta: dict,
    *,
    root: Path,
    known: dict,
    number: int,
    payment_intent: str,
    paid_date: str,
    books_status: str = "",
    expect_file: bool = False,
) -> None:
    """Mark the Pay deposit file for this tap, invoice, and checkout session.

 A missing file is logged when this clear came from the phone. Other
 errors are logged too. The paid invoice is left as it is.
 """
    try:
        import phone_job

        phone_job.mark_schedule_deposit_paid(
            meta,
            root=root,
            invoice_number=number,
            payment_intent=payment_intent,
            paid_date=paid_date,
            books_status=books_status,
            session_id=_stored(known or {}, "pay_link_card_id"),
            card_url=_stored(known or {}, "pay_link_card"),
            expect_file=expect_file,
        )
    except Exception:
        _LOG.exception(
            "Pay deposit mark failed for invoice %s payment %s",
            number,
            payment_intent,
        )


def apply_verified_event(event, *, root: Path, client=None) -> dict:
    """Apply one already-verified Stripe event to the invoice book.

 Handles checkout.session.completed and payment_intent.succeeded.
 A session that is not paid yet is ignored (ACH finishes later).
 charge.updated confirms the card cost once the balance transaction exists.
 charge.refunded and refund.created record the refund once.
 A fee refund this program already sent leaves the invoice paid.
 charge.dispute.created and charge.dispute.closed flag the invoice
 and write a draft. They do not change the paid amount.
 Test mode refuses a livemode event. Live mode refuses a test-mode event.
 Paid dates use America/New_York.
 The same payment id is applied once.
 """
    import invoice_book

    payload = _as_dict(event)
    _refuse_live(payload)
    event_type = str(payload.get("type") or "")
    if event_type in {"charge.dispute.created", "charge.dispute.closed"}:
        return _flag_dispute(payload, root=root)
    if event_type == "payment_intent.payment_failed":
        failed_obj = _as_dict((payload.get("data") or {}).get("object") or {})
        failed_meta = _metadata(failed_obj)
        if str(failed_meta.get("pay_method") or "").casefold() == "ach":
            try:
                failed_number = int(str(failed_meta.get("invoice_number") or "").strip())
            except (TypeError, ValueError):
                failed_number = 0
            if failed_number:
                try:
                    invoice_book.set_bank_status(failed_number, "failed", root=root)
                except invoice_book.JobBooksError:
                    return {"status": "ignored", "reason": "invoice not in the book"}
                return {"status": "failed", "reason": "bank payment failed", "invoice": failed_number}
        return _release_failed_card(payload, failed_obj, root=root)
    if event_type == "charge.updated":
        return _confirm_fee_from_charge(payload, root=root, client=client)
    if event_type in {"charge.refunded", "refund.created"}:
        return _record_refund_event(payload, root=root)
    if event_type not in {
        "checkout.session.completed",
        "payment_intent.succeeded",
        "setup_intent.succeeded",
    }:
        return {"status": "ignored", "reason": "event not used"}
    obj = _as_dict((payload.get("data") or {}).get("object") or {})
    _refuse_live(obj)
    setup_event = event_type == "setup_intent.succeeded" or (
        event_type == "checkout.session.completed" and str(obj.get("mode") or "") == "setup"
    )
    if setup_event:
        return _charge_known_card(payload, obj, root=root, client=client)
    if event_type == "checkout.session.completed" and str(obj.get("payment_status") or "") != "paid":
        waiting = dict(_metadata(obj))
        if str(waiting.get("pay_method") or "").casefold() == "ach":
            try:
                waiting_number = int(str(waiting.get("invoice_number") or "").strip())
            except (TypeError, ValueError):
                waiting_number = 0
            if waiting_number:
                try:
                    invoice_book.set_bank_status(waiting_number, "processing", root=root)
                except invoice_book.JobBooksError:
                    return {"status": "ignored", "reason": "invoice not in the book"}
                return {
                    "status": "processing",
                    "reason": "bank payment processing",
                    "invoice": waiting_number,
                }
        return {"status": "ignored", "reason": "payment not finished"}
    meta = dict(_metadata(obj))
    pi = _payment_intent_id(obj)
    if not pi:
        return _unmatched(root, payload, "Stripe did not include a payment id.")
    if not str(meta.get("invoice_number") or "").strip() and meta.get("phone_client_id"):
        ensured = _schedule_invoice_on_clear(meta, root)
        if ensured:
            meta["invoice_number"] = str(ensured)
    number_raw = meta.get("invoice_number") or ""
    try:
        number = int(str(number_raw).strip())
    except (TypeError, ValueError):
        return _unmatched(root, payload, "Stripe event did not name an invoice.")
    known = _find_invoice(number, root)
    if known is None:
        return _unmatched(root, payload, f"Invoice #{number} is not in the book.", payment_intent=pi)
    if _payment_seen(known, pi):
        drop_fee_preview(number, root=root)
        embedded = obj.get("latest_charge")
        if isinstance(embedded, dict):
            seen_facts = _charge_facts({"latest_charge": embedded}, client=None)
            seen_method, _seen_funding = _method_and_funding(meta, seen_facts)
            detail = _detail_from_facts(seen_facts, seen_method or "card")
            if detail is not None:
                try:
                    invoice_book.merge_external_detail(
                        number, pi, detail, root=root
                    )
                except Exception:
                    _LOG.exception("Could not fill the saved payment on invoice %s", number)
            _detach_payment_method(client, str(seen_facts.get("payment_method") or ""))
        _resync_close_if_needed(known, root)
        _clear_unanswered_hold(number, obj, root=root)
        return {
            "status": "duplicate",
            "reason": "already recorded",
            "invoice": number,
            "row": _find_invoice(number, root) or dict(known),
        }
    pay_text = meta.get("payment_amount") or ""
    pay_amount = money(pay_text)
    if pay_amount is None:
        return _unmatched(root, payload, "Stripe event did not include the invoice amount.")
    disclosed = money(meta.get("fee_amount") or "0")
    if disclosed is None:
        disclosed = Decimal("0.00")
    if client is None:
        client = stripe_client()
    payment_intent = _as_dict(
        client.v1.payment_intents.retrieve(
            pi,
            {"expand": ["latest_charge.balance_transaction"]},
        )
    )
    _refuse_live(payment_intent)
    pi_meta = _metadata(payment_intent)
    if not meta.get("invoice_number") and pi_meta.get("invoice_number"):
        meta = dict(pi_meta)
    # Fill phone/job fields missing on the event object from the PI.
    for key in (
        "phone_client_id",
        "job_key",
        "work",
        "year",
        "purpose",
        "stripe_customer_id",
        "disclosed_fee",
    ):
        if not str(meta.get(key) or "").strip() and str(pi_meta.get(key) or "").strip():
            meta[key] = pi_meta[key]
    reservation = str(
        meta.get("reservation")
        or pi_meta.get("reservation")
        or meta.get("setup_intent")
        or pi_meta.get("setup_intent")
        or ""
    ).strip()
    facts = _charge_facts(payment_intent, client=client)
    if facts.get("stripe_fee") is None and pi:
        pending = invoice_book.peek_pending_card_cost(pi, root=root)
        if pending.get("stripe_fee") is not None:
            facts["stripe_fee"] = pending.get("stripe_fee")
            if not facts.get("charge_id") and pending.get("charge_id"):
                facts["charge_id"] = pending.get("charge_id")
    method, funding = _method_and_funding(meta, facts)
    if method not in {"card", "ach"}:
        return _unmatched(root, payload, "Payment method was not card or bank.")
    if facts.get("stripe_fee") is None and facts.get("charge_id"):
        again = _refetch_charge_fee(client, str(facts.get("charge_id") or ""))
        if again.get("stripe_fee") is not None:
            facts["stripe_fee"] = again.get("stripe_fee")
            facts["stripe_net"] = again.get("stripe_net")
    void = str(known.get("status") or "").casefold() == "void"
    if void or invoice_book.invoice_amount(known) is None:
        reason = (
            f"Invoice #{number} is void."
            if void
            else f"Invoice #{number} has no amount."
        )
        held = invoice_book.record_held_payment(
            number,
            amount=pay_amount,
            paid_date=_event_created_day(payload),
            method=method,
            processing_fee=disclosed,
            card_funding=funding,
            stripe_payment_intent=pi,
            reason=reason,
            root=root,
        )
        if not held.get("duplicate"):
            write_payment_draft(
                root,
                {
                    "invoice": number,
                    "date": _event_created_day(payload),
                    "amount": pay_amount,
                    "method": method,
                    "fee": disclosed,
                    "card_funding": funding,
                    "stripe_fee": "" if facts.get("stripe_fee") is None else facts.get("stripe_fee"),
                    "fee_refund": "0.00",
                    "payment_intent": pi,
                    "note": (
                        f"Review. {reason} "
                        "The payment was recorded and flagged. Nothing was posted to the books. "
                        "Refund the full amount, including the fee."
                    ),  # money was already taken on this path
                },
            )
        _clear_unanswered_hold(number, obj, root=root)
        return {
            "status": "duplicate" if held.get("duplicate") else "held",
            "reason": held.get("reason") or reason,
            "invoice": number,
            "row": held.get("row") or {},
        }
    balance_left = invoice_book.remaining_balance(known)
    if balance_left is not None and balance_left <= 0:
        saved = invoice_book.apply_external_payment(
            number,
            amount=pay_amount,
            paid_date=_event_created_day(payload),
            method=method,
            processing_fee=0,
            card_funding=funding,
            stripe_payment_intent=pi,
            stripe_event_id=str(payload.get("id") or ""),
            reservation_id=reservation,
            stripe_fee=facts.get("stripe_fee"),
            charge_id=str(facts.get("charge_id") or ""),
            detail=_detail_from_facts(facts, method),
            root=root,
        )
        _after_recorded_charge(
            number,
            root,
            client,
            method=method,
            payment_method_id=str(facts.get("payment_method") or ""),
        )
        write_payment_draft(
            root,
            {
                "invoice": number,
                "date": _event_created_day(payload),
                "amount": pay_amount,
                "method": method,
                "fee": "0.00",
                "card_funding": funding,
                "stripe_fee": "" if facts.get("stripe_fee") is None else facts.get("stripe_fee"),
                "fee_refund": "0.00",
                "payment_intent": pi,
                "note": (
                    "A second payment arrived after the invoice was paid. "
                    "Review it. Nothing was posted to the books."
                ),
            },
        )
        if facts.get("stripe_fee") is not None:
            invoice_book.drop_pending_card_cost(
                pi, stripe_fee=facts.get("stripe_fee"), root=root
            )
        _clear_unanswered_hold(number, payment_intent, root=root)
        _warn_refund_after_paid(
            number,
            amount=_amount_charged(payment_intent, invoice_amount=pay_amount, fee=disclosed),
            paid_date=_event_created_day(payload),
            method=method,
            payment_intent=pi,
            root=root,
        )
        return {
            "status": "already_paid",
            "reason": saved.get("reason") or "invoice already paid",
            "invoice": number,
            "row": _find_invoice(number, root) or saved.get("row") or {},
        }
    decision = fee_to_keep(
        method=method,
        funding=funding,
        disclosed=disclosed if method == "card" else Decimal("0.00"),
        stripe_cost=facts.get("stripe_fee"),
    )
    refund_id, refund_error = _refund_disallowed_fee(
        client,
        charge_id=str(facts.get("charge_id") or ""),
        refund=decision["refund"],
        payment_intent=pi,
        number=number,
    )
    day = _event_created_day(payload)
    try:
        saved = invoice_book.apply_external_payment(
            number,
            amount=pay_amount,
            paid_date=day,
            method=method,
            processing_fee=decision["fee"],
            card_funding=funding,
            stripe_payment_intent=pi,
            stripe_event_id=str(payload.get("id") or ""),
            fee_cost_confirmed=bool(decision["cost_confirmed"]),
            fee_refund_cents=_cents(decision["refund"]),
            fee_refund_id=refund_id,
            fee_refund_error=refund_error,
            reservation_id=reservation,
            stripe_fee=facts.get("stripe_fee"),
            charge_id=str(facts.get("charge_id") or ""),
            detail=_detail_from_facts(facts, method),
            root=root,
        )
    except invoice_book.JobBooksError as exc:
        if "not in the book" in str(exc):
            return _unmatched(root, payload, str(exc), payment_intent=pi)
        if not _warn_if_job_key_not_a_folder(exc):
            raise
        fresh = _find_invoice(number, root) or {}
        saved = _fallback_from_saved_row(fresh, pi, pay_amount)
        close_note = _close_skipped_note(fresh)
    else:
        close_note = ""
    row = saved.get("row") or {}
    note = decision["reason"]
    if saved.get("reason") == "invoice already paid":
        note = "A second payment arrived after the invoice was paid. Review it. Nothing was posted."
    elif saved.get("excess"):
        note = (
            f"Stripe amount was above the remaining balance by {saved['excess']}. "
            "Only the remaining balance was recorded."
        )
    elif refund_error:
        note = refund_error
    elif decision["refund"] > 0 and refund_id:
        note = (
            f"Refunded {_money_text(decision['refund'])} "
            "so the kept fee does not exceed the credit card cost."
        )
    note = _note_with_close(note, close_note)
    status = "applied" if saved.get("applied") else "duplicate"
    if saved.get("reason") == "invoice already paid":
        status = "already_paid"
    if status in {"applied", "already_paid"}:
        stripe_fee = facts.get("stripe_fee")
        draft_note = note
        row_notes = str((row or {}).get("notes") or known.get("notes") or "")
        phone_clear = row_notes.startswith("phone-") or bool(meta.get("phone_client_id"))
        paid_day = str(row.get("paid_date") or day or "")
        if phone_clear:
            purpose = str(meta.get("purpose") or "")
            if not purpose and row_notes.startswith("phone-balance:"):
                purpose = "balance"
            elif not purpose:
                purpose = "deposit"
            draft_note = _books_note_for_phone_clear(
                purpose=purpose,
                job_key=str(meta.get("job_key") or known.get("job_key") or ""),
                work=str(meta.get("work") or known.get("work") or ""),
                amount=pay_amount,
                fee=decision["fee"],
                base_note=note,
                invoice_type=str((row or known or {}).get("type") or ""),
                stripe_cost=stripe_fee,
            )
        else:
            type_name = _type_word((row or known or {}).get("type"))
            fee_line = _one_fee_line(decision["fee"], stripe_fee)
            lead = f"{type_name}. {fee_line}" if type_name else fee_line
            draft_note = f"{lead}. {note}" if note else lead
        _mark_phone_deposits(
            meta,
            root=root,
            known=known,
            number=number,
            payment_intent=pi,
            paid_date=paid_day,
            expect_file=phone_clear,
        )
        gnucash_post = None
        refund_amt = decision["refund"] if isinstance(decision["refund"], Decimal) else (
            money(decision["refund"]) or Decimal("0.00")
        )
        figures = _clear_book_figures(
            method=method,
            funding=funding,
            applied=pay_amount,
            disclosed=disclosed,
            decision_fee=decision["fee"],
            refund_amt=refund_amt,
            stripe_fee=facts.get("stripe_fee"),
            stripe_net=facts.get("stripe_net"),
        )
        books_fee = figures["fee"]
        books_fee_source = figures["fee_source"]
        surcharge = figures["surcharge"]
        refunds = list(figures["refunds"])
        fresh_row = {}
        if status == "applied" and saved.get("applied"):
            fresh_row = _find_invoice(number, root) or {}
            if str(fresh_row.get("status") or "").casefold() == "paid":
                _retire_paid_invoice_links(number, root, client)
            elif method == "card":
                _clear_spent_card_link(number, root)
        if status == "applied" and saved.get("applied"):
            if figures["wait"]:
                gnucash_post = {
                    "status": "skipped",
                    "reason": (
                        "Stripe fee is not known yet. Deferred; it posts at the real fee "
                        "when Stripe reports it"
                    ),
                }
                try:
                    _stripe_books_pending().note_deferred(
                        root, pi, invoice=number, method=method, funding=funding
                    )
                except Exception as exc:  # noqa: BLE001 — never fail the paid mark
                    gnucash_post["reason"] += f" (pending list not saved: {type(exc).__name__})"
            else:
                try:
                    stripe_gnucash_post = _stripe_gnucash_post

                    gnucash_post = stripe_gnucash_post.post_stripe_clear_to_gnucash(
                        root,
                        payment_intent=pi,
                        post_date=paid_day,
                        gross=pay_amount,
                        fee=books_fee,
                        surcharge=surcharge,
                        net=figures["net"],
                        refunds=refunds,
                        job_key=str(meta.get("job_key") or known.get("job_key") or ""),
                        work=str(meta.get("work") or known.get("work") or ""),
                        purpose=str(meta.get("purpose") or ("balance" if str((row or {}).get("notes") or known.get("notes") or "").startswith("phone-balance:") else "deposit")),
                        invoice_type=str((fresh_row or row or known or {}).get("type") or ""),
                    )
                except Exception as exc:  # noqa: BLE001 — never fail the paid mark
                    gnucash_post = {"status": "error", "reason": str(exc)[:300]}
            if isinstance(gnucash_post, dict) and gnucash_post.get("status") in {"posted", "already"}:
                fee_code = stripe_gnucash_post.fee_account_code()
                surcharge_note = ""
                if surcharge > 0:
                    surcharge_note = (
                        f" / Cr {stripe_gnucash_post.CARD_SURCHARGE_ACCOUNT_CODE} "
                        f"Card surcharge {_money_text(surcharge)}"
                    )
                draft_note = (
                    f"{draft_note} GnuCash {gnucash_post.get('status')} "
                    f"num=stripe:{pi} (Dr 1000 net / Dr {fee_code} fee "
                    f"{_money_text(books_fee)} via {books_fee_source} / "
                    f"Cr {stripe_gnucash_post.STRIPE_INCOME_ACCOUNT_CODE} applied"
                    f"{surcharge_note})."
                )
                _mark_phone_deposits(
                    meta,
                    root=root,
                    known=known,
                    number=number,
                    payment_intent=pi,
                    paid_date=paid_day,
                    books_status="POSTED",
                    expect_file=phone_clear,
                )
            elif isinstance(gnucash_post, dict) and gnucash_post.get("status") == "error":
                draft_note = (
                    f"{draft_note} GnuCash post FAILED: {gnucash_post.get('reason')}. "
                    "Invoice stays paid; draft remains for review."
                )
            elif isinstance(gnucash_post, dict) and gnucash_post.get("status") == "skipped":
                draft_note = (
                    f"{draft_note} GnuCash post skipped: {gnucash_post.get('reason')}."
                )
        gc_ok = isinstance(gnucash_post, dict) and gnucash_post.get("status") in {"posted", "already"}
        write_payment_draft(
            root,
            {
                "invoice": number,
                "date": row.get("paid_date") or day,
                "amount": row.get("amount_paid") if saved.get("applied") else pay_amount,
                "method": method,
                "fee": books_fee if gc_ok else decision["fee"],
                "card_funding": funding,
                "stripe_fee": "" if stripe_fee is None else stripe_fee,
                "fee_refund": decision["refund"],
                "payment_intent": pi,
                "note": draft_note,
                "gnucash_posted": gc_ok,
                "books_status": "POSTED" if gc_ok else "",
            },
        )
        # A clear deferred for Stripe's fee is still paid. The job closes now;
        # the books entry follows when the fee arrives.
        if gc_ok or (figures["wait"] and saved.get("applied")):
            try:
                import job_auto_close

                tip_job = str(meta.get("job_key") or known.get("job_key") or "").strip()
                tip_work = str(meta.get("work") or known.get("work") or "").strip()
                tip_year = str(meta.get("year") or known.get("year") or "").strip()
                tip_day = str(row.get("paid_date") or day or "")[:10]
                if tip_job and tip_work:
                    auto_close = job_auto_close.sync_paid_close(
                        tip_job,
                        year=tip_year,
                        work=tip_work,
                        root=str(root),
                        payment_date=tip_day,
                    )
                    # Attach for webhook logs / callers; never fail the clear.
                    if isinstance(saved, dict):
                        saved["auto_close"] = auto_close
            except Exception:
                pass
    if status in {"applied", "duplicate", "already_paid"}:
        _clear_unanswered_hold(number, payment_intent, root=root)
        if facts.get("stripe_fee") is not None:
            invoice_book.drop_pending_card_cost(
                pi, stripe_fee=facts.get("stripe_fee"), root=root
            )
        if status == "already_paid":
            _warn_refund_after_paid(
                number,
                amount=_amount_charged(payment_intent, invoice_amount=pay_amount, fee=disclosed),
                paid_date=day,
                method=method,
                payment_intent=pi,
                root=root,
            )
        fresh = _find_invoice(number, root)
        if fresh is not None:
            row = fresh
        _after_recorded_charge(
            number,
            root,
            client,
            method=method,
            payment_method_id=str(facts.get("payment_method") or ""),
        )
    out = {
        "status": status,
        "reason": saved.get("reason") or decision["reason"],
        "invoice": number,
        "row": row,
        "fee": decision["fee"],
        "refund": decision["refund"],
    }
    if isinstance(saved, dict) and saved.get("auto_close") is not None:
        out["auto_close"] = saved.get("auto_close")
    return out


def _unmatched(root: Path, event: dict, note: str, payment_intent: str = "") -> dict:
    write_payment_draft(
        root,
        {
            "invoice": "unmatched",
            "date": _event_created_day(event),
            "amount": "",
            "method": "",
            "fee": "",
            "card_funding": "",
            "stripe_fee": "",
            "fee_refund": "",
            "payment_intent": payment_intent or str(event.get("id") or ""),
            "note": note,
        },
    )
    return {"status": "ignored", "reason": note}


def _lab_backfill_book(root: Path) -> Path:
    """The lab GnuCash file for a fee backfill. A company book is refused."""
    if str(os.environ.get("TRT_STRIPE_MODE") or "").strip().casefold() == "live":
        raise PayLinkError("This check is lab only.")
    try:
        base = Path(root).expanduser().resolve()
    except OSError as exc:
        raise PayLinkError("Books root could not be read.") from exc
    text = str(base)
    if (
        _stripe_gnucash_post.LIVE_BOOKS_ROOT_MARKER in text
        or "RemediationTech" in text
    ):
        raise PayLinkError("Refusing the company book.")
    book = _stripe_gnucash_post.lab_gnucash_book_for_root(base)
    if book is None:
        raise PayLinkError("Refusing a book that is not the lab books-realcopy.")
    return book


def _backfill_invoice_payments(root: Path) -> list[dict]:
    """Stripe payments on the lab invoice book. Read only."""
    import json

    path = Path(root) / "_SYSTEM" / "invoice-book.json"
    if not path.is_file() or path.is_symlink():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return []
    rows = raw.get("rows") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return []
    found: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            number = int(row.get("number") or 0)
        except (TypeError, ValueError):
            number = 0
        payments = row.get("payments") if isinstance(row.get("payments"), list) else []
        if not payments and row.get("stripe_payment_intent"):
            payments = [
                {
                    "external_id": row.get("stripe_payment_intent"),
                    "amount": row.get("amount_paid"),
                    "method": row.get("paid_method"),
                    "stripe_fee": row.get("stripe_fee"),
                    "date": row.get("paid_date"),
                }
            ]
        funding = str(row.get("card_funding") or "").strip().casefold()
        for item in payments:
            if not isinstance(item, dict):
                continue
            pi = str(item.get("external_id") or "").strip()
            if not pi.startswith("pi_"):
                continue
            method = str(item.get("method") or row.get("paid_method") or "").strip().casefold()
            item_funding = str(item.get("card_funding") or funding).strip().casefold()
            found.append(
                {
                    "invoice": number,
                    "payment_intent": pi,
                    "applied": money(item.get("amount")),
                    "method": method,
                    "funding": item_funding,
                    "stripe_fee": money(item.get("stripe_fee")),
                    "date": str(item.get("date") or row.get("paid_date") or "")[:10],
                    "job_key": str(row.get("job_key") or ""),
                }
            )
    return found


def plan_gross_fee_backfill(root: Path) -> dict:
    """Lab payments booked at the gross amount with no 6710 fee entry.

 A hit is debit, prepaid, or ACH whose checking equals the applied
 amount and whose fee total is zero, while the invoice has Stripe's
 fee. The correction books that fee to 6710 and reduces checking by
 the same amount. Card surcharge stays $N. Nothing is written.
 Invoice #1003 is skipped. The company book is refused.
 """
    book = _lab_backfill_book(root)
    corrections: list[dict] = []
    skipped: list[dict] = []
    for payment in _backfill_invoice_payments(root):
        pi = payment["payment_intent"]
        invoice = payment["invoice"]
        if invoice == 1003:
            skipped.append(
                {
                    "payment_intent": pi,
                    "invoice": invoice,
                    "reason": "Invoice #1003 waits for a separate live GO.",
                }
            )
            continue
        if _is_credit_clear(payment["method"], payment["funding"]):
            continue
        if not _books_when_stripe_fee_known(payment["method"], payment["funding"]):
            continue
        booked = _stripe_gnucash_post.sum_booked_stripe(book, pi)
        if not booked["nums"]:
            continue
        if booked["fee"] != 0:
            continue
        applied = payment["applied"]
        stripe_fee = payment["stripe_fee"]
        if applied is None or applied <= 0:
            skipped.append(
                {
                    "payment_intent": pi,
                    "invoice": invoice,
                    "reason": "Applied amount is missing.",
                }
            )
            continue
        gross = (
            booked["checking"] == applied
            and booked["income"] == applied
            and booked["surcharge"] == 0
        )
        if not gross:
            continue
        if stripe_fee is None or stripe_fee <= 0:
            skipped.append(
                {
                    "payment_intent": pi,
                    "invoice": invoice,
                    "reason": "Booked gross with no 6710, and Stripe's fee is not on the invoice.",
                }
            )
            continue
        post_date = payment["date"]
        if not post_date:
            skipped.append(
                {
                    "payment_intent": pi,
                    "invoice": invoice,
                    "reason": "No post date on the payment.",
                }
            )
            continue
        net = _noncredit_clear_net(applied, stripe_fee, None)
        plan = _stripe_gnucash_post.build_card_booking_correction_plan(
            payment_intent=pi,
            post_date=post_date,
            old_checking=booked["checking"],
            old_fee=booked["fee"],
            old_income=booked["income"],
            old_surcharge=booked["surcharge"],
            applied=applied,
            stripe_fee=stripe_fee,
            surcharge=Decimal("0.00"),
            net=net,
            refunds=[],
            job_key=payment["job_key"],
            invoice_number=invoice,
            sequence=_stripe_gnucash_post._next_booking_sequence(set(booked["nums"]), pi),
        )
        plan["invoice"] = invoice
        corrections.append(plan)
    return {
        "book": str(book),
        "corrections": corrections,
        "skipped": skipped,
    }


def apply_gross_fee_backfill(root: Path) -> dict:
    """Post the lab corrections from ``plan_gross_fee_backfill``.

 A second run finds nothing new once 6710 is on the payment.
 """
    planned = plan_gross_fee_backfill(root)
    results = []
    for plan in planned["corrections"]:
        posted = _stripe_gnucash_post.post_card_booking_correction(Path(root), plan)
        results.append({"num": plan.get("num") or "", "post": posted})
    planned["results"] = results
    return planned
