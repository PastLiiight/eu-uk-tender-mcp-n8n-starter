from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time

APIFY_ACTOR_URL = "https://apify.com/zhengheee/eu-uk-public-tender-diff"
PASTLIGHT_URL = "https://pastlight.dev/"
FETCHER_PATH = pathlib.Path(__file__).resolve().parent / "fetch_tenders.py"


def escape_cell(value: object, max_len: int = 90) -> str:
    text = str(value or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()
    text = " ".join(text.split())
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text or "-"


def format_value(amount: object, currency: object) -> str:
    if isinstance(amount, (int, float)):
        cur = str(currency or "").strip()
        formatted = f"{amount:,.0f}"
        return f"{cur} {formatted}".strip() if cur else formatted
    return "-"


def fetch_records(days: int, limit: int, timeout: float, retries: int = 3, retry_delay: float = 3.0) -> dict:
    cmd = [
        sys.executable,
        "-B",
        str(FETCHER_PATH),
        "--days",
        str(days),
        "--limit",
        str(limit),
        "--timeout",
        str(timeout),
        "--json",
    ]
    last_err = ""
    for attempt in range(retries):
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            if isinstance(data, dict) and isinstance(data.get("records"), list) and len(data["records"]) > 0:
                return data
            last_err = "empty records payload from fetch_tenders.py"
        else:
            last_err = (proc.stderr or proc.stdout).strip()[:300]
        if attempt + 1 < retries:
            time.sleep(retry_delay)
    raise RuntimeError(f"failed to fetch EU/UK tenders: {last_err}")


def select_top_records(records: list[dict], top_n: int) -> list[dict]:
    deduped: list[dict] = []
    seen: set[str] = set()
    for row in records:
        if not isinstance(row, dict):
            continue
        key = f"{row.get('jurisdiction', '')}:{row.get('notice_id', '')}"
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    deduped.sort(
        key=lambda r: (
            not bool(r.get("is_amendment")),
            str(r.get("published_at_utc") or ""),
            str(r.get("notice_id") or ""),
        ),
    )
    amendments = [r for r in deduped if r.get("is_amendment")]
    regulars = [r for r in deduped if not r.get("is_amendment")]
    amendments.sort(key=lambda r: (str(r.get("published_at_utc") or ""), str(r.get("notice_id") or "")), reverse=True)
    regulars.sort(key=lambda r: (str(r.get("published_at_utc") or ""), str(r.get("notice_id") or "")), reverse=True)
    eu_reg = [r for r in regulars if str(r.get("jurisdiction") or "").startswith("EU")]
    uk_reg = [r for r in regulars if not str(r.get("jurisdiction") or "").startswith("EU")]

    selected: list[dict] = []
    selected.extend(amendments[: max(1, top_n // 3)])
    idx_eu = 0
    idx_uk = 0
    while len(selected) < top_n and (idx_eu < len(eu_reg) or idx_uk < len(uk_reg)):
        if idx_eu < len(eu_reg):
            selected.append(eu_reg[idx_eu])
            idx_eu += 1
        if len(selected) < top_n and idx_uk < len(uk_reg):
            selected.append(uk_reg[idx_uk])
            idx_uk += 1
    if len(selected) < top_n:
        for r in amendments[len(selected) :]:
            if len(selected) >= top_n:
                break
            if r not in selected:
                selected.append(r)
    return selected[:top_n]


def render_markdown(records: list[dict]) -> str:
    latest_pub = max((str(r.get("published_at_utc") or "") for r in records), default="n/a")
    eu_count = sum(1 for r in records if str(r.get("jurisdiction") or "").startswith("EU"))
    uk_count = len(records) - eu_count
    amend_count = sum(1 for r in records if r.get("is_amendment"))

    lines = [
        "# Live EU TED v3 & UK Find a Tender Public Procurement Index",
        "",
        "Auto-updated daily snapshot of the latest official European Union (**EU TED API v3**) and United Kingdom (**UK Find a Tender Service OCDS 1.0**) procurement notices and corrigenda.",
        "",
        f"- **Featured Notices:** `{len(records)}` (`EU TED`: `{eu_count}`, `UK FTS`: `{uk_count}`, `Amendments`: `{amend_count}`)",
        f"- **Latest Official Publication (UTC):** `{latest_pub}`",
        f"- **Hosted Apify Actor (Full CPV & Amendment Diff Monitor, Zero Proxy Cost):** [apify.com/zhengheee/eu-uk-public-tender-diff]({APIFY_ACTOR_URL})",
        f"- **Private Custom Multi-Sector Tender Briefings ($199/mo):** [pastlight.dev]({PASTLIGHT_URL})",
        "",
        "## Latest 15 EU & UK Public Procurement Notices",
        "",
        "| Source | Type | Buyer | Title | CPV | Est. Value | Published (UTC) | SHA-256 | Notice |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for r in records:
        jur = escape_cell(r.get("jurisdiction") or "-", 20)
        cc = escape_cell(r.get("country_code") or "--", 6)
        kind = "**AMENDMENT**" if r.get("is_amendment") else "NOTICE"
        buyer = escape_cell(r.get("buyer_name"), 44)
        title = escape_cell(r.get("title"), 72)
        cpvs = r.get("cpv_codes") if isinstance(r.get("cpv_codes"), list) else []
        cpv_str = escape_cell(", ".join(str(c) for c in cpvs[:2]), 24)
        val = escape_cell(format_value(r.get("estimated_value"), r.get("currency")), 20)
        pub = escape_cell(r.get("published_at_utc"), 24)
        sha = str(r.get("snapshot_sha256") or "")[:12] or "-"
        url = str(r.get("source_url") or "").strip()
        notice_id = escape_cell(r.get("notice_id") or "view", 24)
        link = f"[{notice_id}]({url})" if url else notice_id
        lines.append(
            f"| `{jur}/{cc}` | {kind} | {buyer} | {title} | `{cpv_str}` | {val} | `{pub}` | `{sha}` | {link} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            f"Run automated CPV, keyword, and corrigenda diff monitoring across full EU TED & UK FTS streams via the hosted Apify Actor at [{APIFY_ACTOR_URL}]({APIFY_ACTOR_URL}), or request custom bid-team Slack/email digests at [{PASTLIGHT_URL}]({PASTLIGHT_URL}).",
            "",
        ]
    )
    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="update_index.py")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--fetch-limit", type=int, default=30)
    parser.add_argument("--top", type=int, default=15)
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--output", default="LIVE-TENDERS.md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    try:
        payload = fetch_records(args.days, args.fetch_limit, args.timeout)
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    selected = select_top_records(payload["records"], args.top)
    if not selected:
        print("error: zero tender records selected", file=sys.stderr)
        return 1

    rendered = render_markdown(selected)
    output_path = pathlib.Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    previous = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
    if rendered != previous:
        output_path.write_text(rendered, encoding="utf-8", newline="\n")
        print(f"updated {output_path} ({len(selected)} notices)")
    else:
        print(f"unchanged {output_path} ({len(selected)} notices)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
