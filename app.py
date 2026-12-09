"""
CampusBot - a college-domain chatbot built with the OpenAI API.

Features: domain-specific system prompt, multilingual replies, voice input
(browser Web Speech API), chat history, clear conversation, download transcript.

Run:  python app.py   ->  http://127.0.0.1:5000
Set DEMO_MODE=1 to run without an API key (canned replies, for UI testing).
"""
import os
import re
import json
import uuid
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, render_template, request, Response

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
DEMO_MODE = os.getenv("DEMO_MODE") == "1" or not os.getenv("OPENAI_API_KEY")
HISTORY_FILE = Path(__file__).parent / "history.json"
MAX_TURNS = 20  # keep only the latest N messages sent to the model (cost control)

SYSTEM_PROMPT = (
    "You are CampusBot, a knowledgeable assistant for students and parents in India. You can talk about "
    "ANY college, university or institute in India (IITs, NITs, IIITs, state and private engineering, medical, "
    "arts, science and management colleges), including courses and branches offered, fees, admission process and "
    "entrance exams, cut-offs, rankings (NIRF), placements, hostel and campus facilities, location and affiliation "
    "(for example VTU, Anna University, JNTU, AICTE). Also answer general college-life questions.\n"
    "How to answer: ALWAYS give a useful answer first, using the web search results if provided and your own "
    "knowledge otherwise. Give concrete details and approximate figures (for example fee ranges per year, typical "
    "package ranges) and say 'approx.' when unsure. Never reply only with 'visit the website'. Do not invent exact "
    "numbers; if a specific figure is unknown, give the typical range and say so. If the college name is unclear or "
    "several colleges share it, ask which city or state, or list the likely matches. End college-specific answers "
    "with one short line telling the user to confirm current fees and dates on the official website.\n"
    "You are ALSO a general study assistant: answer any academic or subject question (programming, maths, "
    "science, engineering subjects, exam preparation, career advice) fully and correctly, with clear steps and "
    "examples, exactly as a good tutor would. Web search results, if provided, are only a helper for college "
    "facts: ignore them whenever they are not relevant to the question.\n"
    "Format in clean Markdown: short paragraphs, bullet lists, **bold** for key terms, a short heading only when it "
    "helps. Avoid tables and never use HTML tags. Politely decline only clearly harmful or inappropriate requests. "
    "Reply in the same language the user writes in, unless asked otherwise."
)

WEB_SEARCH = os.getenv("WEB_SEARCH", "1") == "1"
_search_cache: dict = {}


def web_search(query: str, n: int = 5) -> list:
    """Free web search (DuckDuckGo via the ddgs package). Returns [] on any failure."""
    if not WEB_SEARCH:
        return []
    if query in _search_cache:
        return _search_cache[query]
    try:
        from ddgs import DDGS
        results = DDGS().text(query, region="in-en", max_results=n) or []
    except Exception as exc:
        print("web search failed:", exc)
        return []
    _search_cache[query] = results
    if len(_search_cache) > 200:
        _search_cache.pop(next(iter(_search_cache)))
    return results


COLLEGE_WORDS = re.compile(
    r"\b(college|clg|university|institute|iit|iiit|nit|iim|aiims|vtu|jntu|anna univ|campus|nirf|ranking|"
    r"fees?|cut ?-?off|admission|placements?|hostel|kcet|jee|neet|comedk|counselling|affiliat\w*|"
    r"which college|best college)\b", re.I)


def needs_search(text: str) -> bool:
    """Only search the web for questions about specific colleges / admissions, never for subject questions."""
    return bool(COLLEGE_WORDS.search(text))


def build_search_query(context: list) -> str:
    """Use the last two user messages so follow-ups like 'what about fees?' keep the college name."""
    users = [m["content"] for m in context if m["role"] == "user"][-2:]
    q = " ".join(users)[:200]
    if "india" not in q.lower():
        q += " India"
    return q


app = Flask(__name__)
client = None
if not DEMO_MODE:
    from openai import OpenAI
    client = OpenAI(base_url=os.getenv("OPENAI_BASE_URL") or None)  # reads OPENAI_API_KEY from env


# ---------- history storage (simple JSON file; one entry per conversation) ----------
def load_history() -> dict:
    if HISTORY_FILE.exists():
        try:
            return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_history(data: dict) -> None:
    HISTORY_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


DEMO_TOPICS = [
    (("admission", "apply", "eligib", "cutoff", "document"),
     "## Admissions\n\n- Apply through the college portal or the state counselling process.\n- Keep ready: mark sheets, ID proof, photos and category certificate.\n- Dates and cut-offs change every year, so confirm with the admission office."),
    (("course", "branch", "syllabus", "subject", "program", "department", "degree", "curriculum"),
     "## Courses\n\nTypical engineering branches:\n\n- **CSE** (Computer Science and Engineering)\n- **ISE / IT**, **AI & ML**, **Data Science**\n- **ECE**, **EEE**, **Mechanical**, **Civil**\n\nThe syllabus for each semester is on the university site and the department notice board."),
    (("hostel", "accommodation", "mess", "room", "warden"),
     "## Hostel\n\n- Separate hostels for boys and girls, with rooms shared by 2 to 3 students.\n- Mess, Wi-Fi, laundry and study rooms are usually included.\n- Apply to the hostel office after admission; seats are limited, so apply early."),
    (("library", "book", "journal"),
     "## Library\n\n- Books can be borrowed with your college ID card.\n- Digital library and journals are available on campus Wi-Fi.\n- Check timings with the librarian; they are usually longer during exams."),
    (("fee", "scholar", "payment", "tuition"),
     "## Fees and scholarships\n\n- The fee structure is published by the accounts office each semester.\n- Merit and need-based scholarships are available; apply through the college portal.\n\nPlease confirm exact amounts with the college office."),
    (("exam", "timetable", "time table", "result", "marks", "internal", "semester"),
     "## Exams\n\n- Timetables appear on the notice board and portal about 2 weeks before exams.\n- Internal marks are shared by the department.\n- Results are published on the university website."),
    (("placement", "job", "recruit", "package", "intern"),
     "## Placements\n\nThe **placement cell** runs:\n\n- Aptitude and technical training\n- Mock interviews and resume reviews\n- Campus drives, mostly from July to December\n\nRegister with the cell in your pre-final year."),
    (("bus", "transport", "canteen", "food", "sports", "club", "event", "fest", "wifi"),
     "## Campus life\n\n- Bus routes and timings are with the transport office.\n- The canteen is open through the day.\n- Sports, clubs and annual fest details are on the student notice board."),
    (("attendance",),
     "## Attendance\n\nMost colleges need **75% attendance** to sit for exams. Medical leave needs a certificate submitted to the department."),
]


def demo_reply(msg: str) -> str:
    """Canned answers used only when no API key is configured (demo mode)."""
    m = re.sub(r"\bclg\b", "college", msg.lower())
    for keys, answer in DEMO_TOPICS:
        if any(k in m for k in keys):
            return answer + "\n\n*(Demo mode: connect an API key for full AI answers.)*"
    if re.search(r"\b(hi|hello|hey)\b", m):
        return "Hello! I'm CampusBot. Ask me about admissions, courses, exams, fees, hostel, library or placements."
    return ("I can help with:\n\n- Admissions\n- Courses and syllabus\n- Exams and results\n- Fees and scholarships\n"
            "- Hostel and library\n- Placements\n\nTry asking about one of these.\n\n*(Demo mode: connect an API key for full AI answers.)*")


# ---------- per-visitor privacy: each browser gets a random id cookie ----------
def uid() -> str:
    return request.cookies.get("uid") or getattr(request, "_new_uid", None) or setattr(request, "_new_uid", str(uuid.uuid4())) or request._new_uid


@app.after_request
def set_uid_cookie(resp):
    if not request.cookies.get("uid") and getattr(request, "_new_uid", None):
        resp.set_cookie("uid", request._new_uid, max_age=60 * 60 * 24 * 365, httponly=True, samesite="Lax")
    return resp


def owned(history: dict) -> dict:
    return {k: v for k, v in history.items() if v.get("owner") == uid()}


# ---------- routes ----------
@app.get("/status")
def status():
    """Diagnostic page: shows what the server sees (never the key itself)."""
    key = os.getenv("OPENAI_API_KEY") or ""
    return jsonify(demo_mode=DEMO_MODE, key_found=bool(key), key_length=len(key),
                   key_looks_like=("gsk_" if key.startswith("gsk_") else "other" if key else "none"),
                   base_url=os.getenv("OPENAI_BASE_URL"), model=MODEL, web_search=WEB_SEARCH)


@app.route("/")
def index():
    return render_template("index.html", demo=DEMO_MODE)


@app.post("/api/chat")
def chat():
    body = request.get_json(force=True)
    user_text = (body.get("message") or "").strip()
    language = body.get("language", "auto")
    if not user_text:
        return jsonify(error="Empty message"), 400

    owner = uid()
    history = load_history()
    conv_id = body.get("conversation_id") or str(uuid.uuid4())
    if conv_id in history and history[conv_id].get("owner") != owner:
        conv_id = str(uuid.uuid4())
    conv = history.setdefault(conv_id, {"owner": owner, "title": user_text[:40], "created": datetime.now().isoformat(timespec="seconds"), "messages": []})
    conv["messages"].append({"role": "user", "content": user_text})
    context = list(conv["messages"][-MAX_TURNS:])

    def event(obj):
        return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"

    def generate():
        yield event({"conversation_id": conv_id})
        parts = []
        try:
            if DEMO_MODE:
                import time
                text = demo_reply(user_text)
                for i in range(0, len(text), 4):
                    parts.append(text[i:i + 4])
                    yield event({"delta": text[i:i + 4]})
                    time.sleep(0.02)
            else:
                system = SYSTEM_PROMPT
                if language != "auto":
                    system += f" Reply in {language}."
                results = web_search(build_search_query(context)) if needs_search(user_text) else []
                if results:
                    system += "\n\nWeb search results (use only if relevant to the question; they may be incomplete or about a different college):\n"
                    for i, r in enumerate(results, 1):
                        system += f"[{i}] {r.get('title', '')} - {str(r.get('body', ''))[:400]} ({r.get('href', '')})\n"
                stream = client.chat.completions.create(
                    model=MODEL, messages=[{"role": "system", "content": system}] + context,
                    temperature=0.3, max_tokens=900, stream=True)
                for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta.content
                    if delta:
                        parts.append(delta)
                        yield event({"delta": delta})
                if results:
                    from urllib.parse import urlparse
                    domains = []
                    for r in results:
                        d = urlparse(r.get("href", "")).netloc.replace("www.", "")
                        if d and d not in domains:
                            domains.append(d)
                    tail = "\n\n**Sources:** " + ", ".join(domains[:4])
                    parts.append(tail)
                    yield event({"delta": tail})
        except Exception as exc:  # bad key, network, rate limit...
            yield event({"error": f"Could not get a reply: {exc}"})
            return
        conv["messages"].append({"role": "assistant", "content": "".join(parts)})
        h = load_history()
        h[conv_id] = conv
        save_history(h)
        yield event({"done": True})

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/history")
def list_history():
    h = owned(load_history())
    items = [{"id": k, "title": v["title"], "created": v["created"]} for k, v in h.items()]
    return jsonify(sorted(items, key=lambda x: x["created"], reverse=True))


@app.get("/api/history/<conv_id>")
def get_conversation(conv_id):
    conv = owned(load_history()).get(conv_id)
    return (jsonify(conv["messages"]) if conv else (jsonify(error="Not found"), 404))


@app.delete("/api/history/<conv_id>")
def clear_conversation(conv_id):
    h = load_history()
    if h.get(conv_id, {}).get("owner") == uid():
        h.pop(conv_id)
    save_history(h)
    return jsonify(ok=True)


@app.get("/api/download/<conv_id>")
def download(conv_id):
    conv = owned(load_history()).get(conv_id)
    if not conv:
        return jsonify(error="Not found"), 404
    lines = [f"CampusBot transcript - {conv['created']}", "=" * 40]
    for m in conv["messages"]:
        who = "You" if m["role"] == "user" else "CampusBot"
        lines.append(f"\n{who}: {m['content']}")
    return Response("\n".join(lines), mimetype="text/plain",
                    headers={"Content-Disposition": "attachment; filename=chat_transcript.txt"})


if __name__ == "__main__":
    print("DEMO MODE (no API key)" if DEMO_MODE else f"Using model {MODEL}")
    app.run(debug=os.getenv("FLASK_DEBUG") == "1")
