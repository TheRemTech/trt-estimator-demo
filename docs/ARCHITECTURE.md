# Architecture

A local estimating and takeoff app. Everything runs on one machine; nothing is sent to a cloud service unless you configure it.

```
scope text (typed)
   |
   v
job_reader.py / labor_slices.py     read the scope: rooms, counts, square feet, trades (a local model is optional)
   |
   v
pricing_engine.py + rule_table.py   price labor lines from sample_rate_card.json and rule-table/rule-table-lines.csv:
   |                                 quantity rules, never-stack rules, minimums, service-call rule
   v
takeoff_engine.py + shop_materials.py   materials list ("Shop takeoff") from sample_sku_book.json: pack sizes,
   |                                     fasteners, consumables, holds when a quantity or SKU is missing
   v
estimator_app.py (Streamlit)         desk screens: estimate, takeoff, jobs, customers, invoices, follow-ups
estimator_server.py                  the same app plus the phone job screen routes (static/phone-view)
api/                                 small FastAPI service (estimate, job and payment endpoints)
```

## Four job shapes

Full-home work is described in four shapes, never "phase 1/2/3": systems / rough MEP, open-and-close, full close-in, and finish / trim-out. Each line on the estimate carries a stage. `tests/test_four_shapes.py` prices one sample scope of each shape.

## Holds, not guesses

An item the engine cannot price or cannot size is shown as a hold. A hold is visible on the estimate and can block creating it, so a quote is never silently missing work.

## Money

`invoice_book.py`, `change_order_book.py`, `change_order_settle.py` and `paid_one_place.py` keep invoices, change orders and payment allocation in plain JSON files under the books folder (`TRT_BOOKS_ROOT`). Card pay links (`stripe_pay.py`) are off unless keys are set in the environment.

## Safety rails

Writers take a file lock and write atomically (`vendor/atomic_io.py`, `json_file.py`). Sign-in (`app_login.py`, `app_users.py`) is off unless enabled. Outbound email is drafted, never sent automatically.

## What is not here

The GnuCash Books page (`books_page.py`) is not here. Job-folder storage, Schedule C, year-end tax summaries, and CRM sync modules are included because other demo screens import them. Also not here: the lab/live promotion scripts, the Grok Bot team, n8n flows, and every real price and customer record.
