# Sample data

Nothing in this repo is a real price, customer, or account.

| File | What it is |
| --- | --- |
| `sample_rate_card.json` | Labor lines by trade with example low/high prices. Every price is made up. |
| `rule-table/rule-table-lines.csv` | The rule table the engine reads for prices, quantities, minimums and never-stack rules. Prices are the same made-up numbers as the rate card. |
| `sample_sku_book.json` | A small made-up materials catalog (names, packs, prices). A part the engine asks for that is not in this small book shows as `(not in the sample SKU book: ...)` instead of failing. |
| `sample_data/customers.sample.json` | Three fake customers. `run_demo.sh` copies it to `customers.json` on first run. |
| `sample_data/books/` | An empty job-books folder. Saved jobs, invoices and change orders are created here. |
| `shop_profile.json`, `materials_usage.json`, `year_end_mapping.csv` | Generic shop settings and mappings. |

How the sample prices relate to each other: they are round example numbers, and larger real-world jobs cost more than smaller ones, so rules like "a tiny job bills as a service call" and "paint has a minimum" still behave the way they do in the real app. They are not a quote for anything.

Hard-coded minimums and day rates that live in the code (for example the cabinet painting minimums) were replaced with round example numbers too.

To use your own numbers, replace `sample_rate_card.json`, the price columns in `rule-table/rule-table-lines.csv`, and `sample_sku_book.json`.
