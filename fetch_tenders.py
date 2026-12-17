import argparse
import concurrent.futures
import datetime
import hashlib
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UK_FTS_ENDPOINT = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages"
EU_TED_ENDPOINT = "https://api.ted.europa.eu/v3/notices/search"
APIFY_ACTOR_URL = "https://apify.com/zhengheee/eu-uk-public-tender-diff"
PASTLIGHT_URL = "https://pastlight.dev/"
USER_AGENT = "eu-uk-tender-starter/1.0 (+https://pastlight.dev/)"

TED_FIELDS = [
    "publication-number",
    "notice-title",
    "title-proc",
    "buyer-name",
    "buyer-country",
    "classification-cpv",
    "main-classification-proc",
    "publication-date",
    "deadline-receipt-tender-date-lot",
    "deadline-receipt-tender-time-lot",
    "deadline-receipt-request-date-lot",
    "deadline-receipt-request-time-lot",
    "estimated-value-proc",
    "estimated-value-cur-proc",
    "estimated-value-glo",
    "estimated-value-cur-glo",
    "estimated-value-lot",
    "estimated-value-cur-lot",
    "total-value",
    "total-value-cur",
    "notice-type",
    "notice-version",
    "change-reason-code",
    "change-notice-version-identifier",
]

COUNTRY_ALPHA3_TO_ALPHA2 = {
    "AUT": "AT",
    "BEL": "BE",
    "BGR": "BG",
    "HRV": "HR",
    "CYP": "CY",
    "CZE": "CZ",
    "DNK": "DK",
    "EST": "EE",
    "FIN": "FI",
    "FRA": "FR",
    "DEU": "DE",
    "GRC": "GR",
    "HUN": "HU",
    "IRL": "IE",
    "ITA": "IT",
    "LVA": "LV",
    "LTU": "LT",
    "LUX": "LU",
    "MLT": "MT",
    "NLD": "NL",
    "POL": "PL",
    "PRT": "PT",
    "ROU": "RO",
    "SVK": "SK",
    "SVN": "SI",
    "ESP": "ES",
    "SWE": "SE",
    "GBR": "GB",
    "NOR": "NO",
    "ISL": "IS",
    "LIE": "LI",
    "CHE": "CH",
    "ALB": "AL",
    "BIH": "BA",
    "MNE": "ME",
    "MKD": "MK",
    "SRB": "RS",
    "TUR": "TR",
    "UKR": "UA",
    "MDA": "MD",
    "XKX": "XK",
}


def clean_text(val) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val)).strip()


def normalize_country(raw, fallback: str) -> str:
    s = clean_text(raw).upper()
    if not s:
        return fallback
    if s == "UK":
        return "GB"
    if len(s) == 2:
        return s
    return COUNTRY_ALPHA3_TO_ALPHA2.get(s, s)


def first_scalar(val):
    if isinstance(val, list):
        for item in val:
            s = first_scalar(item)
            if s is not None and s != "":
                return s
        return None
    return val


def parse_number(val) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = str(val).replace(",", "").strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_cpv_prefixes(raw: str) -> list[str]:
    if not raw:
        return []
    seen: list[str] = []
    for part in raw.split(","):
        digits = re.sub(r"\D", "", part)[:8]
        if len(digits) >= 2 and digits not in seen:
            seen.append(digits)
    return seen


def normalize_utc_timestamp(raw_date, raw_time=None) -> str | None:
    if not raw_date:
        return None
    text = clean_text(raw_date)
    if not text:
        return None
    if "T" in text:
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            dt = datetime.datetime.fromisoformat(iso_candidate)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    m_date = re.match(r"^(\d{4}-\d{2}-\d{2})(Z|[+-]\d{2}:\d{2})?$", text)
    if not m_date:
        return None
    date_part = m_date.group(1)
    date_tz = m_date.group(2) or ""
    if raw_time:
        t_text = clean_text(raw_time)
        m_time = re.match(r"^(\d{2}:\d{2}(?::\d{2})?)(Z|[+-]\d{2}:\d{2})?$", t_text)
        if m_time:
            hms = m_time.group(1) if len(m_time.group(1)) == 8 else f"{m_time.group(1)}:00"
            tz = m_time.group(2) or date_tz or "Z"
            iso_candidate = f"{date_part}T{hms}" + ("+00:00" if tz == "Z" else tz)
            try:
                dt = datetime.datetime.fromisoformat(iso_candidate)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                pass
    return f"{date_part}T00:00:00Z"


def compute_snapshot_sha256(record: dict) -> str:
    canonical = {
        "notice_id": record["notice_id"],
        "jurisdiction": record["jurisdiction"],
        "country_code": record["country_code"],
        "title": record["title"],
        "buyer_name": record["buyer_name"],
        "cpv_codes": record["cpv_codes"],
        "estimated_value": record["estimated_value"],
        "currency": record["currency"],
        "published_at_utc": record["published_at_utc"],
        "submission_deadline_utc": record["submission_deadline_utc"],
        "is_amendment": record["is_amendment"],
        "source_url": record["source_url"],
    }
    raw = json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def request_json(
    url: str,
    timeout: float,
    method: str = "GET",
    payload: dict | None = None,
    max_attempts: int = 3,
) -> dict:
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
            except OSError:
                pass
            if (exc.code == 429 or exc.code >= 500) and attempt < max_attempts:
                time.sleep(0.8 * attempt)
                last_exc = RuntimeError(f"HTTP {exc.code}: {err_body}")
                continue
            raise RuntimeError(f"HTTP {exc.code}: {err_body}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last_exc = exc
            if attempt < max_attempts:
                time.sleep(0.8 * attempt)
                continue
            raise RuntimeError(str(exc)) from exc
    raise RuntimeError(str(last_exc or "upstream request failed"))


def extract_uk_value(release: dict) -> tuple[float | None, str | None]:
    tender = release.get("tender") if isinstance(release.get("tender"), dict) else {}
    candidates: list[dict] = []
    if isinstance(tender.get("value"), dict):
        candidates.append(tender["value"])
    if isinstance(tender.get("minValue"), dict):
        candidates.append(tender["minValue"])
    for lot in tender.get("lots") or []:
        if isinstance(lot, dict) and isinstance(lot.get("value"), dict):
            candidates.append(lot["value"])
    for award in release.get("awards") or []:
        if isinstance(award, dict) and isinstance(award.get("value"), dict):
            candidates.append(award["value"])
    for contract in release.get("contracts") or []:
        if isinstance(contract, dict) and isinstance(contract.get("value"), dict):
            candidates.append(contract["value"])

    zero_fallback: tuple[float | None, str | None] | None = None
    for obj in candidates:
        amount = parse_number(obj.get("amount"))
        if amount is None:
            amount = parse_number(obj.get("amountGross"))
        currency = clean_text(obj.get("currency")).upper() or None
        if amount is not None:
            if amount > 0:
                return amount, currency
            if zero_fallback is None:
                zero_fallback = (amount, currency)
    return zero_fallback if zero_fallback is not None else (None, None)


def collect_uk_cpv(holder: dict, target: list[str]) -> None:
    if not isinstance(holder, dict):
        return
    entries = []
    if isinstance(holder.get("classification"), dict):
        entries.append(holder["classification"])
    if isinstance(holder.get("additionalClassifications"), list):
        entries.extend(holder["additionalClassifications"])
    for item in entries:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        scheme = clean_text(item.get("scheme")).upper()
        if scheme and scheme != "CPV":
            continue
        code = clean_text(item.get("id"))
        if code and code not in target:
            target.append(code)


def normalize_uk_release(release: dict) -> dict | None:
    if not isinstance(release, dict):
        return None
    notice_id = clean_text(release.get("id") or release.get("ocid"))
    if not notice_id:
        return None

    parties = release.get("parties") if isinstance(release.get("parties"), list) else []
    buyer_party = None
    for p in parties:
        if isinstance(p, dict) and isinstance(p.get("roles"), list) and "buyer" in p["roles"]:
            buyer_party = p
            break

    buyer_addr = buyer_party.get("address") if isinstance(buyer_party, dict) and isinstance(buyer_party.get("address"), dict) else {}
    country_code = normalize_country(buyer_addr.get("country"), "GB")

    tender = release.get("tender") if isinstance(release.get("tender"), dict) else {}
    planning = release.get("planning") if isinstance(release.get("planning"), dict) else {}
    awards = release.get("awards") if isinstance(release.get("awards"), list) else []
    contracts = release.get("contracts") if isinstance(release.get("contracts"), list) else []

    title = clean_text(
        tender.get("title")
        or (planning.get("project") or {}).get("title")
        or (awards[0].get("title") if awards and isinstance(awards[0], dict) else "")
        or (contracts[0].get("title") if contracts and isinstance(contracts[0], dict) else "")
    )
    buyer_obj = release.get("buyer") if isinstance(release.get("buyer"), dict) else {}
    buyer_name = clean_text(buyer_obj.get("name") or (buyer_party.get("name") if isinstance(buyer_party, dict) else ""))

    cpv_codes: list[str] = []
    collect_uk_cpv(tender, cpv_codes)
    for it in tender.get("items") or []:
        collect_uk_cpv(it, cpv_codes)
    for aw in awards:
        if isinstance(aw, dict):
            for it in aw.get("items") or []:
                collect_uk_cpv(it, cpv_codes)
    for ct in contracts:
        if isinstance(ct, dict):
            for it in ct.get("items") or []:
                collect_uk_cpv(it, cpv_codes)

    estimated_value, currency = extract_uk_value(release)
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    published_at = normalize_utc_timestamp(release.get("date")) or now_iso

    lot_end = None
    for lot in tender.get("lots") or []:
        if isinstance(lot, dict) and isinstance(lot.get("tenderPeriod"), dict) and lot["tenderPeriod"].get("endDate"):
            lot_end = lot["tenderPeriod"]["endDate"]
            break
    tender_period = tender.get("tenderPeriod") if isinstance(tender.get("tenderPeriod"), dict) else {}
    enquiry_period = tender.get("enquiryPeriod") if isinstance(tender.get("enquiryPeriod"), dict) else {}
    deadline = normalize_utc_timestamp(tender_period.get("endDate") or lot_end or enquiry_period.get("endDate"))

    tags = release.get("tag") if isinstance(release.get("tag"), list) else []
    is_amendment = (
        any(re.search(r"update|amend|corrig|change", str(t), re.IGNORECASE) for t in tags)
        or bool(tender.get("amendments"))
        or any(isinstance(a, dict) and bool(a.get("amendments")) for a in awards)
        or any(isinstance(c, dict) and bool(c.get("amendments")) for c in contracts)
    )

    all_docs: list[dict] = []
    for holder in [tender, planning] + [a for a in awards if isinstance(a, dict)] + [c for c in contracts if isinstance(c, dict)]:
        docs = holder.get("documents")
        if isinstance(docs, list):
            all_docs.extend(d for d in docs if isinstance(d, dict))
    source_url = ""
    for d in all_docs:
        u = d.get("url")
        if isinstance(u, str) and "find-tender.service.gov.uk/Notice/" in u:
            source_url = u
            break
    if not source_url:
        source_url = f"https://www.find-tender.service.gov.uk/Notice/{urllib.parse.quote(notice_id, safe='')}"

    record = {
        "notice_id": notice_id,
        "jurisdiction": "UK_FTS",
        "country_code": country_code,
        "title": title,
        "buyer_name": buyer_name,
        "cpv_codes": cpv_codes,
        "estimated_value": estimated_value,
        "currency": currency,
        "published_at_utc": published_at,
        "submission_deadline_utc": deadline,
        "is_amendment": is_amendment,
        "source_url": source_url,
    }
    record["snapshot_sha256"] = compute_snapshot_sha256(record)
    return record


def matches_uk_filters(record: dict, release: dict, cpv_prefixes: list[str], keyword: str) -> bool:
    if cpv_prefixes:
        if not any(code.startswith(prefix) for code in record["cpv_codes"] for prefix in cpv_prefixes):
            return False
    if keyword:
        tender = release.get("tender") if isinstance(release.get("tender"), dict) else {}
        planning = release.get("planning") if isinstance(release.get("planning"), dict) else {}
        amend_parts = [
            clean_text(a.get("description"))
            for a in (tender.get("amendments") or [])
            if isinstance(a, dict)
        ]
        haystack = " ".join(
            [
                record["notice_id"],
                record["title"],
                record["buyer_name"],
                clean_text(tender.get("description")),
                clean_text(planning.get("rationale")),
                " ".join(amend_parts),
            ]
        ).lower()
        if keyword.lower() not in haystack:
            return False
    return True


def fetch_uk_notices(
    cpv_prefixes: list[str],
    keyword: str,
    days: int,
    target_count: int,
    timeout: float,
) -> list[dict]:
    since_dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    since_iso = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    has_filters = bool(cpv_prefixes or keyword)
    page_size = 50 if has_filters else min(50, max(15, target_count))
    max_pages = 3 if has_filters else min(5, (target_count + page_size - 1) // page_size)

    next_url: str | None = (
        f"{UK_FTS_ENDPOINT}?limit={page_size}&updatedFrom={urllib.parse.quote(since_iso, safe='')}"
    )
    results: list[dict] = []
    seen: set[str] = set()

    for _ in range(max_pages):
        if not next_url or len(results) >= target_count:
            break
        data = request_json(next_url, timeout=timeout, method="GET")
        releases = data.get("releases") if isinstance(data.get("releases"), list) else []
        if not releases:
            break
        for rel in releases:
            record = normalize_uk_release(rel)
            if not record or record["notice_id"] in seen:
                continue
            seen.add(record["notice_id"])
            if not matches_uk_filters(record, rel, cpv_prefixes, keyword):
                continue
            results.append(record)
            if len(results) >= target_count:
                break
        links = data.get("links") if isinstance(data.get("links"), dict) else {}
        next_url = links.get("next") if isinstance(links.get("next"), str) else None

    return results


def pick_localized_text(mapping) -> str:
    if not isinstance(mapping, dict):
        return ""
    eng = mapping.get("eng")
    if isinstance(eng, str) and eng.strip():
        return clean_text(eng)
    if isinstance(eng, list):
        for item in eng:
            if isinstance(item, str) and item.strip():
                return clean_text(item)
    for val in mapping.values():
        if isinstance(val, str) and val.strip():
            return clean_text(val)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    return clean_text(item)
    return ""


def pick_localized_list(mapping) -> str:
    if not isinstance(mapping, dict):
        return ""
    source = mapping.get("eng") if isinstance(mapping.get("eng"), list) and mapping["eng"] else None
    if source is None:
        for val in mapping.values():
            if isinstance(val, list) and val:
                source = val
                break
    if not source:
        return pick_localized_text(mapping)
    unique: list[str] = []
    for item in source:
        txt = clean_text(item)
        if txt and txt not in unique:
            unique.append(txt)
    if not unique:
        return pick_localized_text(mapping)
    if len(unique) <= 3:
        return "; ".join(unique)
    return f"{'; '.join(unique[:3])} (+{len(unique) - 3})"


def extract_ted_value(notice: dict) -> tuple[float | None, str | None]:
    raw_lots = notice.get("estimated-value-lot")
    lot_nums = [n for n in (parse_number(x) for x in raw_lots) if n is not None] if isinstance(raw_lots, list) else []
    lot_sum = sum(lot_nums) if lot_nums else None

    candidates = [
        (parse_number(first_scalar(notice.get("estimated-value-proc"))), first_scalar(notice.get("estimated-value-cur-proc"))),
        (parse_number(first_scalar(notice.get("estimated-value-glo"))), first_scalar(notice.get("estimated-value-cur-glo"))),
        (parse_number(first_scalar(notice.get("total-value"))), first_scalar(notice.get("total-value-cur"))),
        (lot_sum, first_scalar(notice.get("estimated-value-cur-lot"))),
    ]

    zero_fallback: tuple[float | None, str | None] | None = None
    for amount, cur in candidates:
        if amount is None:
            continue
        currency = clean_text(cur).upper() or None
        if amount > 0:
            return amount, currency
        if zero_fallback is None:
            zero_fallback = (amount, currency)
    return zero_fallback if zero_fallback is not None else (None, None)


def extract_ted_deadline(notice: dict) -> str | None:
    pairs = [
        (notice.get("deadline-receipt-tender-date-lot"), notice.get("deadline-receipt-tender-time-lot")),
        (notice.get("deadline-receipt-request-date-lot"), notice.get("deadline-receipt-request-time-lot")),
    ]
    for raw_dates, raw_times in pairs:
        dates = raw_dates if isinstance(raw_dates, list) else ([raw_dates] if raw_dates else [])
        times = raw_times if isinstance(raw_times, list) else ([raw_times] if raw_times else [])
        normalized: list[str] = []
        for idx, d in enumerate(dates):
            t = times[idx] if idx < len(times) else (times[0] if times else None)
            iso = normalize_utc_timestamp(d, t)
            if iso:
                normalized.append(iso)
        if normalized:
            normalized.sort()
            return normalized[0]
    return None


def build_ted_query(cpv_prefixes: list[str], keyword: str, days: int) -> str:
    since_dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    yyyymmdd = since_dt.strftime("%Y%m%d")
    clauses = [f"PD >= {yyyymmdd}"]

    if cpv_prefixes:
        cpv_clauses = [
            f"classification-cpv = {p}" if len(p) == 8 else f"classification-cpv = {p}*"
            for p in cpv_prefixes
        ]
        clauses.append(f"({' OR '.join(cpv_clauses)})")

    if keyword:
        sanitized = clean_text(re.sub(r'["\\]', " ", keyword))
        if sanitized:
            clauses.append(f'FT ~ "{sanitized}"')

    return f"{' AND '.join(clauses)} SORT BY PD DESC"


def normalize_ted_notice(notice: dict) -> dict | None:
    if not isinstance(notice, dict):
        return None
    notice_id = clean_text(notice.get("publication-number"))
    if not notice_id:
        return None

    country_code = normalize_country(first_scalar(notice.get("buyer-country")), "EU")
    title = pick_localized_text(notice.get("notice-title")) or pick_localized_text(notice.get("title-proc"))
    buyer_name = pick_localized_list(notice.get("buyer-name"))

    cpv_codes: list[str] = []
    for field in ("main-classification-proc", "classification-cpv"):
        val = notice.get(field)
        items = val if isinstance(val, list) else ([val] if val else [])
        for c in items:
            code = clean_text(c)
            if code and code not in cpv_codes:
                cpv_codes.append(code)

    estimated_value, currency = extract_ted_value(notice)
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    published_at = normalize_utc_timestamp(notice.get("publication-date")) or now_iso
    deadline = extract_ted_deadline(notice)

    notice_type = clean_text(notice.get("notice-type")).lower()
    version_num = parse_number(first_scalar(notice.get("notice-version")))
    is_amendment = (
        notice_type == "can-modif"
        or bool(re.search(r"modif|corr", notice_type))
        or bool(notice.get("change-reason-code"))
        or bool(notice.get("change-notice-version-identifier"))
        or (version_num is not None and version_num >= 2)
    )

    links = notice.get("links") if isinstance(notice.get("links"), dict) else {}
    html_links = links.get("html") if isinstance(links.get("html"), dict) else {}
    source_url = ""
    if isinstance(html_links.get("ENG"), str) and html_links["ENG"].startswith("http"):
        source_url = html_links["ENG"]
    else:
        for u in html_links.values():
            if isinstance(u, str) and u.startswith("http"):
                source_url = u
                break
    if not source_url:
        source_url = f"https://ted.europa.eu/en/notice/-/detail/{urllib.parse.quote(notice_id, safe='')}"

    record = {
        "notice_id": notice_id,
        "jurisdiction": "EU_TED",
        "country_code": country_code,
        "title": title,
        "buyer_name": buyer_name,
        "cpv_codes": cpv_codes,
        "estimated_value": estimated_value,
        "currency": currency,
        "published_at_utc": published_at,
        "submission_deadline_utc": deadline,
        "is_amendment": is_amendment,
        "source_url": source_url,
    }
    record["snapshot_sha256"] = compute_snapshot_sha256(record)
    return record


def fetch_eu_notices(
    cpv_prefixes: list[str],
    keyword: str,
    days: int,
    target_count: int,
    timeout: float,
) -> list[dict]:
    query = build_ted_query(cpv_prefixes, keyword, days)
    page_size = min(50, max(10, target_count))
    max_pages = min(4, (target_count + page_size - 1) // page_size)
    results: list[dict] = []
    seen: set[str] = set()

    for page in range(1, max_pages + 1):
        if len(results) >= target_count:
            break
        data = request_json(
            EU_TED_ENDPOINT,
            timeout=timeout,
            method="POST",
            payload={
                "query": query,
                "fields": TED_FIELDS,
                "limit": page_size,
                "page": page,
                "scope": "ALL",
                "onlyLatestVersions": False,
            },
        )
        notices = data.get("notices") if isinstance(data.get("notices"), list) else []
        if not notices:
            break
        for notice in notices:
            record = normalize_ted_notice(notice)
            if not record or record["notice_id"] in seen:
                continue
            seen.add(record["notice_id"])
            results.append(record)
            if len(results) >= target_count:
                break
        if len(notices) < page_size:
            break

    return results


def merge_buckets(buckets: list[list[dict]], limit: int) -> list[dict]:
    non_empty = [b for b in buckets if b]
    if not non_empty:
        return []
    cursors = [0] * len(non_empty)
    selected: list[dict] = []
    while len(selected) < limit:
        progressed = False
        for i, bucket in enumerate(non_empty):
            if len(selected) >= limit:
                break
            if cursors[i] < len(bucket):
                selected.append(bucket[cursors[i]])
                cursors[i] += 1
                progressed = True
        if not progressed:
            break
    selected.sort(key=lambda r: (r["published_at_utc"], r["jurisdiction"], r["notice_id"]), reverse=True)
    return selected


def escape_cell(text: str, max_len: int = 90) -> str:
    cleaned = clean_text(text).replace("|", "\\|")
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned or "-"


def format_value(amount: float | None, currency: str | None) -> str:
    if amount is None:
        return "-"
    formatted = f"{amount:,.0f}" if amount == int(amount) else f"{amount:,.2f}"
    return f"{currency} {formatted}" if currency else formatted


def render_markdown(
    records: list[dict],
    cpv_prefixes: list[str],
    keyword: str,
    days: int,
    source: str,
    errors: dict[str, str],
) -> str:
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    uk_count = sum(1 for r in records if r["jurisdiction"] == "UK_FTS")
    eu_count = sum(1 for r in records if r["jurisdiction"] == "EU_TED")
    amend_count = sum(1 for r in records if r["is_amendment"])
    cpv_label = ", ".join(cpv_prefixes) if cpv_prefixes else "all"
    kw_label = keyword if keyword else "none"

    lines = [
        "# EU & UK Public Tender Preview Brief",
        "",
        f"- **Generated (UTC):** `{now_utc}`",
        f"- **Sources Queried:** `{source}` (EU TED v3 + UK Find a Tender OCDS)",
        f"- **Lookback Window:** `{days}` day(s)",
        f"- **CPV Filter:** `{cpv_label}`",
        f"- **Keyword Filter:** `{kw_label}`",
        f"- **Matched Notices:** `{len(records)}` (`UK_FTS`: `{uk_count}`, `EU_TED`: `{eu_count}`, `Amendments`: `{amend_count}`)",
        "",
    ]

    if errors:
        lines.append("## Upstream Warnings")
        lines.append("")
        for src_name, msg in errors.items():
            lines.append(f"- `{src_name}`: {clean_text(msg)}")
        lines.append("")

    lines.append("## Latest Notices")
    lines.append("")

    if not records:
        lines.append("No matching public procurement notices were found for the current filters.")
        lines.append("")
    else:
        lines.append("| Source | Country | Notice ID | Type | Title | Buyer | CPV | Est. Value | Deadline (UTC) | Link |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for r in records:
            notice_type = "AMENDMENT" if r["is_amendment"] else "NOTICE"
            cpv_text = ", ".join(r["cpv_codes"][:2]) if r["cpv_codes"] else "-"
            if len(r["cpv_codes"]) > 2:
                cpv_text += f" (+{len(r['cpv_codes']) - 2})"
            deadline_text = r["submission_deadline_utc"][:10] if r["submission_deadline_utc"] else "-"
            link_cell = f"[view]({r['source_url']})" if r["source_url"] else "-"
            lines.append(
                f"| `{r['jurisdiction']}` "
                f"| `{r['country_code']}` "
                f"| `{escape_cell(r['notice_id'], 40)}` "
                f"| **{notice_type}** "
                f"| {escape_cell(r['title'], 80)} "
                f"| {escape_cell(r['buyer_name'], 50)} "
                f"| `{escape_cell(cpv_text, 28)}` "
                f"| {escape_cell(format_value(r['estimated_value'], r['currency']), 24)} "
                f"| `{deadline_text}` "
                f"| {link_cell} |"
            )
        lines.append("")

    lines.extend(
        [
            "## Production Extraction & Automatic Corrigenda Tracking",
            "",
            f"This script is a lightweight local preview. For production-grade structured schemas, deterministic `snapshot_sha256` diffing, automatic corrigenda and deadline-extension tracking (`is_amendment`), and scheduled n8n/Make/Zapier automation, run the hosted Apify Actor directly: [{APIFY_ACTOR_URL}]({APIFY_ACTOR_URL})",
            "",
            f"Need a private sector-specific EU/UK tender & amendment watchlist ($199/mo with custom CPV/buyer matrices and daily Slack/Email/Webhook briefings)? Request a custom briefing at [{PASTLIGHT_URL}]({PASTLIGHT_URL}).",
            "",
        ]
    )
    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="fetch_tenders.py")
    parser.add_argument("--cpv", default="")
    parser.add_argument("--keyword", default="")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--source", choices=("all", "uk", "eu"), default="all")
    parser.add_argument("--output", default="")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--timeout", type=float, default=20.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args(argv if argv is not None else sys.argv[1:])
    cpv_prefixes = parse_cpv_prefixes(args.cpv)
    keyword = clean_text(args.keyword)
    limit = max(1, min(100, args.limit))
    days = max(1, min(90, args.days))

    tasks: list[tuple[str, object]] = []
    if args.source in ("all", "uk"):
        tasks.append(("UK_FTS", lambda: fetch_uk_notices(cpv_prefixes, keyword, days, limit, args.timeout)))
    if args.source in ("all", "eu"):
        tasks.append(("EU_TED", lambda: fetch_eu_notices(cpv_prefixes, keyword, days, limit, args.timeout)))

    buckets: list[list[dict]] = []
    errors: dict[str, str] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks}
        for future in concurrent.futures.as_completed(future_map):
            name = future_map[future]
            try:
                buckets.append(future.result())
            except Exception as exc:
                errors[name] = str(exc)

    if not buckets and errors:
        print(f"error: all procurement sources failed: {json.dumps(errors)}", file=sys.stderr)
        return 1

    records = merge_buckets(buckets, limit)

    if args.json:
        payload = {
            "ok": True,
            "returned_records": len(records),
            "uk_records": sum(1 for r in records if r["jurisdiction"] == "UK_FTS"),
            "eu_records": sum(1 for r in records if r["jurisdiction"] == "EU_TED"),
            "amendment_records": sum(1 for r in records if r["is_amendment"]),
            "upstream_errors": errors,
            "production_actor_url": APIFY_ACTOR_URL,
            "records": records,
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    else:
        rendered = render_markdown(records, cpv_prefixes, keyword, days, args.source, errors)

    if args.output and args.output != "-":
        out_path = pathlib.Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    else:
        print(rendered)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
