"""
CampusBot - a college-domain chatbot built with the OpenAI API.

Features: domain-specific system prompt, multilingual replies, voice input
(browser Web Speech API), chat history, clear conversation, download transcript.

Run:  python app.py   ->  http://127.0.0.1:5000
Set DEMO_MODE=1 to run without an API key (canned replies, for UI testing).
"""
import os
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
    "You are CampusBot, a friendly assistant for a college. Help students with "
    "admissions, courses and syllabus, exam and timetable queries, fees and "
    "scholarships, hostel, library, placements and campus life. Keep answers "
    "short, clear and well structured. Format replies in clean Markdown: short paragraphs, "
    "bullet or numbered lists, **bold** for key terms, and a short heading only when it helps. "
    "Avoid tables and never use HTML tags. If you do not know a college-specific "
    "fact (exact dates, fees), say so and advise contacting the college office "
    "instead of guessing. Politely decline topics unrelated to college life. "
    "Always reply in the same language the user writes in, unless asked otherwise."
)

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


def demo_reply(msg: str) -> str:
    m = msg.lower()
    if "fee" in m or "scholar" in m:
        return ("Fees and scholarships (demo reply)\n- Fee structure is published by the accounts office each semester.\n"
                "- Merit and need-based scholarships are available; apply through the college portal.\n"
                "Please confirm exact amounts with the college office.")
    if "exam" in m or "timetable" in m:
        return ("Exam timetables are released on the college notice board and portal about 2 weeks "
                "before the exams. Check your department notice section for the latest schedule.")
    if "placement" in m:
        return ("## Placements overview\n\nThe **placement cell** helps students get jobs through campus drives.\n\n"
                "- Aptitude and technical training\n- Mock interviews and resume reviews\n- Internships that can lead to offers\n\n"
                "| Stage | When |\n|---|---|\n| Registration | Pre-final year |\n| Drives | July to December |\n\n"
                "Check the college portal for exact dates.")
    return ("Hello! I'm CampusBot. Ask me about admissions, courses, exams, fees, hostel, library or placements.")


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
                stream = client.chat.completions.create(
                    model=MODEL, messages=[{"role": "system", "content": system}] + context,
                    temperature=0.4, max_tokens=700, stream=True)
                for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta.content
                    if delta:
                        parts.append(delta)
                        yield event({"delta": delta})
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
