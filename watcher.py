import csv
import hashlib
import html
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, unquote, urljoin, urlparse

import requests
import urllib3

# Suppress SSL warnings for older .gov.in sites with incomplete certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SHEET_CSV_URL = os.environ["SHEET_CSV_URL"].strip()
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

STATE_FILE = "seen_state.json"
MAX_ALERTS_PER_RUN = 25
MAX_WORKERS = 15  # Scans 15 websites simultaneously

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
}


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"seen_keys": [], "hashes": {}}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def send_telegram(msg):
    try:
        res = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": msg,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        if not res.ok:
            print(f"Telegram HTTP {res.status_code}: {res.text[:150]}")
    except Exception as e:
        print(f"Telegram error: {e}")


def normalize_url(raw):
    s = (raw or "").strip()
    if not s:
        return ""
    md = re.search(r"\((https?://[^\s)]+)\)", s, re.I)
    if md:
        s = md.group(1)
    else:
        s = s.strip("[]()\"' ")
    s = s.split("#")[0].strip()
    if not s:
        return ""
    if not re.match(r"^https?://", s, re.I):
        s = "https://" + s.lstrip("/")
    return s if "." in urlparse(s).netloc else ""


def fetch_with_fallback(url):
    urls_to_try = [url]
    if url.lower().startswith("https://"):
        urls_to_try.append("http://" + url[8:])

    for candidate in urls_to_try:
        try:
            r = requests.get(candidate, headers=HEADERS, timeout=18, verify=False)
            if 200 <= r.status_code < 300:
                return True, r.status_code, r.text, r.url
        except Exception:
            continue
    return False, 0, "", url


def looks_like_empty_spa(body, items):
    if not re.search(r"<app-root\b|ng-version=|__NEXT_DATA__|id=[\"'](?:root|app|__next)[\"']", body, re.I):
        return False
    has_notice = any(
        re.search(r"\.(pdf|docx?|xlsx?)(\?|$)|notice|circular|advt|advert|result|recruit|notification|career|vacancy|exam", f"{u} {t}", re.I)
        for t, u in items
    )
    return not has_notice


def extract_links(body, base_url):
    items = []
    seen_urls = set()

    def add(href, title):
        if not href:
            return
        clean_href = html.unescape(href).strip()
        if not clean_href or clean_href.startswith("#") or re.match(r"^(javascript:|mailto:|tel:)", clean_href, re.I):
            return
        full = urljoin(base_url, clean_href)
        if not full.startswith("http") or full in seen_urls:
            return
        if re.search(r"\.(css|js|png|jpg|jpeg|gif|svg|ico|woff2?|ttf|eot)(\?|$)", full, re.I):
            return
        seen_urls.add(full)
        clean_title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(title or ""))).strip()
        if len(clean_title) < 3:
            clean_title = full.split("/")[-1].split("?")[0] or full
        items.append((clean_title[:230], full))

    # 1. RSS / Atom feeds
    for block in re.findall(r"<(?:item|entry)\b[\s\S]*?</(?:item|entry)>", body, re.I):
        t_m = re.search(r"<title[^>]*>([\s\S]*?)</title>", block, re.I)
        l_m = re.search(r"<link[^>]*>([\s\S]*?)</link>", block, re.I) or re.search(
            r'<link[^>]*\bhref\s*=\s*["\']([^"\']+)["\']', block, re.I
        )
        if l_m:
            t_val = re.sub(r"<!\[CDATA\[|\]\]>", "", t_m.group(1) if t_m else "")
            l_val = re.sub(r"<!\[CDATA\[|\]\]>", "", l_m.group(1))
            add(l_val, t_val)
    if items:
        return items

    # 2. JSON API responses
    trimmed = body.strip()
    if trimmed.startswith("{") or trimmed.startswith("["):
        for m in re.finditer(r'"(?:url|file|filePath|pdf|link|attachment|path|documentUrl|href)"\s*:\s*"([^"]+)"', body, re.I):
            path = m.group(1).replace("\\/", "/")
            ctx = body[max(0, m.start() - 250) : min(len(body), m.end() + 250)]
            t_m = re.search(r'"(?:title|headline|subject|name|description|noticeTitle)"\s*:\s*"([^"]{4,200})"', ctx, re.I)
            add(path, t_m.group(1) if t_m else "Official Notice")
        if items:
            return items

    # 3. HTML <a href> links
    for m in re.finditer(r'<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))[^>]*>([\s\S]*?)</a>', body, re.I):
        href = m.group(1) or m.group(2) or m.group(3) or ""
        inner = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(m.group(4) or ""))).strip()
        if not inner or re.match(r"^(click\s*here|download|view|read\s*more|link|pdf|open)$", inner, re.I):
            before = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(body[max(0, m.start() - 180) : m.start()]))).strip()
            if len(before) > 5:
                inner = f"{before[-140:]} ({inner})" if inner else before[-140:]
        add(href, inner)

    # 4. Embedded <iframe> and JS window.open()
    for m in re.finditer(r'<(?:i?frame)\b[^>]*?\bsrc\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))', body, re.I):
        add(m.group(1) or m.group(2) or m.group(3), "Embedded Notice Frame")
    for m in re.finditer(r"(?:window\.open|location\.href)\s*\(?\s*['\"]([^'\"]+)['\"]", body, re.I):
        add(m.group(1), "Notice Document")

    return items


def check_board(row):
    name = (row.get("Board Name") or "").strip()
    url = normalize_url(row.get("URL") or "")
    active = str(row.get("Active") or "").strip().upper() == "TRUE"
    raw_kw = row.get("Keywords") or row.get("Keywords (Optional)") or ""
    tokens = [k.strip().lower() for k in raw_kw.split(",") if k.strip()]
    links_only = "links_only" in tokens
    keywords = [k for k in tokens if k != "links_only"]

    if not active or not url:
        return None

    ok, code, body, final_url = fetch_with_fallback(url)
    base_url = final_url
    if "url=" in url:
        m = re.search(r"[?&]url=([^&]+)", url, re.I)
        if m:
            base_url = unquote(m.group(1))

    items = extract_links(body, base_url) if ok else []
    used_rss = False
    is_already_rss = bool(re.search(r"news\.google\.com/rss|\.xml(\?|$)|/rss|/feed", url, re.I))
    spa_empty = ok and looks_like_empty_spa(body, items)

    if (not ok or not items or spa_empty) and not is_already_rss:
        domain = urlparse(base_url).netloc.removeprefix("www.")
        if domain:
            rss_url = f"https://news.google.com/rss/search?q=site:{quote(domain)}&hl=en-IN&gl=IN&ceid=IN:en"
            r_ok, _, r_body, _ = fetch_with_fallback(rss_url)
            if r_ok:
                r_items = extract_links(r_body, rss_url)
                if r_items:
                    ok, body, items, used_rss = True, r_body, r_items, True

    if not ok and not items:
        return {"name": name, "status": "FAILED", "items": [], "hash": "", "used_rss": False, "links_only": True, "base_url": base_url, "snippet": ""}

    if keywords:
        items = [(t, u) for t, u in items if any(k in f"{t} {u}".lower() for k in keywords)]

    clean_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(re.sub(r"<(script|style)\b[\s\S]*?</\1>", " ", body, flags=re.I)))).strip()
    text_hash = hashlib.md5(clean_text.encode("utf-8", "ignore")).hexdigest()

    return {
        "name": name,
        "status": "OK",
        "items": items,
        "hash": text_hash,
        "used_rss": used_rss,
        "links_only": links_only or used_rss or spa_empty,
        "base_url": base_url,
        "snippet": clean_text[:260],
    }


def main():
    state = load_state()
    seen_set = set(state.get("seen_keys", []))
    hashes = state.get("hashes", {})

    csv_res = requests.get(SHEET_CSV_URL, timeout=20)
    csv_res.raise_for_status()
    rows = list(csv.DictReader(io.StringIO(csv_res.text)))

    alerts_sent = 0
    seeded_boards = 0
    failed_boards = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [pool.submit(check_board, row) for row in rows]
        for fut in as_completed(futures):
            res = fut.result()
            if not res:
                continue
            name = res["name"]
            if res["status"] != "OK":
                failed_boards.append(name)
                continue

            is_first_run = name not in hashes
            if is_first_run:
                seeded_boards += 1

            new_links = 0
            for title, link in res["items"]:
                key = f"{name}||{link}"
                if key not in seen_set:
                    seen_set.add(key)
                    new_links += 1
                    if not is_first_run and alerts_sent < MAX_ALERTS_PER_RUN:
                        tag = " (Web Feed)" if res["used_rss"] else ""
                        msg = (
                            f"<b>NEW NOTICE: {html.escape(name + tag)}</b>\n\n"
                            f"{html.escape(title)}\n\n"
                            f'<a href="{link}">Open Official Link / PDF</a>'
                        )
                        send_telegram(msg)
                        alerts_sent += 1
                        time.sleep(0.35)

            if (
                not is_first_run
                and not res["links_only"]
                and res["items"]
                and hashes.get(name) != res["hash"]
                and new_links == 0
                and alerts_sent < MAX_ALERTS_PER_RUN
            ):
                msg = (
                    f"<b>PAGE UPDATED: {html.escape(name)}</b>\n"
                    f"<i>Notice text or date updated on page</i>\n\n"
                    f"{html.escape(res['snippet'])}...\n\n"
                    f'<a href="{res["base_url"]}">Check Official Board</a>'
                )
                send_telegram(msg)
                alerts_sent += 1
                time.sleep(0.35)

            hashes[name] = res["hash"]

    state["seen_keys"] = list(seen_set)[-25000:]
    state["hashes"] = hashes
    save_state(state)

    print(f"Scan finished | Seeded new boards: {seeded_boards} | Alerts sent: {alerts_sent} | Unreachable: {len(failed_boards)}")
    if failed_boards:
        print("Unreachable boards:", ", ".join(failed_boards))


if __name__ == "__main__":
    main()
