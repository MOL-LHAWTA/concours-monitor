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
                raw = f.read().strip()
                if not raw:
                    return set(), 0
                data = json.loads(raw)
                if isinstance(data, list):
                    return set(data), 0
                if isinstance(data, dict):
                    return set(data.get("seen", [])), int(data.get("last_update_id", 0))
        except Exception as e:
            print(f"تنبيه تحميل الحالة: {e}")
    return set(), 0


def save_state(seen_set, last_update_id):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {"seen": sorted(list(seen_set)), "last_update_id": last_update_id},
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


def def ask_gemini_rest(prompt, api_key):
    if not api_key:
        return "⚠️ خاصك تزيد GEMINI_API_KEY فـ Secrets."

    models = ["gemini-2.5-flash", "gemini-2.0-flash"]
    last_error = "خطأ غير معروف"

    for model_name in models:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={urllib.parse.quote(api_key)}"
        )
        payload = json.dumps(
            {"contents": [{"parts": [{"text": prompt}]}]}
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                res_data = json.loads(resp.read().decode("utf-8"))
                candidates = res_data.get("candidates") or []
                if candidates:
                    parts = ((candidates[0].get("content") or {}).get("parts")) or []
                    txt = "".join(p.get("text", "") for p in parts).strip()
                    if txt:
                        return re.sub(r"[<>]", "", txt)[:1800]
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            last_error = f"HTTP {e.code} ({model_name}): {err_body[:200]}"
            print(last_error)
        except Exception as e:
            last_error = f"{model_name}: {e}"
            print(last_error)

    return f"⚠️ تعذر الرد من AI:\n{re.sub(r'[<>]', '', last_error)}"




def send_telegram_message(token, chat_id, message, retries=3):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": message[:4000],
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
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status == 200
        except Exception as e:
            print(f"محاولة إرسال {attempt}/{retries} فاشلة: {e}")
            if attempt < retries:
                time.sleep(1.5 * attempt)
    return False


def reply_to_user_messages(token, target_chat_id, gemini_key, last_update_id):
    url = f"https://api.telegram.org/bot{token}/getUpdates?offset={last_update_id + 1}&timeout=3"
    max_id = last_update_id
    replied = 0

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if not data.get("ok"):
                return max_id, replied

            for upd in data.get("result", []):
                uid = int(upd.get("update_id", 0))
                if uid > max_id:
                    max_id = uid

                msg = upd.get("message") or {}
                chat = msg.get("chat") or {}
                cid = str(chat.get("id", ""))
                txt = (msg.get("text") or "").strip()

                if not txt or cid != str(target_chat_id):
                    continue

                if not gemini_key:
                    ans = "⚠️ زيد GEMINI_API_KEY فـ Secrets باش نقدر نجاوبك بالذكاء الاصطناعي."
                else:
                    ans = ask_gemini_rest(
                        "أجب باختصار ووضوح بالدارجة أو العربية لمترشح مغربي يبحث عن مباريات تقني الدرجة 3 ووظائف التطوير:\n"
                        + txt,
                        gemini_key,
                    ) or "ما قدرتش نجاوب دابا، عاود جرب من بعد."

                formatted = (
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    "🤖 <b>جواب AI</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{ans}\n"
                    "━━━━━━━━━━━━━━━━━━━━━━"
                )
                if send_telegram_message(token, target_chat_id, formatted):
                    replied += 1
                    time.sleep(0.3)
    except Exception as e:
        print(f"خطأ قراءة رسائل Telegram: {e}")

    return max_id, replied


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitor/10.0)"},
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


def main():
    start_time = time.time()
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    if not bot_token or not chat_id:
        raise ValueError("خاصك تضيف TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID فـ Secrets.")

    seen, last_update_id = load_state()
    last_update_id, chat_replies = reply_to_user_messages(
        bot_token, chat_id, gemini_key, last_update_id
    )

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
        ai_note = None
        if gemini_key:
            ai_note = ask_gemini_rest(
                f"لخص في سطر واحد: واش هاد الإعلان مباراة تقني 3 ولا عرض شركة، وشنو التخصص؟ العنوان: {safe_title}",
                gemini_key,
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
        if ai_note:
            lines.append("")
            lines.append(f"✨ <b>قراءة AI:</b>\n<i>{ai_note}</i>")
        lines.append("")
        lines.append(f"🔗 <a href=\"{entry['link']}\">فتح الرابط المباشر</a>")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")

        if send_telegram_message(bot_token, chat_id, "\n".join(lines)):
            sent_count += 1
            time.sleep(0.2)
        else:
            seen.discard(entry["uid"])

    save_state(seen, last_update_id)
    elapsed = round(time.time() - start_time, 2)

    summary = (
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🚀 <b>تقرير الفحص — Concours Monitor</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔎 <b>النتائج المجلوبة:</b> <code>{total_found}</code>\n"
        f"📩 <b>إشعارات جديدة:</b> <code>{sent_count}</code>\n"
        f"💬 <b>ردود AI:</b> <code>{chat_replies}</code>\n"
        f"⏱️ <b>المدة:</b> <code>{elapsed}s</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )
    send_telegram_message(bot_token, chat_id, summary)
    print(f"تم في {elapsed}s | المرسل: {sent_count} | ردود: {chat_replies}")


if __name__ == "__main__":
    main()
