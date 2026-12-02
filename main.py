import html
import logging
import os
import re
import secrets
import threading
from collections import defaultdict
from io import BytesIO

import requests
import telebot
from flask import Flask, request, abort

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("emoji-id-bot")

TOKEN = os.environ["BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
PUBLIC_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET") or secrets.token_urlsafe(32)
WEBHOOK_PATH = os.environ.get("WEBHOOK_PATH", "hook")

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")
app = Flask(__name__)

STATS = defaultdict(int)
STATS_LOCK = threading.Lock()


def esc(value):
    return html.escape(str(value or ""), quote=False)


def api_call(method, payload):
    response = requests.post(
        f"{API}/{method}",
        json=payload,
        timeout=45
    )
    data = response.json()

    if not data.get("ok"):
        raise RuntimeError(data.get("description", f"{method} failed"))

    return data["result"]


def make_keyboard(rows):
    result = []

    for row in rows or []:
        buttons = []

        for item in row:
            button = {
                "text": item["text"],
                "style": item.get("style", "primary")
            }

            if "callback_data" in item:
                button["callback_data"] = item["callback_data"]

            elif "url" in item:
                button["url"] = item["url"]

            elif "copy_text" in item:
                button["copy_text"] = {"text": item["copy_text"]}

            buttons.append(button)

        if buttons:
            result.append(buttons)

    return {"inline_keyboard": result} if result else None


def home_buttons():
    return [
        [
            {
                "text": "🎯 Single Sticker",
                "callback_data": "single",
                "style": "primary"
            },
            {
                "text": "✨ Premium Emoji",
                "callback_data": "emoji",
                "style": "success"
            }
        ],
        [
            {
                "text": "📦 Sticker Pack",
                "callback_data": "sticker_pack",
                "style": "primary"
            },
            {
                "text": "🌟 Emoji Pack",
                "callback_data": "emoji_pack",
                "style": "success"
            }
        ],
        [
            {
                "text": "📊 Statistics",
                "callback_data": "stats",
                "style": "primary"
            },
            {
                "text": "❔ Help",
                "callback_data": "help",
                "style": "primary"
            }
        ]
    ]


def home_button():
    return [[
        {
            "text": "⌂ Back to Home",
            "callback_data": "home",
            "style": "primary"
        }
    ]]


def home_html(first_name):
    return (
        "<h1>✨ Emoji &amp; Sticker Studio</h1>"
        f"<p>Welcome, <b>{esc(first_name)}</b>!</p>"
        "<blockquote>"
        "Your all-in-one Telegram sticker and Premium emoji ID extractor."
        "</blockquote>"
        "<h2>🚀 Dashboard</h2>"
        "<p>Select an extraction tool below.</p>"
        "<table compact bordered>"
        "<tr><th>Tool</th><th>Function</th></tr>"
        "<tr><td>🎯 Sticker</td><td>Emoji + file IDs</td></tr>"
        "<tr><td>✨ Premium Emoji</td><td>Unicode emoji + custom ID</td></tr>"
        "<tr><td>📦 Packs</td><td>Extract complete packs</td></tr>"
        "</table>"
        "<details><summary>📖 How to use</summary>"
        "<p>Send a sticker to extract its IDs.</p>"
        "<p>Send a Premium custom emoji to extract its ID.</p>"
        "<p>Send a sticker pack link to extract the pack.</p>"
        "<p>Send a custom emoji pack link to extract the pack.</p>"
        "</details>"
        "<p><i>Fast • Clean • Copy-friendly</i></p>"
    )


def send_screen(chat_id, body, buttons=None, message_id=None):
    payload = {
        "chat_id": chat_id,
        "rich_message": {
            "html": body
        }
    }

    markup = make_keyboard(buttons)

    if markup:
        payload["reply_markup"] = markup

    # Edit an existing bot message when navigating.
    if message_id:
        edit_payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": body,
            "parse_mode": "HTML"
        }

        if markup:
            edit_payload["reply_markup"] = markup

        try:
            return api_call("editMessageText", edit_payload)

        except Exception as exc:
            if "message is not modified" in str(exc).lower():
                return None

            log.warning("Could not edit message: %s", exc)

    try:
        return api_call("sendRichMessage", payload)

    except Exception as exc:
        log.warning("Rich message unavailable: %s", exc)

        # Standard Telegram HTML fallback.
        fallback = re.sub(
            r"</?(?:h[1-6]|details|summary|table|tr|th|td)[^>]*>",
            "\n",
            body
        )

        fallback = re.sub(
            r"<[^>]+>",
            "",
            fallback
        )

        fallback = html.unescape(fallback)

        fallback_payload = {
            "chat_id": chat_id,
            "text": fallback[:4000] or " ",
            "parse_mode": "HTML"
        }

        if markup:
            fallback_payload["reply_markup"] = markup

        if message_id:
            fallback_payload["message_id"] = message_id

            try:
                return api_call("editMessageText", fallback_payload)
            except Exception:
                pass

        return api_call("sendMessage", fallback_payload)


def send_home(chat_id, first_name="there", message_id=None):
    return send_screen(
        chat_id,
        home_html(first_name),
        home_buttons(),
        message_id
    )


def update_stats(kind, count):
    with STATS_LOCK:
        STATS[kind] += count
        STATS["extractions"] += 1


def resolve_custom_emojis(ids):
    resolved = {}

    ids = list(dict.fromkeys(ids))

    for start in range(0, len(ids), 200):
        batch = ids[start:start + 200]

        try:
            stickers = api_call(
                "getCustomEmojiStickers",
                {"custom_emoji_ids": batch}
            )

            for sticker in stickers:
                custom_id = sticker.get("custom_emoji_id")

                if custom_id:
                    resolved[custom_id] = sticker

        except Exception as exc:
            log.warning("Emoji resolution failed: %s", exc)

    return resolved


def custom_emoji_rows(message):
    entities = (
        getattr(message, "entities", None) or []
    ) + (
        getattr(message, "caption_entities", None) or []
    )

    ids = []

    for entity in entities:
        if (
            entity.type == "custom_emoji"
            and getattr(entity, "custom_emoji_id", None)
        ):
            ids.append(entity.custom_emoji_id)

    ids = list(dict.fromkeys(ids))

    resolved = resolve_custom_emojis(ids)

    rows = []

    for custom_id in ids:
        sticker = resolved.get(custom_id, {})
        emoji = sticker.get("emoji") or "❔"

        rows.append(
            f"{emoji}  custom_emoji_id: {custom_id}"
        )

    return rows


def send_ids(chat_id, title, rows, kind="sticker", pack_url=None):
    if not rows:
        send_screen(
            chat_id,
            "<h2>Nothing found</h2>"
            "<p>No IDs were found.</p>",
            home_button()
        )
        return

    update_stats(kind, len(rows))

    content = "\n\n".join(
        f"{index}. {row}"
        for index, row in enumerate(rows, 1)
    )

    body = (
        f"<h2>{esc(title)}</h2>"
        f"<p><b>{len(rows)}</b> item(s) extracted.</p>"
        "<details><summary>📋 View extracted IDs</summary>"
        f"<pre>{esc(content[:24000])}</pre>"
        "</details>"
    )

    buttons = []

    if pack_url:
        buttons.append([
            {
                "text": "🔗 Open Original Pack",
                "url": pack_url,
                "style": "link"
            }
        ])

    buttons.append(home_button()[0])

    if len(content) <= 3500:
        send_screen(chat_id, body, buttons)

    else:
        file_content = (
            f"{title}\n"
            f"Total: {len(rows)}\n\n"
            f"{content}"
        )

        file_obj = BytesIO(file_content.encode("utf-8"))
        file_obj.name = "telegram_ids.txt"

        sent = bot.send_document(
            chat_id,
            file_obj,
            caption=(
                f"<b>{esc(title)}</b>\n"
                f"Extracted {len(rows)} items."
            )
        )

        try:
            api_call(
                "editMessageReplyMarkup",
                {
                    "chat_id": chat_id,
                    "message_id": sent.message_id,
                    "reply_markup": make_keyboard(buttons)
                }
            )
        except Exception as exc:
            log.warning("Could not attach document buttons: %s", exc)


def extract_sticker(message):
    sticker = message.sticker

    emoji = getattr(sticker, "emoji", None) or "❔"

    row = (
        f"Emoji: {emoji}\n"
        f"file_id: {sticker.file_id}\n"
        f"file_unique_id: {sticker.file_unique_id}\n"
        f"Animated: {getattr(sticker, 'is_animated', False)}\n"
        f"Video: {getattr(sticker, 'is_video', False)}"
    )

    send_ids(
        message.chat.id,
        "🎯 Sticker Details",
        [row],
        kind="stickers"
    )


def extract_pack(chat_id, text):
    match = re.search(
        r"(?:https?://)?t\.me/(addstickers|addemoji)/([A-Za-z0-9_]+)",
        text
    )

    if not match:
        return False

    pack_type, pack_name = match.groups()

    pack_url = f"https://t.me/{pack_type}/{pack_name}"

    try:
        sticker_set = bot.get_sticker_set(pack_name)

    except Exception as exc:
        log.warning("Could not retrieve sticker set: %s", exc)

        send_screen(
            chat_id,
            "<h2>⚠️ Pack unavailable</h2>"
            "<p>Check the link and try again.</p>",
            home_button()
        )

        return True

    rows = []

    for index, sticker in enumerate(sticker_set.stickers, 1):
        emoji = getattr(sticker, "emoji", None) or "❔"

        if pack_type == "addemoji":
            custom_id = (
                getattr(sticker, "custom_emoji_id", None)
                or "Not provided"
            )

            rows.append(
                f"{emoji}  custom_emoji_id: {custom_id}\n"
                f"file_id: {sticker.file_id}\n"
                f"file_unique_id: {sticker.file_unique_id}"
            )

        else:
            rows.append(
                f"{emoji}  file_id: {sticker.file_id}\n"
                f"file_unique_id: {sticker.file_unique_id}"
            )

    is_emoji = pack_type == "addemoji"

    send_ids(
        chat_id,
        f"{'🌟 Premium Emoji' if is_emoji else '📦 Sticker'} Pack: {sticker_set.title}",
        rows,
        kind="emoji_pack" if is_emoji else "sticker_pack",
        pack_url=pack_url
    )

    return True


def send_stats(chat_id, message_id=None):
    with STATS_LOCK:
        snapshot = dict(STATS)

    body = (
        "<h2>📊 Statistics</h2>"
        "<table compact bordered>"
        f"<tr><td>Single stickers</td><td>{snapshot.get('stickers', 0)}</td></tr>"
        f"<tr><td>Sticker pack items</td><td>{snapshot.get('sticker_pack', 0)}</td></tr>"
        f"<tr><td>Premium emoji IDs</td><td>{snapshot.get('emoji', 0)}</td></tr>"
        f"<tr><td>Emoji pack items</td><td>{snapshot.get('emoji_pack', 0)}</td></tr>"
        f"<tr><td>Total jobs</td><td>{snapshot.get('extractions', 0)}</td></tr>"
        "</table>"
        "<blockquote>Statistics reset when the service restarts.</blockquote>"
    )

    send_screen(
        chat_id,
        body,
        home_button(),
        message_id
    )


@bot.message_handler(commands=["start", "help"])
def start_handler(message):
    send_home(
        message.chat.id,
        message.from_user.first_name or "there"
    )


@bot.message_handler(content_types=["sticker"])
def sticker_handler(message):
    extract_sticker(message)


@bot.message_handler(content_types=["text"])
def text_handler(message):
    rows = custom_emoji_rows(message)

    if rows:
        send_ids(
            message.chat.id,
            "✨ Premium Custom Emoji",
            rows,
            kind="emoji"
        )
        return

    if "t.me/addstickers/" in message.text or "t.me/addemoji/" in message.text:
        extract_pack(message.chat.id, message.text)

    # Ignore unrelated text to avoid unnecessary replies.


@bot.callback_query_handler(func=lambda call: True)
def callback_handler(call):
    chat_id = call.message.chat.id
    message_id = call.message.message_id

    data = call.data

    bot.answer_callback_query(call.id)

    if data == "home":
        send_home(
            chat_id,
            call.from_user.first_name or "there",
            message_id
        )

    elif data == "single":
        send_screen(
            chat_id,
            "<h2>🎯 Single Sticker Extractor</h2>"
            "<p>Send a sticker here.</p>"
            "<p>I'll return its emoji, file ID and unique ID.</p>",
            home_button(),
            message_id
        )

    elif data == "emoji":
        send_screen(
            chat_id,
            "<h2>✨ Premium Emoji Extractor</h2>"
            "<p>Send a message containing Premium custom emoji.</p>"
            "<p>I'll return the associated Unicode emoji and custom emoji ID.</p>",
            home_button(),
            message_id
        )

    elif data == "sticker_pack":
        send_screen(
            chat_id,
            "<h2>📦 Sticker Pack Extractor</h2>"
            "<p>Paste your sticker pack link into this chat.</p>"
            "<pre>https://t.me/addstickers/PackName</pre>",
            home_button(),
            message_id
        )

    elif data == "emoji_pack":
        send_screen(
            chat_id,
            "<h2>🌟 Premium Emoji Pack Extractor</h2>"
            "<p>Paste your custom emoji pack link into this chat.</p>"
            "<pre>https://t.me/addemoji/PackName</pre>",
            home_button(),
            message_id
        )

    elif data == "stats":
        send_stats(chat_id, message_id)

    elif data == "help":
        send_screen(
            chat_id,
            "<h2>❔ Help</h2>"
            "<ul>"
            "<li>Send a sticker to extract its IDs.</li>"
            "<li>Send Premium custom emoji to extract its ID.</li>"
            "<li>Send a sticker pack link to extract the pack.</li>"
            "<li>Send a custom emoji pack link to extract the pack.</li>"
            "</ul>",
            home_button(),
            message_id
        )


@app.get("/")
def health():
    return {
        "status": "ok",
        "service": "telegram-emoji-id-bot"
    }


@app.post("/telegram-webhook/" + WEBHOOK_PATH)
def webhook():
    supplied = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token",
        ""
    )

    if not secrets.compare_digest(supplied, WEBHOOK_SECRET):
        abort(403)

    update = telebot.types.Update.de_json(
        request.get_json(force=True)
    )

    bot.process_new_updates([update])

    return "OK", 200


def configure_webhook():
    if not PUBLIC_URL:
        raise RuntimeError(
            "RENDER_EXTERNAL_URL is missing."
        )

    bot.remove_webhook()

    bot.set_webhook(
        url=f"{PUBLIC_URL}/telegram-webhook/{WEBHOOK_PATH}",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=["message", "callback_query"]
    )

    log.info("Telegram webhook configured.")


configure_webhook()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))

    app.run(
        host="0.0.0.0",
        port=port
    )
