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
MAX_AGE_DAYS = 45
OLD_YEAR_MARKERS = ["2019", "2020", "2021", "2022", "2023", "2024"]

SEARCH_QUERIES = [
    'site:emploi-public.ma "تقني من الدرجة الثالثة"',
    'site:emploi-public.ma "تقني"',
    'site:emploi-public.ma "مباراة"',
    'site:collectivites-territoriales.gov.ma "تقني من الدرجة الثالثة"',
    'site:collectivites-territoriales.gov.ma "تقني"',
    'site:collectivites-territoriales.gov.ma "مباراة"',
    'site:ma.indeed.com ("développeur" OR "developer" OR "fullstack" OR "full stack")',
    'site:ma.indeed.com ("développement" OR "informatique" OR "software" OR "web")',
]

SPECIALTY_HINTS = [
    ("التنمية المعلوماتية", "التنمية المعلوماتية"),
    ("تطوير المعلوميات", "تطوير المعلوميات"),
    ("الإعلاميات", "الإعلاميات"),
    ("المعلوميات", "المعلوميات"),
    ("الشبكات", "الشبكات"),
    ("développement informatique", "Développement Informatique"),
    ("développeur", "Développeur"),
    ("web developer", "Web Developer"),
    ("fullstack", "Full Stack"),
    ("full stack", "Full Stack"),
    ("software", "Software"),
    ("informatique", "Informatique"),
]


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if not content:
                    return {"seen": [], "last_update_id": 0}
                data = json.loads(content)
                if isinstance(data, list):
                    return {"seen": data, "last_update_id": 0}
                if isinstance(data, dict):
                    return {
                        "seen": data.get("seen", []),
                        "last_update_id": data.get("last_update_id", 0),
                    }
        except Exception:
            pass
    return {"seen": [], "last_update_id": 0}


def save_state(seen_set, last_update_id):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {
                "seen": sorted(list(seen_set)),
                "last_update_id": last_update_id,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )


def normalize_key(item):
    clean_title = re.sub(r"\s+", " ", item["title"].strip().lower())
    return f"{item['link'].strip()}|{clean_title}"


def is_valid_freshness(pub_date_str, title, max_days=MAX_AGE_DAYS):
    if any(yr in title for yr in OLD_YEAR_MARKERS):
        return False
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


def detect_specialty(title):
    t = title.lower()
    found = []
    for needle, label in SPECIALTY_HINTS:
        if needle in t and label not in found:
            found.append(label)
    return " / ".join(found) if found else "حسب الإعلان"


def detect_source_label(query):
    q = query.lower()
    if "emploi-public.ma" in q:
        return "🏛️ بوابة التشغيل العمومي (emploi-public.ma)"
    if "collectivites-territoriales.gov.ma" in q:
        return "🏢 بوابة الجماعات الترابية (collectivites-territoriales)"
    if "indeed.com" in q:
        return "💼 Indeed المغرب (تطوير معلوميات)"
    return "📌 مصدر رسمي"


def ask_gemini(prompt, api_key):
    if not api_key:
        return "⚠️ خاصك تزيد GEMINI_API_KEY فـ GitHub Secrets باش نقدر نجاوبك."
    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = (resp.text or "").strip()
        return re.sub(r"[<>]", "", text) if text else "ما قدرتش نولد جواب دابا."
    except Exception as e:
        return f"⚠️ خطأ من الذكاء الاصطناعي: {e}"


def ai_analyze_item(title, source, specialty, api_key):
    if not api_key:
        return None
    prompt = (
        "أنت مساعد ذكي مختصر. حلل هذا الإعلان في سطرين فقط بالعربية:\n"
        f"- المصدر: {source}\n"
        f"- التخصص الأولي: {specialty}\n"
        f"- العنوان: {title}\n"
        "حدد: 1) النوع (مباراة عمومية تقني 3 أو عرض شغل شركة) 2) هل يبدو حديثاً/مفتوحاً أو يحتاج تحققاً من الرابط."
    )
    res = ask_gemini(prompt, api_key)
    return None if res.startswith("⚠️") else res


def fetch_telegram_updates(token, offset):
    url = f"https://api.telegram.org/bot{token}/getUpdates?offset={offset}&timeout=5"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("ok"):
                return data.get("result", [])
    except Exception as e:
        print(f"خطأ في جلب رسائل Telegram: {e}")
    return []


def handle_user_chat(bot_token, target_chat_id, gemini_key, last_update_id):
    """قراءة الرسائل التي أرسلها المستخدم للبوت والرد عليها بـ Gemini AI."""
    updates = fetch_telegram_updates(bot_token, last_update_id + 1)
    max_id = last_update_id
    replied = 0

    for upd in updates:
        upd_id = upd.get("update_id", 0)
        if upd_id > max_id:
            max_id = upd_id

        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id", ""))
        text = (msg.get("text") or "").strip()

        if not text or chat_id != str(target_chat_id):
            continue

        system_prompt = (
            "أنت مساعد ذكي شخصي لمترشح مغربي يبحث عن مباريات تقني من الدرجة الثالثة "
            "ووظائف التطوير المعلوماتي. أجب بالدارجة المغربية أو العربية الواضحة وبشكل عملي ومباشر:\n\n"
            f"سؤال المستخدم: {text}"
        )
        reply = ask_gemini(system_prompt, gemini_key)
        formatted_reply = (
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🤖 <b>جواب الذكاء الاصطناعي</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{reply}\n"
            "━━━━━━━━━━━━━━━━━━━━━━"
        )
        if send_telegram_message(bot_token, target_chat_id, formatted_reply):
            replied += 1
            time.sleep(0.3)

    return max_id, replied


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitorAI/3.0)"},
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
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    if not bot_token or not chat_id:
        raise ValueError("خاصك تضيف TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID فـ Secrets.")

    state = load_state()
    seen = set(state["seen"])
    last_update_id = state["last_update_id"]

    # 1. الرد على أي رسائل أرسلتها للبوت في Telegram
    last_update_id, chat_replies = handle_user_chat(
        bot_token, chat_id, gemini_key, last_update_id
    )

    # 2. البحث عن المباريات وعروض الشغل الجديدة
    total_found = 0
    new_entries = []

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
                    if not is_valid_freshness(item["pubDate"], item["title"], MAX_AGE_DAYS):
                        continue

                    seen.add(uid)
                    new_entries.append(
                        {
                            "uid": uid,
                            "title": item["title"],
                            "link": item["link"],
                            "pubDate": item["pubDate"],
                            "source": detect_source_label(item["query"]),
                            "specialty": detect_specialty(item["title"]),
                        }
                    )
            except Exception as e:
                print(f"خطأ أثناء الفحص ({query}): {e}")

    sent_count = 0
    for entry in new_entries:
        safe_title = re.sub(r"[<>]", "", entry["title"])
        ai_summary = ai_analyze_item(
            safe_title, entry["source"], entry["specialty"], gemini_key
        )

        lines = [
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"<b>{entry['source']}</b>",
            f"🎯 <b>التخصص:</b> <code>{entry['specialty']}</code>",
        ]
        if entry["pubDate"]:
            lines.append(f"🗓️ <b>التاريخ:</b> {entry['pubDate']}")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"📌 <b>الإعلان:</b>\n{safe_title}")

        if ai_summary:
            lines.append("")
            lines.append(f"✨ <b>قراءة AI:</b>\n<i>{ai_summary}</i>")

        lines.append("")
        lines.append(f"🔗 <a href=\"{entry['link']}\">فتح الرابط المباشر</a>")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")

        msg = "\n".join(lines)
        if send_telegram_message(bot_token, chat_id, msg):
            sent_count += 1
            time.sleep(0.2)
        else:
            seen.discard(entry["uid"])

    save_state(seen, last_update_id)
    elapsed = round(time.time() - start_time, 2)
    ai_status = "مفعل ✅" if gemini_key else "غير مضاف"

    summary = (
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🚀 <b>تقرير الفحص — Concours Monitor</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔎 <b>النتائج المجلوبة:</b> <code>{total_found}</code>\n"
        f"📩 <b>إشعارات جديدة:</b> <code>{sent_count}</code>\n"
        f"💬 <b>ردود AI على رسائلك:</b> <code>{chat_replies}</code>\n"
        f"✨ <b>الذكاء الاصطناعي:</b> {ai_status}\n"
        f"⏱️ <b>مدة التنفيذ:</b> <code>{elapsed}s</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )
    send_telegram_message(bot_token, chat_id, summary)
    print(f"تم الفحص في {elapsed}s. المرسل: {sent_count}, ردود الشات: {chat_replies}")


if __name__ == "__main__":
    main()
