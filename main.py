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
from telebot import types
from flask import Flask, request, abort

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("emoji-id-bot")

TOKEN = os.environ["BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
PUBLIC_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET") or secrets.token_urlsafe(32)
WEBHOOK_PATH = os.environ.get("WEBHOOK_PATH") or "hook"
MAX_MESSAGE_LENGTH = 3500

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")
app = Flask(__name__)

# In-memory counters: reset when the Render instance restarts.
STATS = defaultdict(int)
STATS_LOCK = threading.Lock()

def esc(value):
    return html.escape(str(value or ""), quote=False)

def rich_call(method, payload):
    """Call a Bot API method not yet wrapped by the installed Telegram library."""
    response = requests.post(f"{API}/{method}", json=payload, timeout=45)
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", f"{method} failed"))
    return data["result"]

def dashboard_markup():
    return {
        "inline_keyboard": [
            [
                {"text": "🎯 Single Sticker", "callback_data": "single"},
                {"text": "✨ Premium Emoji", "callback_data": "emoji"},
            ],
            [
                {"text": "📦 Sticker Pack", "callback_data": "sticker_pack"},
                {"text": "🌟 Emoji Pack", "callback_data": "emoji_pack"},
            ],
            [
                {"text": "📊 Statistics", "callback_data": "stats"},
                {"text": "❔ Help", "callback_data": "help"},
            ],
        ]
    }

def button_row(items, align="center"):
    parts = []
    for item in items:
        label = esc(item["text"])
        style = item.get("style", "")
        style_attr = f' style="{style}"' if style else ""
        if "callback_data" in item:
            parts.append(f'<tg-button type="callback_data" data="{esc(item["callback_data"])}"{style_attr}>{label}</tg-button>')
        elif "url" in item:
            parts.append(f'<tg-button type="url" url="{esc(item["url"])}"{style_attr}>{label}</tg-button>')
    return f'<tg-button-row align="{align}">' + "".join(parts) + '</tg-button-row>'

def home_html(first_name):
    return (
        f"<h1>✨ Emoji &amp; Sticker Studio</h1>"
        f"<p>Welcome, <b>{esc(first_name)}</b>! Your all-in-one Telegram ID extractor.</p>"
        f"<blockquote>Extract sticker IDs, Premium custom emoji IDs, and complete public packs — neatly formatted and ready to copy.</blockquote>"
        f"<h2>🚀 Quick actions</h2>"
        f"<p>Choose an extractor below, or send a sticker / paste a pack link directly into this chat.</p>"
        f"<table compact bordered>"
        f"<tr><th>Tool</th><th>What it extracts</th></tr>"
        f"<tr><td>🎯 Sticker</td><td><code>file_id</code> + unique ID</td></tr>"
        f"<tr><td>✨ Premium emoji</td><td><code>custom_emoji_id</code></td></tr>"
        f"<tr><td>📦 Packs</td><td>All IDs + TXT export</td></tr>"
        f"</table>"
        f"<details><summary>📖 How to use this bot</summary>"
        f"<p><b>Single sticker:</b> send or forward any sticker.</p>"
        f"<p><b>Premium emoji:</b> send a message containing custom Premium emojis.</p>"
        f"<p><b>Sticker pack:</b> paste a <code>t.me/addstickers/PackName</code> link.</p>"
        f"<p><b>Emoji pack:</b> paste a <code>t.me/addemoji/PackName</code> link.</p>"
        f"<p>Long results are automatically delivered as a downloadable TXT document.</p>"
        f"</details>"
        f"<p><i>Fast • Clean • Copy-friendly</i></p>"
        + button_row([
            {"text": "🎯 Single Sticker", "callback_data": "single", "style": "primary"},
            {"text": "✨ Premium Emoji", "callback_data": "emoji", "style": "success"},
        ])
        + button_row([
            {"text": "📦 Sticker Pack", "callback_data": "sticker_pack"},
            {"text": "🌟 Emoji Pack", "callback_data": "emoji_pack"},
        ])
        + button_row([
            {"text": "📊 Statistics", "callback_data": "stats"},
            {"text": "❔ Help", "callback_data": "help"},
        ])
    )

def send_home(chat_id, first_name="there", message_id=None):
    try:
        rich_call("sendRichMessage", {
            "chat_id": chat_id,
            "rich_message": {"html": home_html(first_name)},
        })
    except Exception as exc:
        log.warning("Rich home message failed; using HTML fallback: %s", exc)
        fallback = (
            "<b>✨ Emoji &amp; Sticker Studio</b>\n"
            f"Welcome, <b>{esc(first_name)}</b>!\n\n"
            "Extract single stickers, Premium custom emoji IDs, and complete public packs.\n\n"
            "<b>Quick actions</b>\n"
            "🎯 Single sticker · ✨ Premium emoji\n"
            "📦 Sticker pack · 🌟 Emoji pack\n\n"
            "Send a sticker or paste a t.me/addstickers/ or t.me/addemoji/ link."
        )
        bot.send_message(chat_id, fallback, reply_markup=dashboard_markup())

def send_screen(chat_id, html_body, buttons=None):
    """Send Rich HTML with actual rich-message buttons embedded in the content."""
    if buttons:
        html_body += "".join(button_row(row) for row in buttons)
    try:
        rich_call("sendRichMessage", {
            "chat_id": chat_id,
            "rich_message": {"html": html_body},
        })
    except Exception as exc:
        log.warning("Rich message send failed, fallback to sendMessage: %s", exc)
        markup = types.InlineKeyboardMarkup()
        if buttons:
            for row in buttons:
                markup.row(*[
                    types.InlineKeyboardButton(
                        b["text"],
                        callback_data=b.get("callback_data"),
                        url=b.get("url"),
                    ) for b in row
                ])
        fallback = re.sub(r"</?(?:h[1-6]|details|summary|table|tr|th|td|pre|ul|ol|li)[^>]*>", "", html_body)
        fallback = re.sub(r"<tg-button-row[^>]*>.*?</tg-button-row>", "", fallback)
        fallback = re.sub(r"<tg-button[^>]*>.*?</tg-button>", "", fallback)
        bot.send_message(chat_id, fallback, reply_markup=markup if buttons else None)

def home_button():
    return [[{"text": "⌂ Back to Home", "callback_data": "home", "style": "primary"}]]

def send_ids(chat_id, title, rows, pack_url=None, kind="sticker"):
    if not rows:
        send_screen(chat_id, "<h2>Nothing found</h2><p>No IDs were found in that message or pack.</p>", home_button())
        return

    with STATS_LOCK:
        STATS[kind] += len(rows)
        STATS["extractions"] += 1

    lines = [f"{i}. {row}" for i, row in enumerate(rows, 1)]
    # HTML escaping keeps IDs safe and preserves readable code blocks.
    content = "\n".join(lines)
    body = (
        f"<h2>{esc(title)}</h2>"
        f"<p><b>{len(rows)}</b> item(s) extracted successfully.</p>"
        f"<details><summary>📋 View extracted IDs</summary>"
        f"<pre>{esc(content[:25000])}</pre></details>"
    )
    buttons = []
    if pack_url:
        buttons.append([{"text": "🔗 Open original pack", "url": pack_url}])
    buttons.append([{"text": "⌂ Back to Home", "callback_data": "home", "style": "primary"}])

    if len(content) <= MAX_MESSAGE_LENGTH and len(body) <= 30000:
        send_screen(chat_id, body, buttons)
    else:
        file_content = f"{title}\nTotal: {len(rows)}\n\n{content}"
        file_obj = BytesIO(file_content.encode("utf-8"))
        file_obj.name = "telegram_ids.txt"
        caption = f"<b>{esc(title)}</b>\nFound <b>{len(rows)}</b> IDs. Full list attached as TXT."
        markup = types.InlineKeyboardMarkup()
        if pack_url:
            markup.add(types.InlineKeyboardButton("🔗 Open original pack", url=pack_url))
        markup.add(types.InlineKeyboardButton("⌂ Back to Home", callback_data="home"))
        bot.send_document(chat_id, file_obj, caption=caption, reply_markup=markup)

def extract_sticker(message):
    sticker = message.sticker
    row = (
        f"file_id: {sticker.file_id}\n"
        f"file_unique_id: {sticker.file_unique_id}\n"
        f"format: {getattr(sticker, 'format', 'unknown')}\n"
        f"type: {getattr(sticker, 'type', 'unknown')}"
    )
    send_ids(message.chat.id, "🎯 Single sticker details", [row], kind="stickers")

def custom_emoji_rows(message):
    rows = []
    for entity in (message.entities or []) + (message.caption_entities or []):
        if entity.type == "custom_emoji" and getattr(entity, "custom_emoji_id", None):
            rows.append(f"custom_emoji_id: {entity.custom_emoji_id}")
    return list(dict.fromkeys(rows))

def sticker_set_name(text):
    text = text.strip()
    match = re.search(r"(?:https?://)?t\.me/(addstickers|addemoji)/([A-Za-z0-9_]+)", text)
    if match:
        link_type, name = match.group(1), match.group(2)
        return name, f"https://t.me/{link_type}/{name}", link_type
    if re.fullmatch(r"[A-Za-z0-9_]{5,}", text):
        return text, "https://t.me/addstickers/" + text, "addstickers"
    return None, None, None

def extract_pack(chat_id, text):
    name, pack_url, link_type = sticker_set_name(text)
    if not name:
        send_screen(
            chat_id,
            "<h2>🔗 Send a pack link</h2>"
            "<p>Sticker pack: <code>https://t.me/addstickers/PackName</code></p>"
            "<p>Custom emoji pack: <code>https://t.me/addemoji/PackName</code></p>",
            home_button(),
        )
        return
    try:
        sticker_set = bot.get_sticker_set(name)
    except Exception as exc:
        log.info("getStickerSet failed for %s: %s", name, exc)
        send_screen(
            chat_id,
            "<h2>⚠️ Pack unavailable</h2>"
            "<p>Telegram could not return this set. Check the link and make sure the pack is public and accessible to bots.</p>",
            home_button(),
        )
        return

    rows = []
    for index, sticker in enumerate(sticker_set.stickers, 1):
        rows.append(
            f"{index}. file_id: {sticker.file_id}\n"
            f"   file_unique_id: {sticker.file_unique_id}\n"
            f"   format: {getattr(sticker, 'format', 'unknown')}\n"
            f"   type: {getattr(sticker, 'type', 'unknown')}"
        )
    title = f"{'🌟 Custom emoji' if link_type == 'addemoji' else '📦 Sticker'} pack: {sticker_set.title}"
    send_ids(chat_id, title, rows, pack_url=pack_url, kind="emoji_pack" if link_type == "addemoji" else "sticker_pack")

def send_stats(chat_id):
    with STATS_LOCK:
        snapshot = dict(STATS)
    body = (
        "<h2>📊 Extraction statistics</h2>"
        "<table compact=\"true\">"
        f"<tr><td>Single stickers</td><td><b>{snapshot.get('stickers', 0)}</b></td></tr>"
        f"<tr><td>Sticker-pack items</td><td><b>{snapshot.get('sticker_pack', 0)}</b></td></tr>"
        f"<tr><td>Premium emoji IDs</td><td><b>{snapshot.get('emoji', 0)}</b></td></tr>"
        f"<tr><td>Emoji-pack items</td><td><b>{snapshot.get('emoji_pack', 0)}</b></td></tr>"
        f"<tr><td>Total extraction jobs</td><td><b>{snapshot.get('extractions', 0)}</b></td></tr>"
        "</table>"
        "<blockquote>Statistics are stored in memory and reset when the Render service restarts. Add persistent storage if you need lifetime totals.</blockquote>"
    )
    send_screen(chat_id, body, home_button())

@bot.message_handler(commands=["start", "help"])
def start(message):
    send_home(message.chat.id, message.from_user.first_name or "there")

@bot.message_handler(content_types=["sticker"])
def sticker_handler(message):
    extract_sticker(message)

@bot.message_handler(content_types=["text"])
def text_handler(message):
    text = message.text or ""
    emoji_rows = custom_emoji_rows(message)
    if emoji_rows:
        send_ids(message.chat.id, "✨ Premium custom emoji IDs", emoji_rows, kind="emoji")
        return
    if "t.me/" in text or re.fullmatch(r"[A-Za-z0-9_]{5,}", text.strip()):
        extract_pack(message.chat.id, text)
        return
    send_screen(
        message.chat.id,
        "<h2>Ready when you are ✨</h2>"
        "<p>Send a sticker, a message containing Premium custom emojis, or a sticker/emoji pack link.</p>",
        home_button(),
    )

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    chat_id = call.message.chat.id
    data = call.data
    bot.answer_callback_query(call.id)
    if data == "home":
        send_home(chat_id, call.from_user.first_name or "there")
    elif data == "single":
        send_screen(chat_id, "<h2>🎯 Single sticker extractor</h2><p>Send or forward one sticker here. I'll return its <code>file_id</code> and <code>file_unique_id</code>.</p>", home_button())
    elif data == "emoji":
        send_screen(chat_id, "<h2>✨ Premium emoji extractor</h2><p>Send a message containing Telegram custom Premium emojis. I'll return each <code>custom_emoji_id</code>.</p><blockquote>Tip: ordinary Unicode emojis are not custom Premium emoji entities and do not have a Telegram custom_emoji_id.</blockquote>", home_button())
    elif data == "sticker_pack":
        send_screen(chat_id, "<h2>📦 Sticker pack extractor</h2><p>Paste a public link:</p><pre>https://t.me/addstickers/PackName</pre>", home_button())
    elif data == "emoji_pack":
        send_screen(chat_id, "<h2>🌟 Premium emoji pack extractor</h2><p>Paste a custom emoji pack link:</p><pre>https://t.me/addemoji/PackName</pre>", home_button())
    elif data == "stats":
        send_stats(chat_id)
    elif data == "help":
        send_screen(
            chat_id,
            "<h2>❔ Help &amp; commands</h2>"
            "<ul><li><code>/start</code> — open dashboard</li>"
            "<li>Send a sticker — extract sticker IDs</li>"
            "<li>Send custom Premium emoji — extract emoji IDs</li>"
            "<li>Send <code>t.me/addstickers/...</code> — extract sticker pack</li>"
            "<li>Send <code>t.me/addemoji/...</code> — extract emoji pack</li></ul>"
            "<details><summary>What are the IDs?</summary>"
            "<p><code>file_id</code> lets your bot reuse a Telegram file. <code>file_unique_id</code> is a stable identifier but cannot be used to download or resend the file. <code>custom_emoji_id</code> identifies a custom Telegram emoji entity.</p>"
            "</details>",
            home_button(),
        )

@app.get("/")
def health():
    return {"status": "ok", "service": "telegram-emoji-id-bot"}

@app.post("/telegram-webhook/" + WEBHOOK_PATH)
def webhook():
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not secrets.compare_digest(supplied, WEBHOOK_SECRET):
        abort(403)
    update = telebot.types.Update.de_json(request.get_json(force=True))
    bot.process_new_updates([update])
    return "OK", 200

def configure_webhook():
    if not PUBLIC_URL:
        raise RuntimeError("RENDER_EXTERNAL_URL is missing. Deploy as a Render Web Service.")
    bot.remove_webhook()
    bot.set_webhook(
        url=f"{PUBLIC_URL}/telegram-webhook/{WEBHOOK_PATH}",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=["message", "callback_query"],
    )
    log.info("Webhook configured at %s/telegram-webhook/%s", PUBLIC_URL, WEBHOOK_PATH)

configure_webhook()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
