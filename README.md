# TickFlow AI Chatbot

AI chatbot for TickFlow IT support ticketing.
User describes a problem, the bot replies in the user's language
(Egyptian Arabic or English) with a one-line summary + exactly 3 safe steps,
then asks if the problem is solved. If not, it offers to create a ticket.

## Files
- `api.py` — FastAPI service, `POST /api/chat`
- `chatbot.py` — terminal client for testing (run api.py first)
- `requirements.txt` — Python dependencies
- `test_scenarios.py` — 42 scenario tests

## Run locally
```powershell
py -m venv venv
.\venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
copy .env.example .env
# put your real GEMINI_API_KEY in .env
py -m uvicorn api:app --reload --port 8000
```

Test at http://127.0.0.1:8000/docs, or in a second terminal:
```powershell
py chatbot.py
```

## Run on a server
```bash
uvicorn api:app --host 0.0.0.0 --port 8000
```
Set `GEMINI_API_KEY` as a server environment variable.
Do NOT upload a real `.env` file. Use one uvicorn worker only.

## API
Request: `{"message": "...", "session_id": "...", "choice": "yes"|"no"}`
Response: `{"reply": "...", "session_id": "...", "state": "awaiting_confirmation|awaiting_ticket_consent|ticket_ready|solved|closed", "solved": false, "ticket_ready": false, "ticket_data": {...}}`

## Create Ticket auto-fill (matches the Create Ticket page)
When `ticket_ready` is true, `ticket_data` is sent once:
- `requestType` -> Request type: "Service Request" or "Incident"
  (Incident = something broken/down, Service Request = asking for something new/access)
- `category` -> Category: Hardware, Network, Software, Account
- `subCategory` -> Subcategory: short specific one from the AI, list not decided yet
- `subject` -> Subject (max 200 characters)
- `description` -> Description (the improved description)
- No priority: the chatbot does NOT suggest a priority.
- `requester` is NOT in ticket_data: the frontend fills it from the logged-in user. Do not touch it here.
- Attachments are added by the user on the ticket page, not by the AI.

Sessions live in memory only, are deleted when the conversation ends,
expire after 30 minutes of inactivity, and user messages are never logged.
