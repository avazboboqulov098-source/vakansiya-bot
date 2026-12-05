"""
Vakansiya qidiruvchi Telegram bot (to'liq bepul, Telegram API kaliti kerak emas).

Avtomatik qidiriladigan manbalar:
  1) hh.uz            (api.hh.ru, area=97 -> O'zbekiston)
  2) OLX.uz           (Ish bo'limi: kalit so'zlar + moliya/IT/ofis kategoriyalari)
  3) Telegram kanallar (t.me/s/<kanal> ochiq veb-ko'rinishi orqali)
  4) Xorijiy masofaviy ishlar: Remotive va RemoteOK

Qo'lda tekshirish uchun tayyor linklar (sana filtri bilan):
  LinkedIn, Indeed, ish.uz, ish-bor.uz, ishkop.uz, gorodrabot.uz, osonish.uz, ish.mehnat.uz

Ishlatish: botga /bugun, /2kun yoki /3kun deb yozing (yoki tugmalarni bosing).
"""
import asyncio
import html
import json
import logging
import os
import email.utils
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes)

# ====================== SOZLAMALAR ======================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))      # 0 = hamma; o'z ID'ingiz = faqat siz
HH_TOKEN = os.getenv("HH_TOKEN", "")            # ixtiyoriy (hh.uz ishlamasa kerak bo'ladi)
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "you@example.com")

# Ochiq Telegram kanallar (@ belgisiz yoki bilan). Ko'proq qo'shing!
# Faqat OCHIQ kanallar ishlaydi (t.me/s/kanal_nomi brauzerda ochilishi kerak).
CHANNELS = [
    "uzdev_jobs",        # IT vakansiyalar
    "autcareer",         # karyera/stajirovka e'lonlari
    "internshipandcareer",
    # "yana_kanal_nomi",
]

TZ = timezone(timedelta(hours=5))  # Toshkent
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

HH_QUERIES = [
    "стажер", "стажёр", "стажировка", "студент", "intern", "talaba", "stajyor",
    "экономист", "помощник экономиста", "финансист", "помощник финансиста",
    "аналитик данных", "data analyst", "бухгалтер", "помощник бухгалтера",
    "excel", "оператор ПК", "ввод данных",
]

OLX_QUERIES = [
    "stajyor", "стажер", "стажировка", "intern", "talaba", "студент",
    "iqtisodchi", "экономист", "moliya", "финансист", "buxgalter", "бухгалтер",
    "data analitik", "аналитик", "excel", "kompyuter operatori", "оператор пк",
    "yordamchi", "assistant",
]
OLX_CATEGORIES = [
    "yurisprudentsiya-i-buhgalteriya",  # yuridik / buxgalteriya / moliya
    "it-telekom-kompyutery",
    "cekretariat-aho",                  # ofis / menejment / HR
]
OLX_PAGES = 3

PRIORITY_RE = re.compile(
    r"стажер|стажёр|стажировк|студент|talaba|stajyor|stajer|stajirovka|"
    r"\bintern(s|ship|ships)?\b|\btrainee\b|\bjunior\b|без опыта|tajribasiz|"
    r"tajriba talab qilinmaydi",
    re.I,
)
MAIN_RE = re.compile(
    r"экономист|iqtisodchi|economist|финанс|moliya|moliyachi|financ|"
    r"бухгалтер|buxgalter|bookkeep|accountant|accounting|"
    r"аналитик|analitik|data analy|"
    r"excel|эксель|word|оператор пк|kompyuter operator|ввод данных|data entry|"
    r"помощник|yordamchi|assistant|ассистент",
    re.I,
)

REMOTIVE_QUERIES = [
    "intern", "data entry", "excel", "financial analyst", "bookkeeper",
    "accounting", "data analyst", "virtual assistant",
]


# ============================== MODEL ==============================
@dataclass
class Job:
    title: str
    company: str
    url: str
    source: str
    date: datetime
    priority: bool = False
    date_known: bool = True
    text: str = ""


def classify(text: str):
    p = bool(PRIORITY_RE.search(text))
    return (p or bool(MAIN_RE.search(text))), p


def since_dt(days: int) -> datetime:
    now = datetime.now(TZ)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=days - 1)


def parse_iso(s: str) -> datetime:
    s = s.replace("Z", "+00:00")
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


# ============================== hh.uz ==============================
async def fetch_hh(client: httpx.AsyncClient, since: datetime):
    headers = {"User-Agent": f"JobBot/1.0 ({CONTACT_EMAIL})"}
    if HH_TOKEN:
        headers["Authorization"] = f"Bearer {HH_TOKEN}"
    found = {}
    for q in HH_QUERIES:
        page = 0
        while True:
            r = await client.get(
                "https://api.hh.ru/vacancies",
                params={"text": q, "area": 97, "per_page": 100, "page": page,
                        "date_from": since.date().isoformat(),
                        "order_by": "publication_time"},
                headers=headers,
            )
            r.raise_for_status()
            data = r.json()
            for it in data.get("items", []):
                vid = it["id"]
                if vid in found:
                    continue
                snip = it.get("snippet") or {}
                text = " ".join([it.get("name", ""), snip.get("requirement") or "",
                                 snip.get("responsibility") or ""])
                _, prio = classify(text)
                blob = json.dumps(it, ensure_ascii=False)
                if re.search(r'"id": "(?i:remote)"', blob):
                    text += " удалённая работа"
                if re.search(r'"id": "(?i:part)"', blob):
                    text += " неполная занятость"
                if re.search(r'"id": "(?i:probation)"', blob):
                    text += " стажировка"
                found[vid] = Job(it["name"], (it.get("employer") or {}).get("name", ""),
                                 f"https://hh.uz/vacancy/{vid}", "hh.uz",
                                 parse_iso(it["published_at"]), prio, text=text)
            page += 1
            if page >= data.get("pages", 0) or page >= 10:
                break
            await asyncio.sleep(0.2)
    return [j for j in found.values() if j.date >= since]


# ============================== OLX.uz ==============================
MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
    "yanvar": 1, "fevral": 2, "mart": 3, "aprel": 4, "may": 5, "iyun": 6,
    "iyul": 7, "avgust": 8, "sentabr": 9, "oktabr": 10, "noyabr": 11, "dekabr": 12,
}
REL_RE = re.compile(r"(Сегодня|Вчера|Bugun|Kecha)\D{0,12}(\d{1,2}):(\d{2})", re.I)
ABS_RE = re.compile(r"(\d{1,2})\s+([A-Za-zА-Яа-яЁё]+)\.?\s+(\d{4})")
OBY_RE = re.compile(r"/obyavlenie/")


def parse_olx_date(text: str):
    m = REL_RE.search(text)
    if m:
        d = datetime.now(TZ).replace(hour=int(m.group(2)), minute=int(m.group(3)),
                                     second=0, microsecond=0)
        if m.group(1).lower() in ("вчера", "kecha"):
            d -= timedelta(days=1)
        return d
    for m in ABS_RE.finditer(text):
        mon = MONTHS.get(m.group(2).lower())
        if mon:
            try:
                return datetime(int(m.group(3)), mon, int(m.group(1)), 12, 0, tzinfo=TZ)
            except ValueError:
                pass
    return None


def parse_olx(page_html: str):
    """Sahifadagi har bir e'lonni topadi: sinfga bog'liq emas (OLX dizayni o'zgarsa ham ishlaydi)."""
    soup = BeautifulSoup(page_html, "html.parser")
    out = {}
    for a in soup.find_all("a", href=OBY_RE):
        href = a["href"].split("#")[0].split("?")[0]
        url = href if href.startswith("http") else "https://www.olx.uz" + href
        if url in out:
            continue
        # faqat shu bitta e'lonni o'z ichiga olgan eng katta blokni topamiz
        prev, node = a, a.parent
        while node is not None and node.name not in ("body", "html"):
            hrefs = {x["href"].split("?")[0] for x in node.find_all("a", href=OBY_RE)}
            if len(hrefs) > 1:
                break
            prev, node = node, node.parent
        text = prev.get_text(" ", strip=True)
        h = prev.find(["h4", "h6", "h3", "h5"])
        title = (h.get_text(" ", strip=True) if h else a.get_text(" ", strip=True)) or "(nomsiz)"
        out[url] = (title, text, parse_olx_date(text))
    return list(out.items())


async def fetch_olx(client: httpx.AsyncClient, since: datetime):
    urls = []
    for q in OLX_QUERIES:
        slug = quote(q.replace(" ", "-"))
        for p in range(1, OLX_PAGES + 1):
            urls.append(f"https://www.olx.uz/rabota/q-{slug}/?search%5Border%5D=created_at%3Adesc&page={p}")
    for c in OLX_CATEGORIES:
        for p in range(1, OLX_PAGES + 2):
            urls.append(f"https://www.olx.uz/rabota/{c}/?search%5Border%5D=created_at%3Adesc&page={p}")

    sem = asyncio.Semaphore(4)
    stats = {"ok": 0, "err": None}
    found = {}
    headers = {"User-Agent": BROWSER_UA, "Accept-Language": "ru,uz;q=0.8,en;q=0.5"}

    async def one(u):
        async with sem:
            try:
                r = await client.get(u, headers=headers)
                r.raise_for_status()
                stats["ok"] += 1
                for url, (title, text, d) in parse_olx(r.text):
                    ok, prio = classify(title + " " + text)
                    if not ok or url in found:
                        continue
                    if d is not None and d < since:
                        continue
                    found[url] = Job(title, "", url, "OLX.uz", d or datetime.now(TZ),
                                     prio, date_known=d is not None, text=text)
            except Exception as e:
                stats["err"] = e
            await asyncio.sleep(0.3)

    await asyncio.gather(*(one(u) for u in urls))
    if stats["ok"] == 0:
        raise RuntimeError(f"OLX ochilmadi: {stats['err']}")
    return list(found.values())


# ============================== Telegram kanallar (t.me/s) ==============================
async def fetch_channels(client: httpx.AsyncClient, since: datetime):
    jobs, errors = [], []
    headers = {"User-Agent": BROWSER_UA}
    for ch in CHANNELS:
        name = ch.lstrip("@")
        before, got_any = None, False
        try:
            for _ in range(15):
                url = f"https://t.me/s/{name}" + (f"?before={before}" if before else "")
                r = await client.get(url, headers=headers)
                r.raise_for_status()
                soup = BeautifulSoup(r.text, "html.parser")
                msgs = soup.select("div.tgme_widget_message")
                if not msgs:
                    break
                got_any = True
                ids, dates = [], []
                for m in msgs:
                    try:
                        mid = int(m.get("data-post", "").split("/")[-1])
                    except ValueError:
                        continue
                    ids.append(mid)
                    t = m.select_one("time")
                    d = parse_iso(t["datetime"]) if t and t.get("datetime") else None
                    if d:
                        dates.append(d)
                    if d is None or d < since:
                        continue
                    box = m.select_one("div.tgme_widget_message_text")
                    text = box.get_text("\n", strip=True) if box else ""
                    ok, prio = classify(text)
                    if not ok:
                        continue
                    first = next((ln for ln in text.splitlines() if ln.strip()), "(matn)")
                    jobs.append(Job(first[:100], "@" + name, f"https://t.me/{name}/{mid}",
                                    "Telegram", d, prio, text=text))
                if not ids or (dates and min(dates) < since):
                    break
                if before == min(ids):
                    break
                before = min(ids)
                await asyncio.sleep(0.3)
            if not got_any:
                errors.append(f"@{name}: ochiq veb-ko'rinish yo'q")
        except Exception as e:
            errors.append(f"@{name}: {e}")
    if errors and not jobs:
        raise RuntimeError("; ".join(errors))
    return jobs, errors


# ============================== Xorijiy masofaviy ==============================
async def fetch_remotive(client: httpx.AsyncClient, since: datetime):
    found = {}
    for q in REMOTIVE_QUERIES:
        r = await client.get("https://remotive.com/api/remote-jobs", params={"search": q})
        r.raise_for_status()
        for it in r.json().get("jobs", []):
            d = parse_iso(it["publication_date"])
            if d < since or it["url"] in found:
                continue
            _, prio = classify(it["title"])
            found[it["url"]] = Job(it["title"], it.get("company_name", ""), it["url"],
                                   "Xorijiy (Remotive)", d, prio,
                                   text=" ".join([it["title"], "remote",
                                                  str(it.get("job_type", "")).replace("_", " "),
                                                  str(it.get("category", ""))]))
        await asyncio.sleep(1)
    return list(found.values())


async def fetch_remoteok(client: httpx.AsyncClient, since: datetime):
    r = await client.get("https://remoteok.com/api",
                         headers={"User-Agent": f"JobBot/1.0 ({CONTACT_EMAIL})"})
    r.raise_for_status()
    jobs = []
    for it in r.json()[1:]:
        if not isinstance(it, dict) or "position" not in it:
            continue
        d = parse_iso(it["date"])
        if d < since:
            continue
        ok, prio = classify(it["position"] + " " + " ".join(it.get("tags") or []))
        if ok:
            jobs.append(Job(it["position"], it.get("company", ""), it["url"],
                            "Xorijiy (RemoteOK)", d, prio,
                            text=it["position"] + " remote " + " ".join(it.get("tags") or [])))
    return jobs



# ============================== Xalqaro masofaviy manbalar (kalitsiz, bepul) ==============================
JOBICY_TAGS = ["intern", "internship", "finance", "accounting", "analyst", "excel",
               "data entry", "economist", "bookkeeper", "part-time"]
HIMALAYAS_SEARCH = ["intern", "finance", "accounting", "analyst"]
WWR_FEEDS = [
    "https://weworkremotely.com/remote-jobs.rss",
    "https://weworkremotely.com/categories/remote-management-and-finance-jobs.rss",
]


def to_dt(v):
    """Epoch, ISO yoki RFC822 sanani UTC datetime'ga aylantiradi (bo'lmasa None)."""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().isdigit()):
            x = float(v)
            if x > 1e12:
                x /= 1000
            return datetime.fromtimestamp(x, timezone.utc)
        sv = str(v).strip()
        if re.match(r"\d{4}-\d{2}-\d{2} \d", sv):
            sv = sv.replace(" ", "T", 1)
        return parse_iso(sv)
    except Exception:
        try:
            d = email.utils.parsedate_to_datetime(str(v))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except Exception:
            return None


def strip_html(t: str) -> str:
    return BeautifulSoup(t or "", "html.parser").get_text(" ", strip=True)


def salary_text(lo, hi, cur):
    if lo or hi:
        return f" salary {lo or ''}-{hi or ''} {cur or ''}"
    return ""


def add_intl(found, source, title, company, url, d, text, since):
    if not url or url in found or not title:
        return
    if d is not None and d < since:
        return
    ok, prio = classify(title + " " + text)
    if not ok:
        return
    found[url] = Job(title, company or "", url, source, d or datetime.now(TZ), prio,
                     date_known=d is not None, text=title + " " + text)


async def fetch_jobicy(client, since):
    found, ok, err = {}, 0, None
    for tag in JOBICY_TAGS:
        try:
            r = await client.get("https://jobicy.com/api/v2/remote-jobs",
                                 params={"count": 50, "tag": tag},
                                 headers={"User-Agent": BROWSER_UA})
            r.raise_for_status()
            data = r.json()
            ok += 1
        except Exception as e:
            err = e
            continue
        for it in data.get("jobs", []):
            jt = it.get("jobType")
            jt = " ".join(jt) if isinstance(jt, list) else str(jt or "")
            text = " ".join(["remote", jt, str(it.get("jobLevel") or ""),
                             strip_html(it.get("jobExcerpt") or "")]) + \
                salary_text(it.get("salaryMin"), it.get("salaryMax"), it.get("salaryCurrency"))
            add_intl(found, "Xorijiy (Jobicy)", it.get("jobTitle", ""), it.get("companyName", ""),
                     it.get("url"), to_dt(it.get("pubDate")), text, since)
        await asyncio.sleep(0.5)
    if ok == 0:
        raise RuntimeError(f"Jobicy ochilmadi: {err}")
    return list(found.values())


async def fetch_himalayas(client, since):
    found = {}
    headers = {"User-Agent": BROWSER_UA}

    def add(items):
        for it in items:
            cats = it.get("categories") or []
            cats = " ".join(cats) if isinstance(cats, list) else str(cats)
            text = " ".join(["remote", str(it.get("employmentType") or ""), cats,
                             str(it.get("seniority") or ""),
                             strip_html(it.get("description") or "")[:500]]) + \
                salary_text(it.get("minSalary"), it.get("maxSalary"), it.get("currency"))
            add_intl(found, "Xorijiy (Himalayas)", it.get("title", ""), it.get("companyName", ""),
                     it.get("applicationLink") or it.get("guid"), to_dt(it.get("pubDate")),
                     text, since)

    offset, cursor, got = 0, None, False
    for _ in range(15):
        params = {"limit": 20}
        if cursor:
            params["cursor"] = cursor
        else:
            params["offset"] = offset
        r = await client.get("https://himalayas.app/jobs/api", params=params, headers=headers)
        r.raise_for_status()
        data = r.json()
        items = data.get("jobs", [])
        if not items:
            break
        got = True
        add(items)
        dates = [d for d in (to_dt(i.get("pubDate")) for i in items) if d]
        if dates and min(dates) < since:
            break
        cursor = data.get("nextCursor")
        offset += len(items)
        await asyncio.sleep(0.5)
    if not got:
        raise RuntimeError("Himalayas bo'sh javob berdi")
    for kw in HIMALAYAS_SEARCH:  # qidiruv endpointi xato bersa, e'tibor bermaymiz
        try:
            r = await client.get("https://himalayas.app/jobs/api/search",
                                 params={"q": kw}, headers=headers)
            r.raise_for_status()
            add(r.json().get("jobs", []))
        except Exception:
            pass
        await asyncio.sleep(0.5)
    return list(found.values())


async def fetch_arbeitnow(client, since):
    found = {}
    for page in range(1, 6):
        r = await client.get("https://www.arbeitnow.com/api/job-board-api",
                             params={"page": page}, headers={"User-Agent": BROWSER_UA})
        r.raise_for_status()
        items = r.json().get("data", [])
        if not items:
            break
        dates = []
        for it in items:
            d = to_dt(it.get("created_at"))
            if d:
                dates.append(d)
            if not it.get("remote"):
                continue
            text = " ".join(["remote", " ".join(it.get("tags") or []),
                             " ".join(it.get("job_types") or []),
                             strip_html(it.get("description") or "")[:500]])
            add_intl(found, "Xorijiy (Arbeitnow)", it.get("title", ""), it.get("company_name", ""),
                     it.get("url"), d, text, since)
        if dates and min(dates) < since:
            break
        await asyncio.sleep(0.5)
    return list(found.values())


async def fetch_wwr(client, since):
    found, ok, err = {}, 0, None
    for feed in WWR_FEEDS:
        try:
            r = await client.get(feed, headers={"User-Agent": BROWSER_UA})
            r.raise_for_status()
            root = ET.fromstring(r.content)
            ok += 1
        except Exception as e:
            err = e
            continue
        for item in root.iter("item"):
            raw = (item.findtext("title") or "").strip()
            company, _, title = raw.partition(": ")
            if not title:
                company, title = "", raw
            text = " ".join(["remote", item.findtext("category") or "", item.findtext("type") or "",
                             strip_html(item.findtext("description") or "")[:500]])
            add_intl(found, "Xorijiy (WWR)", title, company, item.findtext("link"),
                     to_dt(item.findtext("pubDate")), text, since)
        await asyncio.sleep(0.5)
    if ok == 0:
        raise RuntimeError(f"WWR ochilmadi: {err}")
    return list(found.values())


# ============================== Qo'lda tekshirish linklari ==============================
def manual_links(days: int):
    secs = {1: 86400, 2: 172800, 3: 259200}[days]
    fromage = {1: 1, 2: 3, 3: 3}[days]  # Indeed faqat 1/3/7 kunni biladi
    li = lambda kw, loc: (f"https://www.linkedin.com/jobs/search/?keywords={quote(kw)}"
                          f"&location={quote(loc)}&f_TPR=r{secs}")
    ind = lambda kw: f"https://www.indeed.com/jobs?q={quote(kw)}&l=Remote&fromage={fromage}"
    return [
        ("LinkedIn — internship (O'zbekiston)", li("internship", "Uzbekistan")),
        ("LinkedIn — intern (Remote)", li("intern", "Worldwide")),
        ("LinkedIn — data analyst (O'zbekiston)", li("data analyst", "Uzbekistan")),
        ("LinkedIn — financial / accounting assistant", li("accounting assistant", "Uzbekistan")),
        ("LinkedIn — data entry / excel (Remote)", li("data entry excel", "Worldwide")),
        ("Indeed — intern (Remote)", ind("intern")),
        ("Indeed — data entry excel (Remote)", ind("data entry excel")),
        ("Indeed — accounting assistant (Remote)", ind("accounting assistant")),
        ("ish.uz", "https://ish.uz"),
        ("ish-bor.uz", "https://ish-bor.uz"),
        ("ishkop.uz", "https://ishkop.uz"),
        ("gorodrabot.uz", "https://gorodrabot.uz"),
        ("osonish.uz (Bandlik vazirligi)", "https://osonish.uz"),
        ("ish.mehnat.uz", "http://ish.mehnat.uz"),
    ]


# ============================== QIDIRUV ==============================
async def search_all(days: int):
    since = since_dt(days)
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        tasks = {
            "hh.uz": fetch_hh(client, since),
            "OLX.uz": fetch_olx(client, since),
            "Remotive": fetch_remotive(client, since),
            "RemoteOK": fetch_remoteok(client, since),
            "Jobicy": fetch_jobicy(client, since),
            "Himalayas": fetch_himalayas(client, since),
            "Arbeitnow": fetch_arbeitnow(client, since),
            "WeWorkRemotely": fetch_wwr(client, since),
        }
        if CHANNELS:
            tasks["Telegram kanallar"] = fetch_channels(client, since)
        names = list(tasks)
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

    jobs, status, seen = [], [], set()
    for name, res in zip(names, results):
        if isinstance(res, Exception):
            status.append(f"❌ {name}: xato ({str(res)[:90]})")
            logging.error("%s xato: %r", name, res)
            continue
        extra = []
        if isinstance(res, tuple):  # (jobs, kanal xatolari)
            res, extra = res
        n = 0
        for j in res:
            if j.url not in seen:
                seen.add(j.url)
                jobs.append(j)
                n += 1
        status.append(f"✅ {name}: {n} ta")
        for e in extra:
            status.append(f"   ⚠️ {e[:90]}")
    jobs.sort(key=lambda j: (not j.priority, -j.date.timestamp()))
    return jobs, status


def format_messages(jobs, status, days):
    label = {1: "bugun", 2: "oxirgi 2 kun", 3: "oxirgi 3 kun"}[days]
    head = (f"🔎 <b>{label.capitalize()} uchun: {len(jobs)} ta vakansiya</b>\n"
            f"⭐ = stajyor/talaba/junior")
    blocks = []
    for source in ["hh.uz", "OLX.uz", "Telegram", "Xorijiy (Remotive)", "Xorijiy (RemoteOK)",
                   "Xorijiy (Jobicy)", "Xorijiy (Himalayas)", "Xorijiy (Arbeitnow)", "Xorijiy (WWR)"]:
        part = [j for j in jobs if j.source == source]
        if not part:
            continue
        lines = [f"\n<b>— {source} ({len(part)}) —</b>"]
        for j in part:
            star = "⭐ " if j.priority else ""
            comp = f" — {html.escape(j.company)}" if j.company else ""
            when = j.date.astimezone(TZ).strftime("%d.%m %H:%M") if j.date_known else "sana noma'lum"
            lines.append(f'{star}<a href="{html.escape(j.url)}">{html.escape(j.title)}</a>{comp} ({when})')
        blocks.append("\n".join(lines))

    links = ["\n<b>🔗 Qo'lda tekshiring (avtomatik o'qib bo'lmaydigan saytlar):</b>"]
    links += [f'<a href="{html.escape(u)}">{html.escape(t)}</a>' for t, u in manual_links(days)]

    text = head + "\n" + "\n".join(blocks) + "\n\n" + "\n".join(status) + "\n" + "\n".join(links)
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3800:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        chunks.append(cur)
    return chunks


# ============================== BOT ==============================
def allowed(update: Update) -> bool:
    return OWNER_ID == 0 or (update.effective_user and update.effective_user.id == OWNER_ID)


KEYBOARD = InlineKeyboardMarkup([[
    InlineKeyboardButton("📅 Bugun", callback_data="d1"),
    InlineKeyboardButton("2 kun", callback_data="d2"),
    InlineKeyboardButton("3 kun", callback_data="d3"),
]])


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    await update.message.reply_text("Qaysi muddat uchun vakansiyalarni qidiray?", reply_markup=KEYBOARD)


async def do_search(chat_id, days, ctx: ContextTypes.DEFAULT_TYPE):
    await ctx.bot.send_message(chat_id, "⏳ Qidiryapman, 1-3 daqiqa kuting...")
    try:
        jobs, status = await search_all(days)
        for chunk in format_messages(jobs, status, days):
            await ctx.bot.send_message(chat_id, chunk, parse_mode=ParseMode.HTML,
                                       disable_web_page_preview=True)
    except Exception as e:
        logging.exception("qidiruv xatosi")
        await ctx.bot.send_message(chat_id, f"❌ Xatolik: {e}")
    await ctx.bot.send_message(chat_id, "Yana qidirish:", reply_markup=KEYBOARD)


async def cmd_days(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    cmd = update.message.text.split()[0].lstrip("/").split("@")[0]
    days = {"bugun": 1, "1kun": 1, "2kun": 2, "3kun": 3}.get(cmd, 1)
    await do_search(update.effective_chat.id, days, ctx)


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not allowed(update):
        return
    await do_search(q.message.chat_id, int(q.data[1]), ctx)


def main():
    logging.basicConfig(level=logging.INFO)
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler(["bugun", "1kun", "2kun", "3kun"], cmd_days))
    app.add_handler(CallbackQueryHandler(on_button, pattern=r"^d[123]$"))
    app.run_polling()


if __name__ == "__main__":
    main()
