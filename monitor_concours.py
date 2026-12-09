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
MAX_AGE_DAYS = 30

# كلمات مفتاحية للبحث على مباريات التقني من الدرجة الثالثة
SEARCH_QUERIES = [
    '"مباراة لتوظيف تقني من الدرجة الثالثة" المغرب when:30d',
    '"تقني من الدرجة الثالثة" "مباراة" المغرب when:30d',
    '"تقني من الدرجة الثالثة" "إعلان" المغرب when:30d',
    'site:emploi-public.ma "تقني من الدرجة الثالثة" when:30d',
    '"technicien 3ème grade" OR "technicien de 3ème grade" maroc when:30d',
]

# كلمات كاتبيّن واش فيها طابع معلوميات / تقني
SPECIALTY_HINTS = [
    ("التنمية المعلوماتية", "التنمية المعلوماتية"),
    ("تطوير المعلوميات", "تطوير المعلوميات"),
    ("الإعلاميات", "الإعلاميات"),
    ("المعلوميات", "المعلوميات"),
    ("الشبكات", "الشبكات"),
    ("développement informatique", "Développement Informatique"),
    ("informatique", "Informatique"),
    ("réseaux", "Réseaux"),
    ("ميكانيك", "الميكانيك"),
    ("كهرباء", "الكهرباء"),
    ("بناء / أشغال", "البناء والأشغال"),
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
            print(f"تنبيه: تعذر قراءة {STATE_FILE}، سيتم البدء بقائمة جديدة: {e}")
            return set()
    return set()


def save_seen(seen_set):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, ensure_ascii=False, indent=2)


def is_recent(pub_date_str, max_days=MAX_AGE_DAYS):
    if not pub_date_str:
        return True
    try:
        dt = parsedate_to_datetime(pub_date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        age_days = (now - dt).total_seconds() / 86400.0
        return age_days <= max_days
    except Exception:
        return True


def detect_specialty(text):
    t = text.lower()
    found = []
    for needle, label in SPECIALTY_HINTS:
        if needle in t and label not in found:
            found.append(label)
    return " / ".join(found) if found else "حسب الإعلان (تحقق من الرابط)"


def is_grade_3_concours(title):
    t = title.lower()
    markers = [
        "تقني من الدرجة الثالثة",
        "تقني الدرجة الثالثة",
        "technicien 3ème grade",
        "technicien de 3ème grade",
        "3ème grade",
    ]
    return any(m in t for m in markers)


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitor/3.0)"},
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
    new_items = []

    for query in SEARCH_QUERIES:
        try:
            items = fetch_rss_items(query)
            for item in items:
                uid = item["link"]
                if uid in seen:
                    continue
                if not is_recent(item["pubDate"], MAX_AGE_DAYS):
                    continue
                if not is_grade_3_concours(item["title"]):
                    continue

                seen.add(uid)
                new_items.append(item)
        except Exception as e:
            print(f"خطأ أثناء الفحص ({query}): {e}")

    sent_count = 0
    for item in new_items:
        safe_title = re.sub(r"[<>]", "", item["title"])
        specialty = detect_specialty(item["title"])
        msg = (
            "🏛️ <b>مباراة: تقني من الدرجة الثالثة</b>\n"
            f"🎯 <b>التخصص:</b> {specialty}\n"
            "📌 <b>التسجيل:</b> تحقق من آخر أجل داخل الإعلان (قد يكون مفتوحاً)\n\n"
            f"📝 <b>العنوان:</b> {safe_title}\n"
            f"🗓️ <b>تاريخ النشر:</b> {item['pubDate'] or 'غير محدد'}\n"
            f"🔗 <a href=\"{item['link']}\">فتح الإعلان</a>"
        )
        if send_telegram_message(bot_token, chat_id, msg):
            sent_count += 1
            time.sleep(0.5)
        else:
            seen.discard(item["link"])

    save_seen(seen)
    print(f"تم الفحص. عدد الإشعارات الجديدة المرسلة: {sent_count}")


if __name__ == "__main__":
    main()
