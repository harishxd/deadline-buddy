# Deadline Buddy ⏳

A Telegram bot that remembers your assignments, tests and deadlines.
Open it in Telegram, then just type what you need to do.

## What it does

You only ever type to it. There is nothing to sign up for or connect.

- **Save something in plain English.** `chem record friday`, `call mom tomorrow 5pm`,
  `check oven in 30 mins`, `I have chemistry test tomorrow`. The bot finds the date and time and
  removes them from the name. Small typos are fine (`arpil 9th`, `wendesday`), and normal numbers
  like `chapter 5 notes` are left alone. Several lines = several tasks.
- **Voice notes and photo captions** work too.
- **Repeats.** `gym every mon wed fri`, `pay rent every 5th`, `haircut every 3 weeks`. Finishing one
  moves it to its next date.
- **Birthdays** stay out of the task list. They repeat every year, get one line on the day, and live in `/birthdays`.
- **Ask it.** `what's due this week?`, `any tests next week?`, `when is chem test?`,
  `what did I finish?`.
- **Finish it.** Tap ✅, or type `done chem record`. Every finish and save has ↩️ Undo.
- **A plain 1, 2, 3 list.** 📋 My tasks has one row per task: ✅ finishes it, ✏️ opens its menu
  (Done, Snooze, Edit, Delete, Share). Ten tasks per page.
- **Snooze.** 😴 moves a task to tomorrow, in 3 days or next week. Or type `snooze chem record to monday`.
- **Help.** ❓ Help lists every feature, with a page of examples for each.
- **Share a task.** 📤 sends a link; whoever opens it gets their own copy and their own reminders.
- **Class groups.** Add the bot to a group and use `/add lab record friday` and `/list` there. The group
  gets one shared list. The bot ignores normal chat.
- **Reminders.** A morning message (5:30 AM IST by default) with what's overdue, due today and due
  tomorrow, tests that are 3 or 7 days away, and on Sundays the tasks with no date. Tasks with a time also
  get a heads-up before they start. Change or stop both with `/reminders`.
- **Google Calendar.** `/calendar` gives you a private link to subscribe to.
- **Private.** Every query filters by your chat id. `/deleteme` erases everything.

Owner only: two-way Google Calendar sync (`/connect`, `/sync`, `/disconnect`), and voice notes are saved as
ideas that the owner's laptop collects into Obsidian. The sync uses the `calendar.app.created` scope, so the
bot can't see any other calendar.

Other commands: `/add`, `/list`, `/edit <n>`, `/done <n>`, `/snooze <n>`, `/birthdays`, `/doneall`, `/calendar reset`, `/cancel`, `/help`.

## How it works

```
Telegram ──webhook──▶ Vercel (Flask, app.py) ──▶ Neon Postgres
Google Calendar ──GET /cal/<token>.ics──▶ Vercel
Vercel cron (every hour) ──GET /cron/tick──▶ Vercel ──▶ Telegram
```

| File | What's in it |
|---|---|
| `app.py` | The Flask app: webhook, buttons, commands, calendar feed, reminders |
| `dates.py` | Finds a date and time inside a sentence (`extract_when`) |
| `repeat.py` | Repeating tasks and birthdays: finds "every monday", works out the next date |
| `asking.py` | Tells a question ("what's due tomorrow?") apart from a new task |
| `icsfeed.py` | Builds the `.ics` calendar text (`make_ics`) |
| `gsync.py` | Owner's two-way Google Calendar sync (OAuth sign-in, push, pull) |
| `stt.py` | Speech to text, with backup providers |
| `ideas.py` | Voice ideas: save, edit, delete, and hand over to the laptop |
| `test_gsync.py` | Tests for the Google event conversion and sign-in link |
| `test_dates.py` | Example sentences for the date and time finder |
| `test_understanding.py` | Tests for typos, repeats, birthdays and questions |
| `test_bot.py` | Talks to the whole bot like Telegram does, on a throwaway database |
| `test_ics.py` | Checks the calendar feed is valid, using the `icalendar` package |
| `fake_telegram.py` | Pretends to be Telegram for local testing |
| `vercel.json` | The hourly cron jobs (the free plan allows each job once a day, so there are 24) |
| `.github/workflows/exact-timer.yml` | Optional: precise heads-ups, see below |

Database tables:

- `tasks(id, chat_id, task, due, due_time, repeat, done_at, created_at, alerted_for, share_token, gcal_event_id)`
- `users(chat_id, first_name, created_at, cal_token, editing_task_id, morning_hour, last_morning, alerts, voice_day, voice_count)`
- `bot_state(key, at)`: when the exact timer last called
- `google_accounts(chat_id, refresh_token, access_token, access_expires, calendar_id, sync_token, oauth_state, oauth_state_at)`

Tables are created automatically (`CREATE TABLE IF NOT EXISTS`) the first time the
app connects.

## Running it locally (Windows PowerShell)

`.env` needs `BOT_TOKEN`, `DATABASE_URL` and `CRON_SECRET` (never commit it).

```powershell
pip install -r requirements.txt -r requirements-dev.txt
python test_dates.py
python test_ics.py
python test_gsync.py

# Terminal 1: start the bot. DRY_RUN=1 means it won't really message Telegram.
$env:DRY_RUN="1"; flask --app app run

# Terminal 2: pretend to be Telegram
python fake_telegram.py "chem record friday"
python fake_telegram.py "📋 My tasks"
python fake_telegram.py --tap done:12
```

The local bot uses the real database, but `fake_telegram.py` uses a fake chat id
(999000001), so your tests never mix with real users' tasks.

To run every test, including the ones that need a database (use an empty one, it gets wiped):

```
TEST_DATABASE_URL=postgresql://... python -m pytest
```

## Precise heads-ups (optional)

Vercel's free plan runs the bot about once an hour, so a heads-up comes somewhere between 10 minutes and
2 hours before a task. GitHub can call the bot in between, which catches tasks added after the last hourly
run: `gh secret set CRON_SECRET` with the same value as in Vercel. GitHub often skips these runs for hours, so
the hourly run never relies on them.

## Deploying

`git push` to `main`. Vercel deploys automatically.
Environment variables in Vercel: `BOT_TOKEN`, `DATABASE_URL`, `CRON_SECRET`,
`WEBHOOK_SECRET` (optional: `BASE_URL`, defaults to `https://deadline-buddy-one.vercel.app`).

For the owner's Google sync: `OWNER_CHAT_ID` (the owner's Telegram chat id),
`GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` (a Google Cloud OAuth "Web application"
client with redirect URI `https://deadline-buddy-one.vercel.app/oauth/callback`).

`WEBHOOK_SECRET` must be the same in `.env`, in Vercel, and in Telegram's webhook
settings (`setWebhook` with `secret_token`). If you ever change it, update Vercel and
redeploy first, then call `setWebhook` again.
