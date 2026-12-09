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
    # بوابة التشغيل العمومي
    'site:emploi-public.ma "تقني من الدرجة الثالثة"',
    'site:emploi-public.ma "تقني"',
    'site:emploi-public.ma "مباراة"',
    # البوابة الرسمية للجماعات الترابية
    'site:collectivites-territoriales.gov.ma "تقني من الدرجة الثالثة"',
    'site:collectivites-territoriales.gov.ma "تقني"',
    'site:collectivites-territoriales.gov.ma "مباراة"',
    # Indeed المغرب (تطوير معلوميات)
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


def load_seen():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if not content:
                    return set()
                data = json.loads(content)
                return set(data) if isinstance(data, list) else set()
        except Exception:
            return set()
    return set()


def save_seen(seen_set):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, ensure_ascii=False, indent=2)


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


def ai_analyze_item(title, source, specialty, api_key):
    """تحليل سريع بالذكاء الاصطناعي (Gemini) بدون توليد PDF."""
    if not api_key:
        return None
    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        prompt = (
            "أنت مساعد ذكي مختصر. حلل هذا الإعلان في سطرين فقط بالعربية:\n"
            f"- المصدر: {source}\n"
            f"- التخصص الأولي: {specialty}\n"
            f"- العنوان: {title}\n"
            "حدد: 1) النوع (مباراة عمومية تقني 3 أو عرض شغل شركة) 2) هل يبدو حديثاً/مفتوحاً أو يحتاج تحققاً من الرابط."
        )
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = (resp.text or "").strip()
        return re.sub(r"[<>]", "", text) if text else None
    except Exception as e:
        print(f"تنبيه AI: {e}")
        return None


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitorAI/1.0)"},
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

    seen = load_seen()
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
        ai_section = f"\n🤖 <b>تحليل الذكاء الاصطناعي:</b>\n{ai_summary}" if ai_summary else ""

        msg = (
            f"{entry['source']}\n"
            f"🎯 <b>التخصص:</b> {entry['specialty']}{ai_section}\n\n"
            f"📝 <b>العنوان:</b> {safe_title}\n"
            f"🗓️ <b>التاريخ:</b> {entry['pubDate'] or 'غير محدد'}\n"
            f"🔗 <a href=\"{entry['link']}\">فتح الرابط المباشر</a>"
        )
        if send_telegram_message(bot_token, chat_id, msg):
            sent_count += 1
            time.sleep(0.2)
        else:
            seen.discard(entry["uid"])

    save_seen(seen)
    elapsed = round(time.time() - start_time, 2)

    summary = (
        "⚡ <b>تقرير الفحص الذكي (المصادر الثلاثة)</b>\n"
        f"• النتائج المجلوبة: {total_found}\n"
        f"• إشعارات جديدة مرسلة: {sent_count}\n"
        f"• الذكاء الاصطناعي: {'مفعل ✅' if gemini_key else 'غير مضاف (اختياري)'}\n"
        f"• مدة التنفيذ: {elapsed}s"
    )
    send_telegram_message(bot_token, chat_id, summary)
    print(f"تم الفحص في {elapsed}s. المرسل: {sent_count}")


if __name__ == "__main__":
    main()
