"""Tests for typos, "in 2 hours", filler words, repeats and questions. Run with:  python test_understanding.py"""
from datetime import date, datetime, time
import repeat
from asking import find_question
from dates import extract_when

NOW = datetime(2026, 10, 21, 14, 0)  # Wednesday, 2:00 PM
TODAY = NOW.date()


def check(cases, fn):
    bad = [(text, fn(text), want) for text, want in cases if fn(text) != want]
    assert not bad, "\n".join(f"{t!r}\n   got  {g}\n   want {w}" for t, g, w in bad)


def test_typos_and_filler():
    check([
        ("Sam P bday Arpil 9th", ("Sam P bday", date(2027, 4, 9), None)),  # typo from real use
        ("Tara bday arpil 22th", ("Tara bday", date(2027, 4, 22), None)),      # typo from real use
        ("quiz on wendesday", ("quiz", date(2026, 10, 21), None)),
        ("lab record thrusday", ("lab record", date(2026, 10, 22), None)),
        ("submit it tommorow", ("submit it", date(2026, 10, 22), None)),
        ("match 5 tickets", ("match 5 tickets", None, None)),
        ("call Frida", ("call Frida", None, None)),
        ("sundae party", ("sundae party", None, None)),
        ("Thursday there is module test on C", ("module test on C", date(2026, 10, 22), None)),
        ("Tomorrow I have chemistry test.", ("chemistry test", date(2026, 10, 22), None)),
        ("remind me to call mom tomorrow 5pm", ("call mom", date(2026, 10, 22), time(17, 0))),
        ("I have to upload a reel tomorrow", ("upload a reel", date(2026, 10, 22), None)),
        ("call mom in 2 hours", ("call mom", TODAY, time(16, 0))),
        ("check oven in 30 mins", ("check oven", TODAY, time(14, 30))),
        ("sleep in 11 hours", ("sleep", date(2026, 10, 22), time(1, 0))),
        ("renew pass in 2 months", ("renew pass", date(2026, 12, 21), None)),
        ("submit record by tmrw night", ("submit record", date(2026, 10, 22), None)),
        ("night study plan", ("night study plan", None, None)),
        ("meeting at 5", ("meeting", None, time(17, 0))),
        ("review monday at 11", ("review", date(2026, 10, 26), time(11, 0))),
        ("dinner at 8 tomorrow night", ("dinner", date(2026, 10, 22), time(20, 0))),
        ("call at 11 today", ("call", TODAY, time(23, 0))),  # 11 AM has passed
        ("run at 6 tomorrow morning", ("run", date(2026, 10, 22), time(6, 0))),
        ("meet at 5 star hotel", ("meet at 5 star hotel", None, None)),
        ("hackathon 3-4 jan", ("hackathon (till 4 Jan)", date(2027, 1, 3), None)),
        ("exam from 5 jan to 12 jan", ("exam (till 12 Jan)", date(2027, 1, 5), None)),
        ("fest 30 dec to 2 jan", ("fest (till 2 Jan)", date(2026, 12, 30), None)),
        ("pages 10-12 friday", ("pages 10-12", date(2026, 10, 23), None)),
        ("I have", ("I have", None, None)),
    ], lambda t: extract_when(t, NOW))


def test_find_repeat():
    def found(text):
        rest, rule = repeat.find_repeat(text)
        return " ".join(rest.split()), rule
    check([
        ("gym every monday", ("gym", "days:0")),
        ("lab every mon and thu 9am", ("lab 9am", "days:0,3")),
        ("class every mon, wed, fri", ("class", "days:0,2,4")),
        ("dance every sundays", ("dance", "days:6")),
        ("water plants every day", ("water plants", "every:1")),
        ("take tablet daily", ("take tablet", "every:1")),
        ("everyday walk", ("walk", "every:1")),
        ("attendance every weekday", ("attendance", "days:0,1,2,3,4")),
        ("haircut every 3 weeks", ("haircut", "every:21")),
        ("backup every other day", ("backup", "every:2")),
        ("pay rent every 5th", ("pay rent", "monthly:5")),
        ("pay mess bill every month on 10", ("pay mess bill", "monthly:10")),
        ("pay rent every month on the 5th", ("pay rent", "monthly:5")),
        ("recharge every month", ("recharge", "month")),
        ("weekly report friday", ("weekly report friday", None)),
        ("daily standup notes", ("daily standup notes", None)),
        ("read every chapter", ("read every chapter", None)),
    ], found)


def test_next_dates():
    n = repeat.next_after
    assert n("days:0", TODAY) == date(2026, 10, 26)
    assert n("days:2", TODAY) == date(2026, 10, 28)  # it is Wednesday: the next one, not today
    assert n("every:1", TODAY, TODAY) == date(2026, 10, 22)
    assert n("every:14", TODAY, date(2026, 10, 1)) == date(2026, 10, 29)
    assert n("every:7", date(2026, 10, 29), date(2026, 10, 29)) == date(2026, 11, 5)
    assert n("monthly:31", date(2026, 10, 31)) == date(2026, 11, 30)
    assert n("monthly:31", date(2026, 11, 30)) == date(2026, 12, 31)
    assert n("monthly:5", date(2026, 12, 5)) == date(2027, 1, 5)
    assert n("yearly:2-29", date(2027, 3, 1)) == date(2028, 2, 29)
    assert n("yearly:7-11", date(2027, 7, 11)) == date(2028, 7, 11)
    assert repeat.first_date("days:2", TODAY) == TODAY
    assert repeat.finish("month", date(2026, 10, 9)) == "monthly:9"
    assert repeat.describe("monthly:22") == "every month on the 22nd"
    assert repeat.describe("monthly:11") == "every month on the 11th"


def test_birthdays():
    for yes in ("Riya bday", "Neha's birthday", "Bday of Kiran", "mom dad anniversary"):
        assert repeat.is_birthday(yes), yes
    for no in ("buy cake for Riya birthday", "birthday party at Raj's", "chem test", "wednesday"):
        assert not repeat.is_birthday(no), no


def test_questions():
    tomorrow = date(2026, 10, 22)
    everything = ("range", None, None, "Your tasks", None)
    check([
        ("what's due tomorrow?", ("range", tomorrow, tomorrow, "Tomorrow", None)),
        ("What do I have today", ("range", TODAY, TODAY, "Today", None)),
        ("tomorrow", ("range", tomorrow, tomorrow, "Tomorrow", None)),
        ("this week", ("range", TODAY, date(2026, 10, 27), "This week", None)),
        ("anything due next week?", ("range", date(2026, 10, 26), date(2026, 11, 1), "Next week", None)),
        ("any tests this month", ("range", TODAY, date(2026, 10, 31), "This month", "exam")),
        ("what is due on friday", ("range", date(2026, 10, 23), date(2026, 10, 23), "Friday", None)),
        ("what did I finish?", ("finished",)),
        ("completed tasks", ("finished",)),
        ("what have I done this week?", ("finished",)),
        ("finish chem record", None),
        ("birthdays", ("range", None, None, "Birthdays", "birthday")),
        ("show my tasks", everything),
        ("my tasks", everything),
        ("when is chem test?", ("search", "chem test")),
        ("when's Riya's bday", ("search", "Riya's bday")),
        # These are tasks, not questions:
        ("exam tomorrow", None),
        ("test on friday", None),
        ("chem test tomorrow", None),
        ("show project to sir friday", None),
        ("list of books to buy", None),
        ("my exam tomorrow", None),
        ("do homework tomorrow", None),
        ("when he comes give the book", None),
        ("find a good topic for the physics project", None),
        ("work", None),
        ("is", None),
    ], lambda t: find_question(t, TODAY))


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(name, "passed ✅")


def test_a_date_at_the_end():
    now = datetime(2026, 12, 27, 10)
    assert extract_when("robotics expo 31st", now)[:2] == ("robotics expo", date(2026, 12, 31))
    assert extract_when("snooze chem to 31st", now)[:2] == ("snooze chem", date(2026, 12, 31))
    assert extract_when("2nd assignment", now)[1] is None
