# collateral-to-config

Turn a customer's collections playbook, dunning templates, and a messy AR aging export into a validated account config.

No API key is required for the default path. With `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` set, an LLM pass fills gaps the rules leave in the review queue, then fails over to the other provider.

![CLI demo: folder in, config summary out](docs/demo.png)

## Problem

Every new customer arrives with its own playbook, email templates, and spreadsheet. Headers say "Inv #" or "Invoice No". Amounts look like `$1,234.50`. Dates mix `12/15/2026`, `2026-12-15`, and `Dec 2 2026`. Someone has to turn that into payment terms, a dunning cadence, template variables, and a column map before the account can load. That work is slow and easy to get silently wrong.

## Quickstart

```bash
pip install -e .
collateral-to-config examples/acme --out config.json
```

That writes `config.json`, `data_report.json`, `clean_ar.csv`, and `review.json` next to the config file. `examples/acme` and `examples/globex` are fictional customers.

```text
Acme Industrial Supply
Payment terms: Net 30
Escalation: escalate@acme.example
Dunning steps: 5
Templates: 3
Mapped fields: 6
Review items: 3
Bad rows: 6 of 25
Wrote config.json
```

`collateral-to-config build <folder> --out <dir>` is the same command with an explicit subcommand. `collateral-to-config review <dir>` walks each review item (`a` accept, `e` edit, `s` skip), re-validates, and saves the decisions to `corrections.json`.

The sample Acme config maps `Inv #` to `invoice_number`, `Bal Due` to `amount_due`, and keeps the unparsed courtesy line in the review queue instead of guessing a dunning step:

```json
{
  "field": "playbook.unparsed",
  "reason": "Could not parse confidently: \"Also email a courtesy note ten days prior to the due date using courtesy.\"",
  "confidence": 0.4,
  "proposed_value": "Also email a courtesy note ten days prior to the due date using courtesy.",
  "source": "playbook.md:19"
}
```

## Workflow

1. Put a playbook (`*.md`), a `templates/` folder, and one CSV in a directory.
2. The mapper normalizes headers, checks a synonym table, then uses fuzzy match. Value sniffing (email, money, date) breaks ties. A required field under 0.75 confidence becomes a review item. Two fields never share a column.
3. Row validation strips `$` and commas, treats `(1,200.00)` as negative, parses several date formats, and flags ambiguous numeric dates, blank invoices, bad emails, and duplicate invoice numbers. Problems are listed in `data_report.json`. Valid rows are written to `clean_ar.csv`.
4. Template placeholders (`{{ customer_name }}`, `[Invoice Number]`, `{InvoiceNo}`) are rewritten to the canonical `{{variable}}` form. Unknown placeholders stay in the text and go to review.
5. The playbook rules read payment terms, dunning steps, and the escalation email. A line that does not match, including anything that asks for judgment, is quoted into the review queue.
6. If an API key is set, the LLM is asked for the same JSON shape with a confidence and a source line. The response is validated. It is retried once with the validation error, then the rules stand. An LLM value replaces the rule value only at confidence 0.8 or higher.
7. `AccountConfig` is validated (email, canonical template variables, sorted dunning steps, no shared columns) and written out.

## Architecture

```mermaid
flowchart LR
  intake[Folder or POST /onboard] --> map[Column mapping]
  map --> rows[Row validation]
  intake --> rules[Playbook and template rules]
  rules --> llm[LLM extraction]
  rows --> schema[Schema validation]
  llm --> schema
  schema --> review[Review queue]
  review --> config[config.json]
```

The HTTP API is optional (`pip install -e ".[api]"`):

- `POST /onboard` multipart upload (`playbook`, `templates`, `csv`) returns `{config, data_report, review_items}`
- `GET /schema` returns the JSON Schema of `AccountConfig`

The CLI and the API call the same `build_config` function.

## Design decisions

- **Rules first, LLM second.** The offline path is the one CI scores. The model is for the lines the rules already sent to review, not for the happy path.
- **Schema-validated model output.** The response has to match the Pydantic models. A bad response is retried once with the error, then dropped.
- **Review instead of a silent guess.** Low confidence, unknown placeholders, and ambiguous playbook lines stay visible, with the source line attached.
- **Provider failover.** Each provider is retried with exponential backoff and a per-call timeout. Anthropic is tried first, then OpenAI. Model names come from `ANTHROPIC_MODEL` and `OPENAI_MODEL`. No key means no network call.
- **Evals are the quality gate.** `python evals/run_evals.py` scores payment terms, escalation, company, dunning steps, template variables, column mapping, bad-row recall, and review-item precision. The run fails below 0.9, or immediately when a required field, an expected dunning step, or a planted bad row is wrong.

## Eval results

Offline path, both sample customers:

| customer | terms | escalation | company | dunning | templates | mapping | bad rows | review | overall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| acme | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| globex | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |

GitHub Actions runs `pytest` and the eval script on Python 3.11 and 3.12. The LLM path is a manual workflow, `.github/workflows/llm-eval.yml`, and uses repository secrets.

## Add a customer

1. Create `examples/<name>/` with `playbook.md`, `templates/*.txt`, and one CSV. Use fictional data.
2. Label `evals/expected/<name>.json` with the config fields, the bad rows, and the review items a person should see.
3. Run `python evals/run_evals.py`.

`collateral-to-config review <dir>` appends each accept, edit, or skip to `corrections.json`. A correction that shows a repeated miss is the start of the next labeled customer: copy the corrected fields into a new expected file rather than teaching the scorer to ignore them.

## What I'd build next

- Connectors for the systems the aging file comes from, such as NetSuite and QuickBooks, so the CSV is not the only intake.
- A partner-facing intake form on top of `GET /schema` and `POST /onboard`.
- Learning from `corrections.json`: a third labeled customer, then synonym and playbook updates that have to clear the same eval gate.

## Development

```bash
pip install -e ".[dev]"
pytest
python evals/run_evals.py
```

MIT license. The companies, invoices, and email addresses under `examples/` are fictional.
