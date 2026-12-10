#!/usr/bin/env python3
"""Fetch daily high-severity CVEs, CISA KEV additions, and official security news for SaaS engineers."""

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

NVD_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
GHSA_URL = "https://api.github.com/advisories"
REF_RANK = {"Vendor Advisory": 0, "US Government Resource": 1, "Patch": 2, "Mitigation": 3, "Release Notes": 4}

# (kind, source_name, url, is_cert_alert, default_tz_name)
XML_FEEDS: list[tuple[str, str, str, bool, str | None]] = [
    ("aws", "AWS Security Bulletins", "https://aws.amazon.com/security/security-bulletins/rss/feed/", True, None),
    ("gcp", "Google Cloud Security Bulletins", "https://cloud.google.com/feeds/google-cloud-security-bulletins.xml", True, None),
    ("chrome", "Google Chrome Releases", "https://chromereleases.googleblog.com/feeds/posts/default", False, None),
    ("jpcert", "JPCERT/CC 注意喚起・Weekly Report", "https://www.jpcert.or.jp/rss/jpcert.rdf", True, "Asia/Tokyo"),
    ("jpcert_blog", "JPCERT/CC Eyes 公式ブログ", "https://blogs.jpcert.or.jp/ja/atom.xml", False, None),
    ("ipa", "IPA 重要なセキュリティ情報", "https://www.ipa.go.jp/security/rss/alert.rdf", True, "Asia/Tokyo"),
    ("jvn", "JVN 脆弱性対策情報", "https://jvn.jp/rss/jvn.rdf", False, "Asia/Tokyo"),
    ("cisa", "CISA Cybersecurity Advisories", "https://www.cisa.gov/cybersecurity-advisories/all.xml", True, None),
]

NOISE_CNA_SUBSTR = (
    "wordfence", "wpscan", "patchstack", "vuldb.com", "ics-cert", "nozominetworks",
    "siemens", "schneider", "rockwell", "mitsubishielectric", "hikvision", "dahua",
    "security@android.com", "qualcomm", "mediatek", "unisoc",
)
_WB_L = r"(?<![A-Za-z0-9_])"
_WB_R = r"(?![A-Za-z0-9_])"
NOISE_RE = re.compile(
    _WB_L
    + r"(?:wordpress|woocommerce|elementor|joomla|moodle|drupal\s+module|"
    r"plc|scada|modbus|profinet|bacnet|icsa-\d|icsma-\d|industrial\s+control|"
    r"d-link|tenda|totolink|tp-link|netgear|hikvision|dahua|qnap|synology\s+router|"
    r"sourcecodester|code-projects|phpgurukul|campcodes|"
    r"keyence|kv\s+studio|vt\s+studio|melsec|powercms|"
    r"adobe\s+(?:acrobat|reader|photoshop|illustrator|indesign|premiere|after\s+effects)|"
    r"laserjet|inkjet|printer\s+firmware|smart\s+tv|ip\s+camera)"
    + _WB_R
    + r"|キーエンス|PowerCMS|タブレットのAndroid|制御システム|産業用",
    re.IGNORECASE,
)

SAAS_ECOSYSTEMS = {"npm", "pip", "go", "rust", "rubygems", "maven", "composer", "nuget", "actions"}
SAAS_RE = re.compile(
    _WB_L
    + r"(?:aws|amazon\s+web\s+services|google\s+cloud|gcp|azure|cloudflare|vercel|netlify|fastly|supabase|datadog|okta|auth0|stripe|"
    r"linux\s+kernel|ubuntu|debian|alpine|red\s*hat|rhel|docker|containerd|runc|podman|buildkit|kubernetes|k8s|helm|istio|envoy|cilium|argocd|argo\s+cd|harbor|terraform|opentofu|ansible|pulumi|vault|consul|"
    r"nginx|apache\s+http|httpd|tomcat|jetty|netty|caddy|traefik|haproxy|varnish|unbound|coredns|bind\s*9|"
    r"openssl|boringssl|libressl|rustls|gnutls|openssh|libssh|curl|libcurl|glibc|musl|libxml2|libwebp|imagemagick|ffmpeg|git|sudo|systemd|"
    r"node\.?js|v8|deno|bun|npm|pnpm|yarn|typescript|react|next\.?js|nuxt|vue|svelte|astro|vite|webpack|express|fastify|nestjs|hono|"
    r"python|cpython|pypi|django|flask|fastapi|uvicorn|gunicorn|pydantic|celery|jinja2|"
    r"golang|go\s+stdlib|rust|cargo|tokio|hyper|axum|ruby|rails|rubygems|puma|sidekiq|"
    r"openjdk|java\s+se|jdk|spring\s+(?:boot|framework|security|cloud)|kotlin|gradle|maven|"
    r"laravel|symfony|composer|asp\.net|\.net\s+(?:core|framework|runtime)|"
    r"graphql|apollo|grpc|protobuf|prisma|typeorm|sequelize|hibernate|"
    r"postgresql|postgres|mysql|mariadb|sqlite|redis|valkey|memcached|mongodb|elasticsearch|opensearch|clickhouse|kafka|rabbitmq|nats|pgbouncer|"
    r"github|gitlab|bitbucket|circleci|jenkins|buildkite|keycloak|oauth|openid|oidc|saml|jwt|webauthn|passkey|"
    r"vscode|visual\s+studio\s+code|cursor|jetbrains|claude|anthropic|openai|langchain|llamaindex|vllm|ollama|mcp|model\s+context\s+protocol|sandbox\s+escape|"
    r"google\s+chrome|chromium|webkit|safari|firefox|macos)"
    + _WB_R,
    re.IGNORECASE,
)
SAAS_NEWS_RE = re.compile(
    r"サプライチェーン|supply\s+chain|不正アクセス|認証情報|credential|api\s*key|token|悪用|ランサムウェア|ゼロデイ|zero-day|AI悪用|AIリソース|クラウド|脆弱性悪用",
    re.IGNORECASE,
)


def is_saas_relevant(text: str, source: str = "", ecosystems: list[str] | None = None, is_news: bool = False) -> bool:
    src_low = source.lower()
    if any(n in src_low for n in NOISE_CNA_SUBSTR) or NOISE_RE.search(text):
        return False
    if ecosystems and any(e.lower() in SAAS_ECOSYSTEMS for e in ecosystems):
        return True
    if SAAS_RE.search(text):
        return True
    return bool(is_news and SAAS_NEWS_RE.search(text))


def clean(raw: str | None, limit: int = 340) -> str:
    if not raw:
        return ""
    txt = WS_RE.sub(" ", TAG_RE.sub(" ", html.unescape(raw))).strip()
    return (txt[: limit - 1].rstrip() + "…") if limit and len(txt) > limit else txt


def find_cves(text: str | None) -> list[str]:
    return list(dict.fromkeys(m.upper() for m in CVE_RE.findall(text or "")))


def sev_label(score: float) -> str:
    return "CRITICAL" if score >= 9.0 else "HIGH" if score >= 7.0 else "MEDIUM" if score >= 4.0 else "LOW"


def http_get(url: str, timeout: int = 20, headers: dict[str, str] | None = None, retries: int = 1) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*", **(headers or {})})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.8 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"Unreachable: {url}")


def parse_ts(raw: str | None, default_tz: ZoneInfo | timezone = timezone.utc) -> tuple[datetime | None, bool]:
    text = (raw or "").strip()
    if not text:
        return None, False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return datetime.combine(date.fromisoformat(text), dtime(0, 0), tzinfo=default_tz).astimezone(timezone.utc), True
    iso = re.sub(
        r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})([+-]\d{2}:?\d{2})$",
        r"\1:00\2",
        text.removesuffix("Z") + ("+00:00" if text.endswith("Z") else ""),
    )
    try:
        dt = datetime.fromisoformat(iso)
        dt = dt if dt.tzinfo else dt.replace(tzinfo=default_tz)
        return dt.astimezone(timezone.utc), ("T00:00:00" in text and dt.time() == dtime(0, 0))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(text)
        return (dt if dt.tzinfo else dt.replace(tzinfo=default_tz)).astimezone(timezone.utc), False
    except (TypeError, ValueError):
        return None, False


def in_window(dt_utc: datetime | None, date_only: bool, start_utc: datetime, end_utc: datetime, tz: ZoneInfo | timezone = timezone.utc) -> bool:
    if dt_utc is None:
        return False
    if not date_only:
        return start_utc <= dt_utc <= end_utc
    d = dt_utc.astimezone(tz).date()
    d0 = datetime.combine(d, dtime(0, 0), tzinfo=tz).astimezone(timezone.utc)
    d1 = datetime.combine(d, dtime(23, 59, 59, 999999), tzinfo=tz).astimezone(timezone.utc)
    return d0 <= end_utc and d1 >= start_utc


def fetch_nvd(start_utc: datetime, end_utc: datetime, timeout: int) -> tuple[int, list[dict[str, Any]]]:
    hdrs = {"apiKey": k} if (k := os.environ.get("NVD_API_KEY", "").strip()) else {}
    p_start = max(start_utc, end_utc - timedelta(days=119)).strftime("%Y-%m-%dT%H:%M:%S.000")
    p_end = end_utc.strftime("%Y-%m-%dT%H:%M:%S.000")
    items: list[dict[str, Any]] = []
    idx, total = 0, 0

    for _ in range(5):
        qs = urllib.parse.urlencode({"pubStartDate": p_start, "pubEndDate": p_end, "resultsPerPage": 2000, "startIndex": idx})
        payload = json.loads(http_get(f"{NVD_URL}?{qs}", timeout=max(timeout, 25), headers=hdrs, retries=2))
        total = int(payload.get("totalResults") or 0)
        vulns = payload.get("vulnerabilities") or []
        if not vulns:
            break
        for w in vulns:
            cve = w.get("cve") or {}
            cid = (cve.get("id") or "").upper()
            if not cid or cve.get("vulnStatus") == "Rejected":
                continue
            metrics = cve.get("metrics") or {}
            has_v34 = any(metrics.get(k) for k in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30"))
            cands = []
            for mkey, ver, vrank in (("cvssMetricV40", "4.0", 4), ("cvssMetricV31", "3.1", 3), ("cvssMetricV30", "3.0", 2), ("cvssMetricV2", "2.0", 1)):
                if has_v34 and mkey == "cvssMetricV2":
                    continue
                for m in metrics.get(mkey) or []:
                    cd = m.get("cvssData") or {}
                    if cd.get("baseScore") is None:
                        continue
                    sc, src = float(cd["baseScore"]), m.get("source") or ""
                    is_nvd = src == "nvd@nist.gov" or (m.get("type") == "Primary" and "nist.gov" in src)
                    cands.append((
                        (sc, 1 if is_nvd else 0, 1 if m.get("type") == "Primary" else 0, vrank),
                        {
                            "score": sc,
                            "severity": (cd.get("baseSeverity") or m.get("baseSeverity") or sev_label(sc)).upper(),
                            "version": ver,
                            "role": "NVD" if is_nvd else f"CNA/ADP ({src})" if src else "CNA/ADP",
                            "vector": cd.get("vectorString") or "",
                        },
                    ))
            best = max(cands, key=lambda x: x[0])[1] if cands else None
            descs = cve.get("descriptions") or []
            desc = next((d.get("value") for d in descs if d.get("lang") == "en"), descs[0].get("value") if descs else "")

            prods: list[str] = []
            for cfg in cve.get("configurations") or []:
                for node in cfg.get("nodes") or []:
                    for cm in node.get("cpeMatch") or []:
                        parts = (cm.get("criteria") or "").split(":")
                        if cm.get("vulnerable", True) and len(parts) >= 5 and parts[0] == "cpe":
                            v, p = parts[3].replace("_", " ").strip(), parts[4].replace("_", " ").strip()
                            if v not in ("", "*") and p not in ("", "*"):
                                lbl = p if v.lower() == p.lower() else f"{v} {p}"
                                if lbl not in prods:
                                    prods.append(lbl)

            refs = sorted(
                {
                    r["url"].strip(): min((REF_RANK.get(t, 99) for t in (r.get("tags") or [])), default=99)
                    for r in (cve.get("references") or [])
                    if (r.get("url") or "").strip()
                }.items(),
                key=lambda kv: kv[1],
            )
            pub_dt, _ = parse_ts(cve.get("published"), timezone.utc)
            items.append({
                "id": cid,
                "published_utc": pub_dt.isoformat() if pub_dt else "",
                "source": cve.get("sourceIdentifier") or "",
                "cvss": best,
                "description": clean(desc, 400),
                "targets": prods[:4],
                "urls": [f"https://nvd.nist.gov/vuln/detail/{cid}", f"https://www.cve.org/CVERecord?id={cid}", *[u for u, _ in refs[:3]]],
                "in_kev": bool(cve.get("cisaExploitAdd")),
            })
        idx += len(vulns)
        if idx >= total:
            break
    return total, items


def fetch_kev(start_utc: datetime, end_utc: datetime, timeout: int) -> tuple[set[str], list[dict[str, Any]]]:
    payload = json.loads(http_get(KEV_URL, timeout=timeout))
    est = ZoneInfo("America/New_York")
    all_ids: set[str] = set()
    added: list[dict[str, Any]] = []
    for v in payload.get("vulnerabilities") or []:
        cid = (v.get("cveID") or "").upper()
        if not cid:
            continue
        all_ids.add(cid)
        d_add = (v.get("dateAdded") or "").strip()
        dt_utc, d_only = parse_ts(d_add, est)
        if in_window(dt_utc, d_only, start_utc, end_utc, est):
            note_urls = list(dict.fromkeys(u.rstrip(".,;") for u in URL_RE.findall(v.get("notes") or "")))
            added.append({
                "cve_id": cid,
                "product": f"{(v.get('vendorProject') or '').strip()} {(v.get('product') or '').strip()}".strip(),
                "name": (v.get("vulnerabilityName") or "").strip(),
                "date_added": d_add,
                "due_date": (v.get("dueDate") or "").strip(),
                "ransomware": (v.get("knownRansomwareCampaignUse") or "").strip(),
                "description": clean(v.get("shortDescription"), 340),
                "action": clean(v.get("requiredAction"), 220),
                "urls": list(dict.fromkeys([*note_urls, f"https://nvd.nist.gov/vuln/detail/{cid}", "https://www.cisa.gov/known-exploited-vulnerabilities-catalog"]))[:4],
            })
    added.sort(key=lambda x: (x["date_added"], x["cve_id"]), reverse=True)
    return all_ids, added


def fetch_ghsa(start_utc: datetime, end_utc: datetime, timeout: int) -> list[dict[str, Any]]:
    hdrs = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if tok := os.environ.get("GITHUB_TOKEN", "").strip():
        hdrs["Authorization"] = f"Bearer {tok}"
    since = (start_utc - timedelta(days=1)).strftime("%Y-%m-%d")
    out: dict[str, dict[str, Any]] = {}
    for sev in ("critical", "high"):
        qs = urllib.parse.urlencode({"type": "reviewed", "severity": sev, "published": f">={since}", "per_page": 100})
        for adv in json.loads(http_get(f"{GHSA_URL}?{qs}", timeout=timeout, headers=hdrs)):
            gid = adv.get("ghsa_id") or ""
            pub_dt, _ = parse_ts(adv.get("published_at"), timezone.utc)
            if not gid or adv.get("withdrawn_at") or not pub_dt or not (start_utc <= pub_dt <= end_utc):
                continue
            c_obj, c_sev = adv.get("cvss") or {}, adv.get("cvss_severities") or {}
            v4, v3 = c_sev.get("cvss_v4") or {}, c_sev.get("cvss_v3") or {}
            sc, vec, ver = c_obj.get("score"), c_obj.get("vector_string") or "", ""
            if not sc and v4.get("score"):
                sc, vec, ver = v4["score"], v4.get("vector_string") or "", "4.0"
            elif not sc and v3.get("score"):
                sc, vec, ver = v3["score"], v3.get("vector_string") or "", "3.1"
            else:
                ver = "3.1" if vec.startswith("CVSS:3.1") else "3.0" if vec.startswith("CVSS:3.0") else "GHSA"
            sc_f = float(sc) if sc else (9.0 if sev == "critical" else 7.5)
            pkgs, ecos, patched = [], [], []
            for vu in adv.get("vulnerabilities") or []:
                pk = vu.get("package") or {}
                eco, nm, fp = (pk.get("ecosystem") or "").strip(), (pk.get("name") or "").strip(), (vu.get("first_patched_version") or "").strip()
                if eco and eco not in ecos:
                    ecos.append(eco)
                if nm and (lbl := f"{eco}:{nm}" if eco else nm) not in pkgs:
                    pkgs.append(lbl)
                if fp and fp not in patched:
                    patched.append(fp)
            cid = (adv.get("cve_id") or "").upper() or None
            hurl = adv.get("html_url") or f"https://github.com/advisories/{gid}"
            out[gid] = {
                "id": cid or gid,
                "published_utc": pub_dt.isoformat(),
                "source": "GHSA",
                "title": clean(adv.get("summary"), 220),
                "description": clean(adv.get("description") or adv.get("summary"), 340),
                "cvss": {"score": sc_f, "severity": (adv.get("severity") or sev).upper(), "version": ver, "role": "GHSA", "vector": vec},
                "targets": pkgs[:4],
                "ecosystems": ecos,
                "patched": patched[:4],
                "urls": [hurl, *([f"https://nvd.nist.gov/vuln/detail/{cid}"] if cid else []), *[r for r in (adv.get("references") or []) if isinstance(r, str)][:2]],
            }
    return list(out.values())


def fetch_xml_feed(spec: tuple[str, str, str, bool, str | None], start_utc: datetime, end_utc: datetime, timeout: int) -> list[dict[str, Any]]:
    kind, name, url, is_cert, tz_name = spec
    tz = ZoneInfo(tz_name) if tz_name else timezone.utc
    root = ET.fromstring(http_get(url, timeout=timeout).decode("utf-8-sig", errors="replace"))
    out: list[dict[str, Any]] = []

    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        title = link = summary = pub = upd = ""
        for c in el:
            t, txt = c.tag.rsplit("}", 1)[-1], (c.text or "").strip()
            if t == "title" and not title:
                title = txt
            elif t == "link":
                cand = (c.attrib.get("href") or "").strip() or txt
                if cand and (not link or c.attrib.get("rel", "alternate") == "alternate"):
                    link = urllib.parse.urljoin(url, cand).replace("http://chromereleases.googleblog.com/", "https://chromereleases.googleblog.com/")
            elif t in ("description", "summary", "content") and (not summary or t != "content"):
                summary = txt
            elif t in ("issued", "pubDate", "published", "date") and (not pub or t == "issued"):
                pub = txt
            elif t in ("updated", "modified") and not upd:
                upd = txt

        dt_utc, d_only = parse_ts(pub or upd, tz)
        if tz_name and dt_utc and dt_utc.astimezone(tz).time() == dtime(0, 0):
            d_only = True
        if not in_window(dt_utc, d_only, start_utc, end_utc, tz):
            continue

        raw_full = f"{clean(title, 0)} {clean(summary, 0)}"
        cves = find_cves(raw_full)
        t_clean, s_clean = clean(title, 220), clean(summary, 300)
        if kind == "chrome" and not cves and not any(w in raw_full.lower() for w in ("security", "vulnerability")):
            continue
        out.append({
            "kind": kind,
            "source_name": name,
            "is_cert_alert": is_cert,
            "title": t_clean,
            "summary": s_clean,
            "url": link,
            "published_utc": dt_utc.isoformat() if dt_utc else "",
            "date_only": d_only,
            "cves": cves,
        })
    return out


def upsert_cve(store: dict[str, dict[str, Any]], key: str, **kw: Any) -> None:
    rec = store.setdefault(key, {
        "id": key, "published_utc": "", "source": "", "cvss": None, "title": "",
        "description": "", "targets": [], "ecosystems": [], "patched": [], "urls": [], "in_kev": False,
    })
    for field in ("published_utc", "source", "title", "description"):
        if kw.get(field) and not rec[field]:
            rec[field] = kw[field]
    if (nc := kw.get("cvss")) and (rec["cvss"] is None or nc["score"] > rec["cvss"]["score"]):
        rec["cvss"] = nc
    for lfield in ("targets", "ecosystems", "patched"):
        for val in kw.get(lfield) or []:
            if val and val not in rec[lfield]:
                rec[lfield].append(val)
    if kw.get("prepend_urls"):
        rec["urls"] = list(dict.fromkeys([*kw["prepend_urls"], *rec["urls"]]))
    for u in kw.get("urls") or []:
        if u and u not in rec["urls"]:
            rec["urls"].append(u)
    rec["in_kev"] = rec["in_kev"] or bool(kw.get("in_kev"))


def bucket_name(rec: dict[str, Any]) -> str:
    if rec["ecosystems"]:
        return "/".join(rec["ecosystems"][:2])
    if rec["targets"]:
        return rec["targets"][0].split()[0]
    if "@" in (src := rec["source"].lower()):
        parts = src.split("@", 1)[1].split(".")
        if len(parts) >= 2:
            return parts[-2]
    m = re.match(r"^(?:In\s+)?([A-Z][A-Za-z0-9._+-]+)", rec["description"])
    return m.group(1) if m else "Other"


def build_digest(args: argparse.Namespace) -> dict[str, Any]:
    tz = ZoneInfo(args.tz)
    now = datetime.now(timezone.utc)
    if args.date:
        d = date.fromisoformat(args.date)
        s_loc = datetime.combine(d, dtime(0, 0), tzinfo=tz)
        e_loc = min(datetime.combine(d, dtime(23, 59, 59), tzinfo=tz), now.astimezone(tz)) if d == now.astimezone(tz).date() else datetime.combine(d, dtime(23, 59, 59), tzinfo=tz)
        start_utc, end_utc = s_loc.astimezone(timezone.utc), e_loc.astimezone(timezone.utc)
    else:
        start_utc, end_utc = now - timedelta(hours=args.hours), now

    nvd_total, nvd_items, ghsa_items, news_items, errors = 0, [], [], [], []
    kev_all: set[str] = set()
    kev_added: list[dict[str, Any]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs: dict[concurrent.futures.Future[Any], str] = {
            pool.submit(fetch_nvd, start_utc, end_utc, args.timeout): "NVD API 2.0",
            pool.submit(fetch_kev, start_utc, end_utc, args.timeout): "CISA KEV",
            pool.submit(fetch_ghsa, start_utc, end_utc, args.timeout): "GitHub Security Advisories",
            **{pool.submit(fetch_xml_feed, s, start_utc, end_utc, args.timeout): s[1] for s in XML_FEEDS},
        }
        for fut, label in futs.items():
            try:
                res = fut.result()
                if label == "NVD API 2.0":
                    nvd_total, nvd_items = res
                elif label == "CISA KEV":
                    kev_all, kev_added = res
                elif label == "GitHub Security Advisories":
                    ghsa_items = res
                else:
                    news_items.extend(res)
            except Exception as exc:
                errors.append({"source": label, "error": str(exc)})

    cert_cves = {cid for n in news_items if n["is_cert_alert"] for cid in n["cves"]}
    cves: dict[str, dict[str, Any]] = {}

    for it in nvd_items:
        upsert_cve(cves, it["id"], published_utc=it["published_utc"], source=it["source"], cvss=it["cvss"], description=it["description"], targets=it["targets"], urls=it["urls"], in_kev=it["in_kev"] or it["id"] in kev_all)
    for adv in ghsa_items:
        upsert_cve(cves, adv["id"], published_utc=adv["published_utc"], source=adv["source"], cvss=adv["cvss"], title=adv["title"], description=adv["description"], targets=adv["targets"], ecosystems=adv["ecosystems"], patched=adv["patched"], prepend_urls=adv["urls"][:1], urls=adv["urls"][1:], in_kev=adv["id"] in kev_all)

    def match_kw(text: str) -> bool:
        return not args.keyword or any(k.lower() in text.lower() for k in args.keyword)

    all_high_count = 0
    high_cves: list[dict[str, Any]] = []
    for r in cves.values():
        if not ((r["cvss"] and r["cvss"]["score"] >= args.min_cvss) or r["in_kev"]):
            continue
        all_high_count += 1
        blob = f"{r['id']} {r['title']} {r['description']} {' '.join(r['targets'])} {' '.join(r['ecosystems'])}"
        if not args.all and not is_saas_relevant(blob, r["source"], r["ecosystems"]):
            continue
        if match_kw(f"{blob} {r['source']}"):
            high_cves.append({**r, "has_cert_alert": r["id"] in cert_cves})

    high_cves.sort(
        key=lambda r: (
            r["in_kev"],
            r["has_cert_alert"],
            bool(r["ecosystems"]),
            r["cvss"]["score"] if r["cvss"] else -1.0,
            "AV:N" in (r["cvss"]["vector"] if r["cvss"] else "") and "PR:N" in (r["cvss"]["vector"] if r["cvss"] else ""),
            r["published_utc"],
        ),
        reverse=True,
    )

    if args.top <= 0 or args.keyword:
        shown = high_cves if args.top <= 0 else high_cves[: args.top]
    else:
        pri, defer, seen = [], [], Counter()
        for r in high_cves:
            tkey = (r["targets"][0] if r["targets"] else bucket_name(r)).lower()
            if r["in_kev"] or r["has_cert_alert"] or tkey == "other" or seen[tkey] < 2:
                seen[tkey] += 0 if (r["in_kev"] or r["has_cert_alert"]) else 1
                pri.append(r)
            else:
                defer.append(r)
        shown = (pri + defer)[: args.top]

    kev_f = [
        k for k in kev_added
        if (args.all or is_saas_relevant(f"{k['product']} {k['name']} {k['description']}"))
        and match_kw(f"{k['cve_id']} {k['product']} {k['name']} {k['description']}")
    ]
    always_keep_news = {"aws", "gcp", "chrome", "jpcert_blog"}
    news_f = sorted(
        [
            n for n in news_items
            if (args.all or (n["kind"] in always_keep_news and not NOISE_RE.search(f"{n['title']} {n['summary']}")) or is_saas_relevant(f"{n['title']} {n['summary']}", is_news=True))
            and match_kw(f"{n['source_name']} {n['title']} {n['summary']} {' '.join(n['cves'])}")
        ],
        key=lambda x: (x["is_cert_alert"], x["published_utc"]),
        reverse=True,
    )
    buckets = Counter(bucket_name(c) for c in high_cves)

    return {
        "window": {
            "timezone": args.tz,
            "start_local": start_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z"),
            "end_local": end_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z"),
        },
        "scope": "all" if args.all else "saas",
        "min_cvss": args.min_cvss,
        "keywords": args.keyword,
        "stats": {
            "nvd_total": nvd_total,
            "global_high_total": all_high_count,
            "saas_high_total": len(high_cves),
            "critical": sum(1 for c in high_cves if c["cvss"] and c["cvss"]["score"] >= 9.0),
            "high": sum(1 for c in high_cves if c["cvss"] and 7.0 <= c["cvss"]["score"] < 9.0),
            "kev_added": len(kev_f),
            "news": len(news_f),
            "breakdown": [{"name": k, "count": v} for k, v in buckets.most_common(8)],
        },
        "kev_added": kev_f,
        "high_cves": shown,
        "news": news_f,
        "errors": errors,
    }


def fmt_time(iso_utc: str, tz: ZoneInfo, date_only: bool = False) -> str:
    dt, _ = parse_ts(iso_utc, timezone.utc)
    return dt.astimezone(tz).strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M") if dt else (iso_utc or "日時不明")


def render_md(d: dict[str, Any]) -> str:
    tz, w, st = ZoneInfo(d["window"]["timezone"]), d["window"], d["stats"]
    scope_lbl = "全領域" if d["scope"] == "all" else "SaaSエンジニア向け抽出"
    out = [
        f"# セキュリティダイジェスト（{w['start_local']} 〜 {w['end_local']} / {scope_lbl}）\n",
        "## 集計サマリー",
        f"- SaaS関連 高深刻度CVE（CVSS >= {d['min_cvss']} または KEV）: **{st['saas_high_total']}件**（Critical: {st['critical']}件, High: {st['high']}件 / 全体 {st['global_high_total']}件中）",
        f"- SaaS関連 CISA KEV 新規追加: **{st['kev_added']}件** / 公式セキュリティ情報: **{st['news']}件**",
    ]
    if st["breakdown"]:
        out.append("- 主な技術領域・出典: " + ", ".join(f"{b['name']} ({b['count']}件)" for b in st["breakdown"]))
    if d["keywords"]:
        out.append(f"- キーワード絞り込み: {', '.join(d['keywords'])}")

    out.append("\n## 1. CISA KEV（悪用確認済み脆弱性）新規追加")
    if not d["kev_added"]:
        out.append("- 対象期間内の該当追加はありません。")
    for k in d["kev_added"]:
        rw = f" / ランサムウェア悪用: {k['ransomware']}" if k["ransomware"] and k["ransomware"] != "Unknown" else ""
        out.extend([
            f"- **{k['cve_id']}** — {k['product']}: {k['name']}（CISA追加日: {k['date_added']}, 対応期限: {k['due_date']}{rw}）",
            f"  - 概要: {k['description']}",
            f"  - 推奨対応: {k['action']}",
            f"  - 公式URL: {' | '.join(k['urls'])}",
        ])

    out.append(f"\n## 2. 高深刻度CVE（上位 {len(d['high_cves'])} / SaaS関連 {st['saas_high_total']} 件）")
    if not d["high_cves"]:
        out.append("- 条件に一致する高深刻度CVEはありません。")
    for c in d["high_cves"]:
        cv = c["cvss"]
        sc_txt = f"{cv['score']:.1f} {cv['severity']} (CVSS v{cv['version']}, {cv['role']})" if cv else "スコア未付与"
        badges = [b for b, ok in (("CISA KEV（悪用確認済み）", c["in_kev"]), ("公式注意喚起あり", c["has_cert_alert"])) if ok]
        b_txt = f" [{', '.join(badges)}]" if badges else ""
        t_txt = f" — 対象: {', '.join(c['targets'][:3])}" if c["targets"] else ""
        ti_txt = f" — {c['title']}" if c["title"] else ""
        out.append(f"- **{c['id']}** | **{sc_txt}**{b_txt}{t_txt}{ti_txt}（公開: {fmt_time(c['published_utc'], tz)}）")
        if c["description"]:
            out.append(f"  - 概要: {c['description']}")
        if c["patched"]:
            out.append(f"  - 修正バージョン: {', '.join(c['patched'])}")
        out.append(f"  - 公式URL: {' | '.join(c['urls'][:4])}")

    out.append("\n## 3. 公的機関・クラウド・ベンダー公式セキュリティニュース")
    if not d["news"]:
        out.append("- 対象期間内の該当ニュースはありません。")
    for n in d["news"]:
        c_note = f"（関連: {', '.join(n['cves'][:4])}）" if n["cves"] else ""
        out.append(f"- [{fmt_time(n['published_utc'], tz, n['date_only'])}] **[{n['source_name']}]** {n['title']}{c_note}")
        if n["summary"]:
            out.append(f"  - 要旨: {n['summary']}")
        out.append(f"  - 公式URL: {n['url']}")

    if d["errors"]:
        out.append("\n## 取得エラー・未確認ソース")
        out.extend(f"- {e['source']}: {e['error']}" for e in d["errors"])
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Collect SaaS-relevant high-severity CVEs, CISA KEV additions, and official security news.")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--date", help="Target calendar date in YYYY-MM-DD (evaluated in --tz).")
    g.add_argument("--hours", type=float, default=24.0, help="Lookback window in hours (default: 24).")
    p.add_argument("--tz", default="Asia/Tokyo", help="IANA timezone name (default: Asia/Tokyo).")
    p.add_argument("--min-cvss", type=float, default=7.0, help="Minimum CVSS base score (default: 7.0).")
    p.add_argument("--top", type=int, default=15, help="Max high-severity CVEs to return (0 for all, default: 15).")
    p.add_argument("--keyword", action="append", default=[], help="Case-insensitive filter keyword (repeatable).")
    p.add_argument("--all", action="store_true", help="Disable SaaS-engineer scope filtering and include all domains.")
    p.add_argument("--timeout", type=int, default=20, help="Per-request HTTP timeout in seconds (default: 20).")
    p.add_argument("--json", action="store_true", help="Output structured JSON instead of Markdown.")
    args = p.parse_args(argv)
    try:
        ZoneInfo(args.tz)
        if args.date:
            date.fromisoformat(args.date)
    except Exception as exc:
        print(f"Invalid argument: {exc}", file=sys.stderr)
        return 2
    digest = build_digest(args)
    print(json.dumps(digest, ensure_ascii=False, indent=2) if args.json else render_md(digest), end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
