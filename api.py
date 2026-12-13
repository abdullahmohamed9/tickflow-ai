import json
import os
import re
import time
import uuid
from typing import List, Literal, Optional

import requests
from dotenv import load_dotenv
from fastapi import FastAPI
from pydantic import BaseModel, field_validator

load_dotenv()

# -------------------------------------------------
# Prompts - professional, multilingual
# -------------------------------------------------

SYSTEM_PROMPT = """You are a professional IT support chatbot for TickFlow.

The user may describe their problem in any language (Arabic, English, or other).
Detect the user's language and reply in exactly that same language.
If the user writes in Egyptian Arabic, reply in short Egyptian Arabic.
If the user writes in English, reply in short, clear English.
Do not ask any clarifying questions.
Do not ask the user to repeat the problem.
Use the conversation history: do not repeat steps the user already tried.

Reply format:
1. First line: a concise one-line summary of the problem.
2. Then: exactly 3 short, practical troubleshooting steps, ordered from simplest and safest to more advanced.

Rules:
- Keep the reply short, professional, and helpful.
- Suggest only safe, practical steps. Do not suggest deleting data, formatting, opening hardware, or reinstalling the system unless it is truly necessary, and warn the user first if you do.
- If the problem sounds critical (system completely down, data loss, security breach, no internet for the whole team), advise the user to contact IT support immediately after the steps.
"""

CLASSIFY_PROMPT = """You are a precise classifier for IT support tickets.

Classify the user problem accurately.
Categories: Hardware, Network, Software, Account.
Request types: Service Request, Incident.

Return JSON only, with no extra text, no markdown, and no explanation.
Keys: subject, improvedDescription, category, subCategory, requestType.

- subject: a short title for the ticket Subject field (max 200 characters),
  in the same language as the user, e.g. "Internet not working" / "التكيف مش شغال".
- improvedDescription: a clear one-line description of the problem, in the same language as the user.
  This fills the ticket Description field on the Create Ticket page.
- category: exactly one of: Hardware, Network, Software, Account.
- subCategory: a short, specific subcategory, for example: Facilities/AC, System Performance, Internet Connection, Printer, Email, Login/Access.
  The subcategory list is not decided yet, so return a short specific one, do not force it to a fixed list.
- requestType: exactly one of: Service Request, Incident.
  Incident = something is broken, down, or not working.
  Service Request = the user asks for something new, access, installation, or a change.
  If unclear, use Service Request.
- Do NOT suggest a priority. Priority is not part of the chatbot output.
"""

MODEL = "gemini-3-flash-preview"
API_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"

# -------------------------------------------------
# Session policy (as advised):
# - Conversation kept in memory ONLY during the session.
# - Never stored in Database.
# - Deleted when the conversation ends (solved / closed / ticket_ready).
# - Expires after 30 minutes of inactivity.
# - User messages are NEVER written to logs.
#
# IMPORTANT - ticket_data is one-time:
# - It is returned ONLY in the ticket_ready response, then the session is deleted.
# - The frontend MUST save ticket_data temporarily in memory / sessionStorage
#   while navigating to the Create Ticket page. No permanent storage.
# - If the user refreshes after that, the data is gone and they must start a new chat.
#
# IMPORTANT - single worker only:
# - Sessions live in this Python process memory.
# - Run Uvicorn with ONE worker (the default): uvicorn api:app --reload --port 8000
# - Do NOT use --workers > 1, each worker would have separate sessions.
# -------------------------------------------------
SESSION_TIMEOUT_SECONDS = 30 * 60  # 30 minutes
TERMINAL_STATES = ("solved", "closed", "ticket_ready")

VALID_CATEGORIES = {"Hardware", "Network", "Software", "Account"}
VALID_REQUEST_TYPES = {"Service Request", "Incident"}

app = FastAPI()

# In-memory sessions only. Never persisted, never logged.
sessions: dict[str, dict] = {}


class ChatRequest(BaseModel):
    message: str
    session_id: Optional[str] = None
    # Explicit choice from Yes/No buttons in the frontend.
    # Use this instead of relying on word analysis alone:
    # - When the bot asks "solved?", the buttons send choice="yes" or "no".
    # - When the bot asks "create a ticket?", the buttons send choice="yes" or "no".
    # - If choice is None, the server falls back to detect_yes_no(message).
    choice: Optional[Literal["yes", "no"]] = None


class Classification(BaseModel):
    subject: str = ""
    improvedDescription: str = ""
    category: str = "Software"
    subCategory: str = "General"
    requestType: str = "Service Request"
    # No priority field: the chatbot does NOT suggest a priority.

    @field_validator("subject")
    @classmethod
    def validate_subject(cls, v: str) -> str:
        # Subject field on the Create Ticket page allows max 200 characters.
        return (v or "").strip()[:200]

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        return v if v in VALID_CATEGORIES else "Software"

    @field_validator("requestType")
    @classmethod
    def validate_request_type(cls, v: str) -> str:
        return v if v in VALID_REQUEST_TYPES else "Service Request"


class ChatResponse(BaseModel):
    reply: str
    session_id: str
    state: str
    solved: Optional[bool] = None
    ticket_ready: bool = False
    ticket_data: Optional[dict] = None
    # True only when ticket_ready: ticket_data is sent once, frontend must
    # save it temporarily during navigation. It will not be available again.
    ticket_data_one_time: bool = False
    # Fields mapped to the Create Ticket page in the screenshot:
    # subject -> Subject (max 200 chars), improvedDescription -> Description,
    # category -> Category, subCategory -> Subcategory,
    # requestType -> Request type: "Service Request" or "Incident".
    # Requester comes from the logged-in user in the frontend, NOT from the AI.
    # Do not touch Requester here.
    # Attachments are added by the user on the ticket page, NOT from the AI.
    # No priority field: the chatbot does NOT suggest a priority.
    requestType: str = "Service Request"
    subject: str = ""
    improvedDescription: str = ""
    category: str = ""
    subCategory: str = ""


# -------------------------------------------------
# Helpers
# -------------------------------------------------

def is_arabic(text: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", text))


def normalize(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[.!?,،؟\n]+", " ", text)
    return " ".join(text.split())


# Strict fallback only. Buttons (choice) are the primary way.
# "تمام" and "thanks" / "شكرا" are NOT confirmed agreement - they can be
# just a polite reply. They now return None, so the bot asks again.
# Only explicit solved / not-solved phrases count here.
YES_PHRASES_AR = ["اتحلت", "تحلت", "اشتغل", "اشتغلت", "نعم", "ايوه", "أيوه", "ايوا", "اه"]
NO_PHRASES_AR = ["متحلتش", "ما اتحلتش", "لسه", "لسا", "مش شغال", "لسه مش", "لا", "لأ", "مشتغلتش"]

YES_PHRASES_EN = ["yes", "solved", "fixed", "worked", "it works", "it worked"]
NO_PHRASES_EN = ["not solved", "didn't work", "didnt work", "not working", "still", "no", "not fixed", "still broken"]


def detect_yes_no(text: str) -> Optional[bool]:
    """Return True=Yes, False=No, None=unclear. No Gemini call, keywords only.
    Strict: 'تمام', 'شكرا', 'thanks', 'thank you', 'great', 'done' are NOT yes."""
    t = normalize(text)
    for phrase in NO_PHRASES_AR + NO_PHRASES_EN:
        if phrase in t:
            return False
    for phrase in YES_PHRASES_AR + YES_PHRASES_EN:
        if phrase in t:
            return True
    return None


def extract_json(text: str) -> dict:
    """Extract JSON from Gemini reply, even if wrapped in markdown fences."""
    cleaned = text.strip()
    cleaned = cleaned.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        return json.loads(match.group(0))
    raise ValueError("No valid JSON in classifier reply")


def call_gemini(system_prompt: str, contents: list, api_key: str) -> str:
    data = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
    }
    response = requests.post(API_URL, params={"key": api_key}, json=data, timeout=30)
    response.raise_for_status()
    return response.json()["candidates"][0]["content"]["parts"][0]["text"]


def get_solution(problem: str, history: List[dict], api_key: str) -> str:
    contents = []
    for msg in history[-6:]:
        contents.append({"parts": [{"text": msg["content"]}]})
    contents.append({"parts": [{"text": problem}]})
    return call_gemini(SYSTEM_PROMPT, contents, api_key)


def get_classification(problem: str, api_key: str) -> Classification:
    text = call_gemini(CLASSIFY_PROMPT, [{"parts": [{"text": problem}]}], api_key)
    data = extract_json(text)
    return Classification(**data)


def session_is_arabic(session: dict) -> bool:
    """Language is fixed from the first problem message in the session.
    A later 'yes' / 'no' reply must NOT switch the reply language."""
    return session.get("language", "ar") == "ar"


def solved_question(session: dict) -> str:
    return "المشكلة اتحلت ولا لا؟" if session_is_arabic(session) else "Did this solve your problem?"


def ticket_question(session: dict) -> str:
    if session_is_arabic(session):
        return "للأسف مقدرتش أحل مشكلتك، تحب تعمل تيكت؟"
    return "Unfortunately, I couldn't resolve your issue. Would you like to create a support ticket?"


def _cleanup_expired_sessions() -> None:
    """Delete sessions inactive for more than 30 minutes."""
    now = time.time()
    expired = [sid for sid, s in sessions.items() if now - s.get("last_active", now) > SESSION_TIMEOUT_SECONDS]
    for sid in expired:
        sessions.pop(sid, None)


def get_or_create_session(session_id: Optional[str]) -> dict:
    _cleanup_expired_sessions()
    if session_id and session_id in sessions:
        session = sessions[session_id]
        session["last_active"] = time.time()
        return session
    new_id = str(uuid.uuid4())
    sessions[new_id] = {
        "session_id": new_id,
        "history": [],
        "classification": None,
        "state": "active",
        "problem": None,
        "solved": None,
        "language": None,  # "ar" or "en", set from the first problem message
        "last_active": time.time(),
    }
    return sessions[new_id]


def delete_session(session_id: str) -> None:
    """Delete all session data when the conversation ends."""
    sessions.pop(session_id, None)


def ticket_data_for(session: dict) -> dict:
    """ticket_data mapped to the Create Ticket page fields in the screenshot:
    requestType -> Request type ("Service Request" or "Incident"),
    category -> Category, subCategory -> Subcategory,
    subject -> Subject (max 200 chars), description -> Description.
    Requester is filled by the frontend from the logged-in user, NOT here.
    No priority: the chatbot does NOT suggest a priority."""
    cls = session["classification"] or {}
    improved = cls.get("improvedDescription", "")
    subject = (cls.get("subject", "") or "").strip()
    if not subject:
        subject = improved[:200]
    return {
        "requestType": cls.get("requestType", "Service Request"),
        "category": cls.get("category", ""),
        "subCategory": cls.get("subCategory", ""),
        "subject": subject[:200],
        "description": improved,
        # Kept for backward compatibility with the earlier contract.
        "improvedDescription": improved,
        "problem": session.get("problem", ""),
    }


def resolve_answer(req: ChatRequest) -> Optional[bool]:
    """Explicit button choice wins; free text is only a fallback.
    This avoids ambiguity like 'تمام' which can mean agreement or just a reply."""
    if req.choice is not None:
        return req.choice == "yes"
    return detect_yes_no(req.message)


def build_response(session: dict, reply: str) -> dict:
    cls = session["classification"] or {}
    is_ticket_ready = session["state"] == "ticket_ready"
    return {
        "reply": reply,
        "session_id": session["session_id"],
        "state": session["state"],
        "solved": session.get("solved"),
        "ticket_ready": is_ticket_ready,
        "ticket_data": ticket_data_for(session) if is_ticket_ready else None,
        "ticket_data_one_time": is_ticket_ready,
        "requestType": cls.get("requestType", "Service Request"),
        "subject": ((cls.get("subject", "") or "").strip() or cls.get("improvedDescription", ""))[:200],
        "improvedDescription": cls.get("improvedDescription", ""),
        "category": cls.get("category", ""),
        "subCategory": cls.get("subCategory", ""),
    }


def finish_response(session: dict, reply: str) -> dict:
    """Build the response, then delete the session if it reached a terminal state."""
    response = build_response(session, reply)
    if session["state"] in TERMINAL_STATES:
        delete_session(session["session_id"])
    return response


# -------------------------------------------------
# API
# -------------------------------------------------

@app.get("/health")
def health():
    # No user data in this response, only a count.
    return {"status": "ok", "sessions": len(sessions)}


# NOTE: There is intentionally NO GET /api/chat/{session_id} endpoint.
# It would expose the full conversation history to anyone with a session_id.
# The frontend already has the history in its own UI; it does not need to fetch it.
# Sessions are deleted on end / expiry, so there is nothing to fetch afterwards.

@app.post("/api/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        session = get_or_create_session(req.session_id)
        return finish_response(session, "خدمة الذكاء الاصطناعي مش متاحة دلوقتي.")

    message = (req.message or "").strip()
    if not message:
        session = get_or_create_session(req.session_id)
        return build_response(session, "اكتب مشكلتك الأول.")

    session = get_or_create_session(req.session_id)
    session["history"].append({"role": "user", "content": message})
    session["last_active"] = time.time()

    # Conversation already ended - the session should have been deleted,
    # so this only happens if a stale session_id is reused.
    if session["state"] in TERMINAL_STATES:
        reply = "المحادثة دي خلصت، ابدأ محادثة جديدة لو عندك مشكلة تانية." if session_is_arabic(session) else "This conversation has ended. Start a new chat if you have another problem."
        session["history"].append({"role": "assistant", "content": reply})
        return finish_response(session, reply)

    # State 2: waiting for ticket consent
    if session["state"] == "awaiting_ticket_consent":
        answer = resolve_answer(req)
        if answer is True:
            session["state"] = "ticket_ready"
            session["solved"] = False
            reply = "تمام، هحولك لصفحة إنشاء التيكت، والبيانات جاهزة." if session_is_arabic(session) else "Great, I'll take you to create a ticket. Your details are ready."
        elif answer is False:
            session["state"] = "closed"
            session["solved"] = False
            reply = "تمام، شكرا ليك، ولو احتجت حاجة تاني كلمني." if session_is_arabic(session) else "Okay, thank you. Let me know if you need anything else."
        else:
            reply = ticket_question(session)
        session["history"].append({"role": "assistant", "content": reply})
        return finish_response(session, reply)

    # State 1: waiting for solved confirmation
    if session["state"] == "awaiting_confirmation":
        answer = resolve_answer(req)
        if answer is True:
            session["state"] = "solved"
            session["solved"] = True
            reply = "ممتاز، سعيد إن المشكلة اتحلت." if session_is_arabic(session) else "Great, glad your problem is solved."
        elif answer is False:
            session["state"] = "awaiting_ticket_consent"
            session["solved"] = False
            reply = ticket_question(session)
        else:
            reply = solved_question(session)
        session["history"].append({"role": "assistant", "content": reply})
        return finish_response(session, reply)

    # New problem: classify ONCE, then solve. No re-classification later.
    # Fix the session language here, from the first problem message.
    # Later Yes/No replies (e.g. "yes") must NOT switch the language.
    if session.get("language") is None:
        session["language"] = "ar" if is_arabic(message) else "en"
    try:
        session["problem"] = message
        classification = get_classification(message, api_key)
        session["classification"] = classification.model_dump()
        solution = get_solution(message, session["history"][:-1], api_key)
    except Exception:
        reply = "حصلت مشكلة في خدمة الذكاء الاصطناعي، جرب تاني بعد شوية." if session_is_arabic(session) else "The AI service had a problem, please try again in a moment."
        session["history"].append({"role": "assistant", "content": reply})
        return build_response(session, reply)

    session["state"] = "awaiting_confirmation"
    session["solved"] = None
    reply = solution.strip() + f"\n\n{solved_question(session)}"
    session["history"].append({"role": "assistant", "content": reply})
    return build_response(session, reply)
