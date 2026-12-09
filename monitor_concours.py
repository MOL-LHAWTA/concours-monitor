from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
from xml.etree import ElementTree

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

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


def ai_enrich_title(title, api_key):
    """تحليل سريع اختياري بـ Gemini API إذا توفر المفتاح."""
    if not api_key:
        return None
    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        prompt = (
            "حلل هذا العنوان الوظيفي/الإداري باختصار شديد (سطرين كحد أقصى بالعربية):\n"
            f"العنوان: {title}\n"
            "اذكر: الفئة (مباراة عمومية تقني 3 أو عرض شركة) + التخصص المحتمل."
        )
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        txt = (resp.text or "").strip()
        return txt if txt else None
    except Exception:
        return None


def _register_font_if_available():
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("AppFont", path))
                return "AppFont"
            except Exception:
                pass
    return "Helvetica"


def generate_talab_pdf(entity_name, output_path):
    """توليد طلب خطي رسمي بصيغة A4 نظيف مع مكان التوقيع."""
    applicant_name = os.environ.get("APPLICANT_NAME", "الاسم الكامل للمترشح").strip()
    applicant_cin = os.environ.get("APPLICANT_CIN", "رقم البطاقة الوطنية").strip()
    applicant_address = os.environ.get("APPLICANT_ADDRESS", "العنوان الكامل").strip()
    applicant_phone = os.environ.get("APPLICANT_PHONE", "رقم الهاتف").strip()
    applicant_diploma = os.environ.get(
        "APPLICANT_DIPLOMA", "دبلوم التقني - تخصص الإعلاميات / التنمية المعلوماتية"
    ).strip()

    font_name = _register_font_if_available()
    c = canvas.Canvas(output_path, pagesize=A4)
    width, height = A4

    margin_x = 55
    y = height - 65

    c.setFont(font_name, 11)
    c.drawString(margin_x, y, f"المترشح: {applicant_name}")
    y -= 18
    c.drawString(margin_x, y, f"رقم ب.ت.و: {applicant_cin}")
    y -= 18
    c.drawString(margin_x, y, f"العنوان: {applicant_address}")
    y -= 18
    c.drawString(margin_x, y, f"الهاتف: {applicant_phone}")

    y -= 35
    c.setFont(font_name, 12)
    c.drawRightString(width - margin_x, y, f"إلى السيد(ة): {entity_name}")

    y -= 35
    c.setFont(font_name, 13)
    c.drawCentredString(width / 2.0, y, "الموضوع: طلب الترشيح لمباراة توظيف تقني من الدرجة الثالثة")

    y -= 32
    c.setFont(font_name, 11)
    body_lines = [
        "سلام تام بوجود مولانا الإمام،",
        "",
        "وبعد، يشرفني أن أتقدم إلى سيادتكم بطلبي هذا قصد المشاركة في المباراة المفتوحة",
        "لتوظيف تقني من الدرجة الثالثة (تخصص الإعلاميات / التنمية المعلوماتية)،",
        f"وذلك بالمصلحة / الإدارة: {entity_name}.",
        "",
        f"وأحيطكم علماً أنني حاصل على: {applicant_diploma}، وأتوفر على المؤهلات التقنية",
        "والعملية المطلوبة لشغل هذا المنصب بكل جدية وانضباط.",
        "",
        "وتجدون رفقة هذا الطلب الوثائق المطلوبة في ملف الترشيح.",
        "",
        "وفي انتظار ردكم الكريم، تفضلوا بقبول أسمى عبارات الاحترام والتقدير.",
    ]

    for line in body_lines:
        if line == "":
            y -= 10
            continue
        c.drawRightString(width - margin_x, y, line)
        y -= 18

    y -= 35
    c.setFont(font_name, 11)
    c.drawRightString(width - margin_x - 30, y, "الإمضاء:")
    y -= 45
    c.line(width - margin_x - 160, y, width - margin_x, y)

    c.showPage()
    c.save()


def fetch_rss_items(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ar&gl=MA&ceid=MA:ar"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ConcoursMonitorPro/9.0)"},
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


def send_telegram_document(token, chat_id, file_path, caption, retries=3):
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    boundary = "----WebKitFormBoundary7MA4YWxkTrZu0gW"

    with open(file_path, "rb") as f:
        file_bytes = f.read()

    filename = os.path.basename(file_path)
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n".encode(
            "utf-8"
        ),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption}\r\n".encode(
            "utf-8"
        ),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{filename}\"\r\nContent-Type: application/pdf\r\n\r\n".encode(
            "utf-8"
        ),
        file_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)

    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                data=body,
                method="POST",
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "User-Agent": "Mozilla/5.0",
                },
            )
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.status == 200
        except Exception as e:
            print(f"محاولة {attempt}/{retries} لإرسال PDF فاشلة: {e}")
            if attempt < retries:
                time.sleep(1.5 * attempt)
    return False


def main():
    start_time = time.time()
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    custom_entity = os.environ.get("CUSTOM_TALAB_ENTITY", "").strip()

    if not bot_token or not chat_id:
        raise ValueError("خاصك تضيف TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID فـ Secrets.")

    # إذا حدد المستخدم جهة مخصصة لطلب خطي PDF، نولده ونرسله فوراً
    if custom_entity:
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = os.path.join(tmpdir, "Talab_Khati_A4.pdf")
            generate_talab_pdf(custom_entity, pdf_path)
            send_telegram_document(
                bot_token,
                chat_id,
                pdf_path,
                f"📄 طلب خطي (A4) جاهز للطباعة: {custom_entity}",
            )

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
    pdf_sent_count = 0

    with tempfile.TemporaryDirectory() as tmpdir:
        for entry in new_entries:
            safe_title = re.sub(r"[<>]", "", entry["title"])
            ai_note = ai_enrich_title(safe_title, gemini_key)
            ai_block = f"\n🤖 <b>تحليل AI:</b> {re.sub(r'[<>]', '', ai_note)}" if ai_note else ""

            msg = (
                f"{entry['source']}\n"
                f"🎯 <b>التخصص:</b> {entry['specialty']}{ai_block}\n\n"
                f"📝 <b>العنوان:</b> {safe_title}\n"
                f"🗓️ <b>التاريخ:</b> {entry['pubDate'] or 'غير محدد'}\n"
                f"🔗 <a href=\"{entry['link']}\">فتح الرابط المباشر</a>"
            )
            if send_telegram_message(bot_token, chat_id, msg):
                sent_count += 1
                time.sleep(0.2)

                # إذا كان إعلان تقني من الدرجة الثالثة، نولد ملف طلب خطي PDF ونرسله معه
                if "تقني" in safe_title or "technicien" in safe_title.lower():
                    short_slug = re.sub(r"[^A-Za-z0-9]+", "_", safe_title[:30]).strip("_") or "Concours"
                    pdf_path = os.path.join(tmpdir, f"Talab_{short_slug}.pdf")
                    generate_talab_pdf(safe_title[:120], pdf_path)
                    if send_telegram_document(
                        bot_token,
                        chat_id,
                        pdf_path,
                        f"📄 نموذج طلب خطي (A4) مقترح: {safe_title[:90]}",
                    ):
                        pdf_sent_count += 1
                        time.sleep(0.2)
            else:
                seen.discard(entry["uid"])

    save_seen(seen)
    elapsed = round(time.time() - start_time, 2)

    summary = (
        "⚡ <b>تقرير الفحص الشامل (المصادر الثلاثة)</b>\n"
        f"• النتائج المجلوبة: {total_found}\n"
        f"• إشعارات جديدة مرسلة: {sent_count}\n"
        f"• ملفات طلب خطي PDF مرسلة: {pdf_sent_count}\n"
        f"• مدة التنفيذ: {elapsed}s"
    )
    send_telegram_message(bot_token, chat_id, summary)
    print(f"تم الفحص في {elapsed}s. المرسل: {sent_count}, PDF: {pdf_sent_count}")


if __name__ == "__main__":
    main()
