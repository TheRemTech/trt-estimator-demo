"""Help under Log payment. Put B auto-close stays off.

TRT_AUTO_CLOSE_ON_PAY is off unless it is 1, yes, true, or on.
Off, the help keeps paid-to-date language and does not say the job may
auto-close or that a tip latches the job shut. On, the auto-close
sentence is restored in the help text only. This module does not mark a
job Done, does not write close.txt, and does not post the monthly books.
Leave the flag off.
"""

from __future__ import annotations

import env_switch

PAID_TO_DATE = (
    "Paid to date is what this job has collected. "
    "Log payment records that amount. It does not post the monthly books."
)
AUTO_CLOSE = "Log payment may auto-close when paid in full."
NO_CLOSE = "It does not mark the job Done."
CARD_SECTION = "Card pay link (Deposit)"
LOG_SECTION = "Log cash, check, or wallet"
CARD_LINK_HELP = (
    "This is the card link. It does not log cash, check, or a wallet. "
    "Deposit, not ready does not take a payment."
)
LOG_CASH_HELP = "This records money already collected. It is not a card pay link."
FEE_LINE = (
    "Credit cards add 3%. Debit, ACH, and check do not. "
    "The fee will not exceed the card processing cost."
)


def auto_close_on_pay() -> bool:
    """True only when TRT_AUTO_CLOSE_ON_PAY is explicitly on."""
    return env_switch.on("TRT_AUTO_CLOSE_ON_PAY")


def log_payment_help() -> str:
    """Muted help for Log payment on the phone and Record payment on the desk."""
    if auto_close_on_pay():
        return f"{PAID_TO_DATE} {AUTO_CLOSE}"
    return f"{PAID_TO_DATE} {NO_CLOSE}"


def card_section_title() -> str:
    """Phone heading for the card link. It is not the cash log."""
    return CARD_SECTION


def log_section_title() -> str:
    """Phone heading for money already collected. It is not a card link."""
    return LOG_SECTION


def card_link_help() -> str:
    """Helper under Deposit, not ready. One job: the card link."""
    return CARD_LINK_HELP


def log_cash_help() -> str:
    """Helper under Log payment. One job: record cash, check, or a wallet."""
    return LOG_CASH_HELP


def fee_line() -> str:
    """One muted fee line. Credit cards only. The percent matches stripe_pay.FEE_RATE."""
    return FEE_LINE
