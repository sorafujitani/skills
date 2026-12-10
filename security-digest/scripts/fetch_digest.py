#!/usr/bin/env python3
"""Fetch high-severity CVEs, CISA KEV additions, and official security advisories."""

from __future__ import annotations

import argparse
import concurrent.futures
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

USER_AGENT = "security-digest-skill/1.0 (+https://github.com/sorafujitani/skills)"
CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,}\b", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s;|<>\"')]+")
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")

NVD_API_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
CISA_KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
GHSA_API_URL = "https://api.github.com/advisories"
JVNDB_NEW_RDF_URL = "https://jvndb.jvn.jp/ja/rss/jvndb_new.rdf"
MSRC_RSS_URL = "https://api.msrc.microsoft.com/update-guide/rss"

OFFICIAL_FEEDS: list[dict[str, Any]] = [
    {
        "id": "jpcert_alert",
        "name": "JPCERT/CC 注意喚起・Weekly Report",
        "category": "cert_jp",
        "url": "https://www.jpcert.or.jp/rss/jpcert.rdf",
        "base_url": "https://www.jpcert.or.jp/",
        "is_cert_alert": True,
    },
    {
        "id": "ipa_alert",
        "name": "IPA 重要なセキュリティ情報",
        "category": "cert_jp",
        "url": "https://www.ipa.go.jp/security/rss/alert.rdf",
        "base_url": "https://www.ipa.go.jp/",
        "is_cert_alert": True,
        "date_only_tz": "Asia/Tokyo",
    },
    {
        "id": "jvn_rss",
        "name": "JVN 脆弱性対策情報",
        "category": "cert_jp",
        "url": "https://jvn.jp/rss/jvn.rdf",
        "base_url": "https://jvn.jp/",
        "is_cert_alert": False,
    },
    {
        "id": "jpcert_blog",
        "name": "JPCERT/CC Eyes 公式ブログ",
        "category": "cert_jp",
        "url": "https://blogs.jpcert.or.jp/ja/atom.xml",
        "base_url": "https://blogs.jpcert.or.jp/",
        "is_cert_alert": False,
    },
    {
        "id": "cisa_advisories",
        "name": "CISA Cybersecurity Advisories",
        "category": "cert_global",
        "url": "https://www.cisa.gov/cybersecurity-advisories/all.xml",
        "base_url": "https://www.cisa.gov/",
        "is_cert_alert": True,
    },
    {
        "id": "ncsc_uk",
        "name": "NCSC-UK Advisories & News",
        "category": "cert_global",
        "url": "https://www.ncsc.gov.uk/api/1/services/v1/all-rss-feed.xml",
        "base_url": "https://www.ncsc.gov.uk/",
        "is_cert_alert": True,
    },
    {
        "id": "chrome_releases",
        "name": "Google Chrome Releases",
        "category": "vendor",
        "url": "https://chromereleases.googleblog.com/feeds/posts/default",
        "base_url": "https://chromereleases.googleblog.com/",
        "is_cert_alert": False,
        "security_filter": True,
    },
    {
        "id": "gcloud_bulletins",
        "name": "Google Cloud Security Bulletins",
        "category": "vendor",
        "url": "https://cloud.google.com/feeds/google-cloud-security-bulletins.xml",
        "base_url": "https://cloud.google.com/",
        "is_cert_alert": False,
    },
    {
        "id": "aws_bulletins",
        "name": "AWS Security Bulletins",
        "category": "vendor",
        "url": "https://aws.amazon.com/security/security-bulletins/rss/feed/",
        "base_url": "https://aws.amazon.com/",
        "is_cert_alert": False,
    },
]

REFERENCE_PRIORITY = {
    "Vendor Advisory": 0,
    "US Government Resource": 1,
    "Patch": 2,
    "Mitigation": 3,
    "Release Notes": 4,
    "Third Party Advisory": 5,
    "Issue Tracking": 6,
    "Exploit": 7,
}


def clean_text(raw: str | None, max_len: int = 360) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    stripped = TAG_RE.sub(" ", unescaped)
    compact = WS_RE.sub(" ", stripped).strip()
    if max_len and len(compact) > max_len:
        return compact[: max_len - 1].rstrip() + "…"
    return compact


def extract_cves(text: str | None) -> list[str]:
    if not text:
        return []
    seen: dict[str, None] = {}
    for match in CVE_RE.findall(text):
        seen[match.upper()] = None
    return list(seen.keys())


def http_get(
    url: str,
    timeout: int = 20,
    headers: dict[str, str] | None = None,
    retries: int = 1,
) -> bytes:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.8 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def parse_timestamp(raw: str | None, default_tz: ZoneInfo | timezone = timezone.utc) -> tuple[datetime | None, bool]:
    """Return (UTC-aware datetime, is_date_only)."""
    if not raw:
        return None, False
    text = raw.strip()
    if not text:
        return None, False

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        d = date.fromisoformat(text)
        dt = datetime.combine(d, dtime(0, 0), tzinfo=default_tz)
        return dt.astimezone(timezone.utc), True

    iso_candidate = text
    if iso_candidate.endswith("Z"):
        iso_candidate = iso_candidate[:-1] + "+00:00"
    # Normalize YYYY-MM-DDTHH:MM+09:00 -> YYYY-MM-DDTHH:MM:00+09:00 for older Python compatibility.
    iso_candidate = re.sub(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})([+-]\d{2}:?\d{2})$", r"\1:00\2", iso_candidate)
    try:
        dt = datetime.fromisoformat(iso_candidate)
        is_midnight_only = (
            dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0 and "T00:00:00" in text
        )
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=default_tz)
        return dt.astimezone(timezone.utc), is_midnight_only
    except ValueError:
        pass

    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=default_tz)
        return dt.astimezone(timezone.utc), False
    except (TypeError, ValueError):
        return None, False


def in_window(
    dt_utc: datetime | None,
    is_date_only: bool,
    start_utc: datetime,
    end_utc: datetime,
    date_tz: ZoneInfo | timezone = timezone.utc,
) -> bool:
    if dt_utc is None:
        return False
    if not is_date_only:
        return start_utc <= dt_utc <= end_utc
    local_date = dt_utc.astimezone(date_tz).date()
    day_start = datetime.combine(local_date, dtime(0, 0), tzinfo=date_tz).astimezone(timezone.utc)
    day_end = datetime.combine(local_date, dtime(23, 59, 59, 999999), tzinfo=date_tz).astimezone(timezone.utc)
    return day_start <= end_utc and day_end >= start_utc


def local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def severity_for_score(score: float) -> str:
    if score >= 9.0:
        return "CRITICAL"
    if score >= 7.0:
        return "HIGH"
    if score >= 4.0:
        return "MEDIUM"
    if score > 0.0:
        return "LOW"
    return "NONE"


def extract_nvd_cvss(metrics: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return (best_metric_across_v4_v3, nvd_primary_metric)."""
    candidates: list[dict[str, Any]] = []
    version_map = [
        ("cvssMetricV40", "4.0", 4),
        ("cvssMetricV31", "3.1", 3),
        ("cvssMetricV30", "3.0", 2),
        ("cvssMetricV2", "2.0", 1),
    ]
    nvd_primary: dict[str, Any] | None = None
    has_v3_or_v4 = any(metrics.get(k) for k, _, _ in version_map[:3])

    for key, ver_label, ver_rank in version_map:
        if has_v3_or_v4 and key == "cvssMetricV2":
            continue
        for item in metrics.get(key, []) or []:
            data = item.get("cvssData") or {}
            score = data.get("baseScore")
            if score is None:
                continue
            score_f = float(score)
            sev = (data.get("baseSeverity") or item.get("baseSeverity") or severity_for_score(score_f)).upper()
            source = item.get("source") or ""
            mtype = item.get("type") or ""
            is_nvd = source == "nvd@nist.gov" or (mtype == "Primary" and "nist.gov" in source)
            entry = {
                "version": ver_label,
                "version_rank": ver_rank,
                "score": score_f,
                "severity": sev,
                "vector": data.get("vectorString") or "",
                "source": source,
                "role": "NVD" if is_nvd else f"CNA/ADP ({source})" if source else "CNA/ADP",
                "is_primary": mtype == "Primary",
                "is_nvd": is_nvd,
            }
            candidates.append(entry)
            if is_nvd and (nvd_primary is None or entry["version_rank"] > nvd_primary["version_rank"]):
                nvd_primary = entry

    if not candidates:
        return None, None

    candidates.sort(
        key=lambda c: (c["score"], 1 if c["is_nvd"] else 0, 1 if c["is_primary"] else 0, c["version_rank"]),
        reverse=True,
    )
    return candidates[0], nvd_primary


def extract_cpe_products(configurations: list[dict[str, Any]] | None) -> list[str]:
    products: dict[str, None] = {}
    for cfg in configurations or []:
        for node in cfg.get("nodes", []) or []:
            for match in node.get("cpeMatch", []) or []:
                if not match.get("vulnerable", True):
                    continue
                criteria = match.get("criteria") or ""
                parts = criteria.split(":")
                if len(parts) >= 5 and parts[0] == "cpe" and parts[1] == "2.3":
                    vendor = parts[3].replace("_", " ").strip()
                    product = parts[4].replace("_", " ").strip()
                    if vendor and product and vendor != "*" and product != "*":
                        label = product if vendor.lower() == product.lower() else f"{vendor} {product}"
                        products[label] = None
                if len(products) >= 5:
                    return list(products.keys())
    return list(products.keys())


def fetch_nvd(start_utc: datetime, end_utc: datetime, timeout: int) -> dict[str, Any]:
    headers: dict[str, str] = {}
    api_key = os.environ.get("NVD_API_KEY", "").strip()
    if api_key:
        headers["apiKey"] = api_key

    # NVD limits pubStartDate..pubEndDate to 120 consecutive days.
    effective_start = max(start_utc, end_utc - timedelta(days=119))
    pub_start = effective_start.strftime("%Y-%m-%dT%H:%M:%S.000")
    pub_end = end_utc.strftime("%Y-%m-%dT%H:%M:%S.000")

    results: list[dict[str, Any]] = []
    start_index = 0
    total_results = 0
    max_pages = 5
    pages = 0

    while pages < max_pages:
        params = urllib.parse.urlencode(
            {
                "pubStartDate": pub_start,
                "pubEndDate": pub_end,
                "resultsPerPage": 2000,
                "startIndex": start_index,
            }
        )
        raw = http_get(f"{NVD_API_URL}?{params}", timeout=max(timeout, 25), headers=headers, retries=2)
        payload = json.loads(raw.decode("utf-8"))
        total_results = int(payload.get("totalResults") or 0)
        vulns = payload.get("vulnerabilities") or []
        if not vulns:
            break

        for wrapper in vulns:
            cve = wrapper.get("cve") or {}
            cve_id = (cve.get("id") or "").upper()
            status = cve.get("vulnStatus") or ""
            if not cve_id or status == "Rejected":
                continue

            best_cvss, nvd_primary = extract_nvd_cvss(cve.get("metrics") or {})
            descs = cve.get("descriptions") or []
            desc_en = next((d.get("value") for d in descs if d.get("lang") == "en"), "")
            desc_any = desc_en or (descs[0].get("value") if descs else "")

            cwes: list[str] = []
            for w in cve.get("weaknesses") or []:
                for wd in w.get("description") or []:
                    val = (wd.get("value") or "").strip()
                    if val.startswith("CWE-") and val not in cwes:
                        cwes.append(val)

            refs_raw = cve.get("references") or []
            scored_refs: list[tuple[int, str, list[str]]] = []
            seen_urls: set[str] = set()
            for ref in refs_raw:
                u = (ref.get("url") or "").strip()
                if not u or u in seen_urls:
                    continue
                seen_urls.add(u)
                tags = [t for t in (ref.get("tags") or []) if isinstance(t, str)]
                best_tag_rank = min((REFERENCE_PRIORITY.get(t, 99) for t in tags), default=99)
                scored_refs.append((best_tag_rank, u, tags))
            scored_refs.sort(key=lambda r: r[0])

            pub_dt, _ = parse_timestamp(cve.get("published"), timezone.utc)
            products = extract_cpe_products(cve.get("configurations"))
            source_id = cve.get("sourceIdentifier") or ""

            results.append(
                {
                    "cve_id": cve_id,
                    "published_utc": pub_dt.isoformat() if pub_dt else (cve.get("published") or ""),
                    "vuln_status": status,
                    "source_identifier": source_id,
                    "description": clean_text(desc_any, 420),
                    "best_cvss": best_cvss,
                    "nvd_primary_cvss": nvd_primary,
                    "cwes": cwes[:4],
                    "products": products,
                    "nvd_url": f"https://nvd.nist.gov/vuln/detail/{cve_id}",
                    "cve_org_url": f"https://www.cve.org/CVERecord?id={cve_id}",
                    "references": [{"url": u, "tags": tags} for _, u, tags in scored_refs[:5]],
                    "cisa_exploit_add": cve.get("cisaExploitAdd"),
                    "cisa_required_action": cve.get("cisaRequiredAction"),
                }
            )

        start_index += len(vulns)
        pages += 1
        if start_index >= total_results:
            break

    return {"total_published": total_results, "fetched_non_rejected": len(results), "items": results}


def fetch_cisa_kev(start_utc: datetime, end_utc: datetime, timeout: int) -> dict[str, Any]:
    raw = http_get(CISA_KEV_URL, timeout=timeout, retries=1)
    payload = json.loads(raw.decode("utf-8"))
    us_eastern = ZoneInfo("America/New_York")

    all_kev: dict[str, dict[str, Any]] = {}
    added_in_window: list[dict[str, Any]] = []

    for v in payload.get("vulnerabilities") or []:
        cve_id = (v.get("cveID") or "").upper()
        if not cve_id:
            continue
        date_added = (v.get("dateAdded") or "").strip()
        notes_raw = (v.get("notes") or "").strip()
        note_urls = list(dict.fromkeys(u.rstrip(".,;") for u in URL_RE.findall(notes_raw)))
        entry = {
            "cve_id": cve_id,
            "vendor": (v.get("vendorProject") or "").strip(),
            "product": (v.get("product") or "").strip(),
            "name": (v.get("vulnerabilityName") or "").strip(),
            "date_added": date_added,
            "short_description": clean_text(v.get("shortDescription"), 360),
            "required_action": clean_text(v.get("requiredAction"), 240),
            "due_date": (v.get("dueDate") or "").strip(),
            "ransomware_use": (v.get("knownRansomwareCampaignUse") or "").strip(),
            "notes": notes_raw,
            "note_urls": note_urls[:4],
            "kev_catalog_url": "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
            "nvd_url": f"https://nvd.nist.gov/vuln/detail/{cve_id}",
        }
        all_kev[cve_id] = entry
        dt_utc, is_date_only = parse_timestamp(date_added, us_eastern)
        if in_window(dt_utc, is_date_only, start_utc, end_utc, us_eastern):
            added_in_window.append(entry)

    added_in_window.sort(key=lambda x: (x["date_added"], x["cve_id"]), reverse=True)
    return {
        "catalog_version": payload.get("catalogVersion"),
        "date_released": payload.get("dateReleased"),
        "all_kev": all_kev,
        "added_in_window": added_in_window,
    }


def fetch_ghsa(start_utc: datetime, end_utc: datetime, timeout: int) -> list[dict[str, Any]]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    since_date = (start_utc - timedelta(days=1)).strftime("%Y-%m-%d")
    collected: dict[str, dict[str, Any]] = {}

    for severity in ("critical", "high"):
        params = urllib.parse.urlencode(
            {
                "type": "reviewed",
                "severity": severity,
                "published": f">={since_date}",
                "per_page": 100,
            }
        )
        raw = http_get(f"{GHSA_API_URL}?{params}", timeout=timeout, headers=headers, retries=1)
        items = json.loads(raw.decode("utf-8"))
        for adv in items:
            ghsa_id = adv.get("ghsa_id") or ""
            if not ghsa_id or adv.get("withdrawn_at"):
                continue
            pub_dt, _ = parse_timestamp(adv.get("published_at"), timezone.utc)
            if not pub_dt or not (start_utc <= pub_dt <= end_utc):
                continue

            cvss_obj = adv.get("cvss") or {}
            score = cvss_obj.get("score")
            vector = cvss_obj.get("vector_string") or ""
            version = "3.1" if vector.startswith("CVSS:3.1") else "3.0" if vector.startswith("CVSS:3.0") else ""
            cvss_sev = adv.get("cvss_severities") or {}
            v4 = cvss_sev.get("cvss_v4") or {}
            v3 = cvss_sev.get("cvss_v3") or {}
            if (score is None or float(score) == 0.0) and v4.get("score"):
                score = v4.get("score")
                vector = v4.get("vector_string") or vector
                version = "4.0"
            elif (score is None or float(score) == 0.0) and v3.get("score"):
                score = v3.get("score")
                vector = v3.get("vector_string") or vector
                version = "3.1"

            score_f = float(score) if score is not None else (9.0 if severity == "critical" else 7.5)

            packages: list[str] = []
            ecosystems: list[str] = []
            patched: list[str] = []
            for vuln in adv.get("vulnerabilities") or []:
                pkg = vuln.get("package") or {}
                eco = (pkg.get("ecosystem") or "").strip()
                name = (pkg.get("name") or "").strip()
                fpv = (vuln.get("first_patched_version") or "").strip()
                if eco and eco not in ecosystems:
                    ecosystems.append(eco)
                if name:
                    label = f"{eco}:{name}" if eco else name
                    if label not in packages:
                        packages.append(label)
                if fpv and fpv not in patched:
                    patched.append(fpv)

            collected[ghsa_id] = {
                "ghsa_id": ghsa_id,
                "cve_id": (adv.get("cve_id") or "").upper() or None,
                "published_utc": pub_dt.isoformat(),
                "severity": (adv.get("severity") or severity).upper(),
                "score": score_f,
                "cvss_version": version or "GHSA",
                "vector": vector,
                "summary": clean_text(adv.get("summary"), 240),
                "description": clean_text(adv.get("description"), 340),
                "html_url": adv.get("html_url") or f"https://github.com/advisories/{ghsa_id}",
                "packages": packages[:5],
                "ecosystems": ecosystems,
                "patched_versions": patched[:4],
                "references": [r for r in (adv.get("references") or []) if isinstance(r, str)][:4],
            }

    return list(collected.values())


def fetch_jvndb(start_utc: datetime, end_utc: datetime, timeout: int) -> list[dict[str, Any]]:
    raw = http_get(JVNDB_NEW_RDF_URL, timeout=max(timeout, 25), retries=1)
    text = raw.decode("utf-8-sig", errors="replace")
    root = ET.fromstring(text)
    jst = ZoneInfo("Asia/Tokyo")

    entries: list[dict[str, Any]] = []
    for item in root.iter():
        if local_tag(item.tag) != "item":
            continue
        title = ""
        link = ""
        desc = ""
        jvndb_id = ""
        issued_raw = ""
        date_raw = ""
        cves: list[str] = []
        products: list[str] = []
        best_score = 0.0
        best_cvss: dict[str, Any] | None = None

        for child in item:
            ctag = local_tag(child.tag)
            ctxt = (child.text or "").strip()
            if ctag == "title":
                title = ctxt
            elif ctag == "link":
                link = ctxt
            elif ctag == "description":
                desc = ctxt
            elif ctag == "identifier":
                jvndb_id = ctxt
            elif ctag == "issued":
                issued_raw = ctxt
            elif ctag == "date" and not date_raw:
                date_raw = ctxt
            elif ctag == "references":
                ref_id = (child.attrib.get("id") or "").upper()
                if ref_id.startswith("CVE-") and ref_id not in cves:
                    cves.append(ref_id)
            elif ctag == "cpe":
                vendor = (child.attrib.get("vendor") or "").strip()
                product = (child.attrib.get("product") or "").strip()
                if vendor or product:
                    label = f"{vendor} {product}".strip()
                    if label not in products:
                        products.append(label)
            elif ctag == "cvss":
                try:
                    sc = float(child.attrib.get("score") or 0.0)
                except ValueError:
                    sc = 0.0
                if sc >= best_score:
                    best_score = sc
                    best_cvss = {
                        "version": child.attrib.get("version") or "",
                        "score": sc,
                        "severity": (child.attrib.get("severity") or severity_for_score(sc)).upper(),
                        "vector": child.attrib.get("vector") or "",
                        "role": "JVN iPedia",
                    }

        dt_utc, is_date_only = parse_timestamp(issued_raw or date_raw, jst)
        if not in_window(dt_utc, is_date_only, start_utc, end_utc, jst):
            continue

        for m in extract_cves(f"{title} {desc}"):
            if m not in cves:
                cves.append(m)

        entries.append(
            {
                "jvndb_id": jvndb_id,
                "cves": cves,
                "published_utc": dt_utc.isoformat() if dt_utc else "",
                "title": clean_text(title, 200),
                "description": clean_text(desc, 340),
                "link": link,
                "products": products[:5],
                "cvss": best_cvss,
            }
        )
    return entries


def fetch_msrc_rss(start_utc: datetime, end_utc: datetime, timeout: int) -> list[dict[str, Any]]:
    raw = http_get(MSRC_RSS_URL, timeout=timeout, retries=1)
    text = raw.decode("utf-8-sig", errors="replace")
    root = ET.fromstring(text)
    items: list[dict[str, Any]] = []
    for el in root.iter():
        if local_tag(el.tag) != "item":
            continue
        title = ""
        link = ""
        desc = ""
        pub = ""
        guid = ""
        for c in el:
            ctag = local_tag(c.tag)
            ctxt = (c.text or "").strip()
            if ctag == "title":
                title = ctxt
            elif ctag == "link":
                link = ctxt
            elif ctag == "description":
                desc = ctxt
            elif ctag == "pubDate":
                pub = ctxt
            elif ctag == "guid":
                guid = ctxt
        dt_utc, is_date_only = parse_timestamp(pub, timezone.utc)
        if not in_window(dt_utc, is_date_only, start_utc, end_utc, timezone.utc):
            continue
        cves = extract_cves(f"{guid} {title}")
        items.append(
            {
                "cve_id": cves[0] if cves else None,
                "title": clean_text(title, 200),
                "description": clean_text(desc, 260),
                "link": link or (f"https://msrc.microsoft.com/update-guide/vulnerability/{cves[0]}" if cves else ""),
                "published_utc": dt_utc.isoformat() if dt_utc else "",
            }
        )
    return items


def fetch_generic_feed(feed: dict[str, Any], start_utc: datetime, end_utc: datetime, timeout: int) -> list[dict[str, Any]]:
    raw = http_get(feed["url"], timeout=timeout, retries=1)
    text = raw.decode("utf-8-sig", errors="replace")
    root = ET.fromstring(text)

    default_tz: ZoneInfo | timezone = (
        ZoneInfo(feed["date_only_tz"]) if feed.get("date_only_tz") else timezone.utc
    )

    items: list[dict[str, Any]] = []
    for el in root.iter():
        etag = local_tag(el.tag)
        if etag not in ("item", "entry"):
            continue
        title = ""
        link = ""
        summary = ""
        published_raw = ""
        updated_raw = ""
        categories: list[str] = []

        for c in el:
            ctag = local_tag(c.tag)
            ctxt = (c.text or "").strip()
            if ctag == "title" and not title:
                title = ctxt
            elif ctag == "link":
                href = (c.attrib.get("href") or "").strip()
                rel = (c.attrib.get("rel") or "alternate").strip()
                candidate = href or ctxt
                if candidate and (not link or rel == "alternate"):
                    link = urllib.parse.urljoin(feed["base_url"], candidate)
            elif ctag in ("description", "summary", "content"):
                if not summary or ctag in ("description", "summary"):
                    summary = ctxt
            elif ctag in ("pubDate", "published", "issued", "date") and not published_raw:
                published_raw = ctxt
            elif ctag in ("updated", "modified") and not updated_raw:
                updated_raw = ctxt
            elif ctag == "category":
                term = (c.attrib.get("term") or ctxt).strip()
                if term and term not in categories:
                    categories.append(term)

        raw_ts = published_raw or updated_raw
        dt_utc, is_date_only = parse_timestamp(raw_ts, default_tz)
        if feed.get("date_only_tz") and dt_utc is not None:
            local_dt = dt_utc.astimezone(default_tz)
            if local_dt.hour == 0 and local_dt.minute == 0 and local_dt.second == 0:
                is_date_only = True

        if not in_window(dt_utc, is_date_only, start_utc, end_utc, default_tz):
            continue

        clean_title = clean_text(title, 220)
        clean_summary = clean_text(summary, 320)
        cves = extract_cves(f"{clean_title} {clean_summary}")

        if feed.get("security_filter"):
            combined_low = f"{clean_title} {clean_summary}".lower()
            if not cves and "security" not in combined_low and "vulnerability" not in combined_low:
                continue

        items.append(
            {
                "source_id": feed["id"],
                "source_name": feed["name"],
                "category": feed["category"],
                "is_cert_alert": bool(feed.get("is_cert_alert")),
                "title": clean_title,
                "summary": clean_summary,
                "url": link,
                "published_utc": dt_utc.isoformat() if dt_utc else "",
                "date_only": is_date_only,
                "categories": categories[:4],
                "cves": cves,
            }
        )

    items.sort(key=lambda x: x["published_utc"], reverse=True)
    return items


def matches_keywords(record_text: str, keywords: list[str]) -> bool:
    if not keywords:
        return True
    hay = record_text.lower()
    return any(kw.lower() in hay for kw in keywords)


def infer_vendor_bucket(cve: dict[str, Any]) -> str:
    if cve.get("ecosystems"):
        return f"OSS ({'/'.join(cve['ecosystems'][:2])})"
    if cve.get("products"):
        first = cve["products"][0]
        return first.split()[0] if first else "Other"
    src = (cve.get("source_identifier") or "").lower()
    if "@" in src:
        domain = src.split("@", 1)[1]
        parts = domain.split(".")
        if len(parts) >= 2:
            return parts[-2]
    desc = (cve.get("description") or "")
    m = re.match(r"^(?:In\s+)?([A-Z][A-Za-z0-9._+-]+(?:\s+[A-Z][A-Za-z0-9._+-]+)?)", desc)
    if m:
        return m.group(1)
    return "Other"


def build_digest(args: argparse.Namespace) -> dict[str, Any]:
    tz = ZoneInfo(args.tz)
    now_utc = datetime.now(timezone.utc)

    if args.date:
        target_date = date.fromisoformat(args.date)
        start_local = datetime.combine(target_date, dtime(0, 0, 0), tzinfo=tz)
        end_local = datetime.combine(target_date, dtime(23, 59, 59), tzinfo=tz)
        if end_local.astimezone(timezone.utc) > now_utc and target_date == now_utc.astimezone(tz).date():
            end_local = now_utc.astimezone(tz)
        start_utc = start_local.astimezone(timezone.utc)
        end_utc = end_local.astimezone(timezone.utc)
        window_mode = f"date:{args.date}"
    else:
        end_utc = now_utc
        start_utc = end_utc - timedelta(hours=args.hours)
        window_mode = f"last_{args.hours}h"

    errors: list[dict[str, str]] = []
    nvd_data: dict[str, Any] = {"total_published": 0, "fetched_non_rejected": 0, "items": []}
    kev_data: dict[str, Any] = {"all_kev": {}, "added_in_window": []}
    ghsa_items: list[dict[str, Any]] = []
    jvndb_items: list[dict[str, Any]] = []
    msrc_items: list[dict[str, Any]] = []
    feed_items: list[dict[str, Any]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        future_map: dict[concurrent.futures.Future[Any], str] = {
            pool.submit(fetch_nvd, start_utc, end_utc, args.timeout): "NVD API 2.0",
            pool.submit(fetch_cisa_kev, start_utc, end_utc, args.timeout): "CISA KEV",
            pool.submit(fetch_ghsa, start_utc, end_utc, args.timeout): "GitHub Security Advisories",
            pool.submit(fetch_jvndb, start_utc, end_utc, args.timeout): "JVN iPedia",
            pool.submit(fetch_msrc_rss, start_utc, end_utc, args.timeout): "MSRC Update Guide RSS",
        }
        for feed in OFFICIAL_FEEDS:
            future_map[pool.submit(fetch_generic_feed, feed, start_utc, end_utc, args.timeout)] = feed["name"]

        for fut, label in future_map.items():
            try:
                res = fut.result()
                if label == "NVD API 2.0":
                    nvd_data = res
                elif label == "CISA KEV":
                    kev_data = res
                elif label == "GitHub Security Advisories":
                    ghsa_items = res
                elif label == "JVN iPedia":
                    jvndb_items = res
                elif label == "MSRC Update Guide RSS":
                    msrc_items = res
                else:
                    feed_items.extend(res)
            except Exception as exc:
                errors.append({"source": label, "error": str(exc)})

    all_kev: dict[str, dict[str, Any]] = kev_data.get("all_kev") or {}

    # Map CERT/official news alerts mentioning CVE IDs.
    cve_alerts: dict[str, list[dict[str, str]]] = {}
    for item in feed_items:
        for cid in item.get("cves") or []:
            cve_alerts.setdefault(cid, []).append(
                {
                    "source": item["source_name"],
                    "title": item["title"],
                    "url": item["url"],
                    "is_cert_alert": item["is_cert_alert"],
                }
            )

    msrc_by_cve: dict[str, dict[str, Any]] = {}
    for m in msrc_items:
        if m.get("cve_id"):
            msrc_by_cve[m["cve_id"]] = m

    merged_cves: dict[str, dict[str, Any]] = {}

    for item in nvd_data.get("items") or []:
        cid = item["cve_id"]
        best = item.get("best_cvss")
        merged_cves[cid] = {
            "id": cid,
            "cve_id": cid,
            "published_utc": item["published_utc"],
            "vuln_status": item["vuln_status"],
            "source_identifier": item["source_identifier"],
            "score": best["score"] if best else None,
            "severity": best["severity"] if best else "UNSCORED",
            "cvss_version": best["version"] if best else "",
            "cvss_role": best["role"] if best else "",
            "vector": best["vector"] if best else "",
            "nvd_primary_cvss": item.get("nvd_primary_cvss"),
            "title": "",
            "description": item["description"],
            "description_ja": "",
            "products": list(item.get("products") or []),
            "packages": [],
            "ecosystems": [],
            "patched_versions": [],
            "cwes": list(item.get("cwes") or []),
            "official_urls": [item["nvd_url"], item["cve_org_url"]],
            "advisory_urls": [r["url"] for r in (item.get("references") or [])],
            "in_kev": cid in all_kev or bool(item.get("cisa_exploit_add")),
            "kev_info": all_kev.get(cid),
            "cert_alerts": cve_alerts.get(cid, []),
        }

    for adv in ghsa_items:
        key = adv["cve_id"] or adv["ghsa_id"]
        rec = merged_cves.get(key)
        if rec is None:
            rec = {
                "id": key,
                "cve_id": adv["cve_id"],
                "published_utc": adv["published_utc"],
                "vuln_status": "GHSA Reviewed",
                "source_identifier": "GitHub Advisory Database",
                "score": adv["score"],
                "severity": adv["severity"],
                "cvss_version": adv["cvss_version"],
                "cvss_role": "GHSA",
                "vector": adv["vector"],
                "nvd_primary_cvss": None,
                "title": adv["summary"],
                "description": adv["description"] or adv["summary"],
                "description_ja": "",
                "products": [],
                "packages": list(adv["packages"]),
                "ecosystems": list(adv["ecosystems"]),
                "patched_versions": list(adv["patched_versions"]),
                "cwes": [],
                "official_urls": (
                    [
                        adv["html_url"],
                        f"https://nvd.nist.gov/vuln/detail/{adv['cve_id']}",
                    ]
                    if adv["cve_id"]
                    else [adv["html_url"]]
                ),
                "advisory_urls": list(adv["references"]),
                "in_kev": bool(adv["cve_id"] and adv["cve_id"] in all_kev),
                "kev_info": all_kev.get(adv["cve_id"]) if adv["cve_id"] else None,
                "cert_alerts": cve_alerts.get(adv["cve_id"], []) if adv["cve_id"] else [],
            }
            merged_cves[key] = rec
        else:
            if not rec["title"] and adv["summary"]:
                rec["title"] = adv["summary"]
            if rec["score"] is None or adv["score"] > rec["score"]:
                rec["score"] = adv["score"]
                rec["severity"] = adv["severity"]
                rec["cvss_version"] = adv["cvss_version"]
                rec["cvss_role"] = "GHSA"
                rec["vector"] = adv["vector"]
            if adv["html_url"] not in rec["official_urls"]:
                rec["official_urls"].insert(0, adv["html_url"])
            for p in adv["packages"]:
                if p not in rec["packages"]:
                    rec["packages"].append(p)
            for e in adv["ecosystems"]:
                if e not in rec["ecosystems"]:
                    rec["ecosystems"].append(e)
            for pv in adv["patched_versions"]:
                if pv not in rec["patched_versions"]:
                    rec["patched_versions"].append(pv)

    for jv in jvndb_items:
        jcvss = jv.get("cvss")
        target_keys = jv["cves"] or ([jv["jvndb_id"]] if jv["jvndb_id"] else [])
        for key in target_keys:
            rec = merged_cves.get(key)
            if rec is None:
                if not jcvss or jcvss["score"] < args.min_cvss:
                    continue
                is_cve = key.startswith("CVE-")
                rec = {
                    "id": key,
                    "cve_id": key if is_cve else None,
                    "published_utc": jv["published_utc"],
                    "vuln_status": "JVN iPedia",
                    "source_identifier": "JVN iPedia",
                    "score": jcvss["score"],
                    "severity": jcvss["severity"],
                    "cvss_version": jcvss["version"],
                    "cvss_role": "JVN iPedia",
                    "vector": jcvss["vector"],
                    "nvd_primary_cvss": None,
                    "title": jv["title"],
                    "description": jv["description"],
                    "description_ja": jv["description"],
                    "products": list(jv["products"]),
                    "packages": [],
                    "ecosystems": [],
                    "patched_versions": [],
                    "cwes": [],
                    "official_urls": (
                        [jv["link"], f"https://nvd.nist.gov/vuln/detail/{key}"]
                        if is_cve and jv["link"]
                        else [u for u in [jv["link"]] if u]
                    ),
                    "advisory_urls": [],
                    "in_kev": is_cve and key in all_kev,
                    "kev_info": all_kev.get(key) if is_cve else None,
                    "cert_alerts": cve_alerts.get(key, []) if is_cve else [],
                }
                merged_cves[key] = rec
            else:
                if jv["title"] and not rec["title"]:
                    rec["title"] = jv["title"]
                if jv["description"] and not rec["description_ja"]:
                    rec["description_ja"] = jv["description"]
                if jv["link"] and jv["link"] not in rec["official_urls"]:
                    rec["official_urls"].append(jv["link"])
                for p in jv["products"]:
                    if p not in rec["products"]:
                        rec["products"].append(p)
                if jcvss and (rec["score"] is None or jcvss["score"] > rec["score"]):
                    rec["score"] = jcvss["score"]
                    rec["severity"] = jcvss["severity"]
                    rec["cvss_version"] = jcvss["version"]
                    rec["cvss_role"] = "JVN iPedia"

    for cid, mitem in msrc_by_cve.items():
        rec = merged_cves.get(cid)
        if rec is not None:
            if not rec["title"] and mitem["title"]:
                rec["title"] = mitem["title"]
            if mitem["link"] and mitem["link"] not in rec["official_urls"]:
                rec["official_urls"].insert(0, mitem["link"])
            if not rec["products"]:
                rec["products"].append("Microsoft")

    high_cves: list[dict[str, Any]] = []
    for rec in merged_cves.values():
        score = rec["score"]
        qualifies = (score is not None and score >= args.min_cvss) or rec["in_kev"]
        if not qualifies:
            continue
        blob = " ".join(
            [
                rec["id"],
                rec["title"],
                rec["description"],
                rec["description_ja"],
                " ".join(rec["products"]),
                " ".join(rec["packages"]),
                " ".join(rec["ecosystems"]),
                rec["source_identifier"],
            ]
        )
        if not matches_keywords(blob, args.keyword):
            continue
        high_cves.append(rec)

    def rank_key(r: dict[str, Any]) -> tuple[Any, ...]:
        has_cert = any(a.get("is_cert_alert") for a in r.get("cert_alerts") or [])
        sc = r["score"] if r["score"] is not None else -1.0
        has_named_target = bool(r["title"] or r["products"] or r["packages"])
        is_remote_unauth = "AV:N" in (r.get("vector") or "") and "PR:N" in (r.get("vector") or "")
        return (
            1 if r["in_kev"] else 0,
            1 if has_cert else 0,
            sc,
            1 if is_remote_unauth else 0,
            1 if has_named_target else 0,
            r.get("published_utc") or "",
        )

    high_cves.sort(key=rank_key, reverse=True)

    kev_added = [
        k
        for k in (kev_data.get("added_in_window") or [])
        if matches_keywords(
            f"{k['cve_id']} {k['vendor']} {k['product']} {k['name']} {k['short_description']}",
            args.keyword,
        )
    ]

    filtered_news = [
        item
        for item in feed_items
        if matches_keywords(
            f"{item['source_name']} {item['title']} {item['summary']} {' '.join(item['cves'])}",
            args.keyword,
        )
    ]
    filtered_news.sort(
        key=lambda x: (1 if x["is_cert_alert"] else 0, x["published_utc"]),
        reverse=True,
    )

    filtered_msrc = [
        m
        for m in msrc_items
        if matches_keywords(f"Microsoft MSRC {m['title']} {m['description']}", args.keyword)
    ]

    critical_count = sum(1 for c in high_cves if (c["score"] or 0.0) >= 9.0)
    high_count = sum(1 for c in high_cves if 7.0 <= (c["score"] or 0.0) < 9.0)
    bucket_counts = Counter(infer_vendor_bucket(c) for c in high_cves)

    if args.top <= 0 or args.keyword:
        shown_cves = high_cves if args.top <= 0 else high_cves[: args.top]
    else:
        primary_pick: list[dict[str, Any]] = []
        deferred_pick: list[dict[str, Any]] = []
        per_target: Counter[str] = Counter()
        for c in high_cves:
            has_cert = any(a.get("is_cert_alert") for a in c.get("cert_alerts") or [])
            if c["in_kev"] or has_cert:
                primary_pick.append(c)
                continue
            targets = c["packages"] or c["products"]
            tkey = targets[0].lower() if targets else infer_vendor_bucket(c).lower()
            if tkey != "other" and per_target[tkey] >= 2:
                deferred_pick.append(c)
            else:
                per_target[tkey] += 1
                primary_pick.append(c)
        shown_cves = (primary_pick + deferred_pick)[: args.top]

    return {
        "window": {
            "mode": window_mode,
            "timezone": args.tz,
            "start_local": start_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z"),
            "end_local": end_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z"),
            "start_utc": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_utc": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "filters": {
            "min_cvss": args.min_cvss,
            "top": args.top,
            "keywords": args.keyword,
        },
        "stats": {
            "nvd_total_published": nvd_data.get("total_published", 0),
            "high_or_kev_total": len(high_cves),
            "critical_count": critical_count,
            "high_count": high_count,
            "kev_added_count": len(kev_added),
            "ghsa_high_critical_count": len(ghsa_items),
            "official_news_count": len(filtered_news),
            "msrc_updates_count": len(filtered_msrc),
            "top_sources_or_vendors": [
                {"name": name, "count": cnt} for name, cnt in bucket_counts.most_common(8)
            ],
        },
        "kev_added": kev_added,
        "high_cves": shown_cves,
        "advisories_and_news": filtered_news,
        "msrc_rollup": {
            "count": len(filtered_msrc),
            "guide_url": "https://msrc.microsoft.com/update-guide/",
            "sample": filtered_msrc[:5],
        },
        "errors": errors,
    }


def format_local_time(iso_utc: str, tz: ZoneInfo, date_only: bool = False) -> str:
    if not iso_utc:
        return "日時不明"
    dt, _ = parse_timestamp(iso_utc, timezone.utc)
    if not dt:
        return iso_utc
    local = dt.astimezone(tz)
    return local.strftime("%Y-%m-%d") if date_only else local.strftime("%Y-%m-%d %H:%M")


def render_markdown(digest: dict[str, Any]) -> str:
    tz = ZoneInfo(digest["window"]["timezone"])
    w = digest["window"]
    st = digest["stats"]
    lines: list[str] = []

    lines.append(f"# セキュリティダイジェスト収集結果（{w['start_local']} 〜 {w['end_local']}）")
    lines.append("")
    lines.append("## 集計サマリー")
    lines.append(
        f"- NVD公開総数: {st['nvd_total_published']}件 / "
        f"高深刻度（CVSS >= {digest['filters']['min_cvss']} または KEV該当）: **{st['high_or_kev_total']}件** "
        f"（Critical: {st['critical_count']}件, High: {st['high_count']}件）"
    )
    lines.append(
        f"- CISA KEV 新規追加: **{st['kev_added_count']}件** / "
        f"GitHub Advisory (Critical/High): {st['ghsa_high_critical_count']}件 / "
        f"公的機関・ベンダー公式情報: {st['official_news_count']}件"
    )
    if st["top_sources_or_vendors"]:
        breakdown = ", ".join(f"{b['name']} ({b['count']}件)" for b in st["top_sources_or_vendors"])
        lines.append(f"- 主な内訳: {breakdown}")
    if digest["filters"]["keywords"]:
        lines.append(f"- キーワード絞り込み: {', '.join(digest['filters']['keywords'])}")
    lines.append("")

    lines.append("## 1. CISA KEV（悪用確認済み脆弱性）新規追加")
    if not digest["kev_added"]:
        lines.append("- 対象期間内の新規追加はありません。")
    else:
        for k in digest["kev_added"]:
            ransom = (
                f" / ランサムウェア悪用: {k['ransomware_use']}"
                if k["ransomware_use"] and k["ransomware_use"] != "Unknown"
                else ""
            )
            lines.append(
                f"- **{k['cve_id']}** — {k['vendor']} {k['product']}: {k['name']} "
                f"（CISA追加日: {k['date_added']}, 対応期限: {k['due_date']}{ransom}）"
            )
            lines.append(f"  - 概要: {k['short_description']}")
            lines.append(f"  - 推奨対応: {k['required_action']}")
            kev_urls = list(dict.fromkeys([*k.get("note_urls", []), k["nvd_url"], k["kev_catalog_url"]]))
            lines.append(f"  - 公式URL: {' | '.join(kev_urls[:4])}")
    lines.append("")

    shown = len(digest["high_cves"])
    total = st["high_or_kev_total"]
    lines.append(f"## 2. 高深刻度CVE（上位 {shown} / 全 {total} 件）")
    if not digest["high_cves"]:
        lines.append("- 条件に一致する高深刻度CVEはありません。")
    else:
        for c in digest["high_cves"]:
            score_txt = (
                f"{c['score']:.1f} {c['severity']} (CVSS v{c['cvss_version']}, {c['cvss_role']})"
                if c["score"] is not None
                else "スコア未付与"
            )
            badges: list[str] = []
            if c["in_kev"]:
                badges.append("CISA KEV（悪用確認済み）")
            if any(a.get("is_cert_alert") for a in c.get("cert_alerts") or []):
                badges.append("公的機関注意喚起あり")
            badge_str = f" [{', '.join(badges)}]" if badges else ""

            targets = c["packages"] or c["products"]
            target_str = f" — 対象: {', '.join(targets[:3])}" if targets else ""
            title_str = f" — {c['title']}" if c["title"] else ""
            pub_str = format_local_time(c["published_utc"], tz)

            lines.append(f"- **{c['id']}** | **{score_str_clean(score_txt)}**{badge_str}{target_str}{title_str}（公開: {pub_str}）")
            body = c["description_ja"] or c["description"]
            if body:
                lines.append(f"  - 概要: {body}")
            if c["patched_versions"]:
                lines.append(f"  - 修正バージョン(GHSA): {', '.join(c['patched_versions'])}")
            urls = list(dict.fromkeys(c["official_urls"] + c["advisory_urls"][:2]))
            lines.append(f"  - 公式URL: {' | '.join(urls[:4])}")
    lines.append("")

    lines.append("## 3. 公的機関・ベンダー公式セキュリティニュース")
    if not digest["advisories_and_news"] and not digest["msrc_rollup"]["count"]:
        lines.append("- 対象期間内の該当フィード更新はありません。")
    else:
        for n in digest["advisories_and_news"]:
            pub_str = format_local_time(n["published_utc"], tz, date_only=n.get("date_only", False))
            cve_note = f"（関連: {', '.join(n['cves'][:4])}）" if n["cves"] else ""
            lines.append(f"- [{pub_str}] **[{n['source_name']}]** {n['title']}{cve_note}")
            if n["summary"]:
                lines.append(f"  - 要旨: {n['summary']}")
            lines.append(f"  - 公式URL: {n['url']}")
        if digest["msrc_rollup"]["count"] > 0:
            mr = digest["msrc_rollup"]
            sample_ids = ", ".join(
                m["cve_id"] or m["title"][:30] for m in mr["sample"]
            )
            lines.append(
                f"- **[MSRC Security Update Guide]** 対象期間内に Microsoft セキュリティ更新 {mr['count']}件 "
                f"（例: {sample_ids}） — 公式一覧: {mr['guide_url']}"
            )
    lines.append("")

    if digest["errors"]:
        lines.append("## 取得エラー・未確認ソース")
        for err in digest["errors"]:
            lines.append(f"- {err['source']}: {err['error']}")
        lines.append("")

    return "\n".join(lines)


def score_str_clean(text: str) -> str:
    return WS_RE.sub(" ", text).strip()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Collect daily high-severity CVEs, CISA KEV additions, and official security advisories."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--date", help="Target calendar date in YYYY-MM-DD (evaluated in --tz).")
    group.add_argument("--hours", type=float, default=24.0, help="Lookback window in hours (default: 24).")
    parser.add_argument("--tz", default="Asia/Tokyo", help="IANA timezone name (default: Asia/Tokyo).")
    parser.add_argument("--min-cvss", type=float, default=7.0, help="Minimum CVSS base score (default: 7.0).")
    parser.add_argument("--top", type=int, default=20, help="Max high-severity CVEs to return (0 for all, default: 20).")
    parser.add_argument(
        "--keyword",
        action="append",
        default=[],
        help="Optional case-insensitive filter keyword (repeatable).",
    )
    parser.add_argument("--timeout", type=int, default=20, help="Per-request HTTP timeout in seconds (default: 20).")
    parser.add_argument("--json", action="store_true", help="Output structured JSON instead of Markdown.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        ZoneInfo(args.tz)
    except Exception as exc:
        print(f"Invalid timezone '{args.tz}': {exc}", file=sys.stderr)
        return 2
    if args.date:
        try:
            date.fromisoformat(args.date)
        except ValueError as exc:
            print(f"Invalid --date '{args.date}' (expected YYYY-MM-DD): {exc}", file=sys.stderr)
            return 2

    digest = build_digest(args)
    if args.json:
        print(json.dumps(digest, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(digest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
