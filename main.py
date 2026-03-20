import os
import re
import requests
from fastapi import FastAPI, Request
import uvicorn
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
INTERAKT_API_KEY = os.getenv("INTERAKT_API_KEY")

print("OpenAI key loaded:", "Yes" if OPENAI_API_KEY else "No")
print("Interakt key loaded:", "Yes" if INTERAKT_API_KEY else "No")

client = OpenAI(api_key=OPENAI_API_KEY)
app = FastAPI()

conversation_memory = {}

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
    print("Interakt response:", response.text)

def get_default_state():
    return {
        "active_flow": "",
        "step": "",
        "waiting_human": False,
        "last_bot_reply_type": "",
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

def classify_intent(message: str) -> str:
    text = normalize_text(message)

    # greeting
    if text in ["hi", "hello", "hii", "hey", "help", "namaste", "koi hai", "tomahawk"]:
        return "greeting"

    # callback / urgent
    if any(k in text for k in ["call me", "callback", "call back", "urgent", "talk to someone", "speak to someone"]):
        return "callback"

    # warranty claim
    if any(k in text for k in [
        "claim warranty", "warranty claim", "want to claim warranty",
        "register warranty", "claim my warranty"
    ]):
        return "warranty_claim"

    # warranty policy
    if any(k in text for k in [
        "warranty policy", "warranty", "policy", "covered", "cover", "t&c", "terms"
    ]) and not any(k in text for k in ["claim", "register"]):
        return "warranty_policy"

    # address / service centre / where to send
    if any(k in text for k in [
        "service centre", "service center", "address", "location",
        "where to send", "where should i send", "send product", "courier",
        "where are you located"
    ]):
        return "address"

    # order status
    if any(k in text for k in [
        "where is my order", "where my order", "order status", "track my order",
        "track order", "order not received"
    ]):
        return "order_status"

    # sales
    if any(k in text for k in [
        "price", "rate", "quotation", "quote", "buy", "purchase",
        "dealer", "bulk", "quantity", "kitna", "cost", "chahiye"
    ]):
        return "sales"

    # troubleshooting
    if any(k in text for k in [
        "not working", "problem", "issue", "broken", "spoilt", "repair",
        "flickering", "blink", "blinking", "not charging", "stopped",
        "damaged", "sound", "noise", "very much sound",
        "kaam nahi", "chalu nahi", "band ho gaya", "kharab",
        "help me", "help me please", "kaise use", "use kaise"
    ]):
        return "troubleshooting"

    # fallback to AI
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

def is_vague_followup(text: str) -> bool:
    vague_messages = [
        "hi", "hello", "hii", "hey", "ok", "okay", "yes", "haan", "hm",
        "any update", "update", "please check", "check", "hello sir",
        "help", "help me", "urgent", "sir", "madam"
    ]
    return text in vague_messages

def is_media_message(payload: dict) -> bool:
    try:
        message_type = payload["data"]["message"].get("message_content_type", "")
        media_url = payload["data"]["message"].get("media_url", "")
        return bool(media_url) or message_type.lower() != "text"
    except Exception:
        return False

@app.get("/")
def home():
    return {"message": "Server is running"}

@app.post("/webhook")
async def webhook(request: Request):
    print("Webhook hit")
    data = await request.json()

    try:
        phone = data["data"]["customer"]["phone_number"]
        user_message = data["data"]["message"].get("message", "")
        message_content_type = data["data"]["message"].get("message_content_type", "")
    except Exception as e:
        print("Payload read error:", e)
        print("Incoming payload:", data)
        return {"status": "ignored"}

    state = conversation_memory.get(phone, get_default_state())
    text = normalize_text(user_message)

    print("Customer:", user_message)
    print("Current state:", state)

    # Handle already waiting for human to avoid loops
    if state.get("waiting_human"):
        if is_vague_followup(text):
            reply = "Your request has already been noted. Our team will get back to you soon."
            state["last_bot_reply_type"] = "waiting_human_followup"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

    # If media comes without enough context
    if is_media_message(data):
        print("Media received")
        if state.get("waiting_human"):
            reply = "Thank you. We have received the photo/video. Our team will review and get back to you."
            state["last_bot_reply_type"] = "media_received_waiting_human"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if state.get("active_flow") == "troubleshooting" and state.get("step") == "ask_photo":
            state["issue_data"]["photo_video_status"] = "Available or mentioned"
            state["step"] = "done"
            state["waiting_human"] = True
            state["last_bot_reply_type"] = "issue_closed"
            conversation_memory[phone] = state

            reply = "Thank you. We have noted your issue. Our team will review and get back to you."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if not state.get("active_flow"):
            state["active_flow"] = "troubleshooting"
            state["step"] = "ask_problem"
            state["last_bot_reply_type"] = "ask_problem_after_media"
            conversation_memory[phone] = state

            reply = "Please tell us what problem you are facing with the product."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

    detected_intent = classify_intent(user_message)
    print("Detected intent:", detected_intent)

    # If already in a live flow, do not reset to menu
    if state.get("active_flow") and detected_intent in {"greeting", "unclear"}:
        if state["active_flow"] == "troubleshooting":
            if state.get("waiting_human"):
                reply = "Your request has already been noted. Our team will get back to you soon."
            elif state.get("step") == "ask_problem":
                reply = "Please share the product name and the problem you are facing."
            elif state.get("step") == "ask_photo":
                reply = "Please send a photo or short video of the issue if possible."
            else:
                reply = "Please continue with the issue details."
            state["last_bot_reply_type"] = "flow_followup"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if state["active_flow"] == "sales":
            sales_data = state["sales_data"]
            if not sales_data["product_name"]:
                reply = "Please share which item you need."
            elif not sales_data["quantity"]:
                reply = "Please share the quantity required."
            else:
                reply = "Our team will get back to you with the details."
            state["last_bot_reply_type"] = "sales_followup"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if state["active_flow"] == "order_status":
            order_data = state["order_data"]
            if not order_data["order_id"]:
                reply = "Please share your order ID so our team can check and assist you."
            else:
                reply = "Our team will check your order status and get back to you."
            state["last_bot_reply_type"] = "order_followup"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

    # Side question: warranty policy during troubleshooting
    if state.get("active_flow") == "troubleshooting" and detected_intent == "warranty_policy":
        if state.get("step") == "ask_photo":
            reply = WARRANTY_POLICY_TEXT + "\n\nIf possible, please also send a photo or short video of the issue."
        else:
            reply = WARRANTY_POLICY_TEXT
        state["last_bot_reply_type"] = "warranty_policy_side_question"
        conversation_memory[phone] = state
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # callback / urgent
    if detected_intent == "callback":
        reply = "Our team will get back to you shortly."
        state["waiting_human"] = True
        state["last_bot_reply_type"] = "callback"
        conversation_memory[phone] = state
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # greeting / unclear only if there is no active flow
    if detected_intent in {"greeting", "unclear"} and not state.get("active_flow"):
        if len(text) <= 5 or text in ["hi", "hello", "hii", "hey", "help", "namaste", "koi hai", "tomahawk"]:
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
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # warranty policy
    if detected_intent == "warranty_policy" and not state.get("active_flow"):
        state["last_bot_reply_type"] = "warranty_policy"
        conversation_memory[phone] = state
        send_interakt_message(phone, WARRANTY_POLICY_TEXT)
        return {"status": "ok"}

    # warranty claim
    if detected_intent == "warranty_claim":
        reply = f"Please fill this warranty claim form:\n\n{WARRANTY_FORM_LINK}"
        state["waiting_human"] = True
        state["last_bot_reply_type"] = "warranty_claim"
        conversation_memory[phone] = state
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # address / service centre
    if detected_intent == "address":
        state["last_bot_reply_type"] = "address"
        conversation_memory[phone] = state
        send_interakt_message(phone, ADDRESS_TEXT)
        return {"status": "ok"}

    # order status
    if detected_intent == "order_status" or state.get("active_flow") == "order_status":
        state["active_flow"] = "order_status"
        order_data = state["order_data"]

        if not order_data["order_id"]:
            order_match = re.search(r"\b[A-Za-z0-9\-_/]{4,}\b", user_message)
            if order_match and "order" in text:
                order_data["order_id"] = order_match.group(0)

        state["order_data"] = order_data
        conversation_memory[phone] = state

        if not order_data["order_id"]:
            reply = "Please share your order ID so our team can check and assist you."
            state["last_bot_reply_type"] = "ask_order_id"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        reply = "Thank you. Our team will check your order status and get back to you."
        state["waiting_human"] = True
        state["last_bot_reply_type"] = "order_status_closed"
        conversation_memory[phone] = state
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # troubleshooting start
    if detected_intent == "troubleshooting" and state.get("active_flow") != "troubleshooting":
        state["active_flow"] = "troubleshooting"
        state["step"] = "ask_problem"
        state["issue_data"] = {
            "product_name": "",
            "problem": "",
            "photo_video_status": ""
        }
        state["waiting_human"] = False
        state["last_bot_reply_type"] = "ask_product_problem"
        conversation_memory[phone] = state

        reply = "Please share:\n1. Product name\n2. What problem you are facing"
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # troubleshooting continue
    if state.get("active_flow") == "troubleshooting":
        issue_data = state["issue_data"]
        step = state.get("step", "ask_problem")

        if step == "ask_problem":
            issue_data["problem"] = user_message

            model_match = re.search(r"([A-Za-z]{2,10}[- ]?\d{1,6}[A-Za-z0-9\-]*)", user_message)
            if model_match:
                issue_data["product_name"] = model_match.group(1)

            state["issue_data"] = issue_data
            state["step"] = "ask_photo"
            state["last_bot_reply_type"] = "ask_photo"
            conversation_memory[phone] = state

            reply = "Please send a photo or short video of the issue if possible."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if step == "ask_photo":
            if any(k in text for k in ["no photo", "photo not available", "video not available", "no video", "not available"]):
                issue_data["photo_video_status"] = "Not available right now"
            elif "photo" in text or "video" in text:
                issue_data["photo_video_status"] = "Available or mentioned"
            else:
                # do not close too early; gentle reminder instead of loop reset
                reply = "If possible, please share a photo or short video of the issue."
                state["last_bot_reply_type"] = "photo_reminder"
                conversation_memory[phone] = state
                send_interakt_message(phone, reply)
                return {"status": "ok"}

            state["issue_data"] = issue_data
            state["step"] = "done"
            state["waiting_human"] = True
            state["last_bot_reply_type"] = "issue_closed"
            conversation_memory[phone] = state

            reply = "Thank you. We have noted your issue. Our team will review and get back to you."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if step == "done":
            reply = "Your request has already been noted. Our team will get back to you soon."
            state["last_bot_reply_type"] = "issue_waiting_human"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

    # sales start / continue
    if detected_intent == "sales" or state.get("active_flow") == "sales":
        state["active_flow"] = "sales"
        sales_data = state.get("sales_data", {"product_name": "", "quantity": ""})

        if not sales_data["quantity"]:
            qty_match = re.search(r"\b(\d+)\b", user_message)
            if qty_match:
                sales_data["quantity"] = qty_match.group(1)

        if not sales_data["product_name"]:
            product_words = [
                "drill", "laser", "grinder", "sprayer", "blower", "battery",
                "charger", "welding", "compressor", "polisher", "sander", "ratchet",
                "fan", "meter", "distance meter"
            ]
            for word in product_words:
                if word in text:
                    sales_data["product_name"] = word
                    break

        state["sales_data"] = sales_data
        conversation_memory[phone] = state

        if not sales_data["product_name"]:
            reply = "Please share which item you need."
            state["last_bot_reply_type"] = "ask_sales_product"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if not sales_data["quantity"]:
            reply = "Please share the quantity required."
            state["last_bot_reply_type"] = "ask_sales_quantity"
            conversation_memory[phone] = state
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        reply = "Thank you. Our team will get back to you with the details."
        state["waiting_human"] = True
        state["last_bot_reply_type"] = "sales_closed"
        conversation_memory[phone] = state
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # final fallback
    reply = "Please tell us how we can help you. You can message us about warranty, sales inquiry, product issue, or order status."
    state["last_bot_reply_type"] = "final_fallback"
    conversation_memory[phone] = state
    send_interakt_message(phone, reply)
    return {"status": "ok"}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)