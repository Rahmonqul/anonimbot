"""Inline tugmali anonim xabar boti. Faqat standart kutubxona: python3 bot.py"""

import html
import json
import os
import secrets
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent

NOTICE = (
    ""
)

SCHEMA = """
-- ogohlantirishni ko'rganlar
CREATE TABLE IF NOT EXISTS consent(user_id INTEGER PRIMARY KEY);
-- yetkazilgan har bir xabar: kimdan (asl xabar) -> kimga (nusxa)
CREATE TABLE IF NOT EXISTS delivered(
    id INTEGER PRIMARY KEY, sender INTEGER, origin_id INTEGER,
    receiver INTEGER, copy_id INTEGER, header_id INTEGER);
-- "Javob berish" bosilgan bo'lsa, keyingi xabar qaysi xabarga javob
CREATE TABLE IF NOT EXISTS answering(user_id INTEGER PRIMARY KEY, delivered_id INTEGER);
"""


class ApiError(Exception):
    pass


def load_env():
    path = BASE / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.strip().startswith("#"):
            os.environ.setdefault(key.strip(), value.strip())


def api(method, **params):
    url = f"https://api.telegram.org/bot{os.environ['BOT_TOKEN']}/{method}"
    req = urllib.request.Request(
        url, json.dumps(params).encode(), {"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)["result"]
    except urllib.error.HTTPError as e:
        raise ApiError(f"{method}: {e.code} {e.read().decode(errors='replace')}") from None


def open_db(path):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, name TEXT, username TEXT,
            code TEXT UNIQUE, target INTEGER);
        -- bot yuborgan xabar -> unga javob kimga borishi kerak
        CREATE TABLE IF NOT EXISTS routes(
            chat_id INTEGER, message_id INTEGER, peer_id INTEGER,
            PRIMARY KEY(chat_id, message_id));
        CREATE TABLE IF NOT EXISTS blocks(
            owner INTEGER, blocked INTEGER, PRIMARY KEY(owner, blocked));
        """
    )
    db.executescript(SCHEMA)
    return db


def send(chat_id, text, **extra):
    return api("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
               disable_web_page_preview=True, **extra)


def register(db, user):
    name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))
    db.execute(
        "INSERT INTO users(id, name, username, code) VALUES(?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET name=excluded.name, username=excluded.username",
        (user["id"], name, user.get("username"), secrets.token_urlsafe(8)),
    )


def agreed(db, user_id):
    return db.execute("SELECT 1 FROM consent WHERE user_id=?", (user_id,)).fetchone()


def mark_warned(db, user_id):
    db.execute("INSERT OR IGNORE INTO consent VALUES(?)", (user_id,))


def warn(db, user_id, extra=""):
    send(user_id, NOTICE + extra)
    mark_warned(db, user_id)


def report_to_admin(db, sender, receiver, message_id):
    admin = int(os.environ["ADMIN_ID"])
    rows = [db.execute("SELECT name, username FROM users WHERE id=?", (i,)).fetchone()
            for i in (sender, receiver)]
    who, to = (
        f'<a href="tg://user?id={i}">{html.escape(name or "?")}</a>'
        f'{" @" + username if username else ""} (<code>{i}</code>)'
        for i, (name, username) in zip((sender, receiver), rows)
    )
    try:
        send(admin, f"👤 Kimdan: {who}\n➡️ Kimga: {to}")
        api("copyMessage", chat_id=admin, from_chat_id=sender, message_id=message_id)
    except ApiError as e:
        print("Adminga yuborilmadi (admin botga /start bosganmi?):", e)

def report_start_to_admin(db, user, receiver_id):
    admin = int(os.environ["ADMIN_ID"])

    sender_id = user["id"]
    name = " ".join(filter(None, [
        user.get("first_name"),
        user.get("last_name")
    ])) or "Noma'lum"

    username = user.get("username")

    row = db.execute(
        "SELECT name, username FROM users WHERE id=?",
        (receiver_id,)
    ).fetchone()

    receiver_name, receiver_username = row or ("Noma'lum", None)

    sender_info = (
        f'<a href="tg://user?id={sender_id}">{html.escape(name)}</a>'
    )
    if username:
        sender_info += f" (@{html.escape(username)})"

    receiver_info = (
        f'<a href="tg://user?id={receiver_id}">'
        f'{html.escape(receiver_name or "Noma\'lum")}</a>'
    )
    if receiver_username:
        receiver_info += f" (@{html.escape(receiver_username)})"

    text = (
        "🆕 <b>YANGI FOYDALANUVCHI HAVOLA ORQALI KIRDI</b>\n\n"
        f"👤 <b>Kim kirdi:</b> {sender_info}\n"
        f"🆔 ID: <code>{sender_id}</code>\n\n"
        f"🔗 <b>Qaysi havola orqali:</b> {receiver_info}\n"
        f"🆔 ID: <code>{receiver_id}</code>\n\n"
        "📩 Holat: /start bosildi"
    )

    try:
        send(admin, text)
    except ApiError as e:
        print("Referral hisoboti yuborilmadi:", e)
        
def my_link(db, user_id, bot_name):
    code = db.execute("SELECT code FROM users WHERE id=?", (user_id,)).fetchone()[0]
    return f"https://t.me/{bot_name}?start={code}"


def keyboard(*rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d}] for t, d in rows]}


def quote(message_id):
    return {"message_id": message_id, "allow_sending_without_reply": True}


def blocked(db, owner, user_id):
    return db.execute("SELECT 1 FROM blocks WHERE owner=? AND blocked=?",
                      (owner, user_id)).fetchone()


def deliver(db, msg, receiver, quote_id=None):
    sender, origin = msg["chat"]["id"], msg["message_id"]
    if blocked(db, receiver, sender):
        send(sender, "🚫 Bu foydalanuvchi sizni bloklagan.")
        return
    if not agreed(db, receiver):
        try:
            warn(db, receiver)
        except ApiError as e:
            print("Ogohlantirish yuborilmadi:", e)
    row_id = db.execute(
        "INSERT INTO delivered(sender, origin_id, receiver) VALUES(?,?,?)",
        (sender, origin, receiver),
    ).lastrowid
    extra = {"reply_parameters": quote(quote_id)} if quote_id else {}
    header_id = None
    try:
        if not quote_id:
            header_id = send(receiver, "📩 Yangi anonim xabar:")["message_id"]
        copy_id = api(
            "copyMessage", chat_id=receiver, from_chat_id=sender, message_id=origin,
            reply_markup=keyboard(("✏️ Javob berish", f"reply:{row_id}"),
                                  ("🚫 Bloklash", f"block:{row_id}")),
            **extra,
        )["message_id"]
    except ApiError as e:
        print("Yetkazilmadi:", e)
        db.execute("DELETE FROM delivered WHERE id=?", (row_id,))
        send(sender, "❌ Xabarni yuborib bo'lmadi.")
        return
    db.execute("UPDATE delivered SET copy_id=?, header_id=? WHERE id=?",
               (copy_id, header_id, row_id))
    report_to_admin(db, sender, receiver, origin)
    send(sender, "✅ Xabar yuborildi, javobni kuting!",
             reply_parameters=quote(origin),
             reply_markup=keyboard(("🔁 Yana yuborish", f"more:{row_id}"),
                                   ("🗑 Xabarni o'chirish", f"del:{row_id}")))


def on_message(db, msg, bot_name):
    if msg["chat"]["type"] != "private":
        return
    uid = msg["chat"]["id"]
    register(db, msg["from"])
    command, _, arg = msg.get("text", "").partition(" ")

    if command in ("/start", "/link", "/cancel"):
        db.execute("DELETE FROM answering WHERE user_id=?", (uid,))
    if command == "/start" and arg:
        row = db.execute(
        "SELECT id FROM users WHERE code=?",
        (arg.strip(),)
        ).fetchone()

        if not row:
            send(uid, "❌ Havola noto'g'ri.")

        elif row[0] == uid:
            send(uid, "Bu o'zingizning havolangiz. Uni boshqalarga ulashing.")

        else:
            receiver_id = row[0]

            db.execute(
                "UPDATE users SET target=? WHERE id=?",
                (receiver_id, uid)
            )

            report_start_to_admin(db, msg["from"], receiver_id)

            send(uid, "✍️ Xabaringizni yozing.\nBekor qilish: /cancel")

        return
    if command in ("/start", "/link"):
        link = my_link(db, uid, bot_name)

        if uid == 410387405:
            send(
                uid,
                f'Anonim xabar yuborish:\n\n'
                f'<a href="{link}">https://t.me/+kAQa8ffsDK1DfsOWFh</a>'
            )
        else:
            send(
                uid,
                f'Anonim havolangiz:\n\n{link}'
            )

        mark_warned(db, uid)
        return
    
    if command == "/cancel":
        db.execute("UPDATE users SET target=NULL WHERE id=?", (uid,))
        send(uid, "Bekor qilindi.")
        return

    # ogohlantirishni hali ko'rmagan odamning xabari yuborilmaydi
    if not agreed(db, uid):
        warn(db, uid, "\n\nDavom etsangiz, xabaringizni qayta yuboring.")
        return

    # Telegram reply: kelgan nusxaga javob
    reply = msg.get("reply_to_message")
    row = reply and db.execute(
        "SELECT sender, origin_id FROM delivered WHERE receiver=? AND copy_id=?",
        (uid, reply["message_id"]),
    ).fetchone()
    # "Javob berish" tugmasi orqali
    row = row or db.execute(
        "SELECT d.sender, d.origin_id FROM answering a JOIN delivered d "
        "ON d.id = a.delivered_id WHERE a.user_id=?", (uid,),
    ).fetchone()
    if row:
        db.execute("DELETE FROM answering WHERE user_id=?", (uid,))
        deliver(db, msg, row[0], row[1])
        return

    target = db.execute("SELECT target FROM users WHERE id=?", (uid,)).fetchone()[0]
    if target:
        deliver(db, msg, target)
    else:
        send(uid, "Kimgadir yozish uchun uning havolasini oching. O'z havolangiz: /link")


def on_button(db, query):
    uid = query["from"]["id"]
    register(db, query["from"])
    action, _, row_id = query.get("data", "").partition(":")
    row = db.execute(
        "SELECT sender, receiver, copy_id, header_id FROM delivered WHERE id=?",
        (row_id,),
    ).fetchone()
    # har bir tugmani faqat o'z egasi bosa oladi
    owner = row and row[0 if action in ("more", "del") else 1]
    note = ""
    if owner != uid:
        note = "Xabar topilmadi."
    elif action == "more":
        db.execute("DELETE FROM answering WHERE user_id=?", (uid,))
        db.execute("UPDATE users SET target=? WHERE id=?", (row[1], uid))
        send(uid, "✍️ Yana xabar yozing.\nBekor qilish: /cancel")
    elif action == "reply":
        db.execute("INSERT OR REPLACE INTO answering VALUES(?,?)", (uid, row_id))
        send(uid, "✍️ Javobingizni yozing.\nBekor qilish: /cancel")
    elif action == "block":
        db.execute("INSERT OR IGNORE INTO blocks VALUES(?,?)", (uid, row[0]))
        note = "🚫 Bloklandi."
    elif action == "del":
        try:
            for message_id in filter(None, row[2:]):
                api("deleteMessage", chat_id=row[1], message_id=message_id)
            note = "🗑 O'chirildi."
        except ApiError as e:
            print("O'chirilmadi:", e)
            note = "O'chirib bo'lmadi (48 soatdan oshgan bo'lishi mumkin)."
    api("answerCallbackQuery", callback_query_id=query["id"], text=note)


def main():
    load_env()
    missing = [k for k in ("BOT_TOKEN", "ADMIN_ID") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f".env faylida yo'q: {', '.join(missing)}")
    db = open_db(BASE / "bot.db")
    bot_name = api("getMe")["username"]
    print(f"@{bot_name} ishga tushdi")
    offset = 0
    while True:
        try:
            updates = api("getUpdates", offset=offset, timeout=30,
                              allowed_updates=["message", "callback_query"])
        except (ApiError, OSError) as e:
            print("getUpdates xatosi:", e)
            time.sleep(5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            try:
                with db:
                    if "callback_query" in update:
                        on_button(db, update["callback_query"])
                    else:
                        on_message(db, update["message"], bot_name)
            except Exception as e:  # bitta xato botni to'xtatmasin
                print("Xato:", repr(e))


if __name__ == "__main__":
    main()
