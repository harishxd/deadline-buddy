"""Tell a question ("what's due tomorrow?") apart from a new task ("submit lab tomorrow").

Careful by design: a sentence only counts as a question about dates if EVERY word is in a small list.
One unknown word and it's saved as a task, because losing a task is worse than missing a question.
"""
import re
from datetime import timedelta
from dates import WEEKDAYS, fix_typos

STARTERS = {"what", "whats", "what's", "which", "show", "any", "anything", "do", "list", "how", "my", "is"}
WHEN_WORDS = {"today", "tomorrow", "tonight", "this", "next", "week", "month", "weekend"} | set(WEEKDAYS)
KINDS = {
    "birthday": {"birthday", "birthdays", "bday", "bdays"},
    "exam": {"test", "tests", "exam", "exams", "internal", "internals", "viva", "vivas", "quiz", "quizzes"},
}
SMALL_WORDS = {"are", "the", "due", "for", "on", "i", "have", "me", "all", "task", "tasks", "deadline", "deadlines",
               "pending", "left", "coming", "up", "upcoming", "many", "there", "to", "in", "of", "work", "a", "got"}
VOCABULARY = STARTERS | WHEN_WORDS | SMALL_WORDS | KINDS["birthday"] | KINDS["exam"]

EXAM = re.compile(r"\b(?:tests?|exams?|internals?|viva|quiz|midterms?|semester|sem|ia\s?-?\d|cie|hackathon|presentation|ppt)\b", re.I)
SEARCH = re.compile(r"^(?:when['\u2019]?s|when\s+(?:is|are|was)|find|search(?:\s+for)?)\s+(?:the\s+|my\s+|our\s+)?(.+?)[\s?.!]*$", re.I)


FINISHED = re.compile(r"^(?:what\s+(?:all\s+)?(?:did\s+i|have\s+i|i)\s+)?(?:finish|finished|complete|completed|done)(?:\s+tasks?)?"
                      r"(?:\s+(?:this|last)\s+week|\s+today)?[\s?.!]*$", re.I)


def find_question(text, today):
    """Returns None (not a question), ("finished",), ("search", words), or ("range", first_day, last_day, title, kind).
    first_day None means "everything", kind is "birthday", "exam" or None."""
    if FINISHED.match(text.strip()):
        return ("finished",)
    m = SEARCH.match(text.strip())
    if m and "\n" not in text and (text.lower().startswith("when") or len(m[1].split()) <= 4):
        return ("search", m[1])

    words = re.findall(r"[a-z'\d]+", fix_typos(text).lower().replace("\u2019", "'"))
    if not words or len(words) > 10 or any(w not in VOCABULARY for w in words):
        return None
    said = set(words)
    kind = next((k for k, names in KINDS.items() if said & names), None)
    only_when = said <= WHEN_WORDS or said <= KINDS["birthday"]
    # "test tomorrow" and "is" alone are not questions; "my tests?", "what's due" and just "tomorrow" are.
    if not (only_when or text.strip().endswith("?") or (words[0] in STARTERS - {"my", "is"})
            or said & {"tasks", "deadlines", "birthdays"}):
        return None
    if said <= SMALL_WORDS | {"is", "how", "do"} and not said & {"tasks", "deadlines", "due", "pending", "left", "upcoming"}:
        return None

    weekday = next((WEEKDAYS[w] for w in words if w in WEEKDAYS), None)
    if weekday is not None:
        day = today + timedelta(days=(weekday - today.weekday()) % 7)
        return ("range", day, day, f"{day:%A}", kind)
    if said & {"today", "tonight"}:
        return ("range", today, today, "Today", kind)
    if "tomorrow" in said:
        day = today + timedelta(days=1)
        return ("range", day, day, "Tomorrow", kind)
    sunday = today + timedelta(days=6 - today.weekday())
    if "weekend" in said:
        return ("range", max(today, sunday - timedelta(days=1)), sunday, "This weekend", kind)
    if "week" in said:
        if "next" in said:
            return ("range", sunday + timedelta(days=1), sunday + timedelta(days=7), "Next week", kind)
        return ("range", today, today + timedelta(days=6), "This week", kind)  # 7 days, so it also helps on a Sunday
    if "month" in said:
        first = today.replace(day=1)
        after = (first + timedelta(days=32)).replace(day=1)
        if "next" in said:
            return ("range", after, (after + timedelta(days=32)).replace(day=1) - timedelta(days=1), "Next month", kind)
        return ("range", today, after - timedelta(days=1), "This month", kind)
    if said & {"next", "this"} and not kind:
        return None
    return ("range", None, None, {"birthday": "Birthdays", "exam": "Tests and exams"}.get(kind, "Your tasks"), kind)
