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

WARRANTY_POLICY_TEXT = """Our warranty policy is:

- Warranty is applicable only on power tools.
- Electric power tools: armature and field coil are covered.
- Battery-powered tools and heat guns: motor is covered.
- Warranty validity is 6 months from purchase date.
"""

SYSTEM_INTENT_PROMPT = """
You are an intent classifier for a WhatsApp support bot for Tomahawk tools.

Classify the customer's latest message into exactly one of these labels:

1. greeting
2. warranty_policy
3. warranty_claim
4. troubleshooting
5. sales
6. unclear

Rules:
- greeting = hi, hello, namaste, help, tomahawk, etc.
- warranty_policy = asking warranty terms, policy, covered parts, T&C
- warranty_claim = wants to claim warranty, register warranty complaint, apply for warranty
- troubleshooting = product not working, issue, problem, broken, flickering, repair help
- sales = price, rate, quotation, quantity, dealer, bulk, buy
- unclear = anything else

Return only one label from the list above.
"""

SYSTEM_CHAT_PROMPT = """
You are a WhatsApp customer care executive for Tomahawk tools.

Rules:
- Use simple language.
- Keep replies short.
- Customers may use English, Hindi, Hinglish, or mixed language.
- Ask only the next necessary question.
- Do not ask too many things together.
- Do not diagnose deeply.
- Do not promise refund, replacement, approval, or final resolution.
"""

def normalize_text(text: str) -> str:
    text = str(text).lower().strip()
    text = re.sub(r"\s+", " ", text)
    return text

def classify_intent(message: str) -> str:
    text = normalize_text(message)

    # strong rules first
    if any(k in text for k in ["warranty claim", "claim warranty", "want warranty", "claim my warranty", "register warranty"]):
        return "warranty_claim"

    if any(k in text for k in ["warranty", "policy", "covered", "cover", "t&c", "terms"]) and \
       not any(k in text for k in ["claim", "register", "apply"]):
        return "warranty_policy"

    if any(k in text for k in [
        "not working", "problem", "issue", "repair", "broken", "flickering",
        "blink", "charging issue", "not charging", "stopped", "damaged",
        "chalu nahi", "kaam nahi", "band ho gaya", "kharab"
    ]):
        return "troubleshooting"

    if any(k in text for k in [
        "price", "rate", "quotation", "quote", "buy", "purchase",
        "dealer", "bulk", "quantity", "kitna", "cost", "chahiye"
    ]):
        return "sales"

    if text in ["hi", "hello", "hii", "hey", "namaste", "help", "tomahawk", "koi hai"]:
        return "greeting"

    try:
        response = client.responses.create(
            model="gpt-4.1-mini",
            input=[
                {"role": "system", "content": SYSTEM_INTENT_PROMPT},
                {"role": "user", "content": message}
            ]
        )
        label = response.output_text.strip().lower()
        if label in {"greeting", "warranty_policy", "warranty_claim", "troubleshooting", "sales", "unclear"}:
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
        customer_name = data["data"]["customer"]["traits"].get("name", "Customer")
    except Exception as e:
        print("Payload read error:", e)
        return {"status": "error"}

    print("Customer:", user_message)

    state = conversation_memory.get(phone, {
        "intent": "",
        "troubleshooting_step": "",
        "troubleshooting": {
            "problem": "",
            "photo_video_status": ""
        },
        "sales": {
            "product_name": "",
            "quantity": ""
        }
    })

    intent = classify_intent(user_message)
    print("Intent:", intent)

    # Greeting / unclear
    if intent in {"greeting", "unclear"}:
        reply = (
            "Hi. How can I help you today?\n\n"
            "1. Warranty claim\n"
            "2. Product issue / repair\n"
            "3. Price / sales enquiry"
        )
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Warranty policy
    if intent == "warranty_policy":
        send_interakt_message(phone, WARRANTY_POLICY_TEXT)
        return {"status": "ok"}

    # Warranty claim
    if intent == "warranty_claim":
        reply = f"Sure. Please fill this warranty claim form:\n\n{WARRANTY_FORM_LINK}"
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Troubleshooting
    if intent == "troubleshooting":
        t_state = state.get("troubleshooting", {"problem": "", "photo_video_status": ""})
        step = state.get("troubleshooting_step", "")

        text = normalize_text(user_message)

        # if no problem captured yet, capture latest user issue
        if not t_state["problem"]:
            t_state["problem"] = user_message
            state["troubleshooting"] = t_state
            state["troubleshooting_step"] = "asked_photo"
            conversation_memory[phone] = state

            reply = "Sorry to hear that. Please send a photo or short video of the issue if possible."
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        # if already asked for photo/video
        if step == "asked_photo":
            if any(k in text for k in ["no photo", "photo not available", "video not available", "no video", "not available"]):
                t_state["photo_video_status"] = "Not available right now"
            elif "photo" in text or "video" in text:
                t_state["photo_video_status"] = "Available or mentioned"
            else:
                t_state["photo_video_status"] = "Not clearly provided"

            state["troubleshooting"] = t_state
            state["troubleshooting_step"] = "done"
            conversation_memory[phone] = state

            reply = (
                "Thank you. I have noted your issue.\n\n"
                f"Problem: {t_state['problem']}\n"
                f"Photo/video: {t_state['photo_video_status']}\n\n"
                "Our support team will review this and get back to you."
            )
            send_interakt_message(phone, reply)
            return {"status": "ok"}

        # fallback
        reply = "Please tell me what problem is happening with the product."
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    # Sales
    if intent == "sales":
        s_state = state.get("sales", {"product_name": "", "quantity": ""})
        text = user_message.strip()
        lower_text = text.lower()

        # quantity
        if not s_state["quantity"]:
            qty_match = re.search(r"\b(\d+)\b", text)
            if qty_match:
                s_state["quantity"] = qty_match.group(1)

        # product
        if not s_state["product_name"]:
            product_words = [
                "drill", "laser", "grinder", "sprayer", "blower", "battery",
                "charger", "welding", "compressor", "polisher", "sander", "ratchet"
            ]
            for word in product_words:
                if word in lower_text:
                    s_state["product_name"] = word
                    break

        state["sales"] = s_state
        conversation_memory[phone] = state

        if not s_state["product_name"]:
            send_interakt_message(phone, "Sure. Which product do you need?")
            return {"status": "ok"}

        if not s_state["quantity"]:
            send_interakt_message(phone, "Please tell me the quantity required.")
            return {"status": "ok"}

        reply = (
            "Thank you.\n\n"
            f"Product: {s_state['product_name']}\n"
            f"Quantity: {s_state['quantity']}\n\n"
            "Our team will get back to you with the details."
        )
        send_interakt_message(phone, reply)
        return {"status": "ok"}

    send_interakt_message(phone, "Hi. Please tell me if you need help with warranty, product issue, or sales enquiry.")
    return {"status": "ok"}

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)