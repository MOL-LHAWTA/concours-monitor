from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
import re
import time
import urllib.parse
import urllib.request
from xml.etree import ElementTree

STATE_FILE = "seen_concours.json"
MAX_AGE_DAYS = 21

OLD_YEAR_MARKERS = ["2020", "2021", "2022", "2023", "2024", "2025"]

NOT_YET_OPEN_HINTS = [
    "قريباً",
    "قريب",
    "مرتقب",
    "مقبلة",
    "مشروع قرار",
    "إعلان عن تنظيم",
    "تعتزم",
    "à venir",
    "prochainement",
    "bientôt",
]

COMPANY_HINTS = [
    "شركة",
    "مقاولة",
    "société",
    "recrute",
    "recrutement",
    "offre d'emploi",
    "emploi",
    "stage",
    "cdi",
    "cdd",
    "développeur",
    "developer",
    "full stack",
]

SPECIALTY_HINTS = [
    ("التنمية المعلوماتية", "التنمية المعلوماتية"),
    ("تطوير المعلوميات", "تطوير المعلوميات"),
    ("الإعلاميات", "الإعلاميات"),
    ("المعلوميات", "المعلوميات"),
    ("الشبكات", "الشبكات"),
    ("développement informatique", "Développement Informatique"),
    ("développeur", "Développeur"),
    ("developer", "Developer"),
    ("full stack", "Full Stack"),
    ("réseaux", "Réseaux"),
    ("informatique", "Informatique"),
    ("ميكانيك", "الميكانيك"),
    ("كهرباء", "الكهرباء"),
]

SEARCH_QUERIES = [
    "تقني من الدرجة الثالثة المغرب when:21d",
    "مباراة لتوظيف تقني من الدرجة الثالثة when:21d",
    "site:emploi-public.ma تقني when:21d",
    "technicien 3eme grade maroc when:21d",
    "recrutement developpeur informatique maroc when:21d",
]


def load_seen():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if not content:
                    return set()
                data = json.loads(content)
                return set(data) if isinstance(data, list) else set()
        except Exception as e:
            print(f"تنبيه قراءة {STATE_FILE}: {e}")
            return set()
    return set()


def save_seen(seen_set):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, ensure_ascii=False, indent=2)


def normalize_key(item):
    clean_title = re.sub(r"\s+", " ", item["title"].strip().lower())
    return f"{item['link'].strip()}|{clean_title}"


def is_recent_21_days(pub_date_str, title, max_days=MAX_AGE_DAYS):
    if any(yr in title for yr in OLD_YEAR_MARKERS):
        return False
    if not pub_date_str:
        return False
    try:
        dt = parsedate_to_datetime(pub_date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        age_days = (now - dt).total_seconds() / 86400.0
        return 0 <= age_days <= max_days
    except Exception:
        return False


def detect_specialty(title):
    t = title.lower()
    found = []
    for needle, label in SPECIALTY_HINTS:
        if needle in t and label not in found:
            found.append(label)
    return " / ".join(found) if found else "حسب الإعلان"


def classify_entry(title, query):
    t = title.lower()
    q = query.lower()

    is_not_yet_open = any(k.lower() in t for k in NOT_YET_OPEN_HINTS)
    is_company = (
        any(k.lower() in t for k in COMPANY_HINTS)
        and "تقني من الدرجة الثالثة" not in title
        and "3eme grade" not in t
        and "3ème grade" not in t
        and "emploi-public.ma" not in q
    )

    if is_company:
        category = "💼 عرض شغل / شركة معلوميات"
        status = "🟢 جديد (تحقق من رابط الشركة)"
    elif is_not_yet_open:
        category = "🏛️ مباراة عمومية (تقني 3)"
        status = "⏳ باقي ما بداش / إعلان قبلي"
    else:
        category = "🏛️ مباراة عمومية (تقني 3)"
        status = "🟢 مفتوح للتسجيل (تحقق من آخر أجل)"

    specialty = detect_specialty(title)
    return category, specialty, status


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitorPro/6.0)"},
    )
    with urllib.request.urlopen(req, timeout=18) as resp:
        xml_data = resp.read()

    root = ElementTree.fromstring(xml_data)
    items = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        if title and link:
            items.append(
                {
                    "title": title,
                    "link": link,
                    "pubDate": pub_date,
                    "query": query,
                }
            )
    return items


def send_telegram_message(token, chat_id, message, retries=3):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": "false",
        }
    ).encode("utf-8")

    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                data=payload,
                method="POST",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=18) as resp:
                return resp.status == 200
        except Exception as e:
            print(f"محاولة {attempt}/{retries} فاشلة: {e}")
            if attempt < retries:
                time.sleep(1.5 * attempt)
    return False


def main():
    start_time = time.time()
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not bot_token or not chat_id:
        raise ValueError("خاصك تضيف TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID فـ Secrets.")

    seen = load_seen()
    total_found = 0
    new_entries = []

    # تنفيذ البحث بالتوازي لتسريع العملية
    with ThreadPoolExecutor(max_workers=len(SEARCH_QUERIES)) as executor:
        future_map = {executor.submit(fetch_rss_items, q): q for q in SEARCH_QUERIES}
        for future in as_completed(future_map):
            query = future_map[future]
            try:
                items = future.result()
                total_found += len(items)
                for item in items:
                    uid = normalize_key(item)
                    if uid in seen:
                        continue
                    if not is_recent_21_days(item["pubDate"], item["title"], MAX_AGE_DAYS):
                        continue

                    category, specialty, status = classify_entry(
                        item["title"], item["query"]
                    )
                    seen.add(uid)
                    new_entries.append(
                        {
                            "uid": uid,
                            "title": item["title"],
                            "link": item["link"],
                            "pubDate": item["pubDate"],
                            "category": category,
                            "specialty": specialty,
                            "status": status,
                        }
                    )
            except Exception as e:
                print(f"خطأ أثناء الفحص ({query}): {e}")

    sent_count = 0
    for entry in new_entries:
        safe_title = re.sub(r"[<>]", "", entry["title"])
        msg = (
            f"{entry['category']}\n"
            f"🎯 <b>التخصص:</b> {entry['specialty']}\n"
            f"📌 <b>الحالة:</b> {entry['status']}\n\n"
            f"📝 <b>العنوان:</b> {safe_title}\n"
            f"🗓️ <b>التاريخ:</b> {entry['pubDate']}\n"
            f"🔗 <a href=\"{entry['link']}\">فتح الرابط</a>"
        )
        if send_telegram_message(bot_token, chat_id, msg):
            sent_count += 1
            time.sleep(0.25)
        else:
            seen.discard(entry["uid"])

    save_seen(seen)
    elapsed = round(time.time() - start_time, 2)

    summary = (
        "⚡ <b>تقرير الفحص السريع (آخر 21 يوم)</b>\n"
        f"• النتائج المجلوبة: {total_found}\n"
        f"• إشعارات جديدة مرسلة: {sent_count}\n"
        f"• مدة التنفيذ: {elapsed}s"
    )
    send_telegram_message(bot_token, chat_id, summary)
    print(f"تم الفحص في {elapsed}s. المرسل: {sent_count}")


if __name__ == "__main__":
    main()
