"""Repeating tasks: "gym every monday", "pay rent every 5th", and birthdays (every year).

A repeat is saved as a short text in the database:

    every:3          every 3 days (every:1 = daily, every:14 = every 2 weeks)
    days:0,3         every Monday and Thursday (0 = Monday)
    monthly:5        the 5th of every month
    yearly:7-11      every 11 July

When you finish a repeating task it isn't removed: it moves to its next date.
"""
import re
from datetime import date, timedelta
from dates import NUMBER_WORDS, WEEKDAYS, _either

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY = r"(?:" + _either(WEEKDAYS) + r")s?"

EVERY_WEEKDAYS = re.compile(r"\b(?:every|each)\s+(" + WEEKDAY + r"(?:\s*(?:,|&|and|\s)\s*" + WEEKDAY + r")*)\b", re.I)
EVERY_WORKDAY = re.compile(r"\b(?:every|each)\s+(?:week\s*day|working\s+day)\b", re.I)
EVERY_N = re.compile(r"\bevery\s+(?P<n>\d{1,2}|other|" + _either(NUMBER_WORDS) + r")\s+(?P<unit>days?|weeks?)\b", re.I)
EVERY_DATE = re.compile(r"\b(?:every|each)\s+(?:month\s+on\s+(?:the\s+)?(?P<plain>\d{1,2})(?!\d|st|nd|rd|th)|(?:month\s+(?:on\s+)?(?:the\s+)?)?(?P<day>\d{1,2})(?:st|nd|rd|th))(?:\s+of\s+(?:every|each|the)\s+month)?\b", re.I)
# "daily" and friends only count as the last word, so "weekly report friday" stays a normal task.
EVERY_UNIT = re.compile(r"\b(?:(?:every|each)\s*(?P<unit>day|week|month|year)\b|(?P<ly>daily|weekly|monthly|yearly)\s*[.!]?$)", re.I)

BIRTHDAY = re.compile(r"\b(?:birth\s?day|b['\u2019]?day|bdy|anniversary)\b", re.I)
# "buy cake for Riya's birthday" is a normal one-time task.
BIRTHDAY_CHORE = re.compile(r"\b(?:buy|get|order|plan|book|gifts?|party|cake|pay|send|make|prepare|dress|shop\w*|celebrat\w*)\b", re.I)


def is_birthday(task):
    return bool(BIRTHDAY.search(task)) and not BIRTHDAY_CHORE.search(task)


def find_repeat(text):
    """Take the repeat words out of a sentence. Returns (text, repeat_or_None).
    "week", "month" and "year" come back unfinished, because they depend on the task's date (see finish)."""
    m = EVERY_WORKDAY.search(text)
    if m:
        return text[:m.start()] + " " + text[m.end():], "days:0,1,2,3,4"
    m = EVERY_WEEKDAYS.search(text)
    if m:
        words = re.findall(r"[a-z]+", m[1].lower())
        days = {WEEKDAYS.get(w, WEEKDAYS.get(w.rstrip("s"))) for w in words if w != "and"}
        days = sorted(d for d in days if d is not None)
        return text[:m.start()] + " " + text[m.end():], "days:" + ",".join(map(str, days))
    m = EVERY_N.search(text)
    if m:
        n = m["n"].lower()
        n = 2 if n == "other" else int(n) if n.isdigit() else NUMBER_WORDS[n]
        if n:
            n *= 7 if m["unit"].lower().startswith("week") else 1
            return text[:m.start()] + " " + text[m.end():], f"every:{n}"
    m = EVERY_DATE.search(text)
    if m and 1 <= int(m["day"] or m["plain"]) <= 31:
        return text[:m.start()] + " " + text[m.end():], f"monthly:{int(m['day'] or m['plain'])}"
    m = EVERY_UNIT.search(text)
    if m:
        unit = m["unit"] or {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[m["ly"].lower()]
        unit = unit.lower()
        return text[:m.start()] + " " + text[m.end():], "every:1" if unit == "day" else unit
    return text, None


def finish(repeat, due):
    """"week"/"month"/"year" + the first date -> the final text ("month" + 5 Jan = "monthly:5")."""
    return {"week": f"days:{due.weekday()}", "month": f"monthly:{due.day}",
            "year": f"yearly:{due.month}-{due.day}"}.get(repeat, repeat)


def _date_or_month_end(year, month, day):
    while True:  # the 31st in a 30-day month = the 30th
        try:
            return date(year, month, day)
        except ValueError:
            day -= 1


def next_after(repeat, after, due=None):
    """The first date of this repeat that is later than `after`. `due` is where "every N days" counts from."""
    kind, _, value = repeat.partition(":")
    if kind == "every":
        n = int(value)
        due = due or after
        return due + timedelta(days=n * max(1, (after - due).days // n + 1))
    if kind == "days":
        days = [int(d) for d in value.split(",")]
        return next(after + timedelta(days=i) for i in range(1, 8) if (after + timedelta(days=i)).weekday() in days)
    if kind == "monthly":
        d = _date_or_month_end(after.year, after.month, int(value))
        if d > after:
            return d
        year, month = (after.year + 1, 1) if after.month == 12 else (after.year, after.month + 1)
        return _date_or_month_end(year, month, int(value))
    month, day = map(int, value.split("-"))
    d = _date_or_month_end(after.year, month, day)
    return d if d > after else _date_or_month_end(after.year + 1, month, day)


def first_date(repeat, start):
    """The first day of a new repeating task, counting `start` itself."""
    if repeat in ("week", "month", "year") or repeat.startswith("every:"):
        return start
    return next_after(repeat, start - timedelta(days=1))


def describe(repeat):
    kind, _, value = repeat.partition(":")
    if kind == "every":
        n = int(value)
        if n == 1:
            return "every day"
        return f"every {n // 7} weeks" if n % 7 == 0 and n > 7 else "every week" if n == 7 else f"every {n} days"
    if kind == "days":
        if value == "0,1,2,3,4":
            return "every weekday"
        return "every " + ", ".join(DAY_NAMES[int(d)] for d in value.split(","))
    if kind == "monthly":
        n = int(value)
        ending = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        return f"every month on the {n}{ending}"
    return "every year"
