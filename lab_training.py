"""Lab training board. Hides real customer rows. Does not delete them.

On when ESTIMATOR_LAB is on, unless TRT_LAB_TRAINING is set to something
other than on (0, off, no, or false). Live leaves the variable unset, so
the full list stays. Set TRT_LAB_TRAINING to 1 to hide real customers
without ESTIMATOR_LAB. Set it to 0 and restart to see the full realcopy
board on the lab.

A row stays when the customer is the example cast in the manual, or when
the name, job key, last name, or work folder starts with TEST. A real
name on a TEST folder stays hidden. The files on disk are not changed.
"""

from __future__ import annotations

import os

import env_switch
from test_paths import is_test_label

# Trade-pun cast and the backup cast. docs/manual/OUTLINE.md. Exact names.
CAST_NAMES = frozenset(
    {
        "sample customer one",
        "sample customer two",
        "sample customer three",
    }
)

TRAINING_NOTE = (
    "Training board. Real customers are hidden. "
    "Turn the training board off and restart to see the full list."
)


def training_board_on() -> bool:
    """True when phone and desk training pages hide real customers.

 A blank TRT_LAB_TRAINING follows ESTIMATOR_LAB. Live is off.
 """
    raw = os.environ.get("TRT_LAB_TRAINING")
    if raw is not None and str(raw).strip() != "":
        return env_switch.on("TRT_LAB_TRAINING")
    return env_switch.on("ESTIMATOR_LAB")


def person_on_training_board(name: object) -> bool:
    """True for a TEST name or an example-cast name. A blank name is hidden."""
    text = " ".join(str(name or "").split())
    if not text:
        return False
    if is_test_label(text):
        return True
    return text.casefold() in CAST_NAMES


def job_on_training_board(rec: dict) -> bool:
    """True when this job row is safe to show on the training board.

 A customer name that is not TEST and not the example cast hides the
 row, including when the folder key starts with TEST. A row with no
 customer name stays when the key, last name, or work folder is TEST
 or the last name is the cast.
 """
    if not isinstance(rec, dict):
        return False
    customer = " ".join(
        str(rec.get("customer_name") or rec.get("customer") or rec.get("name") or "").split()
    )
    if customer:
        return person_on_training_board(customer)
    return is_test_label(
        rec.get("job_key"),
        rec.get("last_name"),
        rec.get("work"),
        rec.get("work_label"),
    ) or person_on_training_board(rec.get("last_name"))


def card_on_training_board(card: dict) -> bool:
    """Phone card. The name on the card is what a helper would read."""
    if not isinstance(card, dict):
        return False
    return job_on_training_board(
        {
            "customer_name": card.get("customer_name"),
            "job_key": card.get("job_key"),
            "last_name": card.get("last_name"),
            "work": card.get("work"),
            "work_label": card.get("work_label"),
        }
    )


def visible_jobs(rows: list) -> list:
    """Job rows for the screen. Unchanged when the training board is off."""
    if not training_board_on():
        return rows
    return [row for row in rows if job_on_training_board(row)]


def visible_people(rows: list) -> list:
    """Customer or lead rows. Unchanged when the training board is off."""
    if not training_board_on():
        return rows
    return [row for row in rows if isinstance(row, dict) and person_on_training_board(row.get("name"))]


# A phone, email, or street with no name is still a customer. A shop stop
# (no person, no job folder, no contact) stays on Mileage.
_IDENTITY_KEYS = (
    "customer_name",
    "customer",
    "name",
    "last_name",
    "job_key",
    "work",
    "work_label",
    "job",
)
_CONTACT_KEYS = (
    "customer_phone",
    "customer_phone_href",
    "customer_email",
    "phone",
    "email",
    "customer_address",
    "site_address",
    "address",
)


def _filled(rec: dict, key: str) -> str:
    return " ".join(str(rec.get(key) or "").split())


def row_on_training_board(rec: dict) -> bool:
    """True when this screen row is safe to show.

 A shop stop with no person and no job folder stays. A name, phone,
 email, street, or job folder uses the same rule as a job row. A phone
 or email with no name stays hidden. Several names in one customer
 field stay only when every name is safe.
 """
    if not isinstance(rec, dict):
        return False
    customer = _filled(rec, "customer_name") or _filled(rec, "customer") or _filled(rec, "name")
    if ", " in customer:
        parts = [part.strip() for part in customer.split(", ") if part.strip()]
        if len(parts) > 1:
            return all(person_on_training_board(part) for part in parts)
    identity = any(_filled(rec, key) for key in _IDENTITY_KEYS)
    contact = any(_filled(rec, key) for key in _CONTACT_KEYS)
    if not identity:
        return not contact
    return job_on_training_board(
        {
            "customer_name": customer,
            "job_key": rec.get("job_key") or "",
            "last_name": rec.get("last_name") or "",
            "work": rec.get("work") or rec.get("work_label") or rec.get("job") or "",
        }
    )


def visible_screen_rows(rows: list) -> list:
    """Follow-ups, invoices, mileage, and other screen rows.

 Unchanged when the training board is off. Does not write or delete.
 """
    if not training_board_on():
        return rows
    return [row for row in rows if row_on_training_board(row)]
