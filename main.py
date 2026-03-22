import json
import os
import re
import time
import requests
from fastapi import FastAPI, Request
import uvicorn
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL_NAME = os.getenv("OPENAI_MODEL_NAME")
INTERAKT_API_KEY = os.getenv("INTERAKT_API_KEY")

GOOGLE_SCRIPT_URL = "https://script.google.com/macros/s/AKfycbzHLeBNBEZUPVV-u8uZwsKORKDgtjxFKTdzfNwgdSskzfbox4jGaTZMOMDQNOxwmqhO/exec"

SPARES_ALLOWED_SENDERS = {
    "919930600959": "Admin Trial"
}

FINAL_MODEL = OPENAI_MODEL_NAME if OPENAI_MODEL_NAME else "gpt-4.1-mini"

print("OpenAI key loaded:", "Yes" if OPENAI_API_KEY else "No")
print("Interakt key loaded:", "Yes" if INTERAKT_API_KEY else "No")
print("Raw OPENAI_MODEL_NAME:", OPENAI_MODEL_NAME)
print("Final model being used:", FINAL_MODEL)

client = OpenAI(api_key=OPENAI_API_KEY)
app = FastAPI()
print("=== SPAREGB VERSION LIVE ===")

conversation_memory = {}
processed_message_ids = {}
recent_reply_tracker = {}
recent_outbound_messages = {}

WARRANTY_FORM_LINK = "https://forms.gle/35diESZ1qvxMbZPN7"
WARRANTY_REGISTRATION_LINK = "https://docs.google.com/forms/d/e/1FAIpQLSeVaEc4JjD5WkAOgdS2vhi111K1P0E1I3LRL2jXzzNXbyGGkw/viewform"

ADDRESS_TEXT = """We are an exclusively online business.

Our address is:
Industrial Tools Corporation
Block E3, Unit No. 3 and 4
Parasnath Complex
Near Pipeline, Valpada, Bhiwandi - 421302
"""

WARRANTY_POLICY_TEXT = """Our warranty policy is:

- Warranty is applicable on all Tomahawk products.
- Cordless power tools and heat guns: motor is covered.
- Electric power tools: armature and field coil are covered.
- Warranty validity is 6 months from purchase date.
- Warranty does not cover misuse, accidental damage, or issues after 6 months.
"""

PRODUCT_KEYWORDS = [
    "cleaning blower",
    "wireless blower",
    "leaf blower",
    "cordless air blower",
    "impact wrench",
    "impact drill",
    "impact driver",
    "cordless screwdriver",
    "drill machine",
    "mini chainsaw",
    "chain saw",
    "chainsaw",
    "laser level",
    "laser leveller",
    "laser leveler",
    "distance meter",
    "heat gun",
    "drill bits",
    "drill bit",
    "chain tensioner",
    "chain tensioner kit",
    "battery",
    "charger",
    "sprayer",
    "drill",
    "laser",
    "grinder",
    "blower",
    "welding",
    "compressor",
    "polisher",
    "sander",
    "ratchet",
    "fan",
    "meter",
    "moto",
]

REPLY_COOLDOWN_SECONDS = 8
MEDIA_BURST_SECONDS = 12
DEDUP_TTL_SECONDS = 600
OUTBOUND_ECHO_TTL_SECONDS = 120


def load_bot_instructions():
    try:
        with open("bot_instructions.md", "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        print("Could not read bot_instructions.md:", e)
        return "You are a WhatsApp customer support assistant for Tomahawk Tools."


BOT_INSTRUCTIONS = load_bot_instructions()


def normalize_text(text: str) -> str:
    text = str(text).lower().strip()
    text = re.sub(r"\s+", " ", text)
    return text


def now_ts() -> float:
    return time.time()


def normalize_phone(phone: str) -> str:
    if not phone:
        return ""
    return re.sub(r"\D", "", str(phone))


def get_default_state():
    return {
        "active_flow": "",
        "step": "",
        "waiting_human": False,
        "last_bot_reply_type": "",
        "last_user_message_ts": 0,
        "last_media_ts": 0,
        "menu_shown": False,
        "issue_data": {
            "product_name": "",
            "problem": "",
            "photo_video_status": ""
        },
        "sales_data": {
            "product_name": "",
            "quantity": "",
            "use_case": "",
            "spare_part_name": ""
        },
        "order_data": {
            "order_id": ""
        }
    }


def load_state(phone: str):
    if phone not in conversation_memory:
        conversation_memory[phone] = get_default_state()
    return conversation_memory[phone]


def smart_extract_all_entities(state, user_message):
    extracted_product = extract_product_name(user_message)

    if extracted_product and not state["issue_data"].get("product_name"):
        state["issue_data"]["product_name"] = extracted_product

    if looks_like_problem(user_message):
        state["issue_data"]["problem"] = user_message

    extracted_qty = extract_quantity(user_message)
    if extracted_product and not state["sales_data"].get("product_name"):
        state["sales_data"]["product_name"] = extracted_product

    if extracted_qty and not state["sales_data"].get("quantity"):
        state["sales_data"]["quantity"] = extracted_qty

    return state


def cleanup_old_entries():
    current = now_ts()

    old_ids = [k for k, v in processed_message_ids.items() if current - v > DEDUP_TTL_SECONDS]
    for k in old_ids:
        processed_message_ids.pop(k, None)

    old_replies = [k for k, v in recent_reply_tracker.items() if current - v > DEDUP_TTL_SECONDS]
    for k in old_replies:
        recent_reply_tracker.pop(k, None)

    old_outbound = []
    for phone, entry in recent_outbound_messages.items():
        if current - entry.get("ts", 0) > OUTBOUND_ECHO_TTL_SECONDS:
            old_outbound.append(phone)
    for phone in old_outbound:
        recent_outbound_messages.pop(phone, None)


def remember_outbound_message(phone: str, message: str):
    recent_outbound_messages[phone] = {
        "message": normalize_text(message),
        "ts": now_ts()
    }


def is_recent_outbound_echo(phone: str, message: str) -> bool:
    if not message:
        return False

    entry = recent_outbound_messages.get(phone)
    if not entry:
        return False

    if now_ts() - entry["ts"] > OUTBOUND_ECHO_TTL_SECONDS:
        return False

    return normalize_text(message) == entry["message"]


def send_interakt_message(phone: str, message: str):
    try:
        phone = normalize_phone(phone)[-10:]

        response = requests.post(
            "https://api.interakt.ai/v1/public/message/",
            headers={
                "Authorization": f"Basic {INTERAKT_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "countryCode": "+91",
                "phoneNumber": phone,
                "type": "Text",
                "data": {"message": message}
            },
            timeout=30
        )
        response.raise_for_status()
        remember_outbound_message(phone, message)
        print("Interakt response:", response.status_code, response.text)
    except requests.RequestException as e:
        print("Interakt send error:", e)


def send_message_once(phone: str, message: str, reply_key: str, force: bool = False):
    current = now_ts()
    phone = normalize_phone(phone)[-10:]
    tracker_key = f"{phone}:{reply_key}"

    if not force:
        last_sent = recent_reply_tracker.get(tracker_key)
        if last_sent and (current - last_sent) < REPLY_COOLDOWN_SECONDS:
            print(f"Skipped duplicate reply for {tracker_key}")
            return

    send_interakt_message(phone, message)
    recent_reply_tracker[tracker_key] = current


def get_message_id(payload: dict) -> str:
    message_obj = payload.get("data", {}).get("message", {})
    possible_keys = ["id", "message_id", "wamid", "whatsapp_message_id", "_id"]

    for key in possible_keys:
        value = message_obj.get(key) or payload.get("data", {}).get(key)
        if value:
            return str(value)

    phone = payload.get("data", {}).get("customer", {}).get("phone_number", "")
    msg = message_obj.get("message", "") or ""
    media_url = message_obj.get("media_url", "") or ""
    created = (
        message_obj.get("received_at_utc")
        or message_obj.get("created_at")
        or payload.get("timestamp")
        or ""
    )
    return f"{phone}|{msg}|{media_url}|{created}"


def is_duplicate_event(message_id: str) -> bool:
    current = now_ts()
    if message_id in processed_message_ids:
        return True
    processed_message_ids[message_id] = current
    return False


def is_media_message(payload: dict) -> bool:
    try:
        message_type = str(payload["data"]["message"].get("message_content_type", "")).lower()
        media_url = payload["data"]["message"].get("media_url", "")
        return bool(media_url) or message_type in {"image", "video", "audio", "document", "sticker"}
    except Exception:
        return False


def is_vague_followup(text: str) -> bool:
    vague_messages = {
        "hi", "hello", "hii", "hey", "ok", "okay", "yes", "haan", "hm",
        "any update", "update", "please check", "check", "hello sir",
        "help", "help me", "urgent", "sir", "madam", "status", "?", "??"
    }
    return normalize_text(text) in vague_messages


def looks_like_problem(text: str) -> bool:
    norm = normalize_text(text)
    problem_keywords = [
        "not work", "not working", "problem", "issue", "broken", "repair",
        "noise", "sound", "not charging", "damaged", "damage", "stopped", "spoilt",
        "flickering", "blink", "blinking", "kaam nahi", "chalu nahi",
        "kharab", "band ho gaya", "help me", "please help", "use kaise",
        "kaise use", "not start", "not starting", "not run", "not running",
        "damaged box", "box broken", "backing damaged", "worst backing",
        "lost invoice", "invoice lost", "i lost my invoice", "got damage",
        "switching on", "not switching on", "motor got damage", "motor problem",
        "unable to tight chain", "unable to tighten chain", "sort problem", "short problem"
    ]
    return any(k in norm for k in problem_keywords)


def is_already_submitted_message(text: str) -> bool:
    norm = normalize_text(text)
    phrases = [
        "already submitted", "already filled", "already sent", "already shared",
        "sent the form", "filled the form", "submitted the form",
        "i have sent the form", "i have filled the form", "i have send a form",
        "form some days ago", "parcel receipt shared", "delivery report shared",
        "item delivered", "parcel delivered", "speed post delivered",
        "all details submitted", "already sent photo", "already sent video",
        "already sent invoice", "already submitted form", "already submitted claim",
        "whatsapped parcel receipt", "warranty claim submitted", "already sent parcel",
        "already done", "done now what", "already completed", "all formalities completed",
        "completed all formalities", "already sent receipt", "already sent tracking"
    ]
    return any(p in norm for p in phrases)


def is_parcel_update(text: str) -> bool:
    norm = normalize_text(text)
    return any(k in norm for k in [
        "parcel sent", "parcel delivered", "item delivered", "tracking report",
        "delivery report", "speed post delivered", "courier receipt",
        "parcel receipt", "sent by speed post", "sent it already",
        "delivered to you", "receipt and photo", "tracking report",
        "delivery report today", "item sent by speed post", "parcel photo"
    ])


def is_spare_part_request(text: str) -> bool:
    norm = normalize_text(text)
    return any(k in norm for k in [
        "spare", "spare part", "spare parts", "kit", "chain tensioner",
        "part chahiye", "need part", "wanted spare", "accessory", "attachment",
        "new battery", "battery order", "battery chahiye", "needle", "drill needle",
        "drill bits", "drill bit"
    ])


def is_usage_help(text: str) -> bool:
    norm = normalize_text(text)
    return any(k in norm for k in [
        "how to use", "kaise use", "how to install", "fit bit",
        "video", "user guidance", "how to fit", "installation",
        "how to install bit", "how to fit bit", "install bit"
    ])


def is_contact_issue(text: str) -> bool:
    norm = normalize_text(text)
    return any(k in norm for k in [
        "contact number switched off", "number switched off", "phone switched off",
        "call not connecting", "could not connect", "not reachable", "phone off",
        "contact number off", "your contact number", "call you but could not connect"
    ])


def extract_product_name(text: str) -> str:
    norm = normalize_text(text)

    for product in sorted(PRODUCT_KEYWORDS, key=len, reverse=True):
        if product in norm:
            return product

    model_patterns = [
        r"\b([A-Za-z]{2,20}[- ]?\d{1,8}[A-Za-z0-9\-]*)\b",
        r"\b(tcs[- ]?\d{2,5})\b",
        r"\b(tlb[- ]?\d{2,5})\b",
        r"\b(tcd[- ]?\d{2,5}[a-z]?)\b",
        r"\b(tur[- ]?\d{2,5})\b",
        r"\b(t7400)\b",
        r"\b(hgv[- ]?\d{2,5})\b",
    ]

    for pattern in model_patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip()

    return ""


def extract_quantity(text: str) -> str:
    qty_match = re.search(r"\b(\d+)\b", text)
    return qty_match.group(1) if qty_match else ""


def extract_order_id(text: str) -> str:
    norm = normalize_text(text)

    if norm in {
        "hi", "hello", "hii", "hey", "ok", "okay", "yes", "haan",
        "help", "help me", "update", "any update", "check"
    }:
        return ""

    matches = re.findall(r"\b[A-Za-z0-9][A-Za-z0-9\-_\/]{3,}\b", text)
    if not matches:
        return ""

    generic_words = {
        "help", "hello", "update", "check", "order", "status",
        "sprayer", "drill", "grinder", "problem", "issue", "bits"
    }

    for match in matches:
        if match.lower() not in generic_words:
            return match

    return ""


def classify_menu_selection(text: str) -> str:
    norm = normalize_text(text)

    if norm in {"1", "1.", "one"}:
        return "warranty_menu"

    if norm in {"2", "2.", "two"}:
        return "sales"

    if norm in {"3", "3.", "three"}:
        return "troubleshooting"

    if norm in {"warranty"}:
        return "warranty_menu"

    if norm in {"sales", "sales inquiry", "sales enquiry"}:
        return "sales"

    if norm in {"others", "other"}:
        return "troubleshooting"

    return ""


def classify_warranty_subselection(text: str) -> str:
    norm = normalize_text(text)

    if norm in {"1", "1.", "one", "policy", "warranty policy"}:
        return "warranty_policy"

    if norm in {"2", "2.", "two", "claim", "warranty claim"}:
        return "warranty_claim"

    if norm in {"3", "3.", "three", "registration", "register", "warranty register", "warranty registration"}:
        return "warranty_registration"

    return ""


def is_angry_customer(text: str) -> bool:
    norm = normalize_text(text)
    angry_keywords = [
        "worst", "bad service", "useless", "fraud", "fake", "angry",
        "very bad", "pathetic", "complaint", "idiot", "nonsense"
    ]
    return any(k in norm for k in angry_keywords)


def is_bulk_order(text: str) -> bool:
    norm = normalize_text(text)
    if any(k in norm for k in ["bulk", "dealer", "distributor", "wholesale", "resale"]):
        return True

    qty = extract_quantity(text)
    if qty and qty.isdigit() and int(qty) >= 20:
        return True

    return False


def is_payment_issue(text: str) -> bool:
    norm = normalize_text(text)
    return any(k in norm for k in [
        "payment", "paid", "upi", "refund", "money", "amount deducted", "transaction failed"
    ])


def classify_intent(message: str) -> str:
    text = normalize_text(message)

    if text in ["hi", "hello", "hii", "hey", "namaste", "koi hai", "tomahawk"]:
        return "greeting"

    if is_contact_issue(text):
        return "contact_issue"

    if any(k in text for k in [
        "call me", "callback", "call back", "urgent", "talk to someone",
        "speak to someone", "contact me", "phone karo", "call please"
    ]):
        return "callback"

    if is_parcel_update(text):
        return "parcel_update"

    if any(k in text for k in [
        "register warranty", "warranty register", "warranty registration", "how to register warranty"
    ]):
        return "warranty_registration"

    if any(k in text for k in [
        "claim warranty", "warranty claim", "want to claim warranty",
        "claim my warranty", "warranty form"
    ]):
        return "warranty_claim"

    if any(k in text for k in [
        "warranty policy", "policy", "covered", "cover", "t&c", "terms",
        "warranty kya", "warranty kitni", "warranty hai"
    ]) and not any(k in text for k in ["claim", "register", "form"]):
        return "warranty_policy"

    if any(k in text for k in [
        "service centre", "service center", "address", "location",
        "where to send", "where should i send", "send product", "courier",
        "where are you located", "service centre kaha", "address kya hai"
    ]):
        return "address"

    if any(k in text for k in [
        "where is my order", "where my order", "order status", "track my order",
        "track order", "order not received", "order kaha hai", "delivery status",
        "docket", "courier contact number"
    ]):
        return "order_status"

    if any(k in text for k in [
        "invoice", "lost invoice", "invoice lost", "i lost my invoice", "need invoice"
    ]):
        return "invoice_help"

    if any(k in text for k in [
        "missing part", "missing parts", "part missing", "parts missing"
    ]):
        return "missing_parts"

    if any(k in text for k in [
        "different product", "product different", "wrong product", "looks different"
    ]):
        return "product_difference"

    if is_spare_part_request(text):
        return "spare_parts"

    if is_usage_help(text):
        return "usage_help"

    if any(k in text for k in [
        "price", "rate", "quotation", "quote", "buy", "purchase",
        "dealer", "bulk", "quantity", "kitna", "cost", "chahiye",
        "best price", "wholesale", "distributor", "milega", "available"
    ]):
        return "sales"

    if any(k in text for k in [
        "not working", "not work", "problem", "issue", "broken", "spoilt", "repair",
        "flickering", "blink", "blinking", "not charging", "stopped",
        "damaged", "damage", "sound", "noise", "very much sound",
        "kaam nahi", "chalu nahi", "band ho gaya", "kharab",
        "help me", "please help", "kaise use", "use kaise",
        "damaged box", "box broken", "backing damaged", "worst backing",
        "invoice lost", "lost invoice", "i lost my invoice", "got damage", "damaged product",
        "switching on", "not switching on", "motor problem", "sort problem", "short problem"
    ]):
        return "troubleshooting"

    print("Calling OpenAI with model:", FINAL_MODEL)

    try:
        response = client.responses.create(
            model=FINAL_MODEL,
            input=[
                {
                    "role": "system",
                    "content": BOT_INSTRUCTIONS + """

Classify the customer's latest message into exactly one of these labels:
greeting
warranty_policy
warranty_registration
warranty_claim
address
sales
troubleshooting
order_status
invoice_help
missing_parts
product_difference
callback
spare_parts
usage_help
parcel_update
contact_issue
unclear

Return only one label.
"""
                },
                {"role": "user", "content": message}
            ]
        )
        label = response.output_text.strip().lower()
        if label in {
            "greeting", "warranty_policy", "warranty_registration", "warranty_claim",
            "address", "sales", "troubleshooting", "order_status",
            "invoice_help", "missing_parts", "product_difference",
            "callback", "spare_parts", "usage_help", "parcel_update",
            "contact_issue", "unclear"
        }:
            return label
    except Exception as e:
        print("Intent classification error:", e)

    return "unclear"


def should_ignore_event(payload: dict, phone: str, user_message: str) -> bool:
    payload_type = str(payload.get("type", "")).lower()
    message_obj = payload.get("data", {}).get("message", {})

    chat_message_type = str(message_obj.get("chat_message_type", "")).lower()
    message_status = str(message_obj.get("message_status", "")).lower()

    print("PAYLOAD TYPE:", payload_type)
    print("MESSAGE STATUS:", message_status)
    print("CHAT MESSAGE TYPE:", chat_message_type)
    print("USER MESSAGE:", user_message)

    if payload_type and payload_type != "message_received":
        print("Ignoring payload type:", payload_type)
        return True

    if is_recent_outbound_echo(phone, user_message):
        print("Ignoring recent outbound echo:", user_message)
        return True

    if chat_message_type == "agentmessage":
        print("Ignoring agent message echo")
        return True

    if message_status == "sent" and is_recent_outbound_echo(phone, user_message):
        print("Ignoring sent-status outbound echo")
        return True

    return False


def is_spares_allowed_sender(phone: str) -> bool:
    normalized = normalize_phone(phone)
    last10 = normalized[-10:]
    allowed_last10 = {k[-10:] for k in SPARES_ALLOWED_SENDERS.keys()}
    return last10 in allowed_last10


def extract_spare_request_structured(message_text: str) -> dict:
    if not OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY is missing")

    prompt = f"""
Extract spare-part request details from this WhatsApp message.

Message:
{message_text}

Return only valid JSON with this exact structure:
{{
  "is_spare_request": true,
  "product_name": "",
  "spare_part_name": "",
  "quantity": "",
  "urgency": "normal",
  "confidence": 0.0
}}

Rules:
- quantity should be a string
- urgency should be one of: low, normal, urgent
- confidence should be a number between 0 and 1
- if product name is missing, keep it empty
- if spare part name is missing, keep it empty
- if this is not a spare request, set is_spare_request to false
- return JSON only
"""

    response = client.responses.create(
        model=FINAL_MODEL,
        input=prompt
    )

    raw_output = (response.output_text or "").strip()
    print("RAW SPARES OPENAI OUTPUT:", repr(raw_output))

    if not raw_output:
        raise ValueError("OpenAI returned empty output for spares flow")

    raw_output = raw_output.replace("```json", "").replace("```", "").strip()
    parsed = json.loads(raw_output)
    parsed["confidence"] = float(parsed.get("confidence", 0) or 0)

    return parsed


def append_spares_to_sheet(sender_phone: str, raw_message: str, extracted: dict):
    response = requests.post(
        GOOGLE_SCRIPT_URL,
        json={
            "sender": normalize_phone(sender_phone)[-10:],
            "message": raw_message,
            "product_name": extracted.get("product_name", ""),
            "spare_part_name": extracted.get("spare_part_name", ""),
            "quantity": extracted.get("quantity", ""),
            "urgency": extracted.get("urgency", ""),
            "confidence": extracted.get("confidence", 0),
        },
        timeout=30
    )
    print("SHEET STATUS:", response.status_code)
    print("SHEET RESPONSE:", response.text)
    response.raise_for_status()


def handle_sparegb_flow(phone: str, user_message: str):
    clean_message = re.sub(r"#sparegb", "", user_message, flags=re.IGNORECASE).strip()

    if not clean_message:
        send_message_once(
            phone,
            "Please send the spare request in this format:\n#SPAREGB Product name, spare part name, quantity",
            "sparegb_format_help",
            force=True
        )
        return {"status": "ok", "route": "spares_format_help"}

    extracted = extract_spare_request_structured(clean_message)
    print("SPARES EXTRACTED:", extracted)

    if not extracted.get("is_spare_request"):
        send_message_once(
            phone,
            "Sorry, I could not understand the spare request. Please send:\n#SPAREGB Product name, spare part name, quantity",
            "sparegb_error",
            force=True
        )
        return {"status": "ok", "route": "spares_not_clear"}

    append_spares_to_sheet(phone, clean_message, extracted)

    reply = (
        "Got it 👍\n\n"
        f"Product: {extracted.get('product_name', '')}\n"
        f"Part: {extracted.get('spare_part_name', '')}\n"
        f"Qty: {extracted.get('quantity', '')}\n\n"
        "Our team will contact you shortly."
    )
    send_message_once(phone, reply, "sparegb_logged", force=True)

    return {
        "status": "ok",
        "route": "spares_logged",
        "extracted": extracted
    }


@app.get("/")
def home():
    return {"message": "Server is running"}


@app.post("/webhook")
async def webhook(request: Request):
    print("Webhook hit")
    data = await request.json()
    print("RAW PAYLOAD:", data)

    cleanup_old_entries()

    try:
        phone = data["data"]["customer"]["phone_number"]
        message_obj = data["data"]["message"]
        user_message = message_obj.get("message", "") or ""
    except Exception as e:
        print("Payload read error:", e)
        return {"status": "ignored"}

    normalized_phone = normalize_phone(phone)[-10:]

    if should_ignore_event(data, normalized_phone, user_message):
        return {"status": "ignored"}

    message_id = get_message_id(data)
    if is_duplicate_event(message_id):
        print("Duplicate event ignored:", message_id)
        return {"status": "ignored"}

    state = load_state(normalized_phone)
    state = smart_extract_all_entities(state, user_message)

    text = normalize_text(user_message)
    current = now_ts()
    state["last_user_message_ts"] = current

    print("RAW user_message repr:", repr(user_message))
    print("NORMALIZED text repr:", repr(text))
    print("SPARE CHECK RESULT:", text.startswith("#sparegb"))

    if text.startswith("#sparegb"):
        print("=== ENTERED SPAREGB BLOCK ===")

        if not is_spares_allowed_sender(normalized_phone):
            print("Ignored SPAREGB: sender not allowed")
            return {"status": "ignored", "reason": "sparegb_sender_not_allowed"}

        try:
            return handle_sparegb_flow(normalized_phone, user_message)
        except Exception as e:
            print("SPAREGB FLOW ERROR:", repr(e))
            send_message_once(
                normalized_phone,
                "Sorry, there was a problem logging your spare request. Please try again.",
                "sparegb_error",
                force=True
            )
            return {"status": "error", "reason": "sparegb_flow_failed"}

    menu_selection = classify_menu_selection(user_message)
    if menu_selection:
        print("Detected menu selection:", menu_selection)

    print("Customer:", user_message)
    print("Current state:", state)

    if is_angry_customer(text) or is_payment_issue(text):
        reply = "Our support team will review this and get back to you shortly."
        state["menu_shown"] = False
        state["waiting_human"] = True
        state["active_flow"] = ""
        state["step"] = ""
        state["last_bot_reply_type"] = "escalation"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "escalation", force=True)
        return {"status": "ok"}

    if is_already_submitted_message(user_message):
        if state.get("active_flow") in {"warranty_claim", "troubleshooting", "missing_parts", "product_difference"} or state.get("waiting_human"):
            reply = "Thank you. We have noted this. Our team will review and get back to you soon."
            state["waiting_human"] = True
            state["step"] = "done"
            state["last_bot_reply_type"] = "already_submitted_ack"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "already_submitted_ack", force=True)
            return {"status": "ok"}

    if state.get("waiting_human") and is_vague_followup(text):
        reply = "Your request has already been noted. Our team will get back to you soon."
        state["last_bot_reply_type"] = "waiting_human_followup"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "waiting_human_followup")
        return {"status": "ok"}

    if state.get("menu_shown"):
        if menu_selection == "warranty_menu":
            state["menu_shown"] = False
            state["active_flow"] = "warranty_menu"
            state["step"] = "ask_warranty_type"
            state["last_bot_reply_type"] = "warranty_menu_selected"
            conversation_memory[normalized_phone] = state

            reply = "Please tell us if you need:\n1. Warranty policy\n2. Warranty claim\n3. Warranty registration"
            send_message_once(normalized_phone, reply, "warranty_menu_selected", force=True)
            return {"status": "ok"}

        if menu_selection == "sales":
            state["menu_shown"] = False
            state["active_flow"] = "sales"
            state["step"] = "collect_sales"
            state["last_bot_reply_type"] = "sales_menu_selected"
            conversation_memory[normalized_phone] = state

            reply = "Please share:\n1. Which item you need\n2. Quantity required"
            send_message_once(normalized_phone, reply, "sales_menu_selected", force=True)
            return {"status": "ok"}

        if menu_selection == "troubleshooting":
            state["menu_shown"] = False
            state["active_flow"] = "troubleshooting"
            state["step"] = "ask_problem"
            state["waiting_human"] = False
            state["last_bot_reply_type"] = "others_menu_selected"
            conversation_memory[normalized_phone] = state

            reply = "Please share:\n1. Product name\n2. What problem you are facing"
            send_message_once(normalized_phone, reply, "others_menu_selected", force=True)
            return {"status": "ok"}

    if state.get("active_flow") == "warranty_menu" and state.get("step") == "ask_warranty_type":
        warranty_subselection = classify_warranty_subselection(user_message)

        if warranty_subselection == "warranty_policy":
            state["menu_shown"] = False
            state["active_flow"] = ""
            state["step"] = ""
            state["last_bot_reply_type"] = "warranty_policy"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, WARRANTY_POLICY_TEXT, "warranty_policy", force=True)
            return {"status": "ok"}

        if warranty_subselection == "warranty_claim":
            state["menu_shown"] = False
            state["active_flow"] = "warranty_claim"
            state["step"] = "ask_invoice_video"
            state["waiting_human"] = False
            state["last_bot_reply_type"] = "warranty_claim_start"
            conversation_memory[normalized_phone] = state
            reply = "Please share:\n1. Invoice\n2. Video of the issue"
            send_message_once(normalized_phone, reply, "warranty_claim_start", force=True)
            return {"status": "ok"}

        if warranty_subselection == "warranty_registration":
            state["menu_shown"] = False
            state["active_flow"] = ""
            state["step"] = ""
            state["last_bot_reply_type"] = "warranty_registration"
            conversation_memory[normalized_phone] = state
            reply = (
                "Please register your product using this link:\n"
                f"{WARRANTY_REGISTRATION_LINK}\n\n"
                "The 12-digit code is available in the parcel/package."
            )
            send_message_once(normalized_phone, reply, "warranty_registration", force=True)
            return {"status": "ok"}

        reply = "Please tell us if you need:\n1. Warranty policy\n2. Warranty claim\n3. Warranty registration"
        state["last_bot_reply_type"] = "warranty_menu_followup"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "warranty_menu_followup")
        return {"status": "ok"}

    if is_media_message(data):
        print("Media received")

        last_media_ts = state.get("last_media_ts", 0)
        state["last_media_ts"] = current
        conversation_memory[normalized_phone] = state

        if state.get("active_flow") == "warranty_claim" and state.get("step") == "ask_invoice_video":
            state["step"] = "send_claim_form"
            state["last_bot_reply_type"] = "warranty_claim_form"
            conversation_memory[normalized_phone] = state
            reply = f"Please fill this warranty claim form:\n\n{WARRANTY_FORM_LINK}"
            send_message_once(normalized_phone, reply, "warranty_claim_form", force=True)
            return {"status": "ok"}

        if state.get("active_flow") == "missing_parts" and state.get("step") == "ask_invoice_media":
            state["waiting_human"] = True
            state["step"] = "done"
            state["last_bot_reply_type"] = "missing_parts_closed"
            conversation_memory[normalized_phone] = state
            reply = "Thank you. Our support team will review and get back to you."
            send_message_once(normalized_phone, reply, "missing_parts_closed", force=True)
            return {"status": "ok"}

        if state.get("active_flow") == "product_difference" and state.get("step") == "ask_product_media":
            state["waiting_human"] = True
            state["step"] = "done"
            state["last_bot_reply_type"] = "product_difference_closed"
            conversation_memory[normalized_phone] = state
            reply = "Thank you. Our support team will review and get back to you."
            send_message_once(normalized_phone, reply, "product_difference_closed", force=True)
            return {"status": "ok"}

        if state.get("waiting_human"):
            if current - last_media_ts < MEDIA_BURST_SECONDS:
                print("Media burst while waiting_human: no extra reply")
                return {"status": "ok"}

            reply = "Thank you. We have received the photo/video. Our team will review and get back to you."
            state["last_bot_reply_type"] = "media_received_waiting_human"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "media_received_waiting_human")
            return {"status": "ok"}

        if state.get("active_flow") == "troubleshooting" and state.get("step") == "ask_photo":
            state["issue_data"]["photo_video_status"] = "Available or mentioned"
            state["step"] = "done"
            state["waiting_human"] = True
            state["last_bot_reply_type"] = "issue_closed"
            conversation_memory[normalized_phone] = state

            reply = "Thank you. We have noted your issue. Our team will review and get back to you."
            send_message_once(normalized_phone, reply, "issue_closed", force=True)
            return {"status": "ok"}

        if state.get("active_flow") == "troubleshooting" and state.get("step") == "done":
            print("Issue already closed; extra media ignored")
            return {"status": "ok"}

        if not state.get("active_flow"):
            if current - last_media_ts < MEDIA_BURST_SECONDS:
                print("Initial media burst: no extra reply")
                return {"status": "ok"}

            state["menu_shown"] = False
            state["active_flow"] = "troubleshooting"
            state["step"] = "ask_problem"
            state["waiting_human"] = False
            state["last_bot_reply_type"] = "ask_problem_after_media"
            conversation_memory[normalized_phone] = state

            reply = "Please tell us what problem you are facing with the product."
            send_message_once(normalized_phone, reply, "ask_problem_after_media", force=True)
            return {"status": "ok"}

        if current - last_media_ts < MEDIA_BURST_SECONDS:
            print("Extra media in active flow ignored")
            return {"status": "ok"}

    detected_intent = classify_intent(user_message)
    print("Detected intent:", detected_intent)

    if state.get("active_flow") and detected_intent in {"greeting", "unclear"}:
        if state["active_flow"] == "troubleshooting":
            if state.get("waiting_human"):
                reply = "Your request has already been noted. Our team will get back to you soon."
            elif state.get("step") == "ask_problem":
                missing_product = not state["issue_data"].get("product_name")
                if missing_product:
                    reply = "Please share the product name and the problem you are facing."
                else:
                    reply = "Please tell us what problem you are facing with the product."
            elif state.get("step") == "ask_photo":
                reply = "Please send a photo or short video of the issue if possible."
            else:
                reply = "Our team will get back to you soon."

            state["last_bot_reply_type"] = "flow_followup"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "flow_followup")
            return {"status": "ok"}

        if state["active_flow"] == "sales":
            sales_data = state["sales_data"]
            if not sales_data["product_name"] and not sales_data["quantity"]:
                reply = "Please share:\n1. Which item you need\n2. Quantity required"
            elif not sales_data["product_name"]:
                reply = "Please share which item you need."
            elif not sales_data["quantity"]:
                reply = "Please share the quantity required."
            else:
                reply = "Thank you. Our team will get back to you with the details."

            state["last_bot_reply_type"] = "sales_followup"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "sales_followup")
            return {"status": "ok"}

        if state["active_flow"] == "order_status":
            order_data = state["order_data"]
            if not order_data["order_id"]:
                reply = "Please share your order ID so our team can check and assist you."
            else:
                reply = "Thank you. Our team will check your order status and get back to you."

            state["last_bot_reply_type"] = "order_followup"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "order_followup")
            return {"status": "ok"}

        if state["active_flow"] == "spare_parts":
            reply = "Please share:\n1. Product name\n2. Which spare part you need"
            state["last_bot_reply_type"] = "spare_parts_followup"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "spare_parts_followup")
            return {"status": "ok"}

    if state.get("active_flow") == "troubleshooting" and detected_intent == "warranty_policy":
        if state.get("step") == "ask_photo":
            reply = WARRANTY_POLICY_TEXT + "\n\nIf possible, please also send a photo or short video of the issue."
        else:
            reply = WARRANTY_POLICY_TEXT
        state["last_bot_reply_type"] = "warranty_policy_side_question"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "warranty_policy_side_question")
        return {"status": "ok"}

    if detected_intent == "contact_issue":
        reply = "We are currently available on WhatsApp. Please share your query here and we will assist you."
        state["menu_shown"] = False
        state["waiting_human"] = False
        state["active_flow"] = ""
        state["step"] = ""
        state["last_bot_reply_type"] = "contact_issue"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "contact_issue", force=True)
        return {"status": "ok"}

    if detected_intent == "callback":
        if re.search(r"\b\d{10}\b", user_message):
            reply = "Thank you. Our team will get back to you shortly."
        else:
            reply = "Please share your alternate number. Our team will get back to you shortly."
        state["menu_shown"] = False
        state["waiting_human"] = True
        state["active_flow"] = ""
        state["step"] = ""
        state["last_bot_reply_type"] = "callback"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "callback", force=True)
        return {"status": "ok"}

    if detected_intent == "parcel_update":
        state["menu_shown"] = False
        state["waiting_human"] = True
        state["active_flow"] = "warranty_claim"
        state["step"] = "done"
        state["last_bot_reply_type"] = "parcel_update_ack"
        conversation_memory[normalized_phone] = state

        reply = "Thank you. We have noted this update. Our team will review and get back to you soon."
        send_message_once(normalized_phone, reply, "parcel_update_ack", force=True)
        return {"status": "ok"}

    if detected_intent == "warranty_registration":
        state["menu_shown"] = False
        state["active_flow"] = ""
        state["step"] = ""
        state["last_bot_reply_type"] = "warranty_registration"
        conversation_memory[normalized_phone] = state
        reply = (
            "Please register your product using the 12-digit code provided in your package using this link:\n"
            f"{WARRANTY_REGISTRATION_LINK}\n\n"
            "The 12-digit code is available in the parcel/package."
        )
        send_message_once(normalized_phone, reply, "warranty_registration", force=True)
        return {"status": "ok"}

    if detected_intent in {"greeting", "unclear"} and not state.get("active_flow") and not state.get("menu_shown"):
        if len(text) <= 5 or text in ["hi", "hello", "hii", "hey", "namaste", "koi hai", "tomahawk"]:
            reply = (
                "Hi, thank you for contacting Tomahawk Tools. How may we help you?\n\n"
                "1. Warranty\n"
                "2. Sales inquiry\n"
                "3. Others"
            )
        else:
            reply = "Please tell us how we can help you. You can message us about warranty, sales inquiry, product issue, or order status."

        state["menu_shown"] = True
        state["last_bot_reply_type"] = "greeting_menu"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "greeting_menu")
        return {"status": "ok"}

    if detected_intent == "warranty_policy" and not state.get("active_flow"):
        state["menu_shown"] = False
        state["last_bot_reply_type"] = "warranty_policy"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, WARRANTY_POLICY_TEXT, "warranty_policy", force=True)
        return {"status": "ok"}

    if detected_intent == "warranty_claim":
        state["menu_shown"] = False
        state["active_flow"] = "warranty_claim"
        state["step"] = "ask_invoice_video"
        state["waiting_human"] = False
        state["last_bot_reply_type"] = "warranty_claim_start"
        conversation_memory[normalized_phone] = state
        reply = "Please share:\n1. Invoice\n2. Video of the issue"
        send_message_once(normalized_phone, reply, "warranty_claim_start", force=True)
        return {"status": "ok"}

    if detected_intent == "address":
        state["menu_shown"] = False
        state["last_bot_reply_type"] = "address"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, ADDRESS_TEXT, "address", force=True)
        return {"status": "ok"}

    if detected_intent == "invoice_help":
        state["menu_shown"] = False
        state["waiting_human"] = True
        state["active_flow"] = "invoice_help"
        state["step"] = "done"
        state["last_bot_reply_type"] = "invoice_help"
        conversation_memory[normalized_phone] = state
        reply = (
            "If you ordered from Amazon, please check Your Orders > Invoice.\n"
            "If you ordered from Flipkart, please open My Orders and download the invoice from the order details page.\n\n"
            "If needed, please share:\n1. Order ID\n2. Platform name"
        )
        send_message_once(normalized_phone, reply, "invoice_help", force=True)
        return {"status": "ok"}

    if detected_intent == "missing_parts":
        state["menu_shown"] = False
        state["active_flow"] = "missing_parts"
        state["step"] = "ask_invoice_media"
        state["waiting_human"] = False
        state["last_bot_reply_type"] = "missing_parts"
        conversation_memory[normalized_phone] = state
        reply = "Please share:\n1. Invoice\n2. Photo or short video of the product/package"
        send_message_once(normalized_phone, reply, "missing_parts", force=True)
        return {"status": "ok"}

    if detected_intent == "product_difference":
        state["menu_shown"] = False
        state["active_flow"] = "product_difference"
        state["step"] = "ask_product_media"
        state["waiting_human"] = False
        state["last_bot_reply_type"] = "product_difference"
        conversation_memory[normalized_phone] = state
        reply = (
            "The product may look slightly different, but the technical features may still be the same.\n\n"
            "Please share:\n1. Product name\n2. Photo or short video"
        )
        send_message_once(normalized_phone, reply, "product_difference", force=True)
        return {"status": "ok"}

    if detected_intent == "usage_help":
        state["menu_shown"] = False
        state["waiting_human"] = True
        state["active_flow"] = "usage_help"
        state["step"] = "done"
        state["last_bot_reply_type"] = "usage_help"
        conversation_memory[normalized_phone] = state

        extracted_product = extract_product_name(user_message)
        if extracted_product:
            reply = "Thank you. Our team will help you with the guidance and get back to you shortly."
        else:
            reply = "Please share the full product name or model number. Our team will help you with the guidance."
        send_message_once(normalized_phone, reply, "usage_help", force=True)
        return {"status": "ok"}

    if detected_intent == "spare_parts":
        state["menu_shown"] = False
        state["active_flow"] = "spare_parts"
        state["step"] = "collect_spare_part_details"
        state["waiting_human"] = False

        extracted_product = extract_product_name(user_message)
        if extracted_product:
            state["sales_data"]["product_name"] = extracted_product

        state["last_bot_reply_type"] = "spare_parts_start"
        conversation_memory[normalized_phone] = state

        if extracted_product:
            reply = "Thank you. Please share which spare part you need."
        else:
            reply = "Please share:\n1. Product name\n2. Which spare part you need"

        send_message_once(normalized_phone, reply, "spare_parts_start", force=True)
        return {"status": "ok"}

    if detected_intent == "order_status" or state.get("active_flow") == "order_status":
        state["menu_shown"] = False
        state["active_flow"] = "order_status"
        state["step"] = "ask_order_id"
        order_data = state["order_data"]

        extracted_order_id = extract_order_id(user_message)
        if extracted_order_id and not order_data["order_id"]:
            order_data["order_id"] = extracted_order_id

        state["order_data"] = order_data
        conversation_memory[normalized_phone] = state

        if not order_data["order_id"]:
            reply = "Please share your order ID so our team can check and assist you."
            state["last_bot_reply_type"] = "ask_order_id"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "ask_order_id")
            return {"status": "ok"}

        reply = "Thank you. Our team will check your order status and get back to you."
        state["waiting_human"] = True
        state["step"] = "done"
        state["last_bot_reply_type"] = "order_status_closed"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "order_status_closed", force=True)
        return {"status": "ok"}

    if detected_intent == "troubleshooting" and state.get("active_flow") != "troubleshooting":
        extracted_product = extract_product_name(user_message)
        extracted_problem = user_message if looks_like_problem(user_message) else ""

        state["menu_shown"] = False
        state["active_flow"] = "troubleshooting"
        state["waiting_human"] = False
        state["issue_data"] = {
            "product_name": extracted_product,
            "problem": extracted_problem,
            "photo_video_status": ""
        }

        if extracted_product and extracted_problem:
            state["step"] = "ask_photo"
            state["last_bot_reply_type"] = "ask_photo"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, "Please send a photo or short video of the issue if possible.", "ask_photo", force=True)
            return {"status": "ok"}

        state["step"] = "ask_problem"
        state["last_bot_reply_type"] = "ask_product_problem"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, "Please share:\n1. Product name\n2. What problem you are facing", "ask_product_problem", force=True)
        return {"status": "ok"}

    if state.get("active_flow") == "warranty_claim":
        if state.get("step") == "ask_invoice_video":
            if "done" in text or "filled" in text or "submitted" in text:
                state["step"] = "done"
                state["waiting_human"] = True
                state["last_bot_reply_type"] = "warranty_claim_done"
                conversation_memory[normalized_phone] = state

                reply = "Thank you. Our team will review your claim and get back to you shortly."
                send_message_once(normalized_phone, reply, "warranty_claim_done", force=True)
                return {"status": "ok"}

            reply = "Please share:\n1. Invoice\n2. Video of the issue"
            state["last_bot_reply_type"] = "warranty_claim_reminder"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "warranty_claim_reminder")
            return {"status": "ok"}

        if state.get("step") == "send_claim_form":
            if any(k in text for k in ["done", "filled", "submitted", "already submitted", "already filled"]):
                state["waiting_human"] = True
                state["step"] = "done"
                state["last_bot_reply_type"] = "warranty_claim_done"
                conversation_memory[normalized_phone] = state

                reply = "Thank you. Our team will review your claim and get back to you shortly."
                send_message_once(normalized_phone, reply, "warranty_claim_done", force=True)
                return {"status": "ok"}

            reply = f"Please fill this warranty claim form:\n\n{WARRANTY_FORM_LINK}"
            state["last_bot_reply_type"] = "warranty_claim_form_repeat"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "warranty_claim_form_repeat")
            return {"status": "ok"}

        if state.get("step") == "done":
            reply = "Your request has already been noted. Our team will get back to you soon."
            state["last_bot_reply_type"] = "warranty_claim_waiting"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "warranty_claim_waiting")
            return {"status": "ok"}

    if state.get("active_flow") == "troubleshooting":
        issue_data = state["issue_data"]
        step = state.get("step", "ask_problem")

        if step == "ask_problem":
            extracted_product = extract_product_name(user_message)

            if extracted_product and not issue_data["product_name"]:
                issue_data["product_name"] = extracted_product

            if looks_like_problem(user_message):
                issue_data["problem"] = user_message
            elif not issue_data["problem"] and not is_vague_followup(text):
                issue_data["problem"] = user_message

            state["issue_data"] = issue_data

            if not issue_data["product_name"]:
                state["last_bot_reply_type"] = "ask_product_only"
                conversation_memory[normalized_phone] = state
                send_message_once(normalized_phone, "Please share the product name.", "ask_product_only")
                return {"status": "ok"}

            if not issue_data["problem"]:
                state["last_bot_reply_type"] = "ask_problem_only"
                conversation_memory[normalized_phone] = state
                send_message_once(normalized_phone, "Please tell us what problem you are facing with the product.", "ask_problem_only")
                return {"status": "ok"}

            state["step"] = "ask_photo"
            state["last_bot_reply_type"] = "ask_photo"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, "Please send a photo or short video of the issue if possible.", "ask_photo")
            return {"status": "ok"}

        if step == "ask_photo":
            no_media_texts = [
                "no photo", "photo not available", "video not available",
                "no video", "not available", "dont have photo", "don't have photo",
                "dont have video", "don't have video", "nahi hai", "not possible",
                "already sent"
            ]

            if any(k in text for k in no_media_texts):
                issue_data["photo_video_status"] = "Not available right now"
                state["issue_data"] = issue_data
                state["step"] = "done"
                state["waiting_human"] = True
                state["last_bot_reply_type"] = "issue_closed"
                conversation_memory[normalized_phone] = state

                reply = "Thank you. We have noted your issue. Our team will review and get back to you."
                send_message_once(normalized_phone, reply, "issue_closed", force=True)
                return {"status": "ok"}

            if is_vague_followup(text):
                reply = "Please send a photo or short video of the issue if possible."
                state["last_bot_reply_type"] = "photo_reminder"
                conversation_memory[normalized_phone] = state
                send_message_once(normalized_phone, reply, "photo_reminder")
                return {"status": "ok"}

            issue_data["photo_video_status"] = "Not available right now"
            state["issue_data"] = issue_data
            state["step"] = "done"
            state["waiting_human"] = True
            state["last_bot_reply_type"] = "issue_closed"
            conversation_memory[normalized_phone] = state

            reply = "Thank you. We have noted your issue. Our team will review and get back to you."
            send_message_once(normalized_phone, reply, "issue_closed", force=True)
            return {"status": "ok"}

        if step == "done":
            reply = "Your request has already been noted. Our team will get back to you soon."
            state["last_bot_reply_type"] = "issue_waiting_human"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "issue_waiting_human")
            return {"status": "ok"}

    if state.get("active_flow") == "spare_parts":
        sales_data = state["sales_data"]
        extracted_product = extract_product_name(user_message)

        if extracted_product and not sales_data["product_name"]:
            sales_data["product_name"] = extracted_product

        if not sales_data.get("spare_part_name") and not extracted_product and not is_vague_followup(text):
            sales_data["spare_part_name"] = user_message

        state["sales_data"] = sales_data
        conversation_memory[normalized_phone] = state

        if not sales_data["product_name"]:
            reply = "Please share the product name."
            send_message_once(normalized_phone, reply, "spare_parts_ask_product")
            return {"status": "ok"}

        if not sales_data["spare_part_name"]:
            reply = "Please share which spare part you need."
            send_message_once(normalized_phone, reply, "spare_parts_need_name")
            return {"status": "ok"}

        state["waiting_human"] = True
        state["step"] = "done"
        state["last_bot_reply_type"] = "spare_parts_closed"
        conversation_memory[normalized_phone] = state
        reply = "Thank you. Our team will check availability and get back to you shortly."
        send_message_once(normalized_phone, reply, "spare_parts_closed", force=True)
        return {"status": "ok"}

    if detected_intent == "sales" or state.get("active_flow") == "sales":
        state["menu_shown"] = False
        state["active_flow"] = "sales"
        state["step"] = "collect_sales"
        sales_data = state.get("sales_data", {"product_name": "", "quantity": "", "use_case": "", "spare_part_name": ""})

        extracted_product = extract_product_name(user_message)
        extracted_quantity = extract_quantity(user_message)

        if extracted_product and not sales_data["product_name"]:
            sales_data["product_name"] = extracted_product

        if extracted_quantity and not sales_data["quantity"]:
            sales_data["quantity"] = extracted_quantity

        if any(k in text for k in ["for home", "home use", "shop use", "industrial", "professional", "use case", "resale"]):
            sales_data["use_case"] = user_message

        state["sales_data"] = sales_data
        conversation_memory[normalized_phone] = state

        if is_bulk_order(user_message):
            reply = "Thank you. Our team will review this bulk inquiry and get back to you shortly."
            state["waiting_human"] = True
            state["step"] = "done"
            state["last_bot_reply_type"] = "bulk_sales_escalation"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "bulk_sales_escalation", force=True)
            return {"status": "ok"}

        if not sales_data["product_name"] and not sales_data["quantity"]:
            reply = "Please share:\n1. Which item you need\n2. Quantity required"
            state["last_bot_reply_type"] = "ask_sales_both"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "ask_sales_both")
            return {"status": "ok"}

        if not sales_data["product_name"]:
            reply = "Please share which item you need."
            state["last_bot_reply_type"] = "ask_sales_product"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "ask_sales_product")
            return {"status": "ok"}

        if not sales_data["quantity"]:
            reply = "Please share the quantity required."
            state["last_bot_reply_type"] = "ask_sales_quantity"
            conversation_memory[normalized_phone] = state
            send_message_once(normalized_phone, reply, "ask_sales_quantity")
            return {"status": "ok"}

        reply = "Thank you. Our team will get back to you with the details."
        state["waiting_human"] = True
        state["step"] = "done"
        state["last_bot_reply_type"] = "sales_closed"
        conversation_memory[normalized_phone] = state
        send_message_once(normalized_phone, reply, "sales_closed", force=True)
        return {"status": "ok"}

    reply = "Please tell us how we can help you. You can message us about warranty, sales inquiry, product issue, or order status."
    state["menu_shown"] = True
    state["last_bot_reply_type"] = "final_fallback"
    conversation_memory[normalized_phone] = state
    send_message_once(normalized_phone, reply, "final_fallback")
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8080)