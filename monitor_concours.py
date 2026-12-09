import json
import os
import re
import urllib.parse
import urllib.request
from xml.etree import ElementTree

STATE_FILE = "seen_concours.json"

# الكلمات المفتاحية لي كنقلبوا عليها
KEYWORDS = [
    "تقني من الدرجة الثالثة",
    "التنمية المعلوماتية",
    "تطوير المعلوميات",
    "الإعلاميات",
    "technicien 3ème grade",
    "développement informatique",
]

# مصادر البحث (عبر Google News RSS كمصدر مرن وسريع)
SEARCH_QUERIES = [
    '"تقني من الدرجة الثالثة" ("الإعلاميات" OR "التنمية المعلوماتية" OR "تطوير المعلوميات") المغرب',
    '"مباراة لتوظيف تقني من الدرجة الثالثة" "المعلوميات" OR "الشبكات"',
    'site:emploi-public.ma "تقني من الدرجة الثالثة"',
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


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitor/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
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


def send_telegram_message(token, chat_id, message):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": "false",
        }
    ).encode("utf-8")

    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status == 200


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
                if matches_keywords(item["title"]) or "emploi-public.ma" in query:
                    seen.add(uid)
                    new_items.append(item)
        except Exception as e:
            print(f"خطأ أثناء الفحص ({query}): {e}")

    for item in new_items:
        safe_title = re.sub(r"[<>]", "", item["title"])
        msg = (
            "📢 <b>مباراة محتملة جديدة (تقني من الدرجة الثالثة)</b>\n\n"
            f"📌 <b>العنوان:</b> {safe_title}\n"
            f"🗓️ <b>التاريخ:</b> {item['pubDate'] or 'غير محدد'}\n"
            f"🔗 <a href=\"{item['link']}\">رابط الإعلان</a>"
        )
        send_telegram_message(bot_token, chat_id, msg)

    save_seen(seen)
    print(f"تم الفحص. عدد الإشعارات الجديدة المرسلة: {len(new_items)}")


if __name__ == "__main__":
    main()
