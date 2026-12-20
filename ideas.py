"""Voice ideas (owner only): saved in the database, then collected by the owner's laptop for Obsidian.

Each change bumps `version`. The laptop says which version it has written, so a change
made while it was busy is never missed.
"""


def create_table(cur):
    cur.execute("CREATE TABLE IF NOT EXISTS ideas (id SERIAL PRIMARY KEY, chat_id BIGINT NOT NULL, "
                "message_id BIGINT NOT NULL, text TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
                "deleted BOOLEAN NOT NULL DEFAULT false, version INTEGER NOT NULL DEFAULT 1, "
                "synced_version INTEGER NOT NULL DEFAULT 0, UNIQUE (chat_id, message_id))")
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS editing_idea_id INTEGER")


def view(idea_id, text, title="📝 Idea saved:"):
    return f"{title}\n\n{text}", [[
        {"text": "⏳ Make it a task", "callback_data": f"itask:{idea_id}"},
        {"text": "✏️ Edit", "callback_data": f"iedit:{idea_id}"},
        {"text": "🗑 Delete", "callback_data": f"idel:{idea_id}"},
    ]]


def add(cur, chat_id, message_id, text):
    """Save an idea. Returns its id, or None if this voice note was already saved
    (Telegram sends an update again when we're slow to answer)."""
    cur.execute("INSERT INTO ideas (chat_id, message_id, text) VALUES (%s, %s, %s) "
                "ON CONFLICT (chat_id, message_id) DO NOTHING RETURNING id", (chat_id, message_id, text))
    row = cur.fetchone()
    return row[0] if row else None


def already_saved(cur, chat_id, message_id):
    cur.execute("SELECT 1 FROM ideas WHERE chat_id = %s AND message_id = %s", (chat_id, message_id))
    return cur.fetchone() is not None


def get(cur, chat_id, idea_id):
    cur.execute("SELECT text FROM ideas WHERE id = %s AND chat_id = %s AND NOT deleted", (idea_id, chat_id))
    row = cur.fetchone()
    return row[0] if row else None


def delete(cur, chat_id, idea_id):
    """Marks it deleted (so the laptop can remove its note too). Returns the text, or None."""
    cur.execute("UPDATE ideas SET deleted = true, version = version + 1 "
                "WHERE id = %s AND chat_id = %s AND NOT deleted RETURNING text", (idea_id, chat_id))
    row = cur.fetchone()
    return row[0] if row else None


def start_edit(cur, chat_id, idea_id):
    text = get(cur, chat_id, idea_id)
    if text is None:
        return None
    # Only one thing can be edited at a time.
    cur.execute("UPDATE users SET editing_idea_id = %s, editing_task_id = NULL WHERE chat_id = %s", (idea_id, chat_id))
    return f"✏️ Send me the corrected idea, or /cancel to keep it.\n\nNow it says:\n{text}"


def take_editing(cur, chat_id):
    """Which idea is being edited (or None). Forgets it, because editing lasts one message."""
    cur.execute("SELECT editing_idea_id FROM users WHERE chat_id = %s", (chat_id,))
    row = cur.fetchone()
    if row and row[0] is not None:
        cur.execute("UPDATE users SET editing_idea_id = NULL WHERE chat_id = %s", (chat_id,))
        return row[0]
    return None


def edit(cur, chat_id, idea_id, text):
    cur.execute("UPDATE ideas SET text = %s, version = version + 1 "
                "WHERE id = %s AND chat_id = %s AND NOT deleted RETURNING id", (text, idea_id, chat_id))
    if cur.fetchone() is None:
        return "That idea is already gone 🤔"
    return view(idea_id, text, "📝 Idea updated:")


def waiting(cur, chat_id):
    """Ideas the laptop hasn't written yet."""
    cur.execute("SELECT id, text, created_at, deleted, version FROM ideas "
                "WHERE chat_id = %s AND version > synced_version ORDER BY id LIMIT 200", (chat_id,))
    return [{"id": i, "text": t, "created_at": c.isoformat(), "deleted": d, "version": v}
            for i, t, c, d, v in cur.fetchall()]


def mark_synced(cur, chat_id, done):
    for item in done:
        cur.execute("UPDATE ideas SET synced_version = GREATEST(synced_version, %s) WHERE id = %s AND chat_id = %s",
                    (int(item["version"]), int(item["id"]), chat_id))
