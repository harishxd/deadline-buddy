"""Talks to the whole bot like Telegram does, with a throwaway database.

    TEST_DATABASE_URL=postgresql://... python -m pytest test_bot.py

It never uses DATABASE_URL (the real one), and with DRY_RUN nothing is sent to Telegram.
"""
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pytest

if not os.getenv("TEST_DATABASE_URL"):
    pytest.skip("set TEST_DATABASE_URL to a throwaway Postgres", allow_module_level=True)
os.environ.update(DATABASE_URL=os.environ["TEST_DATABASE_URL"], DRY_RUN="1", BOT_TOKEN="test", CRON_SECRET="cron",
                  WEBHOOK_SECRET="hook", OWNER_CHAT_ID="1", GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="")
import app as bot  # noqa: E402

INDIA = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 27, 14, 10, tzinfo=INDIA)  # a Sunday afternoon
client = bot.app.test_client()


class Clock(datetime):
    current = NOW

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(bot, "datetime", Clock)
    Clock.current = NOW
    with bot.connect() as conn:
        conn.execute("TRUNCATE tasks, users, ideas, google_accounts, bot_state")


def sql(query, *args):
    with bot.connect() as conn:
        return conn.execute(query, args).fetchall()


def post(update):
    r = client.post("/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "hook"})
    assert r.status_code == 200
    calls = r.get_json()
    assert not any("Oops" in str(c.get("text")) for c in calls), calls
    for c in calls:  # Telegram's own limits
        assert len(c.get("text") or "") <= 4096
        for row in (c.get("reply_markup") or {}).get("inline_keyboard", []):
            assert 1 <= len(row) <= 8
            for b in row:
                assert len(b.get("callback_data", "").encode()) <= 64
    return calls


def say(text, who=5, chat=None, **extra):
    calls = post({"message": {"message_id": 1, "text": text, "from": {"id": who, "first_name": "Asha"},
                              "chat": chat or {"id": who, "type": "private"}, **extra}})
    return calls[-1] if calls else None


def tap(data, who=5):
    calls = post({"callback_query": {"id": "x", "data": data, "from": {"id": who, "first_name": "Asha"},
                                     "message": {"message_id": 1, "chat": {"id": who, "type": "private"}}}})
    return calls[0].get("text"), (calls[1]["text"] if len(calls) > 1 else None), calls[-1]


def buttons(call):
    return [b for row in call["reply_markup"]["inline_keyboard"] for b in row]


def button(call, label):
    return next(b for b in buttons(call) if label in b["text"])


def cron(at, exact=False):
    Clock.current = at
    r = client.get("/cron/tick" + ("?exact=1" if exact else ""), headers={"Authorization": "Bearer cron"})
    assert r.status_code == 200
    return r.get_json()


def test_add_finish_and_undo():
    r = say("chem record tomorrow")
    assert "Saved ✅ chem record" in r["text"] and "28 Dec" in r["text"]
    assert "already have" in say("Chem record tomorrow")["text"]
    popup, text, call = tap(button(say("/list"), "chem record")["callback_data"])
    assert "Done" in popup and "Nothing left" in text
    popup, text, _ = tap(button(call, "Undo")["callback_data"])
    assert "Back on your list" in popup and "chem record" in text
    assert tap(button(call, "Undo")["callback_data"])[0] == "Too late to undo that"


def test_nobody_can_touch_others_tasks():
    say("secret plan tomorrow")
    task_id = sql("SELECT id FROM tasks")[0][0]
    for action in ("done", "undo", "del", "delyes", "snz", "edit", "open", "tmrw", "adone", "atmrw", "rdone", "rtmrw"):
        assert "secret" not in str(tap(f"{action}:{task_id}", who=6))
    tap(f"undone:{task_id}:20200101", who=6)
    assert sql("SELECT task, due::text, done_at FROM tasks") == [("secret plan", "2026-12-28", None)]


def test_repeating_task_moves_on():
    assert "every Mon" in say("gym every monday 6am")["text"]
    task_id = sql("SELECT id FROM tasks")[0][0]
    _, text, call = tap(f"done:{task_id}")
    assert "4 Jan" in nice(text)
    tap(button(call, "Undo")["callback_data"])
    assert sql("SELECT due::text FROM tasks") == [("2026-12-28",)]
    say("/edit 1")
    assert "🔁" not in say("no repeat")["text"]
    assert sql("SELECT repeat, due::text FROM tasks") == [(None, "2026-12-28")]


def nice(text):
    return re.sub(r"\b0(\d)", r"\1", text)


def test_birthdays_are_never_in_the_task_list():
    for line in ("Riya bday 12 march", "Kiran Bday 14 august", "Sam P Bday Arpil 9th", "Ravi bday tomorrow"):
        assert "/birthdays" in say(line)["text"]
    say("lab record tomorrow")
    assert sql("SELECT count(*) FROM tasks WHERE repeat LIKE 'yearly%%'")[0][0] == 4
    for question in ("📋 My tasks", "what's due this week?", "tomorrow"):
        r = say(question)
        assert "1. lab record" in r["text"] and "bday" not in str(r).lower() and "🎂" not in r["text"]
    r = say("/birthdays")
    assert "Kiran" in r["text"] and "Sam P" in r["text"] and "lab record" not in r["text"]
    assert "Riya" in say("when is riya bday?")["text"]
    # Editing, deleting and going back work from there, and there's no Done or Snooze.
    kiran = sql("SELECT id FROM tasks WHERE task LIKE 'Kiran%%'")[0][0]
    _, _, card = tap(f"open:{kiran}:b")
    assert [b["text"] for b in buttons(card)] == ["✏️ Edit", "🗑 Delete", "⬅️ Back"]
    tap(button(card, "Edit")["callback_data"])
    assert "15 Aug" in say("15 august")["text"]
    assert sql("SELECT repeat FROM tasks WHERE id = %s", kiran) == [("yearly:8-15",)]
    assert "Birthdays" in tap(f"delyes:{kiran}:b")[1]
    say("/doneall yes")
    assert sql("SELECT count(*) FROM tasks")[0][0] == 3  # clearing the tasks keeps the birthdays


def test_list_looks_like_1_2_3():
    say("robotics expo 31 dec\nbuy pens\nlab record today")
    r = say("📋 My tasks")
    assert "1. lab record — 🔥 Today\n2. robotics expo — Thu, 31 Dec\n3. buy pens" in r["text"]
    rows = r["reply_markup"]["inline_keyboard"]
    assert [[b["text"] for b in row] for row in rows] == [
        ["✅ 1. lab record", "✏️"], ["✅ 2. robotics expo", "✏️"], ["✅ 3. buy pens", "✏️"]]


def test_snooze_from_everywhere():
    say("lab record today\nchem viva 5 jan 10am")
    lab = sql("SELECT id FROM tasks WHERE task = 'lab record'")[0][0]
    _, _, card = tap(button(say("/list"), "✏️")["callback_data"])
    _, text, menu = tap(button(card, "Snooze")["callback_data"])
    assert "lab record" in text and [b["text"] for b in buttons(menu)] == [
        "Tomorrow (Mon)", "In 3 days (Wed)", "Next week (Sun)", "⬅️ Back"]
    popup, text, _ = tap(button(menu, "In 3 days")["callback_data"])
    assert "Snoozed" in popup and "1. lab record — Wed, 30 Dec" in text
    assert "2 Jan" in say("snooze lab record to 2 jan")["text"]
    assert "Snooze: chem viva" in say("/snooze 2")["text"]
    assert "Snooze: chem viva" in say("snooze viva")["text"]
    assert "couldn't find" in say("snooze unknown thing")["text"]
    assert sql("SELECT count(*) FROM tasks")[0][0] == 2
    assert "28 Dec" in tap(f"atmrw:{lab}")[1]  # a button on an old message
    assert "Good morning" in tap(f"rtmrw:{lab}")[1]


def test_delete_asks_first():
    say("lab record today")
    lab = sql("SELECT id FROM tasks")[0][0]
    _, text, ask = tap(f"del:{lab}:0")
    assert "Delete this?" in text and sql("SELECT count(*) FROM tasks")[0][0] == 1
    assert "lab record" in tap(button(ask, "No")["callback_data"])[1]
    assert "Nothing left" in tap(button(ask, "Yes")["callback_data"])[1]
    assert sql("SELECT count(*) FROM tasks")[0][0] == 0


def test_help_explains_every_feature():
    r = say("❓ Help")
    assert r["parse_mode"] == "HTML" and say("help?")["text"] == r["text"]
    pages = [tap(b["callback_data"]) for b in buttons(r)]
    everything = r["text"] + "".join(text for _, text, _ in pages)
    assert len(pages) == len(bot.HELP_PAGES)
    for word in ("Snooze", "/reminders", "/calendar", "/birthdays", "/deleteme", "/doneall", "Undo", "Share", "every monday",
                 "Voice", "what did I finish", "what's due this week", "group", "no repeat"):
        assert word in everything, word
    assert "{" not in everything and "/connect" not in everything and "Obsidian" not in everything
    for _, text, call in pages:
        assert call["parse_mode"] == "HTML"
        assert text.count("<b>") == text.count("</b>") and text.count("<i>") == text.count("</i>")
        assert "What I can do" in tap(button(call, "All help")["callback_data"])[1]
    assert "/connect" in tap(f"help:{len(pages)}", who=1)[1]
    assert sql("SELECT count(*) FROM tasks")[0][0] == 0


def test_spending_notes_have_no_deadline():
    for note in ("Yesterday 40 for tea, today morning 90 bus and evening 60 snacks", "spent 90 on bus today"):
        say(note)
        assert sql("SELECT task, due FROM tasks ORDER BY id DESC LIMIT 1") == [(note, None)]
    assert "28 Dec" in say("fees to be paid tomorrow")["text"]


def test_keep_as_it_is():
    say("lab record friday")
    lab = sql("SELECT id FROM tasks")[0][0]
    _, _, call = tap(f"edit:{lab}")
    assert "nothing changed" in tap(button(call, "Keep")["callback_data"])[1]
    assert "Saved" in say("buy pens")["text"]


def test_questions_do_not_become_tasks():
    say("physics test friday")
    say("submit form tomorrow")
    assert "submit form" in say("what's due tomorrow?")["text"]
    assert "physics" in say("any tests next week?")["text"]
    assert "physics test" in say("when is physics test")["text"]
    assert "don't have anything" in say("when is the trip?")["text"]
    assert sql("SELECT count(*) FROM tasks")[0][0] == 2
    say("find charger")
    assert sql("SELECT count(*) FROM tasks")[0][0] == 3


def test_typing_done():
    say("chem record\nchem viva\nphysics notes")
    assert "Which one" in say("done chem")["text"]
    assert "✅ Done: physics notes" in say("done with physics")["text"]
    assert "Saved" in say("completed form submission friday")["text"]
    assert "physics notes" in say("what did I finish?")["text"]


def test_card_share_and_copy():
    say("physics test 5 jan 10am")
    task_id = sql("SELECT id FROM tasks")[0][0]
    _, text, call = tap(f"open:{task_id}")
    assert "physics test" in text
    token = sql("SELECT share_token FROM tasks")[0][0]
    assert token in button(call, "Share")["url"]
    assert "from Asha" in say(f"/start s_{token}", who=9)["text"]
    assert "your own" in say(f"/start s_{token}")["text"]
    assert "isn't there" in say("/start s_wrong", who=9)["text"]
    assert sql("SELECT chat_id, due_time::text FROM tasks ORDER BY id") == [(5, "10:00:00"), (9, "10:00:00")]
    assert "Snoozed" in tap(f"tmrw:{task_id}")[0]
    assert "Deleted" in tap(f"delyes:{task_id}:0")[0]


def test_group():
    group = {"id": -100, "type": "supergroup", "title": "CSE A"}
    assert say("hello everyone", chat=group) is None
    assert say("/list@otherbot", chat=group) is None
    r = say("/add@techieharish_bot lab record friday", chat=group)
    assert "Saved" in r["text"] and "keyboard" not in r["reply_markup"]
    assert "Saved" in say("@techieharish_bot viva monday", chat=group)["text"]
    assert "lab record" in say("/list", chat=group)["text"]
    assert "keyboard" not in say("/help", chat=group)["reply_markup"]
    assert sql("SELECT first_name FROM users") == [("CSE A",)]


def test_reply_travels_in_the_webhook_answer(monkeypatch):
    """Without DRY_RUN: the last message is returned to Telegram, everything before it is sent normally."""
    sent = []

    class Ok:
        ok = True
    monkeypatch.setattr(bot, "DRY_RUN", False)
    monkeypatch.setattr(bot.telegram, "post", lambda url, json, timeout: sent.append((url.split("/")[-1], json)) or Ok())

    def hook(update):
        return client.post("/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "hook"})
    chat = {"id": 5, "type": "private"}
    r = hook({"message": {"message_id": 1, "text": "chem record friday", "chat": chat, "from": {"id": 5}}}).get_json()
    assert r["method"] == "sendMessage" and "Saved" in r["text"] and not sent
    r = hook({"callback_query": {"id": "x", "data": "back:0", "from": {"id": 5}, "message": {"message_id": 1, "chat": chat}}}).get_json()
    assert r["method"] == "editMessageText" and [m for m, _ in sent] == ["answerCallbackQuery"]
    assert hook({"poll": {}}).data == b"ok"


def test_photo_messages():
    chat = {"id": 5, "type": "private"}
    r = post({"message": {"message_id": 1, "photo": [{}], "caption": "assignment 2 friday", "chat": chat, "from": {"id": 5}}})
    assert "Saved ✅ assignment 2" in r[-1]["text"]
    r = post({"message": {"message_id": 1, "photo": [{}], "chat": chat, "from": {"id": 5}}})
    assert "caption" in r[-1]["text"]


def test_voice_from_a_friend(monkeypatch):
    monkeypatch.setattr(bot, "download_voice", lambda file_id: b"audio")
    monkeypatch.setattr(bot.stt, "transcribe", lambda audio, words=None: ("Chemistry test tomorrow.", "Fake"))
    voice = {"message": {"message_id": 7, "voice": {"file_id": "f", "duration": 4}, "chat": {"id": 5, "type": "private"},
                         "from": {"id": 5, "first_name": "Asha"}}}
    assert "Saved ✅ Chemistry test" in post(voice)[-1]["text"]
    for _ in range(19):
        post(voice)
    assert "today" in post(voice)[-1]["text"]
    voice["message"]["chat"]["id"] = 1  # the owner still gets ideas
    assert "Idea saved" in post(voice)[-1]["text"]


def test_morning():
    say("submit form tomorrow")
    say("maths exam 31 dec")
    say("buy pens")
    say("nothing much 20 jan", who=6)
    day = NOW.replace(hour=5, minute=50) + timedelta(days=1)
    sent = cron(day)
    assert [c["chat_id"] for c in sent] == [5]
    assert "1. submit form — 🔥 Today" in sent[0]["text"] and "In 3 days: maths exam" in sent[0]["text"]
    assert cron(day + timedelta(hours=1)) == []  # only once a day
    task_id = sql("SELECT id FROM tasks WHERE task = 'submit form'")[0][0]
    _, text, call = tap(f"rdone:{task_id}")
    assert "All done" in text and button(call, "Undo")
    # Sunday: tasks without a date get a mention too.
    assert "buy pens" in cron(day + timedelta(days=6))[0]["text"]


def test_morning_hour_can_change():
    say("submit form 28 dec")
    say("/reminders")
    assert "8:00 AM" in tap("morn:8")[1]
    day = NOW + timedelta(days=1)
    assert cron(day.replace(hour=5)) == []
    assert len(cron(day.replace(hour=8))) == 1
    assert "OFF" in tap("morn:0")[1]
    assert cron((day + timedelta(days=1)).replace(hour=8)) == []


def test_passed_birthday_moves_to_next_year():
    say("Ravi bday 28 dec")
    assert "Ravi" in cron((NOW + timedelta(days=1)).replace(hour=5))[0]["text"]
    assert cron((NOW + timedelta(days=2)).replace(hour=5)) == []
    assert sql("SELECT due::text FROM tasks") == [("2027-12-28",)]


def test_every_timed_task_gets_exactly_one_hourly_heads_up():
    """Vercel runs us once an hour at an unknown minute. Whatever the minutes are, each task is
    announced once, before it starts, unless it was added too late."""
    import random
    random.seed(4)
    for _ in range(6):
        with bot.connect() as conn:
            conn.execute("TRUNCATE tasks, users")
        Clock.current = NOW
        say("call mom tomorrow 5:10pm")
        got = []
        for hour in range(8, 14):  # UTC hours = 1:30 PM to 7:29 PM in India
            at = datetime(2026, 12, 28, hour, random.randint(0, 59), tzinfo=ZoneInfo("UTC")).astimezone(INDIA)
            got += [(at, c) for c in cron(at) if c["text"].startswith("⏰")]
        assert len(got) == 1
        assert timedelta(0) < datetime(2026, 12, 28, 17, 10, tzinfo=INDIA) - got[0][0] < timedelta(hours=2, minutes=15)


def test_exact_heads_up_and_snooze():
    say("call mom 5pm")
    assert cron(NOW, exact=True) == []
    sent = cron(NOW.replace(hour=16, minute=30), exact=True)
    assert "5:00 PM (in 30 min): call mom" in sent[0]["text"]
    assert cron(NOW.replace(hour=16, minute=45), exact=True) == []
    _, _, menu = tap(button(sent[0], "Snooze")["callback_data"])
    assert "😴 Snoozed: call mom\n📅 Mon, 28 Dec, 5:00 PM" in tap(button(menu, "Tomorrow")["callback_data"])[1]
    assert len(cron(NOW.replace(hour=16, minute=30) + timedelta(days=1), exact=True)) == 1


def test_hourly_run_does_not_wait_for_the_exact_timer():
    """GitHub skips its timer for hours at a time. A heads-up must still come."""
    say("call mom 5pm")
    assert cron(NOW, exact=True) == []
    assert "call mom" in cron(NOW.replace(hour=15, minute=35))[0]["text"]
    assert cron(NOW.replace(hour=16, minute=30), exact=True) == []  # and only once


def test_heads_up_can_be_turned_off():
    say("call mom 5pm")
    tap("alert:0")
    assert cron(NOW.replace(hour=16, minute=30), exact=True) == []


def test_cron_and_webhook_need_their_passwords():
    assert client.get("/cron/tick").status_code == 401
    assert client.post("/webhook", json={}).status_code == 401


def test_delete_me():
    say("chem record friday")
    say("other person", who=6)
    say("/deleteme")
    assert sql("SELECT count(*) FROM tasks")[0][0] == 2
    say("/deleteme yes")
    assert sql("SELECT chat_id FROM tasks") == [(6,)] and sql("SELECT chat_id FROM users") == [(6,)]


def test_calendar_feed_hides_finished():
    say("chem record friday\nphysics test 5 jan")
    link = re.search(r"/cal/\S+\.ics", say("/calendar")["text"])[0]
    say("done chem")
    feed = client.get(link).get_data(as_text=True)
    assert "physics test" in feed and "chem" not in feed


def test_long_list_fits():
    for start in range(0, 100, 20):
        say("\n".join(f"task number {i} with quite a long name to fill the message {i}" for i in range(start, start + 20)))
    r = say("/list")
    assert "(1–10 of 100)" in r["text"] and len(buttons(r)) == 21
    _, text, second = tap(button(r, "Next")["callback_data"])
    assert "11. task number 10" in text and button(second, "Previous")
    _, text, _ = tap(button(second, "✅ 11.")["callback_data"])
    assert "(11–20 of 99)" in text  # stays on the same page


def test_owner_google_sync(monkeypatch):
    """Fake Google: remember the calls and check that finishing, undoing and deleting reach the calendar."""
    calls = []

    class Reply:
        def __init__(self, data=None):
            self.ok, self.status_code, self.data = True, 200, data or {}

        def json(self):
            return self.data
    events = {"items": [], "nextSyncToken": "t"}

    def google(cur, acct, method, path, **kw):
        calls.append(method)
        return Reply(events if method == "GET" else None)
    monkeypatch.setattr(bot.gsync, "google", google)
    with bot.connect() as conn:
        conn.execute("INSERT INTO google_accounts (chat_id, refresh_token, calendar_id) VALUES (1, 'r', 'c')")
    say("chem record friday", who=1)
    say("pay rent every 5th", who=1)
    chem, rent = [r[0] for r in sql("SELECT id FROM tasks ORDER BY id")]
    assert sql("SELECT gcal_event_id FROM tasks WHERE id = %s", chem) == [(f"dbtask{chem}",)]
    calls.clear()
    _, _, call = tap(f"done:{chem}", who=1)
    assert "DELETE" in calls
    calls.clear()
    tap(button(call, "Undo")["callback_data"], who=1)
    assert "POST" in calls and sql("SELECT done_at FROM tasks WHERE id = %s", chem) == [(None,)]
    calls.clear()
    tap(f"done:{rent}", who=1)
    assert "PUT" in calls and "DELETE" not in calls
    # Deleted inside Google Calendar = done here.
    events["items"] = [{"id": f"dbtask{chem}", "status": "cancelled"}]
    assert "chem" not in say("/list", who=1)["text"]
    assert sql("SELECT count(*) FROM tasks WHERE done_at IS NOT NULL")[0][0] == 1
