"""30-day synthetic learner: one session/day, 85% perfect / 10% minor / 5% broken.
Checks intervals grow and backlog stays sane. Run: python3 tests/simulate.py"""
import json
import random
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lingo import core  # noqa: E402

random.seed(42)
DB = Path("/tmp/ripasso_sim.db")
DB.unlink(missing_ok=True)
con = core.connect(DB)
core.load_content(con)
core.add_user(con, "sim", new_words_per_day=7)

t0 = core.now_utc()
for day in range(30):
    fake_now = t0 + timedelta(days=day)
    with patch.object(core, "now_utc", lambda: fake_now):
        plan = core.plan_session(con, "sim")
        items = (plan["due_words"] + plan["due_topics"] + plan["new_words"] +
                 ([plan["new_topic"]] if plan["new_topic"] else []))
        for seq, it in enumerate(items):
            r = random.random()
            verdict = "perfect" if r < 0.85 else ("minor" if r < 0.95 else "broken")
            core.record_sentence(con, {
                "session_id": plan["session_id"], "seq": seq, "en": "x",
                "it_ref": "x", "answer": "x",
                "verdicts": [{"item_id": it["item_id"], "verdict": verdict,
                              "note": "" if verdict == "perfect" else "sim"}]})
        summary = core.end_session(con, plan["session_id"])
    if day % 5 == 0 or day == 29:
        s = core.stats(con, "sim")
        print(f"day {day:2d}: reviews={summary['reviews']:3d} "
              f"backlog={plan['backlog']:3d} words={s['words_known']:3d} "
              f"topics={len(s['topics_introduced'])}")

row = con.execute(
    "SELECT AVG(json_extract(card_json,'$.stability')) s,"
    " MAX(json_extract(card_json,'$.stability')) m FROM items WHERE reps>0").fetchone()
print(f"avg stability {row['s']:.1f} d, max {row['m']:.1f} d")
assert row["s"] > 3, "stability failed to grow"
daily = [r[0] for r in con.execute(
    "SELECT reviews FROM (SELECT json_extract(summary_json,'$.reviews') reviews"
    " FROM sessions WHERE summary_json IS NOT NULL)")]
assert max(daily) < 60, "runaway daily load"
print("simulation OK")
