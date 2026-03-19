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

- Warranty is applicable only on power tools.
- Electric power tools: armature and field coil are covered.
- Battery-powered tools and heat guns: motor is covered.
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

def classify_intent(message: str) -> str:
    text = normalize_text(message)

    # greeting
    if text in ["hi", "hello", "hii", "hey", "help", "namaste", "koi hai", "tomahawk"]:
        return "greeting"

    # warranty claim
    if any(k in text for k in [
        "claim warranty", "warranty claim", "want to claim warranty",
        "register warranty", "claim my warranty"
    ]):
        return "warranty_claim"

    # warranty policy
    if any(k in text for k in [
        "warranty policy", "warranty", "policy", "covered", "cover", "t&c", "terms"
    ]):
        return "warranty_policy"

    # address / service centre / where to send
    if any(k in text for k in [
        "service centre", "service center", "address", "location",
        "where to send", "where should i send", "send product", "courier",
        "where are you located"
    ]):
        return "address"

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
        "damaged", "chalu nahi", "kaam nahi", "band ho gaya", "kharab"
    ]):
        return "troubleshooting"

    # fallback to AI classification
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
unclear

Return only one label.
"""
                },
                {"role": "user", "content": message}
            ]
        )
        label = response.output_text.strip().lower()
        if label in {"greeting", "warranty_policy", "warranty_claim", "address", "sales", "troubleshooting", "unclear"}:
            return label
    except Exception as e:
        print("Intent classification error:", e)

    return "unclear"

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

@app.get("/")
def home():
    return {"message": "Server is running"}

@app.post("/webhook")
async def webhook(request: Request):
    print("Webhook hit")
    data = await request.json()

    try:
        user_message = data["data"]["message"]["message"]
        phone = data["data"]["customer"]["phone_number"]
    except Exception as e:
        print("Payload read error:", e)
        print("Incoming payload:", data)
        return {"status": "ignored"}

    print("Customer:", user_message)

    state = conversation_memory.get(phone, {
        "active_flow": "",
        "issue_step": "",
        "issue_data": {
            "product_name": "",
            "problem": "",
            "photo_video_status": ""
        },
        "sales_data": {
            "product_name": "",
            "quantity": ""
        }
    })

    current_flow = state.get("active_flow", "")
    detected_intent = classify_intent(user_message)
    print("Detected intent:", detected_intent)

    text = normalize_text(user_message)

    # If customer is already in issue flow and asks warranty policy, answer it but keep issue flow alive
    if current_flow == "troubleshooting" and detected_intent == "warranty_policy":
        reply = WARRANTY_POLICY_TEXT + "\n\nIf you want to continue with your issue, please send a photo or short video if possible."
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Greeting / unclear
    if detected_intent in {"greeting", "unclear"} and not current_flow:
        reply = (
            "Hi, how may we help you?\n\n"
            "1. Warranty\n"
            "2. Sales inquiry\n"
            "3. Others"
        )
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Warranty policy
    if detected_intent == "warranty_policy" and not current_flow:
        send_interakt_message(phone, WARRANTY_POLICY_TEXT)
        return {"status": "ok"}

    # Warranty claim
    if detected_intent == "warranty_claim":
        reply = f"Please fill this warranty claim form:\n\n{WARRANTY_FORM_LINK}"
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Address / service centre
    if detected_intent == "address":
        send_interakt_message(phone, ADDRESS_TEXT)
        return {"status": "ok"}

    # Troubleshooting start
    if detected_intent == "troubleshooting" and current_flow != "troubleshooting":
        state["active_flow"] = "troubleshooting"
        state["issue_step"] = "ask_problem"
        state["issue_data"] = {
            "product_name": "",
            "problem": "",
            "photo_video_status": ""
        }
        conversation_memory[phone] = state

        reply = "Please share:\n1. Product name\n2. What problem you are facing"
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Troubleshooting continue
    if state.get("active_flow") == "troubleshooting":
        issue_data = state["issue_data"]
        issue_step = state.get("issue_step", "ask_problem")

        if issue_step == "ask_problem":
            issue_data["problem"] = user_message

            # try extracting product name lightly
            model_match = re.search(r"([A-Za-z]{2,10}[- ]?\d{1,6}[A-Za-z0-9\-]*)", user_message)
            if model_match:
                issue_data["product_name"] = model_match.group(1)

            state["issue_data"] = issue_data
            state["issue_step"] = "ask_photo"
            conversation_memory[phone] = state

            reply = "Please send a photo or short video of the issue if possible."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if issue_step == "ask_photo":
            if any(k in text for k in ["no photo", "photo not available", "video not available", "no video", "not available"]):
                issue_data["photo_video_status"] = "Not available right now"
            elif "photo" in text or "video" in text:
                issue_data["photo_video_status"] = "Available or mentioned"
            else:
                issue_data["photo_video_status"] = "Not clearly provided"

            state["issue_data"] = issue_data
            state["issue_step"] = "done"
            conversation_memory[phone] = state

            reply = "Thank you. We have noted your issue. Our team will review and get back to you."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        if issue_step == "done":
            reply = "Thank you. Our support team will review and get back to you."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

    # Sales start / continue
    if detected_intent == "sales" or state.get("active_flow") == "sales":
        state["active_flow"] = "sales"
        sales_data = state.get("sales_data", {"product_name": "", "quantity": ""})

        # detect quantity
        if not sales_data["quantity"]:
            qty_match = re.search(r"\b(\d+)\b", user_message)
            if qty_match:
                sales_data["quantity"] = qty_match.group(1)

        # detect product
        if not sales_data["product_name"]:
            product_words = [
                "drill", "laser", "grinder", "sprayer", "blower", "battery",
                "charger", "welding", "compressor", "polisher", "sander", "ratchet"
            ]
            for word in product_words:
                if word in text:
                    sales_data["product_name"] = word
                    break

        state["sales_data"] = sales_data
        conversation_memory[phone] = state

        if not sales_data["product_name"]:
            send_interakt_message(phone, "Please share which item you need.")
            return {"status": "ok"}

        if not sales_data["quantity"]:
            send_interakt_message(phone, "Please share the quantity required.")
            return {"status": "ok"}

        reply = "Thank you. Our team will get back to you with the details."
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Fallback
    reply = (
        "Hi, how may we help you?\n\n"
        "1. Warranty\n"
        "2. Sales inquiry\n"
        "3. Others"
    )
    send_interakt_message(phone, reply)
    return {"status": "ok"}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)