# collateral-to-config

**Turn messy order-to-cash onboarding collateral into validated, ready-to-load account configs—offline by default, with optional schema-checked LLM fallback.**

> _Demo GIF placeholder: `![collateral-to-config CLI demo](docs/demo.gif)` — drop a recording of `collateral-to-config build` + `review` here._

---

## The Problem

Onboarding a new customer onto an accounts-receivable (order-to-cash) product is slow, brittle, and manual. Every customer hands over a different bundle of collateral:

- **Collections playbooks** written in freeform prose or ad-hoc Markdown tables (`"3 days before due"`, `"Day +14"`, `"Net 45 days"`), often containing vague rules (`"hold off on enterprise accounts for a while"`).
- **Email templates** with inconsistent merge-tag syntaxes (`{{ customer_name }}`, `[Invoice #]`, `{TotalDue}`).
- **AR aging exports** with idiosyncratic column headers (`Inv #`, `Bal Due`, `AP Contact`), mixed currency formats (`"$1,234.50"`, `"(1,200.00)"`, `"USD 920.50"`), mixed dates, and dirty rows (blank invoices, negative credits, duplicate invoice numbers, invalid emails, ambiguous `MM/DD` vs `DD/MM` dates).

Translating those files into a clean configuration by hand takes hours per account and silently introduces bad data or broken merge variables.

---

## Workflow (2-Minute Quickstart)

`collateral-to-config` runs **100% offline with zero API keys** using its deterministic rule-based pipeline.

### 1. Install and run on `examples/acme`

```bash
git clone https://github.com/Andrewx24/collateral-to-config.git
cd collateral-to-config
pip install -e .
collateral-to-config build examples/acme --out out/
```

This prints a summary of filled fields, flagged review items, and bad AR rows, and writes four files into `out/`:

| File | Purpose |
| --- | --- |
| `out/config.json` | Validated `AccountConfig` (Pydantic v2) ready to load |
| `out/data_report.json` | Every bad row in `ar_aging.csv` with line number, column, and reason |
| `out/clean_ar.csv` | Cleaned AR rows with canonical headers, ISO dates, and normalized amounts |
| `out/review.json` | Low-confidence or ambiguous items for human review, each quoting its source line |

### 2. Walk the interactive review queue

```bash
collateral-to-config review out/
```

For each item in `review.json`, accept (`a`), edit (`e`), or skip (`s`). Edits are re-validated against `AccountConfig` on the spot, `out/config.json` and `out/review.json` are rewritten, and every human decision is logged to `out/corrections.json`.

### 3. Optional extras (HTTP API & LLM fallback)

- **Optional FastAPI service**:
  ```bash
  pip install -e ".[api]"
  uvicorn collateral_to_config.api:app --reload
  # GET  /schema  -> AccountConfig JSON Schema
  # POST /onboard -> multipart upload (playbook, csv, templates)
  ```
- **Optional LLM fallback** (only activates when an API key is set):
  ```bash
  pip install -e ".[llm]"
  export ANTHROPIC_API_KEY="sk-ant-..."   # and/or OPENAI_API_KEY="sk-..."
  collateral-to-config build examples/acme --out out/
  ```
  Model names can be overridden with `ANTHROPIC_MODEL`, `OPENAI_MODEL`, and `LLM_PROVIDER_ORDER` (default: `anthropic,openai`). Without API keys, no network calls are made and output is identical to the rule-based run.

---

## Architecture

```mermaid
flowchart LR
    A["Intake (playbook, templates, AR CSV)"] --> B["Column Mapping (synonyms, fuzzy, value sniffing)"]
    B --> C["Row Validation (money, dates, emails, duplicates)"]
    C --> D["Playbook and Template Extraction (rules then LLM)"]
    D --> E["Schema Validation (Pydantic v2)"]
    E --> F["Human Review Queue (review.json -> corrections.json)"]
    E --> G["Config and Clean AR Outputs"]
    F --> G
```

### Package Layout

```text
collateral_to_config/
  schema.py      # Pydantic v2 models (AccountConfig, DunningStep, Template, ReviewItem, RowIssue, DataReport)
  mapping.py     # CSV header normalization, synonyms, difflib fuzzy matching, value sniffing, 1-to-1 assignment
  validate.py    # Currency & date parsing, email checks, duplicate detection, clean_ar.csv writer
  templates.py   # Subject/body parsing and mixed-style placeholder normalization to {{variable}}
  playbook.py    # Payment terms, prose/table dunning cadence, escalation contact, ambiguous rule detection
  llm.py         # Provider interface, RuleBasedProvider, Anthropic/OpenAI providers, FailoverProvider
  pipeline.py    # End-to-end build_config(folder, out_dir) orchestration
  review.py      # Interactive accept/edit/skip review queue + corrections.json audit log
  cli.py         # `collateral-to-config build` and `collateral-to-config review`
  api.py         # Optional FastAPI app (`POST /onboard`, `GET /schema`)
examples/        # Clearly fictional customer bundles (acme, globex)
evals/           # Hand-written ground truth + automated quality-gate runner
```

---

## Tradeoffs & Design Decisions

1. **Rules first, LLM second**: Deterministic rules handle ~90%+ of real AR onboarding collateral with zero latency, zero token cost, and reproducible output. LLMs are reserved strictly for headers, placeholders, and playbook lines that rules cannot resolve cleanly.
2. **Schema-checked LLM output**: Every LLM fallback call requests JSON matching a Pydantic model with per-field `confidence` and `source` line. Invalid JSON triggers **one** retry with the Pydantic validation error; if it fails again—or returns confidence `< 0.8`—the system falls back to the rule-based value and queues a `ReviewItem`.
3. **Review instead of silent guesses**: Ambiguous playbook policies, missing required headers, unknown template placeholders, and ambiguous `MM/DD` vs `DD/MM` dates are never guessed silently. Bad CSV rows are never dropped silently (`clean_rows + bad_rows == total_rows` is enforced by `DataReport`).
4. **Provider failover with isolation**: `FailoverProvider` wraps any list of providers with exponential backoff, per-call timeouts, and structured latency/attempt logging, moving cleanly to the next provider on failure and returning `None` (rule fallback) if all fail.
5. **Evals as the quality gate**: Unit tests check invariants; `evals/run_evals.py` checks end-to-end accuracy on full customer bundles and fails CI if the overall score drops below `0.90` or any required field (`payment_terms_days`, `escalation_contact`, required AR column mappings) is wrong.

---

## Outcome (Eval Results)

Run the full test suite and evaluation harness locally:

```bash
pip install -e ".[dev,api]"
pytest
python evals/run_evals.py
```

Latest offline rule-based eval scores across the two contrasting fictional customers (`examples/acme` prose playbook + US dates vs. `examples/globex` table playbook + ISO/written dates + accounting negatives):

| Customer | Terms | Esc Email | Dunning | Templates | Mapping | Bad-Row Rec | Review Prec | Overall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `acme` | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | **1.00** |
| `globex` | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | **1.00** |
| **OVERALL** | **1.00** | **1.00** | **1.00** | **1.00** | **1.00** | **1.00** | **1.00** | **1.00** |

Gate threshold: overall `>= 0.90` and `0` required-field errors. Both `pytest` and `python evals/run_evals.py` run on every push and PR via [`.github/workflows/ci.yml`](.github/workflows/ci.yml) (Python 3.11 & 3.12), alongside a manual LLM eval workflow in [`.github/workflows/evals-llm.yml`](.github/workflows/evals-llm.yml).

---

## How to Add a Customer

1. Create a folder under `examples/<customer>/` containing:
   - `playbook.md` (payment terms, dunning schedule, escalation contact)
   - `templates/*.txt` (each starting with a `Subject:` line)
   - `ar_aging.csv` (raw AR aging export)
2. Run the pipeline:
   ```bash
   collateral-to-config build examples/<customer> --out out/<customer>
   ```
3. To add the customer to the CI eval gate, add a hand-verified ground-truth fixture at `evals/expected/<customer>.json` (following `evals/expected/acme.json`) and run `python evals/run_evals.py`.

---

## What I'd Build Next

- **ERP connectors**: Native pull/push adapters for NetSuite, QuickBooks Online, and Xero so teams can pull live open AR and push validated dunning schedules directly instead of passing CSVs around.
- **Partner-facing intake portal**: A lightweight web form backed by `POST /onboard` where onboarding specialists or customers upload collateral, inspect flagged rows and review items in the browser, and export a signed config bundle.
- **Learning from corrections**: Feed resolved `corrections.json` logs back into customer-level synonym tables, template-variable mappings, and new regression fixtures in `evals/expected/` so recurring onboarding patterns get faster over time.
