# eu-uk-tender-starter

[![CI](https://github.com/PastLiiight/eu-uk-tender-mcp-n8n-starter/actions/workflows/ci.yml/badge.svg)](https://github.com/PastLiiight/eu-uk-tender-mcp-n8n-starter/actions/workflows/ci.yml)
[![Daily Tender Snapshot](https://github.com/PastLiiight/eu-uk-tender-mcp-n8n-starter/actions/workflows/daily-snapshot.yml/badge.svg)](https://github.com/PastLiiight/eu-uk-tender-mcp-n8n-starter/actions/workflows/daily-snapshot.yml)

Zero-dependency **EU TED API v3 Python** & **UK Find a Tender Service OCDS** starter CLI plus a ready-to-import **n8n procurement tender alert workflow** for B2B bid engineers, tender consultants, and public-sector sales teams.

Query official European Union (`api.ted.europa.eu/v3/notices/search`) and United Kingdom (`find-tender.service.gov.uk/api/1.0/ocdsReleasePackages`) public procurement APIs directly with no API keys, no proxies, and no `pip` installs.

- **Browse today's live 15-notice EU/UK tender brief:** [LIVE-TENDERS.md](./LIVE-TENDERS.md) *(auto-refreshed daily via GitHub Actions)*
- **Run production-grade Actor on Apify Store:** [EU TED & UK Find a Tender Public Procurement Diff Monitor](https://apify.com/zhengheee/eu-uk-public-tender-diff)
- **Need custom EU/UK tender & corrigenda briefings ($199/mo)?** [Request a private tender watchlist at pastlight.dev](https://pastlight.dev/)

## What Is Included

1. `fetch_tenders.py` — Pure Python 3 standard-library CLI (zero third-party packages) that connects directly to the official **EU TED v3 Search API** and **UK Find a Tender OCDS API**, normalizes CPV codes, estimated values, buyer names, and UTC deadlines, and outputs a clean Markdown tender brief.
2. `n8n-tender-alert.json` — Drop-in n8n workflow template that runs [`zhengheee/eu-uk-public-tender-diff`](https://apify.com/zhengheee/eu-uk-public-tender-diff) daily via `POST https://api.apify.com/v2/acts/zhengheee~eu-uk-public-tender-diff/run-sync-get-dataset-items`, filters records where `is_amendment == true` or CPV codes match your target prefixes, and pushes structured alerts to Slack, Discord, Microsoft Teams, or any JSON webhook.

## Quickstart: Python CLI (`fetch_tenders.py`)

Requires Python 3.10+ with zero external dependencies.

```bash
python fetch_tenders.py --cpv 72 --limit 10
```

### Common Examples

```bash
# Preview the latest IT & software tenders (CPV 72* and 48*) across EU TED + UK Find a Tender
python fetch_tenders.py --cpv 72,48 --limit 15

# Search by keyword across titles, buyers, and TED full text
python fetch_tenders.py --keyword "cloud" --limit 10

# Query a single jurisdiction and save Markdown brief to a file
python fetch_tenders.py --source eu --cpv 45 --days 14 --limit 20 --output TENDERS_BRIEF.md

# Emit compact JSON for scripts or CI pipelines
python fetch_tenders.py --cpv 72 --limit 5 --json
```

### CLI Flags

| Flag | Default | Description |
| --- | --- | --- |
| `--cpv` | *(all)* | Comma-separated numeric CPV prefixes (e.g. `72`, `72,48`, `4520`, or full 8-digit `72000000`) |
| `--keyword` | *(none)* | Case-insensitive keyword filter applied to UK OCDS fields and EU TED `FT ~` full-text search |
| `--limit` | `20` | Maximum total preview notices returned (`1` to `100`), balanced across UK and EU |
| `--days` | `7` | Lookback window in days (`1` to `90`) |
| `--source` | `all` | Procurement source scope: `all`, `uk`, or `eu` |
| `--output` | *(stdout)* | Optional path to write the Markdown or JSON output file |
| `--json` | `false` | Output standardized JSON records instead of a Markdown brief |
| `--timeout` | `20.0` | Per-request HTTP timeout in seconds |

## Quickstart: n8n Daily Tender & Amendment Alert Template

1. Open n8n and import `n8n-tender-alert.json` (**Workflows -> Import from File**).
2. Configure environment variables in n8n:
   - `APIFY_API_TOKEN` — your Apify API token for [`zhengheee/eu-uk-public-tender-diff`](https://apify.com/zhengheee/eu-uk-public-tender-diff)
   - `ALERT_WEBHOOK_URL` — your Slack Incoming Webhook, Teams/Discord bridge, or internal CRM webhook endpoint
   - `TARGET_CPV_PREFIXES` *(optional, defaults to `72,48`)* — comma-separated CPV prefixes that trigger alerts in addition to any `is_amendment == true` corrigendum or deadline modification
3. Optional: narrow `cpvPrefixes`, `keywords`, or `jurisdictions` directly inside the **Run Apify EU & UK Tender Diff Monitor** node to reduce result volume.
4. Enable the workflow to run daily and automatically forward matching tenders and corrigenda to your team.

## Local Preview vs. Hosted Apify Actor vs. Custom Briefing ($199/mo)

| Tier | Best For | Link |
| --- | --- | --- |
| **This Starter CLI (`fetch_tenders.py`)** | Quick local EU TED v3 & UK OCDS exploration, prototyping CPV queries, and ad-hoc Markdown previews | [fetch_tenders.py](./fetch_tenders.py) |
| **Hosted Apify Actor (Pay-Per-Result)** | Production-grade unified EU + UK datasets, deterministic `snapshot_sha256` change tracking, automatic `is_amendment` corrigenda filtering, zero proxy fees, and direct n8n/Make/Zapier API runs | [apify.com/zhengheee/eu-uk-public-tender-diff](https://apify.com/zhengheee/eu-uk-public-tender-diff) |
| **Custom Tender & Amendment Briefing ($199/mo)** | Bid teams & consultancies needing private multi-sector CPV/buyer matrices, daily corrigenda and deadline-extension diffs, and managed Slack/Email/Webhook delivery | [pastlight.dev](https://pastlight.dev/) |

## Data Sources

- **EU Tenders Electronic Daily (TED) API v3:** `https://api.ted.europa.eu/v3/notices/search`
- **UK Find a Tender Service (FTS) OCDS API 1.0:** `https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages`

All requests query official public government procurement APIs only.

## License

MIT — see [LICENSE](./LICENSE).
