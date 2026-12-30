# Estimator Takeoff

I'm Ed Mccluskey. I run The Remediation Tech, a one-person remodeling company in Greater Philadelphia. I got tired of quoting jobs from a pile of notes, so I built a local estimating and takeoff app on my Pop!_OS box, and a team of Grok Bots that help me run the business around it.

This repo is a sanitized look at that work. It is not my live app. Real customer names, addresses, and phone numbers are out. Real prices and rate cards are out too — the numbers you see are labeled sample data.

## What the app does

Estimator Takeoff is a Streamlit app I use at the desk and on my phone. I describe the job in plain English. The app turns that into an estimate with line items, then I can invoice the work, handle change orders, and record payments. A local Qwen model on that same machine (not a cloud API) can read the scope text. The prices never come from the model: they come from a rate card and a rule table. This demo runs without the model.

A few things it actually does today:

- Builds estimates from a written scope. Each named item is priced, held, or left unmatched. An unmatched item can block creating the estimate until I deal with it, so a quote isn't silently missing work.
- Uses four job shapes I actually talk in: systems / rough MEP, open-and-close, full close-in, and finish. No "phase 1 / 2 / 3."
- Shop takeoff: a materials list and a pack-the-truck checklist for that job. It does not place orders or check out for me.
- Invoices, change orders, and payment allocation, including pay links when I generate them.
- Customers, jobs, and follow-ups in the same app.
- A Books page where a local Qwen model proposes GnuCash imports from bank, card, and store CSVs, as proposals only. **That GnuCash Books page is not in this copy.** It reads my real books, so it stays private. Nothing posts to the books without my approval. Job-folder storage (`job_books.py`), Schedule C, year-end tax summaries, and CRM sheet sync are in this copy because the rest of the demo imports them. GnuCash posting stays off.

I keep a lab copy and a live copy. Changes get tests first, and they only go live when I say so. That lab/live process is mine; it is not part of this repo.

## The Grok Bot team

I run the company on a Grok Bot team. They coordinate in Slack and track work in Linear. I still make the calls.

- **Chief of Staff** — sequences work, routes jobs between bots, and bridges planning from regular Grok into Slack and Linear.
- **Deskimator** — runs live estimates and is the only one who writes the CRM.
- **ET** — owns development of the estimator, including lab and live updates.
- **Grill Me** — locks the spec on a change before anyone builds it.
- **Money Tracker** — front end to the existing GnuCash books. Works with the Qwen books proposals above.
- **Inbox Manager** — watches incoming mail and tags leads so they get into the proper path.
- **Score keeper** — owns the lead scorecard and follow-up dates across sources.
- **Brand** — writes in my voice for outbound mail and social posts.
- **Video Star** — edits job video and Reels.
- **Webster**, **Test & Docs**, and a few other specialists handle the website, click-through testing, and similar lanes.

Website and QR estimate-form leads flow into the CRM through n8n. Deskimator is still the only CRM writer. The bots and the n8n flows are not in this repo.

Claude Code also does scratch fixes on the estimator. ET reviews that work independently before anything is considered for lab or live.

## Screenshots

All screenshots use the sample data in this repo (no real customer, address, or price).

![Systems / rough MEP: four labor lines and a total, priced by the formula from the sample rate card.](docs/screenshots/01_systems_estimate.png)

_Systems / rough MEP: four labor lines and a total, priced by the formula from the sample rate card._

![Finish / trim-out: priced lines plus a plain 'Still missing' note instead of a guess.](docs/screenshots/02_finish_estimate.png)

_Finish / trim-out: priced lines plus a plain 'Still missing' note instead of a guess._

![Shop takeoff: the materials list from the sample SKU book; items it can't size or price show as HOLD.](docs/screenshots/03_shop_takeoff.png)

_Shop takeoff: the materials list from the sample SKU book; items it can't size or price show as HOLD._

![Customers screen with three fake sample customers.](docs/screenshots/04_customers.png)

_Customers screen with three fake sample customers._


## What it runs on

Required:

- [Python 3](https://www.python.org/downloads/)
- [Streamlit](https://streamlit.io/)
- `pip install -r requirements.lock`, then `./run_demo.sh`

Optional, not in this repo:

- A local model server for the scope reader. The app calls an OpenAI-compatible API at `http://127.0.0.1:11434/v1` (or `ODS_LLM_URL` if you set it), `POST /chat/completions`. The default model file is `Qwen3.5-9B-Q4_K_M.gguf` — that is Qwen 3.5, not 2.5, and it is a llama.cpp GGUF file, not an Ollama tag. When on-demand start is on, the code health-checks `/health` and starts a Docker container named `ods-llama-server` ([llama.cpp](https://github.com/ggml-org/llama.cpp) llama-server). If that server is not up, it can fall back to [Ollama](https://ollama.com/). This demo runs with the model off (`JOB_READER_NO_QWEN=1`). The prices never come from the model.
- [GnuCash](https://www.gnucash.org/). The GnuCash Books page is private and not included. Schedule C and year-end summary screens are in this copy; they need a GnuCash file to show real totals.
- [n8n](https://n8n.io/), used for lead intake. The flows are not included.
- [Stripe](https://stripe.com/), used for card payments. No keys are included, so it's off in the demo.

## This repo

This is a fresh, public-facing copy with sample data. It is not the real repository, and it does not include git history from the private app.

See [LICENSE](LICENSE).

What is real: the application code (Streamlit desk app, phone job screen, estimating engine, shop takeoff, invoices, change orders, follow-ups, small FastAPI service).

What is sample: every price, every catalog item, every customer. See [docs/SAMPLE-DATA.md](docs/SAMPLE-DATA.md).

### Quick start

```bash
./run_demo.sh            # creates a venv, installs requirements.txt, serves the app on http://localhost:8501
PORT=8590 ./run_demo.sh  # pick another port
```

No language model, accounts, or keys are needed. Copy `.env.example` to `.env.local` only if you want to turn something on.

Price a scope from the command line (formula only, no model):

```bash
python demo_estimate.py "Open and close, 1,200 sf living. Hang and finish drywall on the opened walls, 900 sf of walls and ceiling."
```

Run the checks:

```bash
python -m unittest discover -s tests -v
```

### Architecture

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) is a short map of the pieces.

### More about the company

If you want more context on the company, the public site is [theremediationtech.com](https://www.theremediationtech.com). Job photos are at [/work](https://www.theremediationtech.com/work). There is also a YouTube channel, [@TheRemediationTech](https://www.youtube.com/@TheRemediationTech).
