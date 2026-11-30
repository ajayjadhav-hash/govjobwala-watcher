import csv
import hashlib
import html
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import (
    parse_qsl,
    quote,
    unquote,
    urlencode,
    urljoin,
    urlparse,
    urlunparse,
)

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ==================== CONFIGURATION ====================
SHEET_CSV_URL = os.environ["SHEET_CSV_URL"].strip()
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

STATE_FILE = "seen_state.json"
MAX_ALERTS_PER_RUN = 25   # Prevents Telegram group flood limits
MAX_WORKERS = 25          # Parallel scan threads for 100+ portals
IST = timezone(timedelta(hours=5, minutes=30))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
}

# ==================== CATEGORY PRIORITY & SYNONYM DICTIONARY ====================
# Priority order: Updates -> Results -> Exams/Admit Cards -> New Vacancies
CATEGORY_RULES = [
    (
        "VACANCY UPDATE / CORRIGENDUM",
        "🔄",
        [
            # Formal update notices
            "corrigendum", "addendum", "errata", "erratum", "amendment",
            "modification", "revised", "revision", "rectification",
            "clarification", "superseded", "supersession", "withdrawn", "withdrawal",
            # Date & schedule modifications
            "extension", "extended", "last date", "date extended", "closing date",
            "re-open", "reopen", "re-opening", "reopening", "postponed",
            "postponement", "deferred", "rescheduled", "re-scheduled",
            "cancelled", "cancellation", "correction window", "edit window",
            "form correction", "change in exam", "venue change",
            "centre change", "center change",
            # Vacancy / eligibility updates
            "additional vacancy", "increase in vacancy", "revised vacancy",
            "tentative vacancy", "final vacancy", "vacancy position",
            "age relaxation", "eligibility criteria", "update regarding",
            "notice regarding", "important notice", "urgent notice",
            "attention candidates", "supplementary notice",
            # Marathi & Hindi update terms
            "shuddhipatrak", "shuddhipatra", "sudharit", "mudatwadh", "mudat vadh",
            "शुद्धीपत्रक", "शुद्धिपत्र", "सुधारित", "मुदतवाढ", "संशोधित",
            "तिथि विस्तार", "स्थगित", "निरस्त", "महत्वपूर्ण सूचना",
        ],
    ),
    (
        "RESULT / ANSWER KEY",
        "📊",
        [
            # Results & stages
            "result", "final result", "written result", "cbt result",
            "prelims result", "mains result", "tier-i result", "tier-ii result",
            "stage-i result", "stage-ii result", "scrutiny result",
            # Selection & merit lists
            "merit list", "final merit", "select list", "selection list",
            "selected candidates", "provisionally selected", "recommended candidates",
            "shortlisted", "shortlist", "provisional list", "final list",
            "waiting list", "waitlist", "reserve list", "empanelled", "panel",
            "allocation list", "allotment list", "joining letter",
            "offer of appointment", "appointment order", "rejected list",
            "ineligible list", "disqualified",
            # Marks, cutoffs & answer keys
            "cut off", "cut-off", "cutoff", "qualifying marks", "score card",
            "scorecard", "marks", "normalized marks", "answer key",
            "provisional answer key", "final answer key", "model answer",
            "response sheet", "question paper", "objection", "challenge answer",
            "representation",
            # Marathi & Hindi result terms
            "nikal", "gunvatta yadi", "nivad yadi", "uttar talika", "pratiksha yadi",
            "निकाल", "गुणवत्ता यादी", "निवड यादी", "उत्तरतालिका", "प्रतीक्षा यादी",
            "परिणाम", "चयन सूची", "मेरिट लिस्ट", "उत्तर कुंजी",
        ],
    ),
    (
        "EXAM / ADMIT CARD",
        "📝",
        [
            # Admit cards & call letters
            "admit card", "e-admit", "e-admit card", "hall ticket",
            "call letter", "interview call", "city intimation", "exam city",
            "intimation slip",
            # Exam dates & calendars
            "exam date", "examination date", "exam schedule", "schedule of exam",
            "time table", "timetable", "exam calendar", "annual calendar",
            "re-exam", "re-examination",
            # Exam tiers & skill/physical stages
            "cbt", "written test", "written examination", "preliminary exam",
            "mains exam", "tier-i", "tier-ii", "stage-i", "stage-ii",
            "skill test", "typing test", "stenography test", "trade test",
            "practical test", "pet/pst", "physical test", "physical efficiency",
            "physical standard", "pst", "pmt", "interview schedule",
            "viva voce", "personality test", "document verification",
            "dv schedule", "dv list", "medical examination", "dme", "rme",
            "syllabus", "exam pattern", "scheme of examination", "mock test",
            "scribe", "biometric",
            # Marathi & Hindi exam terms
            "praveshpatra", "pravesh patra", "pariksha", "velapatrak",
            "प्रवेशपत्र", "परीक्षा", "वेळापत्रक", "मुलाखत", "कागदपत्र पडताळणी",
            "प्रवेश पत्र", "परीक्षा तिथि", "साक्षात्कार", "दस्तावेज सत्यापन",
        ],
    ),
    (
        "NEW VACANCY / ADVT",
        "🆕",
        [
            # Recruitment & advertisement synonyms
            "recruit", "recruitment", "vacancy", "vacancies", "advt",
            "advertisement", "notification", "employment notice",
            "employment news", "cen", "centralised employment", "engagement",
            "empanelment", "walk-in", "walk in", "walk-in-interview",
            "direct recruitment", "special recruitment", "backlog vacancy",
            "deputation", "contractual", "fixed term", "application invited",
            "applications are invited", "online application", "apply online",
            "online registration", "registration opens", "one time registration",
            "otr", "post of", "posts of", "filling up", "fill up",
            "career", "careers", "job opening", "current opening", "induction",
            "selection of", "short service", "permanent commission",
            # Trainee, apprentice & research openings
            "apprentice", "apprenticeship", "act apprentice", "trade apprentice",
            "graduate apprentice", "technician apprentice", "trainee",
            "management trainee", "executive trainee", "graduate engineer trainee",
            "fellowship", "jrf", "srf", "research associate", "project associate",
            "internship", "agniveer", "agnipath",
            # Major Central & State exam names
            "cgl", "chsl", "mts", "cpo", "gd constable", "capf", "cds", "nda",
            "afcat", "inet", "ese", "ies", "ifos", "upsc cms", "civil services",
            "cse", "forest service", "ntpc", "alp", "group d", "group c",
            "group b", "group a", "rpf", "gds", "gramin dak sevak", "norcet",
            "aiims cre", "ugc net", "csir net", "ctet", "tet", "maha tet",
            "mh-set", "mhset", "rajyaseva", "combine exam", "psi", "sti", "aso",
            "talathi", "gramsevak", "arogya sevak", "anganwadi", "patwari",
            "lekhpal", "vdo", "ro/aro", "pcs", "ras", "hcs", "kas", "wbcs",
            "oas", "tahsildar", "naib tehsildar", "upsssc pet",
            # Engineering & technical posts
            "engineer", "junior engineer", "assistant engineer", "executive engineer",
            "sub engineer", "je", "ae", "technical assistant", "technician",
            "foreman", "supervisor", "draughtsman", "surveyor", "fitter",
            "electrician", "welder", "machinist", "turner", "mechanic",
            "wireman", "lineman", "operator", "chemist", "scientist",
            "scientific assistant", "it officer", "programmer",
            # Police, defence & security posts
            "constable", "head constable", "sub inspector",
            "assistant sub inspector", "inspector", "jail warder", "fireman",
            "forest guard", "vanrakshak", "home guard", "rifleman", "tradesman",
            # Administrative, banking, clerical & legal posts
            "officer", "probationary officer", "specialist officer",
            "section officer", "scale i", "scale ii", "grade a", "grade b",
            "assistant", "junior assistant", "senior assistant", "office assistant",
            "clerk", "ldc", "udc", "deo", "data entry operator", "typist",
            "stenographer", "multi tasking", "peon", "attendant", "helper",
            "driver", "safai karamchari", "accountant", "auditor",
            "legal assistant", "law officer", "civil judge", "judicial service",
            "translator", "rajbhasha", "manager", "deputy manager",
            "assistant manager",
            # Teaching & medical posts
            "teacher", "assistant teacher", "tgt", "pgt", "prt", "lecturer",
            "assistant professor", "professor", "principal", "librarian",
            "lab assistant", "lab technician", "nurse", "staff nurse",
            "nursing officer", "anm", "gnm", "cho", "pharmacist",
            "medical officer", "radiographer", "paramedical",
            # Marathi & Hindi vacancy terms
            "bharti", "bharati", "padbharti", "mega bharti", "saral seva",
            "jahirat", "sarkari naukri", "naukri", "भरती", "पदभरती",
            "सरळसेवा", "जाहिरात", "भर्ती", "विज्ञापन", "रिक्तियां",
            "नौकरी", "आवेदन आमंत्रित",
        ],
    ),
]

# Non-recruitment website clutter to block
NOISE_TERMS = [
    "tender", "e-tender", "etender", "quotation", "rfp", "eoi", "auction",
    "procurement", "gem bid", "contact us", "about us", "rti", "right to information",
    "sitemap", "privacy policy", "terms and conditions", "copyright", "disclaimer",
    "screen reader", "skip to main", "photo gallery", "video gallery",
    "annual report", "citizen charter", "feedback", "grievance", "helpdesk",
    "forgot password", "user manual", "browser compatibility", "web information manager",
    "vigilance", "swachh bharat", "accessibility statement",
    "hyperlinking policy", "website policy", "archive policy", "login", "sign in",
    "press note", "budget", "parliament question", "gallery", "who is who",
]

# Automatic synonym expansion when you add custom keywords in Google Sheet Column C
KEYWORD_SYNONYMS = {
    "engineer": ["engineer", "engineering", "engg", "je", "ae", "junior engineer", "assistant engineer", "executive engineer", "sub engineer", "graduate engineer trainee", "trainee engineer"],
    "mechanical": ["mechanical", "mech", "production", "automobile", "thermal", "manufacturing", "industrial engineering", "heat power"],
    "civil": ["civil", "structural", "construction", "highway", "irrigation", "pwd", "wrd", "surveyor"],
    "electrical": ["electrical", "elec", "power", "transco", "genco", "discom", "mahatransco", "mahagenco", "msedcl", "lineman", "wireman"],
    "computer": ["computer", "cs", "it officer", "software", "programmer", "developer", "system analyst", "data entry", "network", "cyber"],
    "electronics": ["electronics", "ece", "entc", "telecommunication", "instrumentation", "signal", "telecom"],
    "diploma": ["diploma", "polytechnic", "technician", "apprentice", "junior engineer", "je", "technical assistant", "sub engineer"],
    "iti": ["iti", "ncvt", "scvt", "trade apprentice", "technician", "fitter", "electrician", "machinist", "welder", "turner", "wireman", "mechanic"],
    "graduate": ["graduate", "degree", "b.tech", "b.e.", "b.sc", "b.com", "b.a.", "any degree", "graduation", "cgl", "ntpc"],
    "10th": ["10th", "matric", "matriculation", "mts", "multi tasking", "gds", "constable", "group d", "peon", "attendant", "helper"],
    "12th": ["12th", "intermediate", "higher secondary", "hsc", "10+2", "chsl", "stenographer", "ldc", "deo", "clerk"],
    "police": ["police", "constable", "head constable", "sub inspector", "psi", "asi", "jail warder", "home guard", "vanrakshak", "forest guard", "fireman"],
    "defence": ["army", "navy", "air force", "agniveer", "agnipath", "coast guard", "bsf", "crpf", "cisf", "itbp", "ssb", "capf", "cds", "nda", "afcat", "rifleman", "tradesman"],
    "bank": ["bank", "banking", "ibps", "sbi", "rbi", "nabard", "sidbi", "sebi", "probationary officer", "clerk", "specialist officer", "scale i", "scale ii", "office assistant"],
    "insurance": ["insurance", "lic", "niacl", "uiic", "nicl", "oicl", "gic", "aao", "ado", "assistant"],
    "railway": ["railway", "railways", "rrb", "rrc", "ntpc", "alp", "technician", "group d", "rpf", "cen", "apprentice"],
    "teacher": ["teacher", "teaching", "tet", "ctet", "maha tet", "mh-set", "ugc net", "tgt", "pgt", "prt", "lecturer", "professor", "assistant professor", "kvs", "nvs", "shikshak"],
    "medical": ["medical", "doctor", "nurse", "staff nurse", "nursing officer", "norcet", "aiims", "esic", "anm", "gnm", "cho", "pharmacist", "lab technician", "radiographer", "paramedical", "arogya sevak"],
    "maharashtra": ["maharashtra", "mpsc", "rajyaseva", "psi", "sti", "aso", "talathi", "gramsevak", "arogya sevak", "vanrakshak", "zp", "zilla parishad", "saral seva", "padbharti", "mahatransco", "mahagenco", "msedcl", "bmc", "pmc", "nmc"],
    "psu": ["psu", "ongc", "ntpc", "iocl", "bhel", "sail", "gail", "pgcil", "coal india", "bel", "drdo", "isro", "barc", "hal", "npcil", "hpcl", "bpcl", "nalco", "mazagon"],
    "judiciary": ["court", "high court", "supreme court", "district court", "civil judge", "judicial", "law officer", "legal assistant", "stenographer", "clerk"],
    "clerk": ["clerk", "clerical", "ldc", "udc", "deo", "data entry operator", "typist", "stenographer", "junior assistant", "office assistant"],
    "accounts": ["accountant", "accounts", "auditor", "audit", "finance", "commerce", "ca", "icwa", "cag", "treasury"],
    "apprentice": ["apprentice", "apprenticeship", "act apprentice", "trade apprentice", "graduate apprentice", "technician apprentice", "nats", "naps"],
}


# ==================== FAST BOUNDARY-SAFE MATCHING ====================

def build_matcher(term):
    """Uses strict letter boundaries for short ASCII acronyms (<=4 chars) to prevent false spam."""
    t = term.lower().strip()
    if t.isascii() and len(t) <= 4 and " " not in t:
        return re.compile(r"(?<![a-z])" + re.escape(t) + r"(?![a-z])")
    return t


COMPILED_CATEGORIES = [
    (cat_name, emoji, [(t, build_matcher(t)) for t in terms])
    for cat_name, emoji, terms in CATEGORY_RULES
]
ALL_COMPILED_TERMS = [pair for _, _, pairs in COMPILED_CATEGORIES for pair in pairs]
COMPILED_NOISE = [(t, build_matcher(t)) for t in NOISE_TERMS]
STRONG_KEEP_MATCHERS = [
    build_matcher(t)
    for t in [
        "recruit", "vacancy", "vacancies", "admit card", "hall ticket",
        "corrigendum", "merit list", "answer key", "advt", "bharti",
        "padbharti", "jahirat", "भरती", "जाहिरात", "भर्ती", "विज्ञापन",
    ]
]


def matches_pattern(matcher, text):
    if isinstance(matcher, str):
        return matcher in text
    return bool(matcher.search(text))


# ==================== UTILITIES & STATE ====================

def now_ist_str():
    return datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("seen_keys", [])
            data.setdefault("link_titles", {})
            data.setdefault("hashes", {})
            data.setdefault("page_lines", {})
            return data
    return {"seen_keys": [], "link_titles": {}, "hashes": {}, "page_lines": {}}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def md5_short(text):
    return hashlib.md5(text.encode("utf-8", "ignore")).hexdigest()[:12]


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


def canonicalize_link(url):
    """Strips volatile tracking/session params so old PDFs never repeat."""
    try:
        p = urlparse(url)
        drop_params = {
            "sid", "sessionid", "phpsessid", "jsessionid", "timestamp",
            "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
            "_", "t", "ts", "rnd", "nocache",
        }
        clean_q = [
            (k, v)
            for k, v in parse_qsl(p.query, keep_blank_values=True)
            if k.lower() not in drop_params
        ]
        return urlunparse((p.scheme.lower(), p.netloc.lower(), p.path, p.params, urlencode(clean_q), ""))
    except Exception:
        return url


def fetch_with_fallback(url):
    urls_to_try = [url]
    if url.lower().startswith("https://"):
        urls_to_try.append("http://" + url[8:])

    for candidate in urls_to_try:
        try:
            r = requests.get(candidate, headers=HEADERS, timeout=18, verify=False)
            if 200 <= r.status_code < 300:
                if not r.encoding or r.encoding.lower() == "iso-8859-1":
                    r.encoding = r.apparent_encoding or "utf-8"
                return True, r.status_code, r.text, r.url
        except Exception:
            continue
    return False, 0, "", url


def looks_like_empty_spa(body, items):
    if not re.search(r"<app-root\b|ng-version=|__NEXT_DATA__|id=[\"'](?:root|app|__next)[\"']", body, re.I):
        return False
    has_notice = any(
        re.search(
            r"\.(pdf|docx?|xlsx?)(\?|$)|notice|circular|advt|advert|result|recruit|notification|career|vacancy|exam",
            f"{full_u} {title}",
            re.I,
        )
        for title, full_u, _ in items
    )
    return not has_notice


# ==================== EXTRACTION & CLASSIFICATION ====================

def extract_links(body, base_url):
    items = []
    seen_canon = set()

    def add(href, title):
        if not href:
            return
        clean_href = html.unescape(href).strip()
        if not clean_href or clean_href.startswith("#") or re.match(r"^(javascript:|mailto:|tel:)", clean_href, re.I):
            return
        full = urljoin(base_url, clean_href)
        if not full.startswith("http"):
            return
        if re.search(r"\.(css|js|png|jpg|jpeg|gif|svg|ico|woff2?|ttf|eot|mp4|mp3)(\?|$)", full, re.I):
            return
        canon = canonicalize_link(full)
        if canon in seen_canon:
            return
        seen_canon.add(canon)

        clean_title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(title or ""))).strip()
        clean_title = re.sub(r"^(new|latest|hot|imp|important)\s*[:\-|!]*\s*", "", clean_title, flags=re.I).strip()
        if len(clean_title) < 4:
            clean_title = unquote(full.split("/")[-1].split("?")[0]).replace("_", " ").replace("-", " ").strip() or full
        items.append((clean_title[:240], full, canon))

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
        for m in re.finditer(
            r'"(?:url|file|filePath|pdf|link|attachment|path|documentUrl|href)"\s*:\s*"([^"]+)"',
            body,
            re.I,
        ):
            path = m.group(1).replace("\\/", "/")
            ctx = body[max(0, m.start() - 260) : min(len(body), m.end() + 260)]
            t_m = re.search(
                r'"(?:title|headline|subject|name|description|noticeTitle)"\s*:\s*"([^"]{4,220})"',
                ctx,
                re.I,
            )
            add(path, t_m.group(1) if t_m else "Official Notice")
        if items:
            return items

    # 3. HTML <a href> with table-row context recovery
    for m in re.finditer(
        r'<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))[^>]*>([\s\S]*?)</a>',
        body,
        re.I,
    ):
        href = m.group(1) or m.group(2) or m.group(3) or ""
        inner = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(m.group(4) or ""))).strip()
        if not inner or re.match(
            r"^(click\s*here|download|view|read\s*more|link|pdf|open|english|hindi|marathi|notification|details|apply)$",
            inner,
            re.I,
        ):
            before = re.sub(
                r"\s+",
                " ",
                re.sub(r"<[^>]+>", " ", html.unescape(body[max(0, m.start() - 240) : m.start()])),
            ).strip()
            if len(before) > 6:
                inner = f"{before[-160:]} ({inner})" if inner else before[-160:]
        add(href, inner)

    # 4. Embedded <iframe> and JS pop-ups
    for m in re.finditer(r'<(?:i?frame)\b[^>]*?\bsrc\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))', body, re.I):
        add(m.group(1) or m.group(2) or m.group(3), "Embedded Notice Frame")
    for m in re.finditer(r"(?:window\.open|location\.href)\s*\(?\s*['\"]([^'\"]+)['\"]", body, re.I):
        add(m.group(1), "Notice Document")

    return items


def expand_custom_keywords(raw_tokens):
    expanded = set()
    for tok in raw_tokens:
        expanded.add(tok)
        for base, syns in KEYWORD_SYNONYMS.items():
            if tok == base or tok in syns:
                expanded.update(syns)
    return [(k, build_matcher(k)) for k in expanded]


def detect_category(hay):
    for cat_name, emoji, pairs in COMPILED_CATEGORIES:
        for raw_term, matcher in pairs:
            if matches_pattern(matcher, hay):
                return cat_name, emoji, raw_term.strip().upper()
    return "OFFICIAL NOTICE", "📢", "RECRUITMENT"


def is_noise_text(hay):
    has_noise = any(matches_pattern(m, hay) for _, m in COMPILED_NOISE)
    if not has_noise:
        return False
    return not any(matches_pattern(m, hay) for m in STRONG_KEEP_MATCHERS)


def classify_link(title, url, custom_matchers, allow_all):
    hay = f"{title} {url}".lower()

    if custom_matchers:
        matched = [raw for raw, m in custom_matchers if matches_pattern(m, hay)]
        if not matched:
            return False, "", "", ""
        cat, emoji, _ = detect_category(hay)
        return True, cat, emoji, f"Keyword: {matched[0].upper()}"

    if is_noise_text(hay):
        return False, "", "", ""

    if allow_all:
        cat, emoji, tag = detect_category(hay)
        return True, cat, emoji, tag

    for cat_name, emoji, pairs in COMPILED_CATEGORIES:
        for raw_term, matcher in pairs:
            if matches_pattern(matcher, hay):
                return True, cat_name, emoji, raw_term.strip().upper()

    if re.search(r"\.(pdf|docx?)(\?|$)", url, re.I) and len(title) >= 14:
        return True, "OFFICIAL PDF NOTICE", "📄", "PDF DOCUMENT"

    return False, "", "", ""


def extract_recruitment_lines(html_body, custom_matchers):
    """Extracts stable, recruitment-relevant visible text lines (ignoring clocks/counters)."""
    cleaned = re.sub(r"<(script|style|noscript|svg|header|footer|nav)\b[\s\S]*?</\1>", "\n", html_body, flags=re.I)
    cleaned = re.sub(r"<(br|p|div|li|tr|h[1-6]|td|th)\b[^>]*>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", html.unescape(cleaned))

    lines = []
    seen = set()
    for raw_line in cleaned.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if len(line) < 22 or len(line) > 260:
            continue
        low = line.lower()

        if re.search(
            r"visitor|hits|last updated|current time|today is|copyright|all rights reserved|screen reader|skip to|font size|follow us",
            low,
        ):
            continue
        if re.match(r"^[\d\s:/.,-]+(am|pm|ist)?$", low):
            continue
        if is_noise_text(low):
            continue

        if custom_matchers:
            if not any(matches_pattern(m, low) for _, m in custom_matchers):
                continue
        else:
            if not any(matches_pattern(m, low) for _, m in ALL_COMPILED_TERMS):
                continue

        if low not in seen:
            seen.add(low)
            lines.append(line)

    return lines[:80]


# ==================== TELEGRAM FORMATTING & SENDING ====================

def format_link_alert(board_name, category, emoji, tag, title, url, is_update=False, used_rss=False):
    header_prefix = "VACANCY UPDATE" if is_update else category
    source_note = " (Web Feed)" if used_rss else ""
    safe_board = html.escape(board_name + source_note)
    safe_title = html.escape(title)
    safe_tag = html.escape(tag)
    safe_url = url.replace('"', "%22")

    return (
        f"{emoji} <b>{html.escape(header_prefix)}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🏛 <b>Board:</b> {safe_board}\n"
        f"🏷 <b>Tag:</b> <code>{safe_tag}</code>\n\n"
        f"📌 <b>Notice:</b>\n{safe_title}\n\n"
        f"🔗 <a href=\"{safe_url}\"><b>Open Official Notification / PDF</b></a>\n"
        f"🕒 <i>{now_ist_str()}</i>"
    )


def format_text_change_alert(board_name, changed_lines, base_url):
    safe_board = html.escape(board_name)
    safe_url = base_url.replace('"', "%22")
    bullet_text = "\n".join(f"• {html.escape(ln)}" for ln in changed_lines[:3])

    return (
        f"📌 <b>PAGE TEXT / DATE UPDATED</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🏛 <b>Board:</b> {safe_board}\n\n"
        f"📝 <b>Detected Change:</b>\n{bullet_text}\n\n"
        f"🔗 <a href=\"{safe_url}\"><b>Verify on Official Board</b></a>\n"
        f"🕒 <i>{now_ist_str()}</i>"
    )


def send_telegram(msg):
    for _ in range(2):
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
            if res.ok:
                return True
            if res.status_code == 429:
                retry_after = res.json().get("parameters", {}).get("retry_after", 3)
                time.sleep(min(int(retry_after) + 1, 15))
                continue
            print(f"Telegram HTTP {res.status_code}: {res.text[:180]}")
            return False
        except Exception as e:
            print(f"Telegram error: {e}")
            return False
    return False


# ==================== SHEET PARSING & BOARD SCANNER ====================

def parse_sheet_rows(csv_text):
    if csv_text.lstrip().lower().startswith(("<!doctype", "<html")):
        raise RuntimeError("SHEET_CSV_URL returned HTML instead of CSV. Re-publish the Boards tab as CSV.")

    parsed = []
    reader = csv.reader(io.StringIO(csv_text))
    for idx, row in enumerate(reader):
        if not row or len(row) < 2:
            continue
        col_a = (row[0] or "").strip()
        col_b = (row[1] or "").strip()
        col_c = (row[2] or "").strip() if len(row) > 2 else ""
        col_d = (row[3] or "").strip() if len(row) > 3 else ""

        if idx == 0 and ("url" in col_b.lower() or "board" in col_a.lower()):
            continue

        parsed.append({"name": col_a, "url": col_b, "keywords": col_c, "active": col_d})
    return parsed


def check_board(row):
    name = row["name"]
    url = normalize_url(row["url"])
    active = row["active"].upper() == "TRUE"
    if not active or not url:
        return None

    raw_tokens = [k.strip().lower() for k in row["keywords"].split(",") if k.strip()]
    links_only = "links_only" in raw_tokens
    allow_all = "all" in raw_tokens
    custom_matchers = expand_custom_keywords([k for k in raw_tokens if k not in ("links_only", "all")])

    ok, _, body, final_url = fetch_with_fallback(url)
    base_url = final_url
    if "url=" in url:
        m = re.search(r"[?&]url=([^&]+)", url, re.I)
        if m:
            base_url = unquote(m.group(1))

    raw_items = extract_links(body, base_url) if ok else []
    used_rss = False
    is_already_rss = bool(re.search(r"news\.google\.com/rss|\.xml(\?|$)|/rss|/feed", url, re.I))
    spa_empty = ok and looks_like_empty_spa(body, raw_items)

    if (not ok or not raw_items or spa_empty) and not is_already_rss:
        domain = urlparse(base_url).netloc.removeprefix("www.")
        if domain:
            rss_url = f"https://news.google.com/rss/search?q=site:{quote(domain)}&hl=en-IN&gl=IN&ceid=IN:en"
            r_ok, _, r_body, _ = fetch_with_fallback(rss_url)
            if r_ok:
                r_items = extract_links(r_body, rss_url)
                if r_items:
                    ok, body, raw_items, used_rss = True, r_body, r_items, True

    if not ok and not raw_items:
        return {"name": name, "status": "FAILED"}

    relevant_items = []
    for title, full_url, canon_url in raw_items:
        keep, cat, emoji, tag = classify_link(title, full_url, custom_matchers, allow_all)
        if keep:
            relevant_items.append((title, full_url, canon_url, cat, emoji, tag))

    track_text = not (links_only or used_rss or spa_empty)
    rec_lines = extract_recruitment_lines(body, custom_matchers) if track_text else []
    page_hash = md5_short("\n".join(rec_lines)) if rec_lines else ""

    return {
        "name": name,
        "status": "OK",
        "items": relevant_items,
        "lines": rec_lines,
        "hash": page_hash,
        "used_rss": used_rss,
        "track_text": track_text,
        "base_url": base_url,
    }


def main():
    state = load_state()
    seen_set = set(state.get("seen_keys", []))
    link_titles = state.get("link_titles", {})
    hashes = state.get("hashes", {})
    page_lines = state.get("page_lines", {})

    csv_res = requests.get(SHEET_CSV_URL, timeout=20)
    csv_res.raise_for_status()
    rows = parse_sheet_rows(csv_res.text)
    active_rows = [r for r in rows if r["active"].upper() == "TRUE" and normalize_url(r["url"])]
    print(f"CSV rows read: {len(rows)} | Active boards: {len(active_rows)}")

    pending_alerts = []
    seeded_boards = 0
    failed_boards = []

    update_trigger_words = [
        "extend", "revised", "corrigendum", "addendum", "postponed",
        "rescheduled", "cancel", "result", "admit card", "answer key",
        "last date", "updated", "mudatwadh", "shuddhipatrak",
        "शुद्धीपत्रक", "मुदतवाढ", "सुधारित", "निकाल", "परिणाम",
    ]

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [pool.submit(check_board, row) for row in active_rows]
        for fut in as_completed(futures):
            res = fut.result()
            if not res:
                continue
            name = res["name"]
            if res["status"] != "OK":
                failed_boards.append(name)
                continue

            is_brand_new_board = name not in hashes
            is_first_line_seed = name not in page_lines
            if is_brand_new_board:
                seeded_boards += 1

            new_link_found = False

            for title, full_url, canon_url, cat, emoji, tag in res["items"]:
                raw_key = f"{name}||{full_url}"
                canon_key = f"{name}||{canon_url}"
                title_sig = md5_short(title.lower())

                already_seen = (raw_key in seen_set) or (canon_key in seen_set)

                if not already_seen:
                    seen_set.add(canon_key)
                    link_titles[canon_key] = title_sig
                    new_link_found = True

                    if not is_brand_new_board:
                        priority = 1 if "VACANCY" in cat else 2
                        msg = format_link_alert(
                            name, cat, emoji, tag, title, full_url, is_update=False, used_rss=res["used_rss"]
                        )
                        pending_alerts.append((priority, msg))
                else:
                    prev_title_sig = link_titles.get(canon_key)
                    if prev_title_sig is None:
                        link_titles[canon_key] = title_sig
                    elif prev_title_sig != title_sig:
                        link_titles[canon_key] = title_sig
                        if not is_brand_new_board and any(u in title.lower() for u in update_trigger_words):
                            msg = format_link_alert(
                                name, "VACANCY UPDATE", "🔄", "PREVIOUS NOTICE UPDATED",
                                title, full_url, is_update=True, used_rss=res["used_rss"],
                            )
                            pending_alerts.append((1, msg))

            if res["track_text"] and res["lines"]:
                prev_lines = set(page_lines.get(name, []))
                new_lines = [ln for ln in res["lines"] if ln not in prev_lines]

                if not is_brand_new_board and not is_first_line_seed and not new_link_found and new_lines:
                    msg = format_text_change_alert(name, new_lines, res["base_url"])
                    pending_alerts.append((3, msg))

                page_lines[name] = res["lines"]
            elif name not in page_lines:
                page_lines[name] = []

            hashes[name] = res["hash"] or hashes.get(name, "seeded")

    pending_alerts.sort(key=lambda x: x[0])
    alerts_sent = 0
    for _, msg in pending_alerts[:MAX_ALERTS_PER_RUN]:
        if send_telegram(msg):
            alerts_sent += 1
            time.sleep(0.5)

    state["seen_keys"] = list(seen_set)[-35000:]
    if len(link_titles) > 20000:
        for k in list(link_titles.keys())[:-15000]:
            del link_titles[k]
    state["link_titles"] = link_titles
    state["hashes"] = hashes
    state["page_lines"] = page_lines
    save_state(state)

    print(
        f"Scan finished | Seeded new boards: {seeded_boards} | "
        f"Genuine alerts found: {len(pending_alerts)} | Alerts sent: {alerts_sent} | "
        f"Unreachable: {len(failed_boards)}"
    )
    if failed_boards:
        print("Unreachable boards:", ", ".join(failed_boards))


if __name__ == "__main__":
    main()
