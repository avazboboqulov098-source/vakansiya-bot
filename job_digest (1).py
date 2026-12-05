"""
Kunlik 3 marta (10:00, 16:00, 22:00 Toshkent vaqti) YANGI mos vakansiyalarni Telegramga yuboradi.
Faqat iqtisodiyotga oid (iqtisod, moliya, buxgalteriya, tahlil) VA
(stajirovka/talaba YOKI yarim stavka YOKI onlayn) vakansiyalar.
GitHub Actions orqali ishlaydi (digest.yml), kompyuter yoqilgan bo'lishi shart emas.
"""
import asyncio
import html
import json
import logging
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx

import job_bot as jb

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
LOOKBACK = float(os.getenv("LOOKBACK_HOURS") or 30)  # necha soat orqaga qarash
SEEN_FILE = Path("seen.json")
HERE = Path(__file__).parent

ECON_RE = re.compile(
    r"экономист|экономик|iqtisod|ekonomist|economi|финанс|moliya|moliyav|financ|"
    r"бухгалтер|buxgalter|bookkeep|accountant|accounting|аудит|auditor|audit\b|"
    r"налог|soliq|кредит|kredit|бюджет|budjet|hisobchi|"
    r"аналитик|analitik|analyst|analytics|казначей|treasury|payroll|"
    r"excel|эксель|ввод данных|data entry|hisob-kitob",
    re.I,
)
INTERN_RE = re.compile(
    r"стажер|стажёр|стажировк|студент|talaba|stajyor|stajer|stajirovka|amaliyot|"
    r"практикант|\bintern(s|ship|ships)?\b|\btrainee\b|probation", re.I)
PART_RE = re.compile(
    r"неполная занятость|неполный рабочий|частичная занятость|подработк|part[- ]?time|"
    r"yarim stavka|yarim kun|qisman band|0[.,]5 ставк|half[- ]?time|moslashuvchan|гибкий график",
    re.I)
ONLINE_RE = re.compile(
    r"удал[её]нн|masofa|онлайн|online|onlayn|remote|дистанц|uydan ishla|uydan turib|"
    r"work from home|wfh", re.I)

ENTRY_RE = re.compile(
    r"\bjunior\b|entry[- ]level|\bassistant\b|data entry|virtual assistant|\bclerk\b|"
    r"bookkeep|\bexcel\b|\bassociate\b|graduate|trainee", re.I)
PAID_RE = re.compile(
    r"\bpaid\b|stipend|compensat|salary|\$\s?\d|\d\s?(usd|eur|gbp)\b|usd|eur\b|€|£|"
    r"per hour|/hr|hourly", re.I)
UNPAID_RE = re.compile(r"unpaid|no pay\b|without pay|volunteer|for credit only|non-paid", re.I)

OLX_QUERIES = [
    "stajyor", "стажер", "стажировка", "intern", "talaba", "студент",
    "iqtisodchi", "ekonomist", "экономист", "moliya", "moliyachi", "финансист",
    "buxgalter", "бухгалтер", "yordamchi buxgalter", "hisobchi",
    "аналитик", "data analitik", "excel", "yarim stavka", "part time",
    "masofaviy buxgalter", "onlayn buxgalter", "удалённо бухгалтер",
]
HH_EXTRA = [
    "экономист стажер", "студент экономист", "финансы стажировка",
    "бухгалтер удаленно", "экономист удаленно", "бухгалтер подработка",
    "экономист частичная занятость", "финансовый аналитик",
]


def evaluate(j):
    blob = (j.title + " " + j.text).replace("Рекрутинг онлайн", "").replace("Onlayn ishga yollash", "")
    if not ECON_RE.search(blob[:700]):
        return None
    intl = j.source.startswith("Xorijiy")
    is_intern, is_part = bool(INTERN_RE.search(blob)), bool(PART_RE.search(blob))
    badges = ""
    if is_intern:
        badges += "🎓"
    if is_part:
        badges += "⏱"
    if ONLINE_RE.search(blob):
        badges += "💻"
    if intl:
        # xalqaro manbalar hammasi masofaviy: faqat stajirovka / yarim stavka / boshlang'ich
        # darajadagi ishlar kerak, aks holda senior vakansiyalar bosib ketadi
        unpaid = bool(UNPAID_RE.search(blob))
        is_entry = bool(ENTRY_RE.search(blob))
        if not (is_intern or is_part or is_entry):
            return None
        if is_entry and not (is_intern or is_part):
            badges += "🌱"
        if unpaid:
            badges += "🆓"  # ish haqisiz: tashlab yubormaymiz, belgi bilan ko'rsatamiz
        elif PAID_RE.search(blob):
            badges += "💰"
    return badges or None


def load_channels():
    out, seen = [], set()
    f = HERE / "channels.txt"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip().lstrip("@")
            if line and line.lower() not in seen:
                seen.add(line.lower())
                out.append(line)
    return out


def load_seen():
    try:
        d = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    cutoff = (datetime.now(jb.TZ) - timedelta(days=14)).isoformat()
    return {u: t for u, t in d.items() if t >= cutoff}


async def send(client, text):
    r = await client.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json={
        "chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
        "disable_web_page_preview": True})
    if r.status_code != 200:
        raise RuntimeError(f"Telegram yuborish xatosi: {r.status_code} {r.text[:200]}")
    await asyncio.sleep(0.6)


def build_chunks(slot, jobs, status, extra=None):
    head = (f"{slot} digest — <b>{len(jobs)} ta yangi mos vakansiya</b>\n"
            f"🎓 stajirovka/talaba  ⏱ yarim stavka  💻 onlayn  🌱 boshlang'ich  💰 maosh ko'rsatilgan  🆓 ish haqisiz\n")
    lines = []
    for j, badges in jobs:
        comp = f" — {html.escape(j.company)}" if j.company else ""
        when = j.date.astimezone(jb.TZ).strftime("%d.%m %H:%M") if j.date_known else "sana noma'lum"
        lines.append(f'{badges} <a href="{html.escape(j.url)}">{html.escape(j.title[:100])}</a>'
                     f'{comp} · {j.source} ({when})')
    if not lines:
        lines = ["Yangi mos vakansiya topilmadi."]
    body = head + "\n" + "\n\n".join(lines) + "\n\n" + "\n".join(status)
    if extra:
        body += "\n\n" + "\n".join(extra)
    chunks, cur = [], ""
    for part in body.split("\n\n"):
        if len(cur) + len(part) + 2 > 3800:
            chunks.append(cur)
            cur = ""
        cur += part + "\n\n"
    if cur.strip():
        chunks.append(cur)
    return chunks


async def collect(since):
    jb.CHANNELS[:] = load_channels()
    jb.OLX_QUERIES[:] = OLX_QUERIES
    jb.HH_QUERIES[:] = jb.HH_QUERIES + HH_EXTRA
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        tasks = {
            "hh.uz": jb.fetch_hh(client, since),
            "OLX.uz": jb.fetch_olx(client, since),
            "Remotive": jb.fetch_remotive(client, since),
            "RemoteOK": jb.fetch_remoteok(client, since),
            "Jobicy": jb.fetch_jobicy(client, since),
            "Himalayas": jb.fetch_himalayas(client, since),
            "Arbeitnow": jb.fetch_arbeitnow(client, since),
            "WeWorkRemotely": jb.fetch_wwr(client, since),
        }
        if jb.CHANNELS:
            tasks["Telegram"] = jb.fetch_channels(client, since)
        names = list(tasks)
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    all_jobs, status = [], []
    for name, res in zip(names, results):
        if isinstance(res, Exception):
            status.append(f"❌ {name}: {str(res)[:80]}")
            logging.error("%s xato: %r", name, res)
            continue
        extra = []
        if isinstance(res, tuple):
            res, extra = res
        all_jobs += res
        status.append(f"✅ {name}: {len(res)}")
        status += [f"⚠️ {e[:80]}" for e in extra]
    return all_jobs, status


async def main():
    logging.basicConfig(level=logging.INFO)
    if not BOT_TOKEN or not CHAT_ID:
        raise SystemExit("BOT_TOKEN va CHAT_ID kiritilmagan (GitHub Secrets).")
    since = datetime.now(jb.TZ) - timedelta(hours=LOOKBACK)
    all_jobs, status = await collect(since)

    seen = load_seen()
    fresh, urls = [], set()
    for j in all_jobs:
        if j.url in seen or j.url in urls:
            continue
        if j.date_known and j.date < since:
            continue
        b = evaluate(j)
        if b:
            urls.add(j.url)
            fresh.append((j, b))
    fresh.sort(key=lambda x: ("🎓" not in x[1], -x[0].date.timestamp()))

    h = datetime.now(jb.TZ).hour
    slot = "🌅 Ertalabgi" if h < 13 else ("☀️ Tushdan keyingi" if h < 19 else "🌙 Kechki")
    status_line = ["Manbalar: " + " | ".join(status)]
    extra = None
    if h < 13:  # faqat ertalabki digestda: avtomatik o'qib bo'lmaydigan xalqaro saytlar
        q = lambda kw: (f"https://www.linkedin.com/jobs/search/?keywords={quote(kw)}"
                        f"&f_E=1&f_WT=2&f_TPR=r86400")
        extra = ["🔗 <b>Xalqaro saytlar (qo'lda, oxirgi 24 soat, onlayn stajirovka):</b>"] + [
            f'<a href="{html.escape(u)}">{t}</a>' for t, u in [
                ("LinkedIn — finance intern", q("finance intern")),
                ("LinkedIn — accounting intern", q("accounting intern")),
                ("LinkedIn — data analyst intern", q("data analyst intern")),
                ("LinkedIn — economics intern", q("economics intern")),
                ("Internshala — work-from-home internships",
                 "https://internshala.com/internships/work-from-home-internships/"),
            ]]
    async with httpx.AsyncClient(timeout=30) as client:
        for chunk in build_chunks(slot, fresh, status_line, extra):
            await send(client, chunk)

    now = datetime.now(jb.TZ).isoformat()
    for j, _ in fresh:
        seen[j.url] = now
    SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"Yuborildi: {len(fresh)} ta")


if __name__ == "__main__":
    asyncio.run(main())
