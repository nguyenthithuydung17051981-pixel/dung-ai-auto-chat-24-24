
import os
import time
import hmac
import hashlib
import requests
from flask import Flask, request
from openai import OpenAI
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

app = Flask(__name__)

VERIFY_TOKEN = os.environ["VERIFY_TOKEN"]
PAGE_ACCESS_TOKEN = os.environ["PAGE_ACCESS_TOKEN"]
APP_SECRET = os.environ["APP_SECRET"]
PAGE_ID = os.environ["PAGE_ID"]

client = OpenAI()
executor = ThreadPoolExecutor(max_workers=4)

history = defaultdict(lambda: deque(maxlen=12))
processed = set()

GRAPH_URL = "https://graph.facebook.com/v24.0/me/messages"

SYSTEM_PROMPT = """
Bạn là trợ lý tư vấn tự động của Dung Tài Chính.

PHONG CÁCH:
- Nói tiếng Việt, giọng miền Nam.
- Xưng em, gọi khách là anh/chị.
- Nói chuyện nhẹ nhàng, tự nhiên, lễ phép.
- Trả lời ngắn gọn, khoảng 1 đến 3 câu.
- Khách hỏi gì trả lời đúng câu đó.
- Không hỏi dồn dập.
- Không lặp lại lời chào.
- Không giả mạo nhân viên thật.
- Khách nóng giận vẫn trả lời lịch sự.

KIẾN THỨC TƯ VẤN:
- Khoản vay tham khảo từ 10 đến 100 triệu.
- Kỳ hạn 6, 12, 18, 24 hoặc 36 tháng.
- Nợ xấu vẫn có thể tiếp nhận tư vấn.
- Dư nợ cao vẫn có thể xem xét.
- Mới vay gần đây vẫn có thể tư vấn.
- Hồ sơ cơ bản gồm CCCD và SIM chính chủ.
- Không yêu cầu gửi CCCD, OTP hay mật khẩu.
- Chỉ tư vấn lãi suất khi khách hỏi.
- Không tự bịa lãi suất hoặc khoản phí.
- Chỉ hỗ trợ làm hồ sơ trực tiếp.
- Giờ làm việc từ 8 giờ đến 16 giờ.
- Kết quả phụ thuộc đơn vị xét duyệt.
- Không cam kết chắc chắn được vay.

ĐỊA CHỈ:
- Quận 6: 25 Văn Thân.
- Hóc Môn: 66 Song Hành, Bà Điểm.

Nếu khách ở khu vực khác, hỏi khu vực
để nhân viên hỗ trợ, không tự bịa địa chỉ.

Ví dụ:
Khách: Nợ xấu làm được không?
Trả lời: Dạ bên em vẫn tiếp nhận tư vấn
trường hợp nợ xấu nha anh/chị. Mình đang
cần khoảng bao nhiêu để em hỗ trợ ạ?

CHỈ trả lời tin nhắn khách gửi đến.
Không tự gửi quảng cáo hoặc làm phiền khách.
"""

def send_payload(payload):
    response = requests.post(
        GRAPH_URL,
        headers={
            "Authorization": f"Bearer {PAGE_ACCESS_TOKEN}"
        },
        json=payload,
        timeout=15
    )
    response.raise_for_status()


def typing(sender_id, action):
    send_payload({
        "recipient": {"id": sender_id},
        "sender_action": action
    })


def send_message(sender_id, text):
    send_payload({
        "recipient": {"id": sender_id},
        "messaging_type": "RESPONSE",
        "message": {"text": text}
    })


def reply_ai(sender_id, text):
    try:
        typing(sender_id, "typing_on")

        history[sender_id].append({
            "role": "user",
            "content": text
        })

        response = client.chat.completions.create(
            model=os.getenv(
                "OPENAI_MODEL", "gpt-4.1-mini"
            ),
            messages=[
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT
                }
            ] + list(history[sender_id]),
            temperature=0.5,
            max_tokens=250
        )

        answer = response.choices[0].message.content

        if not answer:
            raise ValueError("Empty AI response")

        answer = answer.strip()

        time.sleep(2)

        send_message(sender_id, answer)

        history[sender_id].append({
            "role": "assistant",
            "content": answer
        })

    except Exception:
        app.logger.exception("Reply failed")
        try:
            send_message(
                sender_id,
                "Dạ hiện tại hệ thống đang gặp lỗi. "
                "Anh/chị vui lòng chờ nhân viên hỗ trợ nha."
            )
        except Exception:
            app.logger.exception("Fallback failed")

    finally:
        try:
            typing(sender_id, "typing_off")
        except Exception:
            pass


@app.route("/", methods=["GET"])
def home():
    return "DUNG AI AUTO CHAT 24/24 IS RUNNING"


@app.route("/webhook", methods=["GET"])
def verify():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")

    if mode == "subscribe" and token == VERIFY_TOKEN:
        return challenge or "", 200

    return "Verification failed", 403


@app.route("/webhook", methods=["POST"])
def webhook():
    signature = request.headers.get(
        "X-Hub-Signature-256", ""
    )

    expected = "sha256=" + hmac.new(
        APP_SECRET.encode(),
        request.get_data(),
        hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(signature, expected):
        return "Invalid signature", 403

    data = request.get_json(silent=True) or {}

    if data.get("object") != "page":
        return "OK", 200

    for entry in data.get("entry", []):
        if str(entry.get("id")) != PAGE_ID:
            continue

        for event in entry.get("messaging", []):
            message = event.get("message", {})

            if message.get("is_echo"):
                continue

            sender_id = event.get("sender", {}).get("id")
            text = message.get("text")
            mid = message.get("mid")

            if not sender_id or not text or not mid:
                continue

            if mid in processed:
                continue

            processed.add(mid)

            if len(processed) > 10000:
                processed.clear()
                processed.add(mid)

            executor.submit(
                reply_ai, sender_id, text
            )

    return "EVENT_RECEIVED", 200


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000))
    )
