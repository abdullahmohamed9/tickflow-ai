"""Terminal test client for api.py v2.

Run api.py first in another terminal:
    uvicorn api:app --reload --port 8000

Then run:
    python chatbot.py

It keeps one session_id, so history + state work exactly like the frontend will use them.

Session policy (same as api.py):
- session_id kept in memory only, during this run.
- No Database, no log files, no saved messages.
- When the conversation ends (solved / closed / ticket_ready),
  session_id is cleared locally and the server deletes the session.
- Language is fixed by the server from the first problem message.
  A later Yes/No reply must not switch the language.
- No GET history call: this client never fetches history, it only
  POSTs to /api/chat, like the frontend should.
- Strict Yes/No: buttons send the explicit choice field. Words like
  "تمام" / "thanks" alone are NOT treated as confirmed agreement.
"""

import requests

API_URL = "http://127.0.0.1:8000/api/chat"


def _is_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


def main():
    session_id = None
    last_state = None
    session_is_arabic = True  # set from the first problem message
    print("TickFlow AI - اكتب مشكلتك (خروج / exit للخروج)")
    while True:
        # Simulate the frontend Yes/No buttons: when the bot is waiting for
        # a confirmation or ticket consent, ask for 1=Yes / 2=No and send
        # the explicit choice field, instead of relying on free-text words.
        # The message sent with a button uses the session language, so it
        # cannot switch the reply language.
        choice = None
        if last_state in ("awaiting_confirmation", "awaiting_ticket_consent"):
            pick = input("\nاختار: 1 = نعم / 2 = لا (أو اكتب ردك): ").strip()
            if pick == "1":
                choice = "yes"
                problem = "نعم" if session_is_arabic else "yes"
            elif pick == "2":
                choice = "no"
                problem = "لا" if session_is_arabic else "no"
            else:
                problem = pick
                if problem.lower() in ("خروج", "exit", "quit"):
                    break
                if not problem:
                    continue
        else:
            problem = input("\n> ").strip()
            if problem.lower() in ("خروج", "exit", "quit"):
                break
            if not problem:
                continue
            if session_id is None:
                session_is_arabic = _is_arabic(problem)
        try:
            payload = {"message": problem, "session_id": session_id}
            if choice is not None:
                payload["choice"] = choice
            resp = requests.post(API_URL, json=payload, timeout=60)
        except requests.RequestException:
            print("\nالسيرفر مش شغال. شغل api.py الأول على بورت 8000.")
            break
        if resp.status_code != 200:
            print(f"\nخطأ من السيرفر: {resp.status_code}")
            print(resp.text)
            continue
        data = resp.json()
        session_id = data.get("session_id")
        last_state = data.get("state")
        print(f"\n{data.get('reply', '')}")
        print(f"\n[state={data.get('state')} solved={data.get('solved')} ticket_ready={data.get('ticket_ready')}]")
        if data.get("ticket_ready"):
            print("Ticket data for frontend (one-time - save it temporarily, no permanent storage):")
            print(data.get("ticket_data"))
            print("\nالمحادثة خلصت - الفرونت إند هيحولك لصفحة إنشاء التيكت.")
            session_id = None  # clear local session, server already deleted it
            break
        if data.get("state") == "solved":
            print("\nالمحادثة خلصت - المشكلة اتحلت.")
            session_id = None
            break
        if data.get("state") == "closed":
            print("\nالمحادثة خلصت.")
            session_id = None
            break


if __name__ == "__main__":
    main()
