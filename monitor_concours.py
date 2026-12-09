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
MAX_AGE_DAYS = 14

save_seen(seen)
    summary_msg = f"✅ <b>تم الفحص بنجاح:</b> {sent_count} إعلان جديد."
    send_telegram_message(bot_token, chat_id, summary_msg)
    print(f"تم الفحص. عدد الإشعارات الجديدة المرسلة: {sent_count}")

# كلمات التخصصات المعلوماتية
TECH_SPECIALTIES = [
    "التنمية المعلوماتية",
    "تطوير المعلوميات",
    "الإعلاميات",
    "المعلوميات",
    "الشبكات",
    "développement informatique",
    "informatique",
    "développeur",
    "developer",
    "software",
    "full stack",
    "fullstack",
    "réseaux",
    "data",
    "it ",
]

# كلمات كاتدل على أن المباراة باقي ما بداش التسجيل ديالها أو إعلان قبلي
NOT_YET_OPEN_HINTS = [
    "قريباً",
    "قريب",
    "مرتقب",
    "مقبلة",
    "مشروع قرار",
    "إعلان عن تنظيم",
    "برمجة",
    "تعتزم",
    "à venir",
    "prochainement",
    "bientôt",
]

# كلمات كاتدل على شركات / القطاع الخاص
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

SEARCH_QUERIES = [
    # 1. مباريات تقني من الدرجة الثالثة (تخصص معلوميات / إعلاميات)
    '"تقني من الدرجة الثالثة" ("الإعلاميات" OR "التنمية المعلوماتية" OR "تطوير المعلوميات" OR "المعلوميات") المغرب when:14d',
    'site:emploi-public.ma "تقني من الدرجة الثالثة" when:14d',
    # 2. مباريات باقي ما بداش / إعلانات قبلية
    '"تقني من الدرجة الثالثة" ("قريباً" OR "مرتقب" OR "إعلان عن تنظيم" OR "تعتزم") المغرب when:14d',
    # 3. مناصب جديدة في شركات المعلوميات بالمغرب
    '("développeur" OR "développement informatique" OR "technicien informatique") ("recrute" OR "emploi" OR "maroc" OR "casablanca" OR "rabat" OR "tanger") when:14d',
    '"مطلوب" ("مطور" OR "مبرمج" OR "تقني معلوميات") المغرب when:14d',
]


def load_seen():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(seen_set):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, ensure_ascii=False, indent=2)


def is_recent(pub_date_str, max_days=MAX_AGE_DAYS):
    if not pub_date_str:
        return False
    try:
        dt = parsedate_to_datetime(pub_date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        age_days = (now - dt).total_seconds() / 86400.0
        return age_days <= max_days
    except Exception:
        return False


def detect_specialty(text):
    t = text.lower()
    found = []
    mapping = [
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
        ("data", "Data"),
        ("informatique", "Informatique"),
    ]
    for needle, label in mapping:
        if needle in t and label not in found:
            found.append(label)
    return " / ".join(found) if found else "معلوميات / تقني"


def classify_item(title, query):
    t = title.lower()
    q = query.lower()

    has_tech = any(k.lower() in t for k in TECH_SPECIALTIES) or (
        "تقني من الدرجة الثالثة" in title
    )
    if not has_tech and "emploi-public.ma" not in q:
        return None

    is_not_yet_open = any(k.lower() in t for k in NOT_YET_OPEN_HINTS)
    is_company = (
        any(k.lower() in t for k in COMPANY_HINTS)
        and "تقني من الدرجة الثالثة" not in title
        and "emploi-public.ma" not in q
    )

    if is_company:
        category = "💼 شركة معلوميات (قطاع خاص)"
        status = "🟢 عرض جديد (تحقق من رابط الشركة)"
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
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitor/2.0)"},
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        xml_data = resp.read()

    root = ElementTree.fromstring(xml_data)
    items = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        if title and link:
            items.append({"title": title, "link": link, "pubDate": pub_date})
    return items


def send_telegram_message(token, chat_id, message, retries=4):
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
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.status == 200
        except Exception as e:
            print(f"محاولة {attempt}/{retries} فاشلة لإرسال رسالة Telegram: {e}")
            if attempt < retries:
                time.sleep(2 * attempt)
    return False


def main():
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not bot_token or not chat_id:
        raise ValueError("خاصك تضيف TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID فـ Secrets.")

    seen = load_seen()
    new_notifications = []

    for query in SEARCH_QUERIES:
        try:
            items = fetch_rss_items(query)
            for item in items:
                uid = item["link"]
                if uid in seen:
                    continue
                if not is_recent(item["pubDate"], MAX_AGE_DAYS):
                    continue

                classified = classify_item(item["title"], query)
                if not classified:
                    continue

                category, specialty, status = classified
                seen.add(uid)
                new_notifications.append(
                    {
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
    for entry in new_notifications:
        safe_title = re.sub(r"[<>]", "", entry["title"])
        msg = (
            f"{entry['category']}\n"
            f"🎯 <b>التخصص:</b> {entry['specialty']}\n"
            f"📌 <b>الحالة:</b> {entry['status']}\n\n"
            f"📝 <b>العنوان:</b> {safe_title}\n"
            f"🗓️ <b>تاريخ النشر:</b> {entry['pubDate']}\n"
            f"🔗 <a href=\"{entry['link']}\">فتح الرابط</a>"
        )
        if send_telegram_message(bot_token, chat_id, msg):
            sent_count += 1
            time.sleep(0.5)
        else:
            seen.discard(entry["link"])

    save_seen(seen)
    print(f"تم الفحص. عدد الإشعارات الجديدة المرسلة: {sent_count}")


if __name__ == "__main__":
    main()
