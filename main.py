import os
import re
import time
import requests
from fastapi import FastAPI, Request
import uvicorn
from dotenv import load_dotenv
from openai import OpenAI

recent_outbound_messages = {}
OUTBOUND_ECHO_TTL_SECONDS = 120

load_dotenv()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
INTERAKT_API_KEY = os.getenv("INTERAKT_API_KEY")

print("OpenAI key loaded:", "Yes" if OPENAI_API_KEY else "No")
print("Interakt key loaded:", "Yes" if INTERAKT_API_KEY else "No")

client = OpenAI(api_key=OPENAI_API_KEY)
app = FastAPI()

conversation_memory = {}
processed_message_ids = {}
recent_reply_tracker = {}

WARRANTY_FORM_LINK = "https://forms.gle/Sc9jy9pGhuqBUaZu7"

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
"""

PRODUCT_KEYWORDS = [
    "distance meter",
    "heat gun",
    "laser leveller",
    "laser leveler",
    "sprayer",
    "drill",
    "laser",
    "grinder",
    "blower",
    "battery",
    "charger",
    "welding",
    "compressor",
    "polisher",
    "sander",
    "ratchet",
    "fan",
    "meter",
    "drill bits",
    "bits",
]

REPLY_COOLDOWN_SECONDS = 8
MEDIA_BURST_SECONDS = 12
DEDUP_TTL_SECONDS = 600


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


def cleanup_old_entries():
    current = now_ts()

    old_ids = [k for k, v in processed_message_ids.items() if current - v > DEDUP_TTL_SECONDS]
    for k in old_ids:
        processed_message_ids.pop(k, None)

    old_replies = [k for k, v in recent_reply_tracker.items() if current - v > DEDUP_TTL_SECONDS]
    for k in old_replies:
        recent_reply_tracker.pop(k, None)


def send_interakt_message(phone: str, message: str):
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
    remember_outbound_message(phone, message)
    print("Interakt response:", response.status_code, response.text)


def send_message_once(phone: str, message: str, reply_key: str, force: bool = False):
    current = now_ts()
    tracker_key = f"{phone}:{reply_key}"

    if not force:
        last_sent = recent_reply_tracker.get(tracker_key)
        if last_sent and (current - last_sent) < REPLY_COOLDOWN_SECONDS:
            print(f"Skipped duplicate reply for {tracker_key}")
            return

    send_interakt_message(phone, message)
    recent_reply_tracker[tracker_key] = current


def get_default_state():
    return {
        "active_flow": "",
        "step": "",
        "waiting_human": False,
        "last_bot_reply_type": "",
        "last_user_message_ts": 0,
        "last_media_ts": 0,
        "issue_data": {
            "product_name": "",
            "problem": "",
            "photo_video_status": ""
        },
        "sales_data": {
            "product_name": "",
            "quantity": ""
        },
        "order_data": {
            "order_id": ""
        }
    }


def get_message_id(payload: dict) -> str:
    message_obj = payload.get("data", {}).get("message", {})
    possible_keys = [
        "id", "message_id", "wamid", "whatsapp_message_id", "_id"
    ]
    for key in possible_keys:
        value = message_obj.get(key) or payload.get("data", {}).get(key)
        if value:
            return str(value)

    phone = payload.get("data", {}).get("customer", {}).get("phone_number", "")
    msg = message_obj.get("message", "") or ""
    media_url = message_obj.get("media_url", "") or ""
    created = message_obj.get("created_at") or payload.get("data", {}).get("created_at") or ""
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
        "noise", "sound", "not charging", "damaged", "stopped", "spoilt",
        "flickering", "blink", "blinking", "kaam nahi", "chalu nahi",
        "kharab", "band ho gaya", "help me", "please help", "use kaise",
        "kaise use", "not start", "not starting", "not run", "not running",
        "damage", "damaged box", "box broken", "backing damaged", "worst backing"
    ]
    return any(k in norm for k in problem_keywords)


def extract_product_name(text: str) -> str:
    norm = normalize_text(text)

    for product in sorted(PRODUCT_KEYWORDS, key=len, reverse=True):
        if product in norm:
            return product

    model_match = re.search(r"\b([A-Za-z]{2,20}[- ]?\d{1,8}[A-Za-z0-9\-]*)\b", text)
    if model_match:
        return model_match.group(1)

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


def classify_intent(message: str) -> str:
    text = normalize_text(message)

    if text in ["hi", "hello", "hii", "hey", "namaste", "koi hai", "tomahawk"]:
        return "greeting"

    if any(k in text for k in [
        "call me", "callback", "call back", "urgent", "talk to someone",
        "speak to someone", "contact me", "phone karo", "call please"
    ]):
        return "callback"

    if any(k in text for k in [
        "claim warranty", "warranty claim", "want to claim warranty",
        "register warranty", "claim my warranty", "warranty form"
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
        "track order", "order not received", "order kaha hai", "delivery status"
    ]):
        return "order_status"

    if any(k in text for k in [
        "price", "rate", "quotation", "quote", "buy", "purchase",
        "dealer", "bulk", "quantity", "kitna", "cost", "chahiye",
        "best price", "wholesale", "distributor"
    ]):
        return "sales"

    if any(k in text for k in [
        "not working", "not work", "problem", "issue", "broken", "spoilt", "repair",
        "flickering", "blink", "blinking", "not charging", "stopped",
        "damaged", "sound", "noise", "very much sound",
        "kaam nahi", "chalu nahi", "band ho gaya", "kharab",
        "help me", "please help", "kaise use", "use kaise",
        "damaged box", "box broken", "backing damaged", "worst backing"
    ]):
        return "troubleshooting"

    try:
        response = client.responses.create(
            model="gpt-4.1-mini",
            input=[
                {
                    "role": "system",
                    "content": BOT_INSTRUCTIONS + """

Classify the customer's latest message into exactly one of these labels:
greeting
warranty_policy
warranty_claim
address
sales
troubleshooting
order_status
callback
unclear

Return only one label.
"""
                },
                {"role": "user", "content": message}
            ]
        )
        label = response.output_text.strip().lower()
        if label in {
            "greeting", "warranty_policy", "warranty_claim",
            "address", "sales", "troubleshooting",
            "order_status", "callback", "unclear"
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
    message_content_type = str(message_obj.get("message_content_type", "")).lower()

    # Only handle message webhooks
    if payload_type and payload_type != "message_received":
        print("Ignoring payload type:", payload_type)
        return True

    # Ignore outbound echo of our own sent text
    if is_recent_outbound_echo(phone, user_message):
        print("Ignoring recent outbound echo:", user_message)
        return True

    # Very common sign of self-message echo in your payload
    if message_status == "sent" and is_recent_outbound_echo(phone, user_message):
        print("Ignoring sent-status outbound echo")
        return True

    return False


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

    if should_ignore_event(data, phone, user_message):
        return {"status": "ignored"}

    message_id = get_message_id(data)
    if is_duplicate_event(message_id):
        print("Duplicate event ignored:", message_id)
        return {"status": "ignored"}

    state = conversation_memory.get(phone, get_default_state())
    text = normalize_text(user_message)
    current = now_ts()

    state["last_user_message_ts"] = current

    print("Customer:", user_message)
    print("Current state:", state)

    if state.get("waiting_human") and is_vague_followup(text):
        reply = "Your request has already been noted. Our team will get back to you soon."
        state["last_bot_reply_type"] = "waiting_human_followup"
        conversation_memory[phone] = state
        send_message_once(phone, reply, "waiting_human_followup")
        return {"status": "ok"}

    if is_media_message(data):
        print("Media received")

        # If customer is sending multiple media files quickly, do not reply to every file
        last_media_ts = state.get("last_media_ts", 0)
        state["last_media_ts"] = current
        conversation_memory[phone] = state

        if state.get("waiting_human"):
            # When already waiting for team, do not keep acknowledging each photo/video
            if current - last_media_ts < MEDIA_BURST_SECONDS:
                print("Media burst while waiting_human: no extra reply")
                return {"status": "ok"}

            reply = "Thank you. We have received the photo/video. Our team will review and get back to you."
            state["last_bot_reply_type"] = "media_received_waiting_human"
            conversation_memory[phone] = state
            send_message_once(phone, reply, "media_received_waiting_human")
            return {"status": "ok"}

        if state.get("active_flow") == "troubleshooting" and state.get("step") == "ask_photo":
            # First media closes the issue
            state["issue_data"]["photo_video_status"] = "Available or mentioned"
            state["step"] = "done"
            state["waiting_human"] = True
            state["last_bot_reply_type"] = "issue_closed"
            conversation_memory[phone] = state

            reply = "Thank you. We have noted your issue. Our team will review and get back to you."
            send_message_once(phone, reply, "issue_closed", force=True)
            return {"status": "ok"}

        if state.get("active_flow") == "troubleshooting" and state.get("step") == "done":
            # Do not reply repeatedly after issue is already closed
            print("Issue already closed; extra media ignored")
            return {"status": "ok"}

        if not state.get("active_flow"):
            # Customer sent only media first - ask only once
            if current - last_media_ts < MEDIA_BURST_SECONDS:
                print("Initial media burst: no extra reply")
                return {"status": "ok"}

            state["active_flow"] = "troubleshooting"
            state["step"] = "ask_problem"
            state["waiting_human"] = False
            state["last_bot_reply_type"] = "ask_problem_after_media"
            conversation_memory[phone] = state

            reply = "Please tell us what problem you are facing with the product."
            send_message_once(phone, reply, "ask_problem_after_media", force=True)
            return {"status": "ok"}

        # If already in some other flow, ignore burst media unless specifically needed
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
            conversation_memory[phone] = state
            send_message_once(phone, reply, "flow_followup")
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
            conversation_memory[phone] = state
            send_message_once(phone, reply, "sales_followup")
            return {"status": "ok"}

        if state["active_flow"] == "order_status":
            order_data = state["order_data"]
            if not order_data["order_id"]:
                reply = "Please share your order ID so our team can check and assist you."
            else:
                reply = "Thank you. Our team will check your order status and get back to you."

            state["last_bot_reply_type"] = "order_followup"
            conversation_memory[phone] = state
            send_message_once(phone, reply, "order_followup")
            return {"status": "ok"}

    if state.get("active_flow") == "troubleshooting" and detected_intent == "warranty_policy":
        if state.get("step") == "ask_photo":
            reply = WARRANTY_POLICY_TEXT + "\n\nIf possible, please also send a photo or short video of the issue."
        else:
            reply = WARRANTY_POLICY_TEXT
        state["last_bot_reply_type"] = "warranty_policy_side_question"
        conversation_memory[phone] = state
        send_message_once(phone, reply, "warranty_policy_side_question")
        return {"status": "ok"}

    if detected_intent == "callback":
        reply = "Our team will get back to you shortly."
        state["waiting_human"] = True
        state["active_flow"] = ""
        state["step"] = ""
        state["last_bot_reply_type"] = "callback"
        conversation_memory[phone] = state
        send_message_once(phone, reply, "callback", force=True)
        return {"status": "ok"}

    if detected_intent in {"greeting", "unclear"} and not state.get("active_flow"):
        if len(text) <= 5 or text in ["hi", "hello", "hii", "hey", "namaste", "koi hai", "tomahawk"]:
            reply = (
                "Hi, thank you for contacting Tomahawk Tools. How may we help you?\n\n"
                "1. Warranty\n"
                "2. Sales inquiry\n"
                "3. Others"
            )
        else:
            reply = "Please tell us how we can help you. You can message us about warranty, sales inquiry, product issue, or order status."

        state["last_bot_reply_type"] = "greeting_menu"
        conversation_memory[phone] = state
        send_message_once(phone, reply, "greeting_menu")
        return {"status": "ok"}

    if detected_intent == "warranty_policy" and not state.get("active_flow"):
        state["last_bot_reply_type"] = "warranty_policy"
        conversation_memory[phone] = state
        send_message_once(phone, WARRANTY_POLICY_TEXT, "warranty_policy", force=True)
        return {"status": "ok"}

    if detected_intent == "warranty_claim":
        reply = f"Please fill this warranty claim form:\n\n{WARRANTY_FORM_LINK}"
        state["waiting_human"] = True
        state["active_flow"] = ""
        state["step"] = ""
        state["last_bot_reply_type"] = "warranty_claim"
        conversation_memory[phone] = state
        send_message_once(phone, reply, "warranty_claim", force=True)
        return {"status": "ok"}

    if detected_intent == "address":
        state["last_bot_reply_type"] = "address"
        conversation_memory[phone] = state
        send_message_once(phone, ADDRESS_TEXT, "address", force=True)
        return {"status": "ok"}

    if detected_intent == "order_status" or state.get("active_flow") == "order_status":
        state["active_flow"] = "order_status"
        state["step"] = "ask_order_id"
        order_data = state["order_data"]

        extracted_order_id = extract_order_id(user_message)
        if extracted_order_id and not order_data["order_id"]:
            order_data["order_id"] = extracted_order_id

        state["order_data"] = order_data
        conversation_memory[phone] = state

        if not order_data["order_id"]:
            reply = "Please share your order ID so our team can check and assist you."
            state["last_bot_reply_type"] = "ask_order_id"
            conversation_memory[phone] = state
            send_message_once(phone, reply, "ask_order_id")
            return {"status": "ok"}

        reply = "Thank you. Our team will check your order status and get back to you."
        state["waiting_human"] = True
        state["step"] = "done"
        state["last_bot_reply_type"] = "order_status_closed"
        conversation_memory[phone] = state
        send_message_once(phone, reply, "order_status_closed", force=True)
        return {"status": "ok"}

    if detected_intent == "troubleshooting" and state.get("active_flow") != "troubleshooting":
        extracted_product = extract_product_name(user_message)
        extracted_problem = user_message if looks_like_problem(user_message) else ""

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
            conversation_memory[phone] = state
            send_message_once(phone, "Please send a photo or short video of the issue if possible.", "ask_photo", force=True)
            return {"status": "ok"}

        state["step"] = "ask_problem"
        state["last_bot_reply_type"] = "ask_product_problem"
        conversation_memory[phone] = state
        send_message_once(phone, "Please share:\n1. Product name\n2. What problem you are facing", "ask_product_problem", force=True)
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
            elif not issue_data["problem"]:
                issue_data["problem"] = user_message

            state["issue_data"] = issue_data

            if not issue_data["product_name"]:
                state["last_bot_reply_type"] = "ask_product_only"
                conversation_memory[phone] = state
                send_message_once(phone, "Please share the product name.", "ask_product_only")
                return {"status": "ok"}

            state["step"] = "ask_photo"
            state["last_bot_reply_type"] = "ask_photo"
            conversation_memory[phone] = state
            send_message_once(phone, "Please send a photo or short video of the issue if possible.", "ask_photo")
            return {"status": "ok"}

        if step == "ask_photo":
            no_media_texts = [
                "no photo", "photo not available", "video not available",
                "no video", "not available", "dont have photo", "don't have photo",
                "dont have video", "don't have video", "nahi hai"
            ]

            if any(k in text for k in no_media_texts):
                issue_data["photo_video_status"] = "Not available right now"
                state["issue_data"] = issue_data
                state["step"] = "done"
                state["waiting_human"] = True
                state["last_bot_reply_type"] = "issue_closed"
                conversation_memory[phone] = state

                reply = "Thank you. We have noted your issue. Our team will review and get back to you."
                send_message_once(phone, reply, "issue_closed", force=True)
                return {"status": "ok"}

            if is_vague_followup(text):
                reply = "Please send a photo or short video of the issue if possible."
                state["last_bot_reply_type"] = "photo_reminder"
                conversation_memory[phone] = state
                send_message_once(phone, reply, "photo_reminder")
                return {"status": "ok"}

            issue_data["photo_video_status"] = "Not available right now"
            state["issue_data"] = issue_data
            state["step"] = "done"
            state["waiting_human"] = True
            state["last_bot_reply_type"] = "issue_closed"
            conversation_memory[phone] = state

            reply = "Thank you. We have noted your issue. Our team will review and get back to you."
            send_message_once(phone, reply, "issue_closed", force=True)
            return {"status": "ok"}

        if step == "done":
            reply = "Your request has already been noted. Our team will get back to you soon."
            state["last_bot_reply_type"] = "issue_waiting_human"
            conversation_memory[phone] = state
            send_message_once(phone, reply, "issue_waiting_human")
            return {"status": "ok"}

    if detected_intent == "sales" or state.get("active_flow") == "sales":
        state["active_flow"] = "sales"
        state["step"] = "collect_sales"
        sales_data = state.get("sales_data", {"product_name": "", "quantity": ""})

        extracted_product = extract_product_name(user_message)
        extracted_quantity = extract_quantity(user_message)

        if extracted_product and not sales_data["product_name"]:
            sales_data["product_name"] = extracted_product

        if extracted_quantity and not sales_data["quantity"]:
            sales_data["quantity"] = extracted_quantity

        state["sales_data"] = sales_data
        conversation_memory[phone] = state

        if not sales_data["product_name"] and not sales_data["quantity"]:
            reply = "Please share:\n1. Which item you need\n2. Quantity required"
            state["last_bot_reply_type"] = "ask_sales_both"
            conversation_memory[phone] = state
            send_message_once(phone, reply, "ask_sales_both")
            return {"status": "ok"}

        if not sales_data["product_name"]:
            reply = "Please share which item you need."
            state["last_bot_reply_type"] = "ask_sales_product"
            conversation_memory[phone] = state
            send_message_once(phone, reply, "ask_sales_product")
            return {"status": "ok"}

        if not sales_data["quantity"]:
            reply = "Please share the quantity required."
            state["last_bot_reply_type"] = "ask_sales_quantity"
            conversation_memory[phone] = state
            send_message_once(phone, reply, "ask_sales_quantity")
            return {"status": "ok"}

        reply = "Thank you. Our team will get back to you with the details."
        state["waiting_human"] = True
        state["step"] = "done"
        state["last_bot_reply_type"] = "sales_closed"
        conversation_memory[phone] = state
        send_message_once(phone, reply, "sales_closed", force=True)
        return {"status": "ok"}

    reply = "Please tell us how we can help you. You can message us about warranty, sales inquiry, product issue, or order status."
    state["last_bot_reply_type"] = "final_fallback"
    conversation_memory[phone] = state
    send_message_once(phone, reply, "final_fallback")
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)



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