"""Test all conversation scenarios for api.py v2 without calling real Gemini.

Run from tickflow-ai folder:
    python test_scenarios.py

Needs: fastapi, httpx (TestClient dependency).
"""

import os
import sys

os.environ["GEMINI_API_KEY"] = "test-key"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import api
from fastapi.testclient import TestClient

# Mock Gemini: no real calls, fixed solution + classification
# AC not working = Incident (something broken). No priority: chatbot does not suggest one.
api.get_classification = lambda problem, key: api.Classification(
    subject="التكيف مش شغال",
    improvedDescription="التكيف مش شغال",
    category="Hardware",
    subCategory="Facilities/AC",
    requestType="Incident",
)
api.get_solution = lambda problem, history, key: "ملخص: التكيف مش شغال.\n1. اتأكد من الفيشة.\n2. غير بطاريات الريموت.\n3. اتأكد من مفتاح التكيف."

client = TestClient(api.app)

passed = 0
failed = 0


def check(name, condition):
    global passed, failed
    if condition:
        print(f"PASS: {name}")
        passed += 1
    else:
        print(f"FAIL: {name}")
        failed += 1


def new_chat(message):
    r = client.post("/api/chat", json={"message": message})
    assert r.status_code == 200, r.text
    return r.json()


# 1. detect_yes_no
check("yes عربي - اه اتحلت", api.detect_yes_no("اه اتحلت") is True)
check("تمام وحدها ليست موافقة مؤكدة", api.detect_yes_no("تمام") is None)
check("no عربي - لا لسه متحلتش", api.detect_yes_no("لا لسه متحلتش") is False)
check("no عربي - لسه", api.detect_yes_no("لسه") is False)
check("yes إنجليزي - yes solved", api.detect_yes_no("yes, solved") is True)
check("no إنجليزي - not solved", api.detect_yes_no("not solved") is False)
check("unclear - مش عارف", api.detect_yes_no("مش عارف") is None)

# 2. JSON validation
check("extract JSON مع ```json", api.extract_json('```json\n{"improvedDescription":"x","category":"Hardware","subCategory":"y","requestType":"Incident"}\n```')["category"] == "Hardware")
bad = api.Classification(improvedDescription="x", category="Wrong", subCategory="y", requestType="Wrong")
check("validation يرجع defaults للـ category/requestType الغلط", bad.category == "Software" and bad.requestType == "Service Request")
check("validation: لا يوجد priority في التصنيف", not hasattr(bad, "priority"))

# 3. Scenario A: عربي + اتحلت
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
check("A1: أول رسالة -> awaiting_confirmation", s["state"] == "awaiting_confirmation")
check("A2: classification اتخزنت مرة واحدة", s["category"] == "Hardware" and s["requestType"] == "Incident")
check("A3: history محفوظ", len(api.sessions[sid]["history"]) == 2)
s2 = client.post("/api/chat", json={"message": "اه اتحلت", "session_id": sid}).json()
check("A4: اه اتحلت -> solved", s2["state"] == "solved" and s2["solved"] is True)

# 4. Scenario B: عربي + متحلتش + موافقة على تيكت
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
s2 = client.post("/api/chat", json={"message": "لا لسه متحلتش", "session_id": sid}).json()
check("B1: متحلتش -> awaiting_ticket_consent", s2["state"] == "awaiting_ticket_consent" and s2["solved"] is False)
s3 = client.post("/api/chat", json={"message": "اه", "session_id": sid}).json()
check("B2: موافقة -> ticket_ready", s3["state"] == "ticket_ready" and s3["ticket_ready"] is True)
check("B3: ticket_data جاهز للفرونت إند", s3["ticket_data"] is not None and s3["ticket_data"]["category"] == "Hardware")
# Create Ticket form mapping (from the screenshot)
td = s3["ticket_data"]
check("B4: ticket_data على أساس الفورم - requestType", td["requestType"] == "Incident")
check("B5: ticket_data على أساس الفورم - subject/description", td["subject"] == "التكيف مش شغال" and td["description"] == "التكيف مش شغال" and len(td["subject"]) <= 200)
check("B6: ticket_data على أساس الفورم - category/subCategory", td["subCategory"] == "Facilities/AC" and td["category"] == "Hardware")
check("B7: ticket_data من غير priority", "priority" not in td)

# 5. Scenario C: متحلتش + رفض التيكت
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
client.post("/api/chat", json={"message": "لا", "session_id": sid})
s3 = client.post("/api/chat", json={"message": "لا", "session_id": sid}).json()
check("C1: رفض التيكت -> closed", s3["state"] == "closed")

# 6. Scenario D: إنجليزي + solved
s = new_chat("My AC is not working")
sid = s["session_id"]
check("D1: إنجليزي -> awaiting_confirmation + سؤال إنجليزي", s["state"] == "awaiting_confirmation" and "Did this solve" in s["reply"])
s2 = client.post("/api/chat", json={"message": "yes, solved", "session_id": sid}).json()
check("D2: yes solved -> solved", s2["state"] == "solved")

# 7. Scenario E: رد مش واضح -> يفضل يسأل تاني
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
s2 = client.post("/api/chat", json={"message": "مش عارف", "session_id": sid}).json()
check("E1: رد مش واضح -> يفضل awaiting_confirmation", s2["state"] == "awaiting_confirmation")

# 8. Buttons: explicit choice wins over ambiguous words
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
# "تمام" alone is ambiguous, but a Yes button sends choice="yes" explicitly
s2 = client.post("/api/chat", json={"message": "تمام", "session_id": sid, "choice": "yes"}).json()
check("G1: زر Yes -> solved حتى لو الكلمة مبهمة", s2["state"] == "solved" and s2["solved"] is True)

s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
s2 = client.post("/api/chat", json={"message": "تمام", "session_id": sid, "choice": "no"}).json()
check("G2: زر No -> awaiting_ticket_consent حتى لو الكلمة مبهمة", s2["state"] == "awaiting_ticket_consent")

s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
client.post("/api/chat", json={"message": "لا", "session_id": sid, "choice": "no"})
s3 = client.post("/api/chat", json={"message": "أيوه", "session_id": sid, "choice": "yes"}).json()
check("G4: زر Yes للتيكت -> ticket_ready + one_time", s3["state"] == "ticket_ready" and s3["ticket_data_one_time"] is True and s3["ticket_data"] is not None)

# 9. Session policy: delete on end + 30 min expiry, no DB
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
client.post("/api/chat", json={"message": "اه اتحلت", "session_id": sid})
check("F1: الجلسة تتمسح بعد solved", sid not in api.sessions)

s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
client.post("/api/chat", json={"message": "لا", "session_id": sid})
client.post("/api/chat", json={"message": "اه", "session_id": sid})
check("F2: الجلسة تتمسح بعد ticket_ready", sid not in api.sessions)

s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
import time as _time
api.sessions[sid]["last_active"] = _time.time() - (31 * 60)
s2 = client.post("/api/chat", json={"message": "اه اتحلت", "session_id": sid}).json()
check("F3: جلسة منتهية 31 دقيقة -> جلسة جديدة", s2["session_id"] != sid)
check("F4: لا يوجد تخزين دائم - sessions في الذاكرة فقط", isinstance(api.sessions, dict))

# 10. Language fixed from first message, strict Yes/No, no GET history endpoint
check("H1: تمام ليست موافقة مؤكدة", api.detect_yes_no("تمام") is None)
check("H2: thanks ليست موافقة مؤكدة", api.detect_yes_no("thanks") is None)
check("H3: شكرا ليست موافقة مؤكدة", api.detect_yes_no("شكرا") is None)
check("H4: اه اتحلت موافقة صريحة", api.detect_yes_no("اه اتحلت") is True)
check("H5: yes solved موافقة صريحة", api.detect_yes_no("yes, solved") is True)

# Arabic problem, then a "yes" in English (button sends message="yes") must stay Arabic
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
check("H6: لغة الجلسة عربي من أول رسالة", api.sessions[sid]["language"] == "ar")
s2 = client.post("/api/chat", json={"message": "yes", "session_id": sid, "choice": "yes"}).json()
check("H7: زر Yes بالإنجليزي لا يغير لغة الرد العربي", s2["state"] == "solved" and "ممتاز" in s2["reply"])

# English problem, then Arabic "نعم" must stay English
s = new_chat("My AC is not working")
sid = s["session_id"]
check("H8: لغة الجلسة إنجليزي من أول رسالة", api.sessions[sid]["language"] == "en")
s2 = client.post("/api/chat", json={"message": "نعم", "session_id": sid, "choice": "yes"}).json()
check("H9: زر Yes بالعربي لا يغير لغة الرد الإنجليزي", s2["state"] == "solved" and "Great" in s2["reply"])

# GET history endpoint removed
s = new_chat("التكيف مش راضي يشتغل")
sid = s["session_id"]
r = client.get(f"/api/chat/{sid}")
check("H10: GET /api/chat/{id} اتشال (404)", r.status_code == 404)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
