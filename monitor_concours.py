import json
import os
import re
import time
import urllib.parse
import urllib.request
from xml.etree import ElementTree

STATE_FILE = "seen_concours.json"

SEARCH_QUERIES = [
    "تقني من الدرجة الثالثة المغرب",
    "مباراة لتوظيف تقني من الدرجة الثالثة",
    "site:emploi-public.ma تقني",
    "technicien 3eme grade maroc",
    "recrutement developpeur informatique maroc",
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


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitor/4.0)"},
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
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.status == 200
        except Exception as e:
            print(f"محاولة {attempt}/{retries} فاشلة: {e}")
            if attempt < retries:
                time.sleep(2 * attempt)
    return False


def main():
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not bot_token or not chat_id:
        raise ValueError("خاصك تضيف TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID فـ Secrets.")

    seen = load_seen()
    total_found = 0
    new_items = []

    for query in SEARCH_QUERIES:
        try:
            items = fetch_rss_items(query)
            total_found += len(items)
            print(f"[{query}] -> {len(items)} نتائج")
            for item in items:
                uid = item["link"]
                if uid not in seen:
                    seen.add(uid)
                    new_items.append(item)
        except Exception as e:
            print(f"خطأ أثناء الفحص ({query}): {e}")

    sent_count = 0
    for item in new_items[:15]:
        safe_title = re.sub(r"[<>]", "", item["title"])
        msg = (
            "📌 <b>إعلان / منصب جديد محتمل</b>\n\n"
            f"📝 <b>العنوان:</b> {safe_title}\n"
            f"🗓️ <b>التاريخ:</b> {item['pubDate'] or 'غير محدد'}\n"
            f"🔗 <a href=\"{item['link']}\">فتح الرابط</a>"
        )
        if send_telegram_message(bot_token, chat_id, msg):
            sent_count += 1
            time.sleep(0.4)
        else:
            seen.discard(item["link"])

    save_seen(seen)

    summary = (
        "🤖 <b>تقرير الفحص</b>\n"
        f"• إجمالي النتائج المجلوبة: {total_found}\n"
        f"• إشعارات جديدة مرسلة: {sent_count}"
    )
    ok = send_telegram_message(bot_token, chat_id, summary)
    print(f"إرسال التقرير إلى Telegram: {'نجح' if ok else 'فشل'}")


if __name__ == "__main__":
    main()
