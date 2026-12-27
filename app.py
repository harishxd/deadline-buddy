import os
import re
import hmac
import secrets
import traceback
import requests
import psycopg
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from flask import Flask, request, g, jsonify, Response
from dotenv import load_dotenv
from dates import extract_when, day_for_time, clean
from icsfeed import make_ics
from asking import EXAM, find_question
import repeat as rep
import gsync
import ideas
import stt

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")
URL = f"https://api.telegram.org/bot{TOKEN}/"
# A password only Telegram knows (we give it to Telegram with setWebhook).
# Every real update carries it, so fake updates from anyone else are rejected.
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
# Where the bot lives on the internet. Used to build calendar links.
BASE_URL = os.getenv("BASE_URL", "https://deadline-buddy-one.vercel.app")
# Only this chat gets two-way Google Calendar sync (/connect). Everyone else uses the .ics link.
OWNER_CHAT_ID = os.getenv("OWNER_CHAT_ID")
# Where Google sends you back after you press Allow. Must match the Google Cloud settings exactly.
OAUTH_REDIRECT = os.getenv("OAUTH_REDIRECT_URI", f"{BASE_URL}/oauth/callback")

# The password the owner's laptop uses to collect voice ideas (GET/POST /ideas).
IDEAS_TOKEN = os.getenv("IDEAS_TOKEN")
MAX_VOICE_SECONDS = 600
# Friends can send voice notes too, but with limits, because they use the owner's free speech-to-text key.
FRIEND_VOICE_SECONDS = 60
FRIEND_VOICES_PER_DAY = 20

# Used to build share links (t.me/<username>?start=...).
BOT_USERNAME = os.getenv("BOT_USERNAME", "techieharish_bot")

# Local testing: with DRY_RUN=1 we don't call Telegram at all. The calls we
# *would* make are returned from /webhook so fake_telegram.py can print them.
DRY_RUN = os.getenv("DRY_RUN") == "1"

app = Flask(__name__)

# The big grey buttons under the typing box. They just send their label as a
# normal text message, so handle_message() checks for these exact strings.
BTN_LIST = "📋 My tasks"
BTN_ADD = "➕ Add"
BTN_CAL = "📅 Calendar"  # no longer on the keyboard (use /calendar), still understood from old keyboards
BTN_HELP = "❓ Help"

MAIN_KEYBOARD = {
    "keyboard": [[BTN_LIST, BTN_ADD, BTN_HELP]],  # one row, so it takes less space
    "resize_keyboard": True,
    "is_persistent": True,
}

START_TEXT = (
    "Hi{name}! I'm Deadline Buddy ⏳\n\n"
    "Tell me what's coming up and I'll remind you. Just type it like you'd text a friend:\n\n"
    "• chem record friday\n"
    "• physics test 25 oct 10am\n"
    "• call mom tomorrow 5pm\n\n"
    "Try one now 👇"
)


class Html(str):
    """Text of ours with <b> in it. Never put a task name in one: it isn't escaped."""


# ❓ Help: a numbered list of everything the bot does, and a page with examples for each.
# (key, button, one line for the list, the full page)
HELP_PAGES = [
    ("add", "Add", "type it: <i>chem record friday</i>",
     "➕ <b>Add a task</b>\n\nJust type it. I find the day and time myself.\n\n"
     "• chem record friday\n• physics test 25 oct 10am\n• call mom tomorrow 5pm\n• buy charger (no date is fine)\n\n"
     "Several lines in one message = several tasks.\nWrong? Tap ↩️ Undo or ✏️ Edit under my reply."),
    ("done", "Finish", "tap ✅ in 📋 My tasks",
     "✅ <b>Finish a task</b>\n\nOpen 📋 My tasks and tap the ✅ button with its number.\n"
     "Or type: <i>done chem record</i>\n\nTapped the wrong one? ↩️ Undo is at the bottom of the list.\n\n"
     "To see what you finished this week, type: <i>what did I finish?</i>"),
    ("edit", "Edit", "tap ✏️ next to a task",
     "✏️ <b>Edit, delete or share</b>\n\nTap ✏️ next to a task in 📋 My tasks. You get:\n\n"
     "✏️ Edit – send a new name, a new day, or both\n🗑 Delete – I ask once before removing it\n"
     "📤 Share – sends a friend a link. They get their own copy and their own reminders\n\n"
     "To clear the whole list, send /doneall. I ask first."),
    ("snooze", "Snooze", "tap 😴 to move a task to a later day",
     "😴 <b>Snooze</b>\n\nCan't do it today? Snooze moves the task to a later day, and I remind you again then.\n\n"
     "1. Tap 😴 on a reminder, or ✏️ next to a task and then 😴\n2. Pick Tomorrow, In 3 days or Next week\n\n"
     "Or type it: <i>snooze chem record to monday</i>"),
    ("remind", "Reminders", "I message you by myself",
     "🔔 <b>Reminders</b>\n\nYou don't have to set these up:\n\n"
     "☀️ <b>Morning message</b> – what's late, due today and due tomorrow. No message if there's nothing.\n"
     "⏰ <b>Before a task with a time</b> – like <i>call mom 5pm</i>. It comes 10 minutes to 2 hours before.\n"
     "📚 <b>Tests and exams</b> – also 7 days and 3 days before.\n"
     "📝 <b>Sundays</b> – your tasks that have no date.\n\nChange the hour, or turn them off: /reminders"),
    ("repeat", "Repeat", "type it: <i>gym every monday</i>",
     "🔁 <b>Repeat</b>\n\nPut \"every\" in the task:\n\n• gym every monday\n• pay rent every 5th\n• haircut every 3 weeks\n\n"
     "When you tap ✅ it moves to its next date by itself.\nTo stop it: ✏️, then ✏️ Edit, then send <i>no repeat</i>"),
    ("ask", "Ask", "type it: <i>what's due this week?</i>",
     "🔎 <b>Ask me</b>\n\n• what's due tomorrow?\n• what's due this week?\n• any tests next week?\n• when is chem test?"),
    ("more", "More", "voice notes, calendar, groups, birthdays",
     "✨ <b>More</b>\n\n🎙 <b>Voice notes</b> – {voice}\n\n"
     "📅 <b>Calendar</b> – /calendar shows your tasks in Google Calendar.{google}\n\n"
     "👥 <b>Class group</b> – add me to the group, then use /add and /list there. Everyone shares one list.\n\n"
     "🎂 <b>Birthdays</b> – type <i>Riya bday 12 jan</i>. They stay out of your task list; I send one line on the day. "
     "See them with /birthdays\n\n"
     "🗑 <b>Erase everything</b> – /deleteme"),
]


def help_view():
    lines = ["❓ <b>What I can do</b>", ""]
    lines += [f"{n}. <b>{name}</b> – {line}" for n, (_, name, line, _) in enumerate(HELP_PAGES, start=1)]
    lines += ["", "Tap one to see how it works 👇"]
    row = [{"text": f"{n}. {page[1]}", "callback_data": f"help:{n}"} for n, page in enumerate(HELP_PAGES, start=1)]
    return Html("\n".join(lines)), [row[i:i + 2] for i in range(0, len(row), 2)]


def help_page(number, chat_id):
    text = HELP_PAGES[number - 1][3]
    if HELP_PAGES[number - 1][0] == "more":
        mine = is_owner(chat_id)
        text = text.format(
            voice="say it instead of typing. " + ("Yours are saved as ideas for Obsidian; tap ⏳ Task under one to make it a task." if mine
                                                 else "Up to a minute, one task at a time."),
            google=" Yours can also sync both ways: /connect to start, /sync to refresh, /disconnect to stop." if mine else "")
    return Html(text), [[{"text": "⬅️ All help", "callback_data": "help:0"}]]


def safe(text):
    """Hide secrets before anything gets printed to the logs."""
    text = str(text)
    for secret in (TOKEN, os.getenv("DATABASE_URL"), os.getenv("CRON_SECRET"), WEBHOOK_SECRET,
                   os.getenv("GOOGLE_CLIENT_SECRET"), IDEAS_TOKEN,
                   *(os.getenv(env) for _, env, _ in stt.PROVIDERS)):
        if secret:
            text = text.replace(secret, "***")
    return text


# Keeps the connection to Telegram open between messages, because opening one takes about a second.
telegram = requests.Session()


def tg(method, **params):
    """Call one Telegram Bot API method. Never raises, never logs the token."""
    if DRY_RUN:
        g.setdefault("sent", []).append({"method": method, **params})
        return None
    if request.path == "/webhook" and method in ("sendMessage", "editMessageText"):
        # Telegram accepts one call as the *answer* to its webhook request. That's much faster than
        # calling it ourselves. Only the last message can go that way, so an earlier one is sent now.
        earlier, g.answer = g.get("answer"), {"method": method, **params}
        return call_telegram(**earlier) if earlier else None
    return call_telegram(method, **params)


def call_telegram(method, **params):
    try:
        try:
            r = telegram.post(URL + method, json=params, timeout=10)
        except requests.exceptions.ConnectionError:
            # The connection we kept open was closed while we slept. Try once more with a new one.
            r = telegram.post(URL + method, json=params, timeout=10)
        if not r.ok:
            # "description" is Telegram's error text. It never contains the token.
            print("Telegram", method, "failed:", r.status_code, r.json().get("description"))
        return r
    except Exception as e:
        # Don't print e itself: requests errors include the URL, and the URL has the token!
        print("Telegram", method, "error:", type(e).__name__)
        return None


_db_ready = False
# Change this when you add a table or column below, or it won't be created.
SCHEMA = "schema_2026_12_26"


def schema_is_current(cur):
    cur.execute("SELECT to_regclass('bot_state')")
    if cur.fetchone()[0] is None:
        return False
    cur.execute("SELECT 1 FROM bot_state WHERE key = %s", (SCHEMA,))
    return cur.fetchone() is not None


def create_tables(cur):
    # Every statement is "IF NOT EXISTS", so running it again is harmless
    # and never touches existing rows.
    cur.execute("CREATE TABLE IF NOT EXISTS tasks (id SERIAL PRIMARY KEY, chat_id BIGINT, task TEXT)")
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS due DATE")
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS due_time TIME")
    cur.execute("CREATE INDEX IF NOT EXISTS tasks_chat_id_idx ON tasks (chat_id)")
    cur.execute("CREATE TABLE IF NOT EXISTS users (chat_id BIGINT PRIMARY KEY, first_name TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS cal_token TEXT")
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_cal_token_idx ON users (cal_token)")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS editing_task_id INTEGER")
    # Google sync (owner only): which event belongs to which task, and the saved sign-in.
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS gcal_event_id TEXT")
    cur.execute("CREATE TABLE IF NOT EXISTS google_accounts (chat_id BIGINT PRIMARY KEY, "
                "refresh_token TEXT, access_token TEXT, access_expires TIMESTAMPTZ, calendar_id TEXT, "
                "sync_token TEXT, oauth_state TEXT, oauth_state_at TIMESTAMPTZ)")
    # Finished tasks keep their row (done_at is set), so a wrong tap can be undone.
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS done_at TIMESTAMPTZ")
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now()")
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS repeat TEXT")  # see repeat.py
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS alerted_for TIMESTAMP")  # the start time we already pinged about
    cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS share_token TEXT")
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS tasks_share_token_idx ON tasks (share_token)")
    # Reminder settings. morning_hour NULL = no morning message.
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS morning_hour SMALLINT DEFAULT 5")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_morning DATE")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS alerts BOOLEAN NOT NULL DEFAULT true")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS voice_day DATE")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS voice_count INTEGER NOT NULL DEFAULT 0")
    cur.execute("CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, at TIMESTAMPTZ NOT NULL)")
    ideas.create_table(cur)
    cur.execute("INSERT INTO bot_state VALUES (%s, now()) ON CONFLICT DO NOTHING", (SCHEMA,))


def connect():
    """Open a DB connection. The first time per server process, make sure the tables exist."""
    global _db_ready
    conn = psycopg.connect(os.getenv("DATABASE_URL"), connect_timeout=10)
    if not _db_ready:
        try:
            cur = conn.cursor()
            if not schema_is_current(cur):
                create_tables(cur)
            conn.commit()
        except Exception:
            conn.close()
            raise
        _db_ready = True
    return conn


def is_owner(chat_id):
    return bool(OWNER_CHAT_ID) and str(chat_id) == OWNER_CHAT_ID.strip()


def google_safely(cur, what, fn, *args):
    """Run a Google sync step without ever breaking the bot.

    conn.transaction() inside a transaction makes a "savepoint": if this step crashes,
    only its own database changes are undone, and the task change itself still saves."""
    try:
        with cur.connection.transaction():
            fn(cur, *args)
    except Exception:
        print(f"Google {what} failed:", safe(traceback.format_exc()))


def start_sync(cur, chat_id):
    """For the owner, if connected: remember the Google account for this request
    and first pull any changes made in Google Calendar."""
    g.gacct = None
    if not is_owner(chat_id):
        return
    acct = gsync.load_account(cur, chat_id)
    if acct:
        g.gacct = acct
        google_safely(cur, "pull", gsync.pull, acct)


def sync_task(cur, task_id):
    """A task was added or changed: update Google too (owner only)."""
    if g.get("gacct"):
        google_safely(cur, "push", gsync.push_task, g.gacct, task_id)


def sync_deleted(cur, event_ids):
    """Tasks were deleted: delete their Google events too (owner only)."""
    if g.get("gacct"):
        for event_id in event_ids:
            if event_id:
                google_safely(cur, "delete", gsync.delete_event, g.gacct, event_id)


def save_user(cur, chat_id, first_name):
    """Add/update the user. Returns the id of the task they're editing (or None)."""
    # "Upsert": add the user the first time, update their name after that.
    cur.execute(
        "INSERT INTO users (chat_id, first_name) VALUES (%s, %s) "
        "ON CONFLICT (chat_id) DO UPDATE SET first_name = EXCLUDED.first_name "
        "RETURNING editing_task_id",
        (chat_id, first_name),
    )
    return cur.fetchone()[0]


def india_now():
    """The time in India right now, without timezone info (easier to compare)."""
    return datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)


def india_today():
    return india_now().date()


# Same order everywhere, so "/done 3" means the 3rd task in /list.
# Inside one day, all-day tasks come first, then timed ones by time.
TASK_ORDER = "ORDER BY due NULLS LAST, due_time NULLS FIRST, id"


def nice_date(d):
    text = f"{d:%a}, {d.day} {d:%b}"
    # The year only matters when the date is far away.
    return text if abs((d - india_today()).days) < 300 else f"{text} {d.year}"


def nice_time(t):
    return t.strftime("%I:%M %p").lstrip("0")  # 17:00 -> "5:00 PM"


def nice_when(due, due_time):
    text = nice_date(due)
    if due_time:
        text += f", {nice_time(due_time)}"
    return text


def in_days(due):
    """" (in 5 days)" for dates in the next month, so you don't have to count."""
    days = (due - india_today()).days
    return f" (in {days} days)" if 2 <= days <= 30 else ""


GREETINGS = {"hi", "hello", "hey", "yo", "hola", "namaste", "thanks", "thank you",
             "thx", "ty", "ok", "okay", "k", "cool", "nice", "good morning", "gm", "good night", "gn", "bye"}


def squash(text):
    """Squash repeated letters, so "hellooooo" and "hiii" look like "helo" and "hi"."""
    return re.sub(r"(.)\1+", r"\1", text)


SQUASHED_GREETINGS = {squash(g) for g in GREETINGS}


def is_greeting(text):
    return squash(text.lower().strip("!.? ")) in SQUASHED_GREETINGS


# "Yesterday 40 for tea, today 90 bus" writes down something that already happened. It has no deadline.
PAST_NOTE = re.compile(r"\byesterday\b|^(?:i\s+)?(?:spent|paid|gave)\b", re.I)


def parse_task(text, now):
    """Split one line into (task, due, due_time, repeat). Returns an error message (str) if it can't."""
    if PAST_NOTE.search(text) and " @" not in text:
        return text.strip()[:500], None, None, None
    text, rule = rep.find_repeat(text)
    if " @" in text:
        # Old style: "task @ date". Everything after @ is the date.
        # (Needs a space before @, so emails like prof@college.edu are left alone.)
        task, _, date_text = text.partition(" @")
        task = clean(task)
        _, due, due_time = extract_when(date_text, now)
        if due is None and due_time is None and date_text.strip():
            # Our patterns didn't know it. Let dateparser have a go. (Imported here because it's
            # slow to load and almost never needed, and it would delay the first reply.)
            import dateparser
            parsed = dateparser.parse(date_text, settings={"PREFER_DATES_FROM": "future", "DATE_ORDER": "DMY", "RELATIVE_BASE": now})
            if parsed is None:
                return "I couldn't understand that date 🤔 Try: physics test 25 oct"
            due = parsed.date()
    else:
        task, due, due_time = extract_when(text, now)

    if not task:
        return "What's the task? Type it like this:\nchem record friday"
    task = task[:500]
    if rule and not due:
        # "gym every monday 6am" typed on a Monday at noon starts next Monday.
        start = now.date() if not due_time else day_for_time(due_time, now)
        due = rep.first_date(rule, start)
    if due_time and not due:
        due = day_for_time(due_time, now)  # "call mom 5pm" = today (or tomorrow if 5pm passed)
    if due and not rule and rep.is_birthday(task):
        rule = "year"  # birthdays come back every year without asking
    return task, due, due_time, rep.finish(rule, due) if rule else None


def insert_task(cur, chat_id, task, due, due_time, repeat=None):
    # RETURNING id gives us the new row's id, so the Undo button knows what to delete.
    cur.execute("INSERT INTO tasks (chat_id, task, due, due_time, repeat) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (chat_id, task, due, due_time, repeat))
    task_id = cur.fetchone()[0]
    sync_task(cur, task_id)
    return task_id


def when_line(due, due_time, repeat):
    if not due:
        return ""
    return f"\n📅 {nice_when(due, due_time)}{in_days(due)}" + (f"\n🔁 {rep.describe(repeat)}" if repeat else "")


def add_task(cur, chat_id, text, title="Saved ✅"):
    """Save a task typed as normal text, e.g. "chem record friday"."""
    parsed = parse_task(text, india_now())
    if isinstance(parsed, str):
        return parsed  # an error message
    return save_task(cur, chat_id, parsed, title)


def save_task(cur, chat_id, parsed, title="Saved ✅"):
    task, due, due_time, repeat = parsed
    cur.execute("SELECT id FROM tasks WHERE chat_id = %s AND lower(task) = lower(%s) AND due IS NOT DISTINCT FROM %s "
                "AND due_time IS NOT DISTINCT FROM %s AND done_at IS NULL", (chat_id, task, due, due_time))
    same = cur.fetchone()
    if same:
        return f"You already have this one 👍 {task}{when_line(due, due_time, repeat)}", [[
            {"text": "✏️ Edit", "callback_data": f"edit:{same[0]}"}]]
    task_id = insert_task(cur, chat_id, *parsed)
    where = "\nKept in /birthdays, not in your task list." if due and rep.is_birthday(task) else ""
    return f"{title} {task}{when_line(due, due_time, repeat)}{where}", [[
        {"text": "↩️ Undo", "callback_data": f"undo:{task_id}"},
        {"text": "✏️ Edit", "callback_data": f"edit:{task_id}"}]]


def add_tasks(cur, chat_id, text):
    """A message with several lines = several tasks, one per line."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) <= 1:
        return add_task(cur, chat_id, text)

    now = india_now()
    saved, skipped = [], []
    for line in lines[:20]:
        parsed = parse_task(line, now)
        if isinstance(parsed, str):
            skipped.append(line)
            continue
        saved.append((insert_task(cur, chat_id, *parsed), *parsed))
    if not saved:
        return "I couldn't find any tasks in that 🤔"

    reply = f"Saved ✅ {len(saved)} tasks:\n"
    for _, task, due, due_time, repeat in saved:
        reply += f"\n• {task}" + (f" — 📅 {nice_when(due, due_time)}" if due else "") + (" 🔁" if repeat else "")
    if skipped:
        reply += "\n\nSkipped: " + ", ".join(skipped)
    if len(lines) > 20:
        reply += "\n\n(Only the first 20 lines were saved.)"
    # One button undoes them all. The new ids are in one range, and the chat_id
    # check in the DELETE makes sure only *your* tasks in that range are touched.
    ids = [row[0] for row in saved]
    return reply, [[{"text": f"↩️ Undo all {len(saved)}", "callback_data": f"undo:{min(ids)}-{max(ids)}"}]]


def start_edit(cur, chat_id, task_id):
    """Remember which task this user is editing, and tell them what to send."""
    cur.execute("SELECT task, due, due_time, repeat FROM tasks WHERE id = %s AND chat_id = %s AND done_at IS NULL", (task_id, chat_id))
    row = cur.fetchone()
    if row is None:
        return None
    task, due, due_time, repeat = row
    cur.execute("UPDATE users SET editing_task_id = %s, editing_idea_id = NULL WHERE chat_id = %s", (task_id, chat_id))
    return (
        f"✏️ {task}{when_line(due, due_time, repeat)}\n\n"
        "Send me what to change:\n"
        "• a new day or time: monday 5pm\n"
        "• a new name: chem record part 2\n"
        "• both: chem record part 2 monday\n"
        f"• {'no repeat, to stop repeating' if repeat else 'no date, to remove the date'}"
    ), [[{"text": "✖️ Keep it as it is", "callback_data": f"keep:{task_id}"}]]


def edit_task(cur, chat_id, task_id, text):
    """Apply the user's change to the task they're editing."""
    cur.execute("SELECT task, due, due_time, repeat FROM tasks WHERE id = %s AND chat_id = %s AND done_at IS NULL", (task_id, chat_id))
    row = cur.fetchone()
    if row is None:
        return "That task is already gone 🤔"
    old_task, old_due, old_time, old_repeat = row

    command = text.lower().strip(" .!")
    if command == "no date":
        task, due, due_time, repeat = old_task, None, None, None
    elif command in ("no repeat", "stop repeating", "don't repeat"):
        task, due, due_time, repeat = old_task, old_due, old_time, None
    else:
        now = india_now()
        text, rule = rep.find_repeat(text)
        task, due, due_time = extract_when(text, now)
        new_date = due is not None
        task = (task or old_task)[:500]  # they only sent a new day/time
        if rule:
            due = due or rep.first_date(rule, now.date())
            due_time = due_time or old_time
        elif due is None and due_time is None:
            due, due_time = old_due, old_time  # they only sent a new name
        elif due is None:
            due = old_due or day_for_time(due_time, now)  # only a new time: keep the day
        if not rule:
            # A birthday (new, or moved to another day) repeats on its new date.
            rule = "year" if due and (rep.is_birthday(task) and (new_date or not old_due)
                                      or new_date and (old_repeat or "").startswith("yearly")) else old_repeat
        repeat = rep.finish(rule, due) if rule and due else None

    cur.execute("UPDATE tasks SET task = %s, due = %s, due_time = %s, repeat = %s WHERE id = %s AND chat_id = %s",
                (task, due, due_time, repeat, task_id, chat_id))
    sync_task(cur, task_id)
    return f"Updated ✏️ {task}{when_line(due, due_time, repeat)}", [[{"text": "✏️ Edit again", "callback_data": f"edit:{task_id}"}]]


def finish_task(cur, chat_id, task_id):
    """Mark a task done. A repeating one moves to its next date instead.
    Returns (task, next_due_or_None, undo_button) or None if it's already gone."""
    cur.execute("SELECT task, due, repeat, gcal_event_id FROM tasks WHERE id = %s AND chat_id = %s AND done_at IS NULL",
                (task_id, chat_id))
    row = cur.fetchone()
    if row is None:
        return None
    task, due, repeat, event_id = row
    undo = {"text": f"↩️ Undo: {short(task)}", "callback_data": f"undone:{task_id}:" + (f"{due:%Y%m%d}" if repeat else "0")}
    if repeat:
        next_due = rep.next_after(repeat, max(due, india_today()), due)
        cur.execute("UPDATE tasks SET due = %s WHERE id = %s AND chat_id = %s", (next_due, task_id, chat_id))
        sync_task(cur, task_id)
        return task, next_due, undo
    cur.execute("UPDATE tasks SET done_at = now(), gcal_event_id = NULL WHERE id = %s AND chat_id = %s", (task_id, chat_id))
    sync_deleted(cur, [event_id])
    return task, None, undo


def unfinish_task(cur, chat_id, value):
    """The Undo button after ✅. value = "57:0" or "57:20261026" (the old date of a repeating task)."""
    task_id, _, old_due = value.partition(":")
    if not task_id.isdigit() or not old_due.isdigit():
        return None
    if old_due == "0":
        cur.execute("UPDATE tasks SET done_at = NULL WHERE id = %s AND chat_id = %s AND done_at IS NOT NULL RETURNING task",
                    (task_id, chat_id))
    else:
        cur.execute("UPDATE tasks SET due = %s WHERE id = %s AND chat_id = %s AND done_at IS NULL AND repeat IS NOT NULL RETURNING task",
                    (datetime.strptime(old_due, "%Y%m%d").date(), task_id, chat_id))
    row = cur.fetchone()
    if row:
        sync_task(cur, int(task_id))
    return row[0] if row else None


def done_text(done):
    task, next_due, _ = done
    return f"✅ Done: {task}" + (f"\n🔁 Next: {nice_date(next_due)}" if next_due else "")


def short(task, size=28):
    """Cut long task names so they fit on a button."""
    return task if len(task) <= size else task[:size - 1] + "…"


def open_tasks(cur, chat_id, birthdays=False):
    """Unfinished tasks in list order, as (id, task, due, due_time, repeat). "/done 3" and "/edit 3" use the same order.
    Birthdays are never mixed in with the tasks. Ask for them with birthdays=True."""
    cur.execute(f"SELECT id, task, due, due_time, repeat FROM tasks WHERE chat_id = %s AND done_at IS NULL {TASK_ORDER}", (chat_id,))
    return [r for r in cur.fetchall() if is_saved_birthday(r[1], r[4]) == birthdays]


def is_saved_birthday(task, repeat):
    return (repeat or "").startswith("yearly") and rep.is_birthday(task)


def task_line(number, row):
    """"2. chem record — Fri, 1 Jan". Every list and reminder uses this, so they all look the same."""
    _, task, due, due_time, repeat = row
    line = f"{number}. {task}"
    if due:
        days = (due - india_today()).days
        if days in (0, 1):
            line += f" — {'🔥 Today' if days == 0 else 'Tomorrow'}" + (f", {nice_time(due_time)}" if due_time else "")
        else:
            line += f" — {'⚠️ Late, was ' if days < 0 else ''}{nice_when(due, due_time)}"
    return line + (" 🔁" if repeat and not is_saved_birthday(task, repeat) else "")


def fit(lines, footer=()):
    """Join lines, dropping the last ones if they'd go over Telegram's 4096-character limit."""
    footer = "\n".join(footer)
    text = ""
    for line in lines:
        if len(text) + len(line) + len(footer) > 3900:
            text += "\n…"
            break
        text += line + "\n"
    return text.rstrip("\n") + ("\n\n" + footer if footer else "")


PAGE = 10  # tasks per screen, so a long list never becomes a wall of buttons


def task_buttons(numbered, place="0"):
    """One row per task: ✅ finishes it, ✏️ opens its menu. The number is the same as in the text.
    `place` is where the buttons are, so we can come back there: a page ("0"), or "r" for the morning message."""
    second, action = ("😴 Snooze", "snz") if place == "r" else ("✏️", "open")
    return [[{"text": f"✅ {n}. {short(r[1])}", "callback_data": f"done:{r[0]}:{place}"},
             {"text": second, "callback_data": f"{action}:{r[0]}:{place}"}] for n, r in numbered[:PAGE]]


def list_view(cur, chat_id, undo=None, page=0):
    """📋 My tasks. Also shown again after a ✅ tap (undo = the button to take that back)."""
    rows = open_tasks(cur, chat_id)
    if not rows:
        return "Nothing left to do 🎉\nJust type a new one, like: chem record friday", [[undo]] if undo else None
    page = min(page, (len(rows) - 1) // PAGE)  # finishing the last task on a page goes back one
    numbered = list(enumerate(rows, start=1))[page * PAGE:(page + 1) * PAGE]
    title = "📋 Your tasks" + (f" ({numbered[0][0]}–{numbered[-1][0]} of {len(rows)})" if len(rows) > PAGE else "")
    buttons = task_buttons(numbered, str(page))
    turn = []
    if page:
        turn.append({"text": "⬅️ Previous", "callback_data": f"back:{page - 1}"})
    if (page + 1) * PAGE < len(rows):
        turn.append({"text": "Next ➡️", "callback_data": f"back:{page + 1}"})
    buttons += [turn] if turn else []
    buttons += [[undo]] if undo else []
    return fit([title, ""] + [task_line(n, r) for n, r in numbered],
               ["Tap ✅ to finish, ✏️ to edit, snooze or delete."]), buttons


def birthdays_view(cur, chat_id):
    rows = open_tasks(cur, chat_id, birthdays=True)
    if not rows:
        return "No birthdays saved. To add one, type: Riya bday 12 jan"
    lines = [f"{n}. {r[1]} — {nice_date(r[2])}" for n, r in enumerate(rows, start=1)]
    numbers = [{"text": f"✏️ {n}", "callback_data": f"open:{r[0]}:b"} for n, r in enumerate(rows[:80], start=1)]
    return fit(["🎂 Birthdays", ""] + lines, ["Tap a number to edit or delete it."]), [numbers[i:i + 5] for i in range(0, len(numbers), 5)]


def place_view(cur, chat_id, place, undo=None):
    """Draw the screen a button was tapped on again."""
    if place == "r":
        return reminder_again(cur, chat_id, undo)
    if place == "b":
        view = birthdays_view(cur, chat_id)
        return view if isinstance(view, tuple) else (view, None)
    return list_view(cur, chat_id, undo, int(place) if place.isdigit() else 0)


def answer(cur, chat_id, question):
    """Reply to "what's due this week?" or "when is chem test?". None = nothing found by a search."""
    numbered = list(enumerate(open_tasks(cur, chat_id), start=1))
    if question[0] == "finished":
        cur.execute("SELECT task, done_at FROM tasks WHERE chat_id = %s AND done_at > now() - interval '7 days' "
                    "ORDER BY done_at DESC LIMIT 40", (chat_id,))
        done = [f"{n}. {task} — {nice_date(at.astimezone(ZoneInfo('Asia/Kolkata')).date())}"
                for n, (task, at) in enumerate(cur.fetchall(), start=1)]
        return fit(["✅ Finished in the last 7 days", ""] + done) if done else "Nothing finished in the last 7 days yet 🙂"
    if question[0] == "search":
        words = [w for w in re.findall(r"\w+", re.sub(r"['\u2019]s\b", "", question[1].lower())) if len(w) > 1]

        def match(rows):
            return [r for r in rows if words and all(w in r[1].lower() for w in words)]
        found = [(n, r) for n, r in numbered if r in match([r])]
        birthdays = match(open_tasks(cur, chat_id, birthdays=True))
        if birthdays and not found:
            return fit([f"🎂 {r[1]} — {nice_date(r[2])}{in_days(r[2])}" for r in birthdays])
        if not found:
            return None
        title = "🔎 Found"
    else:
        _, first, last, name, kind = question
        if kind == "birthday":
            return birthdays_view(cur, chat_id)
        if first is None and kind is None:
            return list_view(cur, chat_id)
        # "Today" and "this week" include what's overdue: that still has to be done.
        found = [(n, r) for n, r in numbered if first is None or r[2] and (first <= r[2] <= last or first == india_today() > r[2])]
        if kind == "exam":
            found = [(n, r) for n, r in found if EXAM.search(r[1])]
        if not found:
            return f"{name}: nothing 🎉" if first else f"{name}: none saved yet."
        title = f"📋 {name}"
    more = [f"Buttons are for the first {PAGE}. The rest are in {BTN_LIST}."] if len(found) > PAGE else ()
    return fit([title, ""] + [task_line(n, r) for n, r in found], more), task_buttons(found)


def task_card(cur, chat_id, task_id, place="0"):
    """The ✏️ menu: one task and everything you can do to it. None if it's gone."""
    cur.execute("SELECT task, due, due_time, repeat, share_token FROM tasks WHERE id = %s AND chat_id = %s AND done_at IS NULL",
                (task_id, chat_id))
    row = cur.fetchone()
    if row is None:
        return None
    task, due, due_time, repeat, token = row
    if not token:
        token = secrets.token_urlsafe(9)
        cur.execute("UPDATE tasks SET share_token = %s WHERE id = %s", (token, task_id))
    # Telegram's own "share" screen: you pick a friend or group, and they get a link that saves the task for them too.
    share = "https://t.me/share/url?" + urlencode({
        "url": f"https://t.me/{BOT_USERNAME}?start=s_{token}",
        "text": f"⏳ {task}" + (f" – {nice_when(due, due_time)}" if due else "") + "\nTap the link to get reminded too."})
    edit = {"text": "✏️ Edit", "callback_data": f"edit:{task_id}"}
    delete = {"text": "🗑 Delete", "callback_data": f"del:{task_id}:{place}"}
    back = {"text": "⬅️ Back", "callback_data": f"back:{place}"}
    if is_saved_birthday(task, repeat):  # nobody finishes or snoozes a birthday
        return task + when_line(due, due_time, repeat), [[edit, delete], [back]]
    return task + when_line(due, due_time, repeat), [
        [{"text": "✅ Done", "callback_data": f"done:{task_id}:{place}"}, {"text": "😴 Snooze", "callback_data": f"snz:{task_id}:{place}"}],
        [edit, delete],
        [{"text": "📤 Share", "url": share}, back]]


SNOOZES = [(1, "Tomorrow"), (3, "In 3 days"), (7, "Next week")]


def snooze_view(cur, chat_id, task_id, place):
    """"Until when?" None if the task is gone."""
    cur.execute("SELECT task, due, due_time, repeat FROM tasks WHERE id = %s AND chat_id = %s AND done_at IS NULL", (task_id, chat_id))
    row = cur.fetchone()
    if row is None:
        return None
    today = india_today()
    # Under a heads-up there's no list to go back to, so its Back button opens the task instead.
    return f"😴 Snooze: {row[0]}{when_line(*row[1:])}\n\nRemind me again:", [
        [{"text": f"{name} ({today + timedelta(days=days):%a})", "callback_data": f"snz:{task_id}:{place}:{days}"}]
        for days, name in SNOOZES] + [[{"text": "⬅️ Back", "callback_data": f"open:{task_id}:0" if place == "a" else f"back:{place}"}]]


def snooze(cur, chat_id, task_id, day):
    """Move a task to a later day. Returns its name and new date as text, or None if it's gone."""
    cur.execute("UPDATE tasks SET due = %s WHERE id = %s AND chat_id = %s AND done_at IS NULL RETURNING task, due_time",
                (day, task_id, chat_id))
    row = cur.fetchone()
    if row is None:
        return None
    sync_task(cur, task_id)
    return f"{row[0]}\n📅 {nice_when(day, row[1])}{in_days(day)}"


def take_shared(cur, chat_id, token):
    """Someone opened a share link: give them their own copy of the task."""
    cur.execute("SELECT t.chat_id, t.task, t.due, t.due_time, t.repeat, u.first_name FROM tasks t "
                "LEFT JOIN users u USING (chat_id) WHERE t.share_token = %s AND t.done_at IS NULL", (token,))
    row = cur.fetchone()
    if row is None:
        return "That shared task isn't there anymore 🤔\n\n" + START_TEXT.format(name="")
    owner, *task, name = row
    if owner == chat_id:
        return "That's your own task 🙂 Send the link to a friend and they'll get a copy."
    return save_task(cur, chat_id, task, f"Saved ✅ (from {name or 'a friend'})")


def reminder_view(rows):
    """Morning reminder: the same numbered list as 📋 My tasks, with only what's late, today and tomorrow."""
    numbered = list(enumerate(rows, start=1))
    more = [f"The rest are in {BTN_LIST}."] if len(rows) > PAGE else ()
    return fit(["Good morning! ☀️ Here's what's due:", ""] + [task_line(n, r) for n, r in numbered], more), task_buttons(numbered, "r")


def morning_rows(cur, chat_id, today):
    return [r for r in open_tasks(cur, chat_id) if r[2] and r[2] <= today + timedelta(days=1)]


def reminder_again(cur, chat_id, undo=None):
    """The morning message, redrawn after a button on it was tapped."""
    rows = morning_rows(cur, chat_id, india_today())
    text, buttons = reminder_view(rows) if rows else ("All done for now 🎉 Nice work!", [])
    return text, buttons + ([[undo]] if undo else [])


def morning_extras(cur, chat_id, today):
    """Extra lines: birthdays today, tests coming up in 3 or 7 days, and on Sundays the tasks that have no date."""
    lines = [f"🎂 Today: {r[1]}" for r in open_tasks(cur, chat_id, birthdays=True) if r[2] == today]
    if today.weekday() == 0:
        cur.execute("SELECT count(*) FROM tasks WHERE chat_id = %s AND done_at > now() - interval '7 days'", (chat_id,))
        finished = cur.fetchone()[0]
        if finished > 1:
            lines.append(f"💪 You finished {finished} things last week.")
    cur.execute("SELECT task, due FROM tasks WHERE chat_id = %s AND done_at IS NULL AND due IN (%s, %s) ORDER BY due, id",
                (chat_id, today + timedelta(days=3), today + timedelta(days=7)))
    lines += [f"📚 In {(due - today).days} days: {task}" for task, due in cur.fetchall()
              if EXAM.search(task) and not rep.is_birthday(task)]
    if today.weekday() == 6:
        cur.execute("SELECT task FROM tasks WHERE chat_id = %s AND done_at IS NULL AND due IS NULL ORDER BY id LIMIT 5", (chat_id,))
        undated = [f"• {short(task, 60)}" for (task,) in cur.fetchall()]
        if undated:
            lines += ["", "📝 Still waiting, no date:"] + undated
    return lines


MORNING_HOURS = [5, 6, 7, 8, 9]


def reminders_view(cur, chat_id):
    cur.execute("SELECT morning_hour, alerts FROM users WHERE chat_id = %s", (chat_id,))
    hour, alerts = cur.fetchone()
    names = {h: "5:30" if h == 5 else f"{h}:00" for h in MORNING_HOURS}
    text = Html(
        f"🔔 <b>Reminders</b>\n\n1. ☀️ <b>Morning message: {f'ON, around {names[hour]} AM' if hour else 'OFF'}</b>\n"
        "What's late, due today and due tomorrow. Pick an hour below.\n\n"
        f"2. ⏰ <b>Before a task with a time: {'ON' if alerts else 'OFF'}</b>\n"
        "Comes 10 minutes to 2 hours before it starts.")
    buttons = [[{"text": ("✓ " if h == hour else "") + names[h], "callback_data": f"morn:{h}"} for h in MORNING_HOURS]]
    if hour:
        buttons.append([{"text": "1. Turn off morning message", "callback_data": "morn:0"}])
    buttons.append([{"text": f"2. Turn {'off' if alerts else 'on'} before-task reminder", "callback_data": f"alert:{0 if alerts else 1}"}])
    return text, buttons


def delete_everything(cur, chat_id):
    if is_owner(chat_id):
        disconnect(cur, chat_id)  # also tells Google to forget us
    for table in ("tasks", "ideas", "google_accounts", "users"):
        cur.execute(f"DELETE FROM {table} WHERE chat_id = %s", (chat_id,))
    return "🗑 Everything is erased. If you ever want to come back, just send me a task."


def calendar_message(cur, chat_id, reset):
    """Give the user their private calendar link (make a token the first time)."""
    # token_urlsafe(16) = 22 random letters/digits. Impossible to guess.
    new_token = secrets.token_urlsafe(16)
    if reset:
        cur.execute("UPDATE users SET cal_token = %s WHERE chat_id = %s", (new_token, chat_id))
    else:
        # Only sets a token if the user doesn't have one yet.
        cur.execute("UPDATE users SET cal_token = %s WHERE chat_id = %s AND cal_token IS NULL", (new_token, chat_id))
    cur.execute("SELECT cal_token FROM users WHERE chat_id = %s", (chat_id,))
    link = f"{BASE_URL}/cal/{cur.fetchone()[0]}.ics"

    first = "🔄 New link made. The old one doesn't work anymore.\n\n" if reset else ""
    return (
        f"{first}📅 Your private calendar link:\n{link}\n\n"
        "Add it to Google Calendar (on a computer):\n"
        "1. Open calendar.google.com\n"
        "2. On the left, next to \"Other calendars\", click +\n"
        "3. Choose \"From URL\", paste the link, click \"Add calendar\"\n\n"
        "Tasks with a date show up there. Google only checks for "
        "changes every few hours, so new tasks can take a while to appear.\n\n"
        "🔒 Anyone with this link can see your tasks. If you shared it by "
        "mistake, send /calendar reset to get a new one."
    ) + owner_sync_status(chat_id)


def owner_sync_status(chat_id):
    if not is_owner(chat_id):
        return ""
    if g.get("gacct"):
        return "\n\n🔁 Two-way Google sync is ON (the \"Deadline Buddy\" calendar). /sync to force a sync, /disconnect to stop."
    return "\n\n🔁 Two-way Google sync is off. Send /connect to turn it on."


def connect_message(cur, chat_id):
    """Owner only: send a Google sign-in button."""
    if not os.getenv("GOOGLE_CLIENT_ID") or not os.getenv("GOOGLE_CLIENT_SECRET"):
        return "Google isn't set up yet (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are missing)."
    # A random one-time code. Google hands it back to /oauth/callback, which proves the
    # sign-in was started here and not by someone else.
    state = secrets.token_urlsafe(24)
    cur.execute("INSERT INTO google_accounts (chat_id, oauth_state, oauth_state_at) VALUES (%s, %s, now()) "
                "ON CONFLICT (chat_id) DO UPDATE SET oauth_state = EXCLUDED.oauth_state, oauth_state_at = now()",
                (chat_id, state))
    again = "You're already connected. Signing in again just refreshes it.\n\n" if g.get("gacct") else ""
    text = (
        f"{again}🔐 Tap the button, choose your Google account and press Allow.\n\n"
        "You'll see \"Google hasn't verified this app\". That's expected, it's your own app: "
        "tap Advanced → Go to Deadline Buddy.\n\n"
        "Make sure the calendar box is ticked. The button works for 15 minutes."
    )
    # A "url" button opens a link instead of sending callback_data.
    return text, [[{"text": "🔐 Sign in with Google", "url": gsync.sign_in_link(state, OAUTH_REDIRECT)}]]


def disconnect(cur, chat_id):
    acct = gsync.load_account(cur, chat_id)
    if acct is None:
        return "Google sync isn't on."
    gsync.revoke(acct["refresh_token"])
    cur.execute("DELETE FROM google_accounts WHERE chat_id = %s", (chat_id,))
    cur.execute("UPDATE tasks SET gcal_event_id = NULL WHERE chat_id = %s", (chat_id,))
    g.gacct = None
    return ("🔌 Google sync is off. Your tasks are still here.\n\n"
            "The \"Deadline Buddy\" calendar is still in Google Calendar. To remove it: "
            "Google Calendar → Settings → Deadline Buddy → Remove calendar.")


def handle_message(cur, chat_id, text, editing_id=None, first_name=None):
    if editing_id is not None:
        # They tapped ✏️ before, so this message is the change. Editing ends either way.
        cur.execute("UPDATE users SET editing_task_id = NULL WHERE chat_id = %s", (chat_id,))
        if text == "/cancel":
            return "Okay, nothing changed 👍"
        if not text.startswith("/") and text not in [BTN_LIST, BTN_ADD, BTN_CAL, BTN_HELP]:
            return edit_task(cur, chat_id, editing_id, text)
        # A command or button: stop editing and do that instead (below).

    if is_greeting(text):
        return "Hello buddy 👋 Just type a task, like: chem record friday"

    elif text == "/start":
        return START_TEXT.format(name=f" {first_name}" if first_name else "")

    elif text.startswith("/start s_"):
        return take_shared(cur, chat_id, text[9:])

    elif text in ["/help", BTN_HELP] or text.lower().strip(" ?!.") == "help" or text.startswith("/start "):
        return help_view()

    elif text == "/birthdays":
        return birthdays_view(cur, chat_id)

    elif text == "/reminders":
        return reminders_view(cur, chat_id)

    elif text == "/deleteme":
        return "⚠️ This erases all your tasks and settings, for good.\nSend /deleteme yes to confirm."

    elif text == "/deleteme yes":
        return delete_everything(cur, chat_id)

    elif text in ["/add", BTN_ADD]:
        return "Just type your task and when it's due 👇\n\nchem record friday\nphysics test 25 oct 10am\ngym every monday"

    elif text.startswith("/add ") or text.startswith("/add\n"):
        return add_tasks(cur, chat_id, text[5:])

    elif text in ["/calendar", BTN_CAL]:
        return calendar_message(cur, chat_id, reset=False)

    elif text == "/calendar reset":
        return calendar_message(cur, chat_id, reset=True)

    elif text in ["/list", BTN_LIST]:
        return list_view(cur, chat_id)

    elif text in ["/doneall", "/doneall yes"]:
        rows = open_tasks(cur, chat_id)  # without birthdays: they aren't in the list you're clearing
        if not rows:
            return "You have no tasks to clear 😄"
        if text == "/doneall":
            return f"⚠️ This will delete all {len(rows)} of your tasks.\nSend /doneall yes to confirm."
        cur.execute("DELETE FROM tasks WHERE chat_id = %s AND id = ANY(%s) RETURNING gcal_event_id", (chat_id, [r[0] for r in rows]))
        deleted = cur.fetchall()
        sync_deleted(cur, [row[0] for row in deleted])
        return f"Cleared 🧹 {len(deleted)} tasks deleted."

    elif text == "/done":
        return "Which one did you finish? Type it like this:\n/done 2"

    elif text.startswith("/done "):
        num_text = text[6:].strip()
        rows = open_tasks(cur, chat_id)
        if num_text.isdigit() and 1 <= int(num_text) <= len(rows):
            real_id = rows[int(num_text) - 1][0]
            done = finish_task(cur, chat_id, real_id)
            return done_text(done), [[done[2]]]
        return "No task with that number 🤔"

    elif text == "/edit":
        return "Which one? Type it like this:\n/edit 2\n\nOr tap ✏️ next to it in 📋 My tasks."

    elif text.startswith("/edit "):
        num_text = text[6:].strip()
        rows = open_tasks(cur, chat_id)
        if num_text.isdigit() and 1 <= int(num_text) <= len(rows):
            return start_edit(cur, chat_id, rows[int(num_text) - 1][0])
        return "No task with that number 🤔"

    elif text == "/snooze":
        return "Which one? Type it like this:\n/snooze 2\n\nOr tap ✏️ next to it in 📋 My tasks, then 😴 Snooze."

    elif text.startswith("/snooze "):
        num_text = text[8:].strip()
        rows = open_tasks(cur, chat_id)
        if num_text.isdigit() and 1 <= int(num_text) <= len(rows):
            return snooze_view(cur, chat_id, rows[int(num_text) - 1][0], "0")
        return "No task with that number 🤔"

    elif text == "/cancel":
        return "Nothing to cancel 🙂"

    # Owner-only. For anyone else these fall through to "I don't know that command".
    elif text == "/connect" and is_owner(chat_id):
        return connect_message(cur, chat_id)

    elif text == "/sync" and is_owner(chat_id):
        if not g.get("gacct"):
            return "Google sync isn't on. Send /connect first."
        google_safely(cur, "full sync", gsync.push_unsynced, g.gacct, True)
        return "🔄 Synced with Google Calendar."

    elif text == "/disconnect" and is_owner(chat_id):
        return disconnect(cur, chat_id)

    elif text.startswith("/"):
        return "I don't know that command 🤔 Tap ❓ Help to see what I can do."

    else:
        question = find_question(text, india_today())
        if question:
            reply = answer(cur, chat_id, question)
            if reply:
                return reply
            if text.lower().startswith("when"):
                return f"I don't have anything saved about \"{question[1]}\" 🤔"
            # "find charger" with nothing to find is probably a task.

        # "done chem record" and "snooze chem record to monday" work on the task that matches.
        m = re.match(r"(done|finished|completed|snooze|postpone)\s+(?:with\s+)?(.+)", text, re.IGNORECASE)
        if m:
            later, wanted, day = m[1].lower() in ("snooze", "postpone"), m[2], None
            if later:
                wanted, day, _ = extract_when(wanted, india_now())
                wanted = re.sub(r"\s+(?:to|till|until|for|by)$", "", wanted or "", flags=re.I)
            words = wanted.lower().strip(" .!").split()
            matches = [r for r in open_tasks(cur, chat_id) if words and all(w in r[1].lower() for w in words)]
            if len(matches) == 1 and later:
                if day:
                    return f"😴 Snoozed: {snooze(cur, chat_id, matches[0][0], day)}"
                return snooze_view(cur, chat_id, matches[0][0], "0")
            if len(matches) == 1:
                done = finish_task(cur, chat_id, matches[0][0])
                return done_text(done), [[done[2]]]
            if matches:
                icon, action = ("😴", "snz") if later else ("✅", "done")
                return "Which one? 👇", [[{"text": f"{icon} {short(r[1])}", "callback_data": f"{action}:{r[0]}:0"}] for r in matches[:8]]
            if later:
                return "I couldn't find that task 🤔 Tap ✏️ next to it in 📋 My tasks, then 😴 Snooze."

        # Anything else is a new task (or several, one per line).
        return add_tasks(cur, chat_id, text)


# Buttons on messages sent before 2026-12-27 still work.
OLD_BUTTONS = {"rdone": "done:{}:r", "adone": "done:{}:a", "tmrw": "snz:{}:0:1", "rtmrw": "snz:{}:r:1",
               "atmrw": "snz:{}:a:1", "bdays": "back:b"}


def handle_callback(cur, chat_id, data):
    """A tap on an inline button. Returns (popup_text, new_text, new_buttons, new_message).
    new_text None means "leave the tapped message as it is".
    new_message is an extra message to send (or None)."""
    # callback_data looks like "undo:57" -> action "undo", task id 57. Some also say which screen
    # they're on: "done:57:r" -> place "r" (see task_buttons), and "snz:57:r:3" -> 3 days.
    action, _, task_id = data.partition(":")
    if action in OLD_BUTTONS:
        action, _, task_id = OLD_BUTTONS[action].format(task_id).partition(":")
    place = days = ""
    if action in ("done", "open", "snz", "del", "delyes"):
        task_id, place, days = (task_id.split(":") + ["", ""])[:3]
        place = place or "0"

    if action == "undo" and "-" in task_id:
        # "undo:61-64" = the "Undo all" button after saving several lines at once
        first, _, last = task_id.partition("-")
        if first.isdigit() and last.isdigit() and 0 <= int(last) - int(first) <= 100:
            cur.execute("DELETE FROM tasks WHERE id BETWEEN %s AND %s AND chat_id = %s RETURNING gcal_event_id",
                        (int(first), int(last), chat_id))
            deleted = cur.fetchall()
            if not deleted:
                return "Already removed", None, None, None
            sync_deleted(cur, [row[0] for row in deleted])
            return "Undone ↩️", f"↩️ Removed {len(deleted)} tasks.", None, None

    if action == "undone":
        task = unfinish_task(cur, chat_id, task_id)
        if task is None:
            return "Too late to undo that", None, None, None
        text, buttons = list_view(cur, chat_id)
        return f"Back on your list: {short(task)}", text, buttons, None

    if action == "back":
        return None, *place_view(cur, chat_id, task_id), None

    if not task_id.isdigit():
        return "This button is old. Send /list again 🙂", None, None, None
    task_id = int(task_id)

    # Buttons under a voice idea. Here task_id is really the idea's id.
    if action == "itask":
        text = ideas.get(cur, chat_id, task_id)
        if text is None:
            return "That idea is already gone", None, None, None
        # Speech to text ends sentences with a full stop. Task names don't need it.
        result = add_task(cur, chat_id, text.rstrip(" ."))
        if isinstance(result, str):
            return "Couldn't make a task from that", None, None, result
        ideas.delete(cur, chat_id, task_id)
        return "Now a task ⏳", result[0], result[1], None
    if action == "iedit":
        instructions = ideas.start_edit(cur, chat_id, task_id)
        if instructions is None:
            return "That idea is already gone", None, None, None
        return "Editing ✏️", None, None, instructions
    if action == "idel":
        text = ideas.delete(cur, chat_id, task_id)
        if text is None:
            return "Already deleted", None, None, None
        return "Deleted 🗑", f"🗑 Deleted idea: {text}", None, None

    if action == "undo":
        # chat_id in the WHERE means you can only ever delete your own task.
        cur.execute("DELETE FROM tasks WHERE id = %s AND chat_id = %s RETURNING task, gcal_event_id", (task_id, chat_id))
        row = cur.fetchone()
        if row is None:
            return "Already removed", None, None, None
        sync_deleted(cur, [row[1]])
        return "Undone ↩️", f"↩️ Removed: {row[0]}", None, None

    if action == "help":
        return None, *(help_page(task_id, chat_id) if 1 <= task_id <= len(HELP_PAGES) else help_view()), None

    if action == "open":
        card = task_card(cur, chat_id, task_id, place)
        if card is None:
            return "That task is already gone", *place_view(cur, chat_id, place), None
        return None, *card, None

    if action == "keep":
        cur.execute("UPDATE users SET editing_task_id = NULL WHERE chat_id = %s", (chat_id,))
        return None, "Okay, nothing changed 👍", None, None

    if action == "del":
        cur.execute("SELECT task FROM tasks WHERE id = %s AND chat_id = %s", (task_id, chat_id))
        row = cur.fetchone()
        if row is None:
            return "Already deleted", *place_view(cur, chat_id, place), None
        return None, f"🗑 Delete this?\n\n{row[0]}", [[
            {"text": "Yes, delete", "callback_data": f"delyes:{task_id}:{place}"},
            {"text": "No, keep it", "callback_data": f"open:{task_id}:{place}"}]], None

    if action == "delyes":
        cur.execute("DELETE FROM tasks WHERE id = %s AND chat_id = %s RETURNING gcal_event_id", (task_id, chat_id))
        row = cur.fetchone()
        if row:
            sync_deleted(cur, [row[0]])
        return "Deleted 🗑" if row else "Already deleted", *place_view(cur, chat_id, place), None

    if action == "snz":
        if not days.isdigit():
            view = snooze_view(cur, chat_id, task_id, place)
            return (None, *view, None) if view else ("That task is already gone", None, None, None)
        moved = snooze(cur, chat_id, task_id, india_today() + timedelta(days=min(int(days), 365)))
        if place == "a":  # tapped on a heads-up
            return "Snoozed 😴" if moved else "That task is already gone", f"😴 Snoozed: {moved}" if moved else None, None, None
        popup = f"Snoozed 😴 {moved.splitlines()[-1]}" if moved else "That task is already gone"
        return popup, *place_view(cur, chat_id, place), None

    if action in ("morn", "alert"):
        if action == "morn":
            # Changing the hour shouldn't make a second message today.
            cur.execute("UPDATE users SET morning_hour = %s, last_morning = CASE WHEN morning_hour <= %s THEN %s ELSE last_morning END "
                        "WHERE chat_id = %s", (task_id if task_id in MORNING_HOURS else None, india_now().hour, india_today(), chat_id))
        else:
            cur.execute("UPDATE users SET alerts = %s WHERE chat_id = %s", (task_id == 1, chat_id))
        return "Saved ✅", *reminders_view(cur, chat_id), None

    if action == "edit":
        instructions = start_edit(cur, chat_id, task_id)
        if instructions is None:
            return "That task is already gone", None, None, None
        return "Editing ✏️", None, None, instructions

    if action == "done":
        done = finish_task(cur, chat_id, task_id)
        popup = f"Done ✅ {short(done[0])}" if done else "Already done"
        undo = done[2] if done else None
        if place == "a":  # tapped on a heads-up
            return popup, done_text(done) if done else None, [[undo]] if done else None, None
        # Tapped on the task list or the morning message: show it again, minus that task.
        return popup, *place_view(cur, chat_id, place, undo), None

    return "This button is old. Send /list again 🙂", None, None, None


def warn_if_sync_broke(chat_id):
    """If Google refused our saved sign-in (access removed, or expired), tell the owner once."""
    acct = g.get("gacct")
    if acct and acct.get("broken"):
        tg("sendMessage", chat_id=chat_id,
           text="⚠️ Google Calendar sync stopped: Google no longer accepts the sign-in. Send /connect to turn it back on.")


def is_private(chat):
    return chat.get("type", "private") == "private"


def display_name(chat, person):
    """Who a chat belongs to: the person, or the group's name."""
    return person.get("first_name") if is_private(chat) else chat.get("title")


def group_text(message, text):
    """In a group, only react to commands, mentions and replies to the bot. Returns the text for us, or None."""
    mention = f"@{BOT_USERNAME}"
    replied_to = (message.get("reply_to_message") or {}).get("from") or {}
    if mention.lower() in text.lower():
        text = re.sub(re.escape(mention), "", text, flags=re.IGNORECASE)  # "/add@techieharish_bot x" -> "/add x"
        return re.sub(r"[ \t]+", " ", text).strip() or "/help"
    if text.startswith("/") and "@" not in text.split()[0]:
        return text
    return text if replied_to.get("username") == BOT_USERNAME else None


def send_reply(chat, reply):
    """reply = "text" or ("text", inline_buttons)."""
    text, buttons = reply if isinstance(reply, tuple) else (reply, None)
    params = {"chat_id": chat["id"], "text": text, "link_preview_options": {"is_disabled": True}}
    if isinstance(text, Html):
        params["parse_mode"] = "HTML"
    # A message can only carry one keyboard. If there are no inline buttons, send the main
    # keyboard again so it's always there (not in groups, where it would bother everyone).
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    elif is_private(chat):
        params["reply_markup"] = MAIN_KEYBOARD
    tg("sendMessage", **params)


def on_message(message):
    chat = message["chat"]
    chat_id = chat["id"]
    text = (message.get("text") or message.get("caption") or "").strip()
    name = display_name(chat, message.get("from", {}))
    if not is_private(chat):
        text = group_text(message, text)
        if text is None:
            return
    if not text:
        return send_reply(chat, "I can only read text and voice notes 🙈 Add a caption with the task, like: chem record friday")

    with connect() as conn:
        cur = conn.cursor()
        editing_id = save_user(cur, chat_id, name)
        idea_id = ideas.take_editing(cur, chat_id)
        is_button = text.startswith("/") or text in [BTN_LIST, BTN_ADD, BTN_CAL, BTN_HELP]
        if idea_id is not None and editing_id is None and text == "/cancel":
            reply = "Okay, nothing changed 👍"
        elif idea_id is not None and editing_id is None and not is_button:
            reply = ideas.edit(cur, chat_id, idea_id, text)
        else:
            start_sync(cur, chat_id)
            reply = handle_message(cur, chat_id, text, editing_id, name)
        conn.commit()
    warn_if_sync_broke(chat_id)
    send_reply(chat, reply)


def download_voice(file_id):
    """Get a voice note's audio from Telegram. Returns bytes, or None if it failed."""
    r = tg("getFile", file_id=file_id)
    if r is None or not r.ok:
        return None
    try:
        path = r.json()["result"]["file_path"]
        audio = requests.get(f"https://api.telegram.org/file/bot{TOKEN}/{path}", timeout=20)
        audio.raise_for_status()
        return audio.content
    except Exception as e:
        # Not e itself: the link in it has the token.
        print("Voice download failed:", type(e).__name__)
        return None


def friend_voice(message, say):
    """A voice note from anyone but the owner is treated as if they had typed it."""
    chat_id = message["chat"]["id"]
    name = message.get("from", {}).get("first_name")
    if message["voice"].get("duration", 0) > FRIEND_VOICE_SECONDS:
        return say("That's a bit long for me 😅 Please keep it under a minute, one task at a time.")
    with connect() as conn:
        cur = conn.cursor()
        save_user(cur, chat_id, name)
        cur.execute("UPDATE users SET voice_count = CASE WHEN voice_day = %s THEN voice_count + 1 ELSE 1 END, voice_day = %s "
                    "WHERE chat_id = %s RETURNING voice_count", (india_today(), india_today(), chat_id))
        used = cur.fetchone()[0]
        conn.commit()
    if used > FRIEND_VOICES_PER_DAY:
        return say("That's all the voice notes I can do today 🙈 You can still type.")

    tg("sendChatAction", chat_id=chat_id, action="typing")
    audio = download_voice(message["voice"]["file_id"])
    try:
        text = stt.transcribe(audio, stt.STUDENT_WORDS)[0] if audio else ""
    except stt.NoProvider:
        text = ""
    text = text.strip(" .")[:500]
    if not text:
        return say("I couldn't make out any words 🤔 Try again, or type it.")
    with connect() as conn:
        cur = conn.cursor()
        reply = handle_message(cur, chat_id, text, save_user(cur, chat_id, name), name)
        conn.commit()
    reply, buttons = reply if isinstance(reply, tuple) else (reply, None)
    if isinstance(reply, Html):
        reply = re.sub(r"</?[bi]>", "", reply)  # this message is sent as plain text
    say(f"🎙 \"{text}\"\n\n{reply}", buttons)


def on_voice(message):
    """A voice note becomes a task (or, for the owner, an idea). The audio itself is never stored."""
    chat_id = message["chat"]["id"]
    message_id = message["message_id"]

    def say(text, buttons=None):
        markup = {"inline_keyboard": buttons} if buttons else MAIN_KEYBOARD
        tg("sendMessage", chat_id=chat_id, text=text, reply_markup=markup, link_preview_options={"is_disabled": True})

    if not is_private(message["chat"]):
        return None  # people talk to each other in groups, not to us
    if not is_owner(chat_id):
        return friend_voice(message, say)
    if message["voice"].get("duration", 0) > MAX_VOICE_SECONDS:
        return say("That's too long for me 😅 Please keep voice notes under 10 minutes.")

    with connect() as conn:
        if ideas.already_saved(conn.cursor(), chat_id, message_id):
            return None

    tg("sendChatAction", chat_id=chat_id, action="typing")
    audio = download_voice(message["voice"]["file_id"])
    if audio is None:
        return say("I couldn't download that voice note 😵 Please send it again.")
    try:
        text, provider = stt.transcribe(audio)
    except stt.NoProvider:
        return say("I couldn't turn that into text right now 😵 Your voice note is still in this chat, so forward it to me later.")
    print("Voice note turned into text by", provider)
    if not text:
        return say("I couldn't hear any words in that 🤔 Please try again.")
    text = text[:3500]  # Telegram messages can't be longer than 4096

    with connect() as conn:
        cur = conn.cursor()
        save_user(cur, chat_id, message.get("from", {}).get("first_name"))
        idea_id = ideas.add(cur, chat_id, message_id, text)
        conn.commit()
    if idea_id is not None:
        say(*ideas.view(idea_id, text))


def on_callback(cq):
    # The chat the button's message lives in. In a private chat this is the user.
    message = cq.get("message")
    chat_id = message["chat"]["id"] if message else cq["from"]["id"]
    data = cq.get("data", "")

    with connect() as conn:
        cur = conn.cursor()
        save_user(cur, chat_id, display_name(message["chat"] if message else {}, cq["from"]))
        start_sync(cur, chat_id)
        popup, new_text, buttons, new_message = handle_callback(cur, chat_id, data)
        conn.commit()
    warn_if_sync_broke(chat_id)

    # Always answer, or the button shows a loading spinner for a long time.
    tg("answerCallbackQuery", callback_query_id=cq["id"], **({"text": popup} if popup else {}))

    if new_text is not None and message:
        params = {"chat_id": chat_id, "message_id": message["message_id"], "text": new_text}
        if isinstance(new_text, Html):
            params["parse_mode"] = "HTML"
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        tg("editMessageText", **params)

    if new_message:
        send_reply(message["chat"] if message else {"id": chat_id}, new_message)


@app.route("/")
def home():
    return "Deadline Buddy is alive! 🤖"


# Google needs a privacy policy link before an app that uses Google sign-in can be published.
PRIVACY_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Deadline Buddy – Privacy</title>
<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem;line-height:1.6}</style>
</head><body>
<h1>Deadline Buddy – Privacy policy</h1>
<p>Deadline Buddy is a small personal Telegram bot that remembers tasks and deadlines.</p>
<h2>What it stores</h2>
<ul>
<li>Your Telegram chat id and first name, so your tasks stay yours.</li>
<li>The tasks you send it, with their dates and times.</li>
<li>A random secret for your private calendar link, if you ask for one.</li>
<li>For the owner only: a Google sign-in token used to keep one calendar named
"Deadline Buddy" in sync. The bot cannot see or change any other calendar.</li>
<li>Voice notes: the audio is sent to a speech-to-text service (Groq, ElevenLabs or Deepgram) to turn it
into words, and is not stored by the bot. Only the resulting text is saved, as a task or, for the owner, an idea.</li>
<li>Finished tasks, for up to a year, so a wrong tap can be undone.</li>
</ul>
<h2>What it does with it</h2>
<p>Only shows your tasks back to you, sends your reminders, and builds your calendar. A task is only shown to someone else if you share it,
or if you add it in a group.
Nothing is sold, shared, or used for ads.</p>
<h2>Deleting your data</h2>
<p>Send <code>/deleteme</code> to erase your tasks, history and settings. If you share a task, whoever opens the link
gets their own copy, which only they can delete. Google access can be removed at any time from your Google Account's
"Third-party connections" page.</p>
</body></html>"""


@app.route("/privacy")
def privacy():
    return Response(PRIVACY_PAGE, mimetype="text/html")


@app.route("/webhook", methods=["POST"])
def webhook():
    # Only checked once WEBHOOK_SECRET is set, so the bot keeps working while it's being set up.
    # compare_digest compares safely (it takes the same time whether the guess is close or not).
    if WEBHOOK_SECRET:
        sent = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(sent, WEBHOOK_SECRET):
            return "Not allowed", 401

    update = request.get_json(silent=True) or {}

    # If anything below crashes we still return "ok". Otherwise Telegram keeps
    # re-sending the same update forever and the bot looks dead.
    try:
        if "callback_query" in update:
            on_callback(update["callback_query"])
        elif "message" in update and "voice" in update["message"]:
            on_voice(update["message"])
        elif "message" in update and any(kind in update["message"] for kind in
                                         ("text", "caption", "photo", "document", "video", "audio", "sticker", "video_note")):
            on_message(update["message"])
    except Exception:
        print("Error handling update:", safe(traceback.format_exc()))
        chat = (update.get("message") or {}).get("chat") or {}
        if chat.get("id"):
            tg("sendMessage", chat_id=chat["id"], text="Oops, something went wrong 😵 Please try again.")
        elif "callback_query" in update:
            tg("answerCallbackQuery", callback_query_id=update["callback_query"]["id"], text="Oops, something went wrong 😵")

    if DRY_RUN:
        return jsonify(g.get("sent", []))
    return jsonify(g.answer) if g.get("answer") else "ok"


def small_page(title, text, status=200):
    html = (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, "
            f"initial-scale=1'><title>{title}</title><style>body{{font-family:system-ui,sans-serif;max-width:480px;"
            f"margin:3rem auto;padding:0 1rem;line-height:1.6}}</style></head><body><h1>{title}</h1><p>{text}</p></body></html>")
    return Response(html, status=status, mimetype="text/html")


@app.route("/oauth/callback")
def oauth_callback():
    """Google sends the owner's browser here after they press Allow (or Cancel)."""
    if request.args.get("error"):
        return small_page("Not connected", "Google sign-in was cancelled. Send /connect in Telegram to try again.", 400)
    state, code = request.args.get("state", ""), request.args.get("code", "")

    with connect() as conn:
        cur = conn.cursor()
        # The state must be one we made in the last 15 minutes, for the owner. Then it's used up.
        cur.execute("SELECT chat_id FROM google_accounts WHERE oauth_state = %s "
                    "AND oauth_state_at > now() - interval '15 minutes'", (state,))
        row = cur.fetchone()
        if not state or not code or row is None or not is_owner(row[0]):
            return small_page("Link expired", "This sign-in link is old or not valid. Send /connect in Telegram again.", 400)
        chat_id = row[0]
        cur.execute("UPDATE google_accounts SET oauth_state = NULL WHERE chat_id = %s", (chat_id,))
        conn.commit()

        tokens = gsync.exchange_code(code, OAUTH_REDIRECT)
        if not tokens or not tokens.get("refresh_token"):
            return small_page("Something went wrong", "Google didn't give the bot access. Send /connect and try again.", 500)
        if gsync.SCOPE not in tokens.get("scope", "").split():
            gsync.revoke(tokens["refresh_token"])
            return small_page("Calendar box not ticked",
                              "The bot needs the calendar permission. Send /connect again and tick the calendar box.", 400)
        try:
            with conn.transaction():
                count = gsync.finish_connect(cur, chat_id, tokens)
        except Exception:
            print("Finishing Google connect failed:", safe(traceback.format_exc()))
            count = None
        conn.commit()

    if count is None:
        tg("sendMessage", chat_id=chat_id, text="⚠️ Signed in, but I couldn't create the calendar. Try /connect again.")
        return small_page("Almost", "Signed in, but creating the calendar failed. Send /connect in Telegram to retry.", 500)
    tg("sendMessage", chat_id=chat_id, reply_markup=MAIN_KEYBOARD, text=(
        "✅ Google Calendar connected!\n\n"
        f"I made a calendar called \"Deadline Buddy\" and put {count} task(s) in it.\n"
        "• Add, edit or ✅ here → it changes in Google right away\n"
        "• Move, rename or delete an event there → I pick it up next time you message me\n"
        "• Timed tasks get a phone alert 30 minutes before\n\n"
        "Tip: remove the old 📅 link subscription from Google Calendar, or you'll see every task twice."))
    return small_page("Connected ✅", "Google Calendar is connected. You can close this tab and go back to Telegram.")


@app.route("/cal/<token>.ics")
def calendar_feed(token):
    # Google Calendar fetches this URL every few hours. The token is the only
    # "password", so an unknown token gets a plain 404.
    if len(token) > 64:
        return "Not found", 404
    with connect() as conn:
        cur = conn.cursor()
        cur.execute("SELECT chat_id FROM users WHERE cal_token = %s", (token,))
        user = cur.fetchone()
        if user is None:
            return "Not found", 404
        cur.execute(f"SELECT id, task, due, due_time FROM tasks WHERE chat_id = %s AND due IS NOT NULL AND done_at IS NULL {TASK_ORDER}", (user[0],))
        rows = cur.fetchall()

    return Response(
        make_ics(rows, datetime.now(timezone.utc)),
        mimetype="text/calendar",
        headers={"Cache-Control": "no-cache", "Content-Disposition": 'inline; filename="deadline-buddy.ics"'},
    )


@app.route("/ideas", methods=["GET", "POST"])
def ideas_for_laptop():
    """GET: ideas the laptop hasn't written to Obsidian yet. POST: it has now written these."""
    sent = request.headers.get("Authorization", "")
    if not IDEAS_TOKEN or not OWNER_CHAT_ID or not hmac.compare_digest(sent.encode(), f"Bearer {IDEAS_TOKEN}".encode()):
        return "Not allowed", 401
    owner = int(OWNER_CHAT_ID)
    with connect() as conn:
        cur = conn.cursor()
        if request.method == "GET":
            return jsonify(ideas.waiting(cur, owner))
        ideas.mark_synced(cur, owner, (request.get_json(silent=True) or {}).get("done", []))
        conn.commit()
    return "ok"


def morning_messages(cur, now):
    """Morning messages for everyone whose chosen hour has come. Returns [(chat_id, text, buttons), ...]."""
    today = now.date()
    # Mark first, send later: if something crashes, a missed message is better than ten copies.
    cur.execute("UPDATE users SET last_morning = %s WHERE morning_hour <= %s AND morning_hour > %s - 4 "
                "AND (last_morning IS NULL OR last_morning < %s) RETURNING chat_id", (today, now.hour, now.hour, today))
    messages = []
    for (chat_id,) in cur.fetchall():
        # Nobody needs to "finish" a birthday. Yesterday's move to next year by themselves.
        cur.execute("SELECT id, task, due, repeat FROM tasks WHERE chat_id = %s AND done_at IS NULL AND due < %s AND repeat LIKE 'yearly%%'",
                    (chat_id, today))
        for task_id, task, due, repeat in cur.fetchall():
            if rep.is_birthday(task):
                cur.execute("UPDATE tasks SET due = %s WHERE id = %s", (rep.next_after(repeat, today - timedelta(days=1), due), task_id))
                sync_task(cur, task_id)
        rows, extras = morning_rows(cur, chat_id, today), morning_extras(cur, chat_id, today)
        if rows:
            text, buttons = reminder_view(rows)
        elif extras:
            text, buttons = "Good morning! ☀️ Nothing due today or tomorrow.", None
        else:
            continue
        messages.append((chat_id, text + ("\n\n" + "\n".join(extras).strip() if extras else ""), buttons))
    return messages


HEADS_UP = timedelta(minutes=30)


def heads_ups(cur, now, exact):
    """"Coming up at 5 PM" messages for tasks with a time. Returns (messages, seconds_until_the_next_one).

    exact=True: something calls us every few minutes, so we can wait until 30 minutes before.
    exact=False: we only run about once an hour (Vercel's free plan), at an unknown minute. So we send
    anything that starts before the *end of the next hour*, because the next run could be too late."""
    this_hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    horizon = (this_hour + timedelta(hours=2, minutes=10)).astimezone(now.tzinfo).replace(tzinfo=None)
    zone, now = now.tzinfo, now.replace(tzinfo=None)
    cur.execute("SELECT t.id, t.chat_id, t.task, t.due, t.due_time, t.created_at FROM tasks t JOIN users u USING (chat_id) "
                "WHERE u.alerts AND t.done_at IS NULL AND t.due_time IS NOT NULL AND t.due BETWEEN %s AND %s "
                "AND t.alerted_for IS DISTINCT FROM (t.due + t.due_time) ORDER BY t.due, t.due_time",
                (now.date() - timedelta(days=1), now.date() + timedelta(days=1)))
    messages, waits = [], []
    for task_id, chat_id, task, due, due_time, created in cur.fetchall():
        start = datetime.combine(due, due_time)
        if start < now - timedelta(minutes=30):
            continue  # too late to be useful; the morning message shows it as overdue
        send_at = start - HEADS_UP
        if created.astimezone(zone).replace(tzinfo=None) > send_at:
            send_at = start  # saved less than 30 minutes before: ping when it starts
        if exact and send_at > now + timedelta(seconds=45):
            waits.append((send_at - now).total_seconds())
            continue
        if not exact and start > horizon:
            continue
        # Two runs at the same moment can't both win this update, so nobody is pinged twice.
        cur.execute("UPDATE tasks SET alerted_for = %s WHERE id = %s AND alerted_for IS DISTINCT FROM %s RETURNING id", (start, task_id, start))
        if cur.fetchone():
            minutes = round((start - now).total_seconds() / 60)
            soon = f" (in {minutes} min)" if 1 < minutes < 60 else ""
            messages.append((chat_id, f"⏰ {nice_time(due_time)}{soon}: {task}", [[
                {"text": "✅ Done", "callback_data": f"done:{task_id}:a"},
                {"text": "😴 Snooze", "callback_data": f"snz:{task_id}:a"}]]))
    return messages, min(waits, default=None)


@app.route("/cron/tick")
@app.route("/cron/daily")  # the old address
def tick():
    """Runs every hour (vercel.json), and every few minutes with ?exact=1 if the GitHub timer is set up."""
    secret = os.getenv("CRON_SECRET")
    if not secret or not hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {secret}".encode()):
        return "Not allowed", 401
    exact = request.args.get("exact") == "1"
    now = datetime.now(ZoneInfo("Asia/Kolkata"))

    with connect() as conn:
        cur = conn.cursor()
        # GitHub often skips its runs for hours, so the hourly run never leaves a heads-up to it.
        # The exact runs only catch what was added after the last hourly run.
        if exact:
            cur.execute("INSERT INTO bot_state VALUES ('exact_timer', now()) ON CONFLICT (key) DO UPDATE SET at = now()")
        else:
            cur.execute("DELETE FROM tasks WHERE done_at < now() - interval '1 year'")
        if OWNER_CHAT_ID:
            # Catch up with Google first (so reminders are right), and retry anything that failed to push.
            start_sync(cur, int(OWNER_CHAT_ID))
            if g.get("gacct"):
                google_safely(cur, "catch-up push", gsync.push_unsynced, g.gacct)
            conn.commit()
        messages = morning_messages(cur, now)
        pings, next_in = heads_ups(cur, now, exact)
        conn.commit()

    for chat_id, text, buttons in messages + pings:
        tg("sendMessage", chat_id=chat_id, text=text, **({"reply_markup": {"inline_keyboard": buttons}} if buttons else {}))
    if DRY_RUN:
        return jsonify(g.get("sent", []))
    # The GitHub timer uses next_in to wake up at the right minute. No names or tasks here: its logs are public.
    return jsonify(sent=len(messages) + len(pings), next_in=next_in and round(next_in))
