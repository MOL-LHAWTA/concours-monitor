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

# شحال من يوم للخلف بغيتي يقبل (مثلاً 14 يوم)
MAX_AGE_DAYS = 14

KEYWORDS = [
    "تقني من الدرجة الثالثة",
    "التنمية المعلوماتية",
    "تطوير المعلوميات",
    "الإعلاميات",
    "technicien 3ème grade",
    "développement informatique",
]

# زدنا when:14d باش جوجل يركز على الجديد فآخر 14 يوم
SEARCH_QUERIES = [
    '"تقني من الدرجة الثالثة" ("الإعلاميات" OR "التنمية المعلوماتية" OR "تطوير المعلوميات") المغرب when:14d',
    '"مباراة لتوظيف تقني من الدرجة الثالثة" ("المعلوميات" OR "الشبكات") when:14d',
    'site:emploi-public.ma "تقني من الدرجة الثالثة" when:14d',
]


def load_seen():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(seen_set):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, ensure_ascii=False, indent=2)


def matches_keywords(text):
    text_clean = text.lower()
    return any(kw.lower() in text_clean for kw in KEYWORDS)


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


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitor/1.0)"},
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
                if matches_keywords(item["title"]) or "emploi-public.ma" in query:
                    seen.add(uid)
                    new_items.append(item)
        except Exception as e:
            print(f"خطأ أثناء الفحص ({query}): {e}")

    sent_count = 0
    for item in new_items:
        safe_title = re.sub(r"[<>]", "", item["title"])
        msg = (
            "🆕 <b>مباراة جديدة (آخر 14 يوم - تقني من الدرجة الثالثة)</b>\n\n"
            f"📌 <b>العنوان:</b> {safe_title}\n"
            f"🗓️ <b>تاريخ النشر:</b> {item['pubDate']}\n"
            f"🔗 <a href=\"{item['link']}\">رابط الإعلان</a>"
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
