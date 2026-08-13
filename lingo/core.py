"""ripasso core: deterministic state + FSRS scheduling. No LLM logic here."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fsrs import Card, Rating, Scheduler, State

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "data" / "ripasso.db"
CONTENT_DIR = REPO_ROOT / "content"

# One review per item per session -> no sub-day learning steps.
SCHEDULER = Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=True)

BACKLOG_GUARD = 40          # skip new material when more items are due
LEECH_LAPSES = 6
TOPIC_READY_STABILITY = 4.0  # days; prereq stability needed to unlock a topic
EASY_OVERDUE_FACTOR = 1.3
DEFAULT_SENTENCES = 12

VERDICT_TO_RATING = {"perfect": Rating.Good, "minor": Rating.Hard, "broken": Rating.Again}


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat() if dt else None


def parse_iso(s):
    return datetime.fromisoformat(s) if s else None


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
  new_words_per_day INTEGER DEFAULT 7, created_at TEXT);
CREATE TABLE IF NOT EXISTS words(
  id INTEGER PRIMARY KEY, lemma TEXT NOT NULL, pos TEXT NOT NULL,
  gloss TEXT NOT NULL, tags TEXT DEFAULT '', custom INTEGER DEFAULT 0,
  UNIQUE(lemma, pos));
CREATE TABLE IF NOT EXISTS topics(
  id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  scope TEXT DEFAULT '', sort_order INTEGER, custom INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS topic_prereqs(topic_slug TEXT, prereq_slug TEXT);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('word','topic')), ref_id INTEGER NOT NULL,
  state TEXT DEFAULT 'introduced', card_json TEXT, due_at TEXT,
  reps INTEGER DEFAULT 0, lapses INTEGER DEFAULT 0, introduced_at TEXT,
  UNIQUE(user_id, kind, ref_id));
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
  started_at TEXT, ended_at TEXT, plan_json TEXT, summary_json TEXT);
CREATE TABLE IF NOT EXISTS sentences(
  id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, seq INTEGER,
  en TEXT, it_ref TEXT, answer TEXT, judge_json TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS review_log(
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, session_id INTEGER,
  sentence_id INTEGER, ts TEXT, rating INTEGER, verdict TEXT, note TEXT,
  elapsed_days REAL, scheduled_days REAL);
CREATE INDEX IF NOT EXISTS idx_items_due ON items(user_id, due_at);
"""


def connect(db_path=None):
    path = Path(db_path) if db_path else DEFAULT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    # Mounted/FUSE filesystems (Cowork device bridge) lack file locking and
    # reject journal files; this is a single-writer app, so nolock + in-memory
    # journal is safe everywhere and avoids ever leaving a hot journal behind.
    con = sqlite3.connect(f"file:{path}?nolock=1", uri=True)
    con.execute("PRAGMA journal_mode=MEMORY")
    con.executescript(SCHEMA)
    con.row_factory = sqlite3.Row
    return con


# ---------- content ----------

def load_content(con, lang="it"):
    words = json.loads((CONTENT_DIR / lang / "words.json").read_text())
    topics = json.loads((CONTENT_DIR / lang / "topics.json").read_text())
    for w in words:
        con.execute(
            "INSERT INTO words(lemma,pos,gloss,tags) VALUES(?,?,?,?)"
            " ON CONFLICT(lemma,pos) DO UPDATE SET gloss=excluded.gloss,"
            " tags=excluded.tags",
            (w["lemma"], w["pos"], w["gloss"], w.get("tags", "")))
    for i, t in enumerate(topics):
        con.execute(
            "INSERT INTO topics(slug,name,scope,sort_order) VALUES(?,?,?,?)"
            " ON CONFLICT(slug) DO UPDATE SET name=excluded.name,"
            " scope=excluded.scope, sort_order=excluded.sort_order",
            (t["slug"], t["name"], t.get("scope", ""), t.get("sort_order", i + 1)))
        con.execute("DELETE FROM topic_prereqs WHERE topic_slug=?", (t["slug"],))
        for p in t.get("prereqs", []):
            con.execute("INSERT INTO topic_prereqs(topic_slug,prereq_slug) VALUES(?,?)",
                        (t["slug"], p))
    con.commit()
    return {"words": len(words), "topics": len(topics)}


# ---------- users ----------

def add_user(con, name, new_words_per_day=7):
    con.execute("INSERT INTO users(name,new_words_per_day,created_at) VALUES(?,?,?)",
                (name, new_words_per_day, iso(now_utc())))
    con.commit()
    return get_user(con, name)


def get_user(con, name):
    row = con.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
    if not row:
        raise SystemExit(json.dumps({"error": f"unknown user '{name}'"}))
    return dict(row)


# ---------- items ----------

def _new_item(con, user_id, kind, ref_id, state="introduced"):
    card = Card()
    con.execute(
        "INSERT OR IGNORE INTO items(user_id,kind,ref_id,state,card_json,due_at,introduced_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (user_id, kind, ref_id, state, json.dumps(card.to_dict()),
         iso(now_utc()), iso(now_utc())))


def _item_card(row):
    return Card.from_dict(json.loads(row["card_json"]))


def _due_items(con, user_id, at=None):
    at = at or now_utc()
    return con.execute(
        "SELECT * FROM items WHERE user_id=? AND due_at<=? ORDER BY due_at",
        (user_id, iso(at))).fetchall()


def _word_info(con, ref_id):
    return dict(con.execute("SELECT * FROM words WHERE id=?", (ref_id,)).fetchone())


def _topic_info(con, ref_id):
    t = dict(con.execute("SELECT * FROM topics WHERE id=?", (ref_id,)).fetchone())
    t["prereqs"] = [r[0] for r in con.execute(
        "SELECT prereq_slug FROM topic_prereqs WHERE topic_slug=?", (t["slug"],))]
    return t


def whitelist(con, user_id):
    rows = con.execute(
        "SELECT w.lemma FROM items i JOIN words w ON w.id=i.ref_id"
        " WHERE i.user_id=? AND i.kind='word' ORDER BY w.lemma", (user_id,))
    return sorted({r[0] for r in rows})


def introduced_topics(con, user_id):
    rows = con.execute(
        "SELECT t.slug FROM items i JOIN topics t ON t.id=i.ref_id"
        " WHERE i.user_id=? AND i.kind='topic' ORDER BY t.sort_order", (user_id,))
    return [r[0] for r in rows]


# ---------- planning ----------

def _eligible_new_topic(con, user_id):
    """First topic (by sort_order) not yet an item whose prereqs all have
    stability >= TOPIC_READY_STABILITY."""
    have = {}
    for r in con.execute(
            "SELECT t.slug, i.card_json FROM items i JOIN topics t ON t.id=i.ref_id"
            " WHERE i.user_id=? AND i.kind='topic'", (user_id,)):
        card = Card.from_dict(json.loads(r["card_json"]))
        have[r["slug"]] = card.stability or 0.0
    for t in con.execute("SELECT * FROM topics ORDER BY sort_order"):
        if t["slug"] in have:
            continue
        prereqs = [r[0] for r in con.execute(
            "SELECT prereq_slug FROM topic_prereqs WHERE topic_slug=?", (t["slug"],))]
        if all(have.get(p, 0.0) >= TOPIC_READY_STABILITY for p in prereqs):
            return dict(t)
    return None


def plan_session(con, user_name, n_sentences=DEFAULT_SENTENCES):
    user = get_user(con, user_name)
    uid = user["id"]
    now = now_utc()

    due_rows = _due_items(con, uid)
    due_words, due_topics = [], []
    for r in due_rows:
        entry = {"item_id": r["id"], "kind": r["kind"], "state": r["state"],
                 "reps": r["reps"], "lapses": r["lapses"]}
        if r["kind"] == "word":
            w = _word_info(con, r["ref_id"])
            entry.update(lemma=w["lemma"], pos=w["pos"], gloss=w["gloss"])
            due_words.append(entry)
        else:
            t = _topic_info(con, r["ref_id"])
            entry.update(slug=t["slug"], name=t["name"], scope=t["scope"])
            due_topics.append(entry)
    # caps: what n sentences can pack
    due_words = due_words[: n_sentences * 3]
    due_topics = due_topics[: max(4, n_sentences // 2)]

    backlog = len(due_rows)
    new_words, new_topic = [], None
    if backlog <= BACKLOG_GUARD:
        today = iso(now)[:10]
        introduced_today = con.execute(
            "SELECT COUNT(*) FROM items WHERE user_id=? AND kind='word'"
            " AND substr(introduced_at,1,10)=?", (uid, today)).fetchone()[0]
        k = max(0, user["new_words_per_day"] - introduced_today)
        if k:
            rows = con.execute(
                "SELECT w.* FROM words w WHERE w.id NOT IN"
                " (SELECT ref_id FROM items WHERE user_id=? AND kind='word')"
                " ORDER BY w.id LIMIT ?", (uid, k)).fetchall()
            for w in rows:
                _new_item(con, uid, "word", w["id"])
                item_id = con.execute(
                    "SELECT id FROM items WHERE user_id=? AND kind='word' AND ref_id=?",
                    (uid, w["id"])).fetchone()[0]
                new_words.append({"item_id": item_id, "lemma": w["lemma"],
                                  "pos": w["pos"], "gloss": w["gloss"]})
        topic_today = con.execute(
            "SELECT COUNT(*) FROM items WHERE user_id=? AND kind='topic'"
            " AND substr(introduced_at,1,10)=?", (uid, today)).fetchone()[0]
        t = None if topic_today else _eligible_new_topic(con, uid)
        if t:
            _new_item(con, uid, "topic", t["id"])
            item_id = con.execute(
                "SELECT id FROM items WHERE user_id=? AND kind='topic' AND ref_id=?",
                (uid, t["id"])).fetchone()[0]
            new_topic = {"item_id": item_id, "slug": t["slug"], "name": t["name"],
                         "scope": t["scope"]}

    plan = {
        "user": user_name,
        "due_words": due_words,
        "due_topics": due_topics,
        "new_words": new_words,
        "new_topic": new_topic,
        "leeches": [e["item_id"] for e in due_words + due_topics if e["state"] == "leech"],
        "whitelist": whitelist(con, uid),
        "introduced_topics": introduced_topics(con, uid),
        "backlog": backlog,
        "guidance": {"sentences": n_sentences, "pack_words": [2, 4], "pack_topics_max": 2},
    }
    cur = con.execute("INSERT INTO sessions(user_id,started_at,plan_json) VALUES(?,?,?)",
                      (uid, iso(now), json.dumps(plan)))
    plan["session_id"] = cur.lastrowid
    con.commit()
    return plan


# ---------- recording ----------

def _apply_review(con, item_row, rating, session_id, sentence_id, verdict, note):
    now = now_utc()
    card = _item_card(item_row)
    elapsed = scheduled = None
    if card.last_review:
        elapsed = (now - card.last_review).total_seconds() / 86400.0
        scheduled = (card.due - card.last_review).total_seconds() / 86400.0
        if (verdict == "perfect" and card.state == State.Review and scheduled and
                scheduled > 0 and elapsed / scheduled >= EASY_OVERDUE_FACTOR):
            rating = Rating.Easy
    card, _ = SCHEDULER.review_card(card, rating, review_datetime=now)
    lapses = item_row["lapses"] + (1 if rating == Rating.Again else 0)
    state = "leech" if lapses >= LEECH_LAPSES else "review"
    con.execute(
        "UPDATE items SET card_json=?, due_at=?, reps=reps+1, lapses=?, state=? WHERE id=?",
        (json.dumps(card.to_dict()), iso(card.due), lapses, state, item_row["id"]))
    con.execute(
        "INSERT INTO review_log(item_id,session_id,sentence_id,ts,rating,verdict,note,"
        "elapsed_days,scheduled_days) VALUES(?,?,?,?,?,?,?,?,?)",
        (item_row["id"], session_id, sentence_id, iso(now), int(rating), verdict, note,
         elapsed, scheduled))
    interval = (card.due - now).total_seconds() / 86400.0
    return {"item_id": item_row["id"], "rating": int(rating),
            "next_due": iso(card.due), "interval_days": round(interval, 2)}


def record_sentence(con, payload):
    sid = payload["session_id"]
    sess = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if not sess:
        raise SystemExit(json.dumps({"error": f"unknown session {sid}"}))
    if sess["ended_at"]:
        raise SystemExit(json.dumps({"error": f"session {sid} already ended"}))
    plan = json.loads(sess["plan_json"])
    planned_ids = {e["item_id"] for e in
                   plan["due_words"] + plan["due_topics"] + plan["new_words"]}
    if plan["new_topic"]:
        planned_ids.add(plan["new_topic"]["item_id"])

    cur = con.execute(
        "INSERT INTO sentences(session_id,seq,en,it_ref,answer,judge_json,ts)"
        " VALUES(?,?,?,?,?,?,?)",
        (sid, payload.get("seq"), payload.get("en"), payload.get("it_ref"),
         payload.get("answer"), json.dumps(payload), iso(now_utc())))
    sentence_id = cur.lastrowid

    results = []
    for v in payload.get("verdicts", []):
        row = con.execute("SELECT * FROM items WHERE id=?", (v["item_id"],)).fetchone()
        # valid if planned, or introduced mid-session (on-demand words/topics)
        mid_session = (row and row["user_id"] == sess["user_id"]
                       and row["introduced_at"] >= sess["started_at"])
        if v["item_id"] not in planned_ids and not mid_session:
            results.append({"item_id": v["item_id"], "error": "not in session plan"})
            continue
        verdict = v["verdict"]
        if verdict not in VERDICT_TO_RATING:
            results.append({"item_id": v["item_id"], "error": f"bad verdict '{verdict}'"})
            continue
        results.append(_apply_review(con, row, VERDICT_TO_RATING[verdict], sid,
                                     sentence_id, verdict, v.get("note", "")))
    for f in payload.get("incidental_failures", []):
        row = con.execute("SELECT * FROM items WHERE id=? AND user_id=?",
                          (f["item_id"], sess["user_id"])).fetchone()
        if not row:
            results.append({"item_id": f["item_id"], "error": "unknown item"})
            continue
        results.append(_apply_review(con, row, Rating.Again, sid, sentence_id,
                                     "broken", f.get("note", "incidental failure")))
    con.commit()
    return {"sentence_id": sentence_id, "updates": results}


def end_session(con, session_id):
    sess = con.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if not sess:
        raise SystemExit(json.dumps({"error": f"unknown session {session_id}"}))
    logs = con.execute("SELECT * FROM review_log WHERE session_id=?",
                       (session_id,)).fetchall()
    n = len(logs)
    perfect = sum(1 for l in logs if l["verdict"] == "perfect")
    again = sum(1 for l in logs if l["rating"] == 1)
    tomorrow = now_utc() + timedelta(days=1)
    due_next = con.execute(
        "SELECT COUNT(*) FROM items WHERE user_id=? AND due_at<=?",
        (sess["user_id"], iso(tomorrow))).fetchone()[0]
    n_sentences = con.execute("SELECT COUNT(*) FROM sentences WHERE session_id=?",
                              (session_id,)).fetchone()[0]
    summary = {"session_id": session_id, "sentences": n_sentences, "reviews": n,
               "perfect": perfect, "again": again,
               "accuracy": round(perfect / n, 3) if n else None,
               "due_within_24h": due_next}
    con.execute("UPDATE sessions SET ended_at=?, summary_json=? WHERE id=?",
                (iso(now_utc()), json.dumps(summary), session_id))
    con.commit()
    return summary


# ---------- on-demand additions (user-requested rubrics/words) ----------

def add_words(con, user_name, words, schedule=True):
    """words: [{lemma,pos,gloss,tags?}]. Inserts unknown words as custom and
    (optionally) creates items due now for the user."""
    user = get_user(con, user_name)
    out = []
    for w in words:
        con.execute(
            "INSERT OR IGNORE INTO words(lemma,pos,gloss,tags,custom) VALUES(?,?,?,?,1)",
            (w["lemma"], w["pos"], w["gloss"], w.get("tags", "")))
        wid = con.execute("SELECT id FROM words WHERE lemma=? AND pos=?",
                          (w["lemma"], w["pos"])).fetchone()[0]
        if schedule:
            _new_item(con, user["id"], "word", wid)
        out.append({"lemma": w["lemma"], "word_id": wid})
    con.commit()
    return {"added": out}


def introduce_topic(con, user_name, slug, name=None, scope=""):
    """Force-introduce a topic (bypasses prereq gating). Creates the topic row
    if it doesn't exist (custom rubric like 'imperative')."""
    user = get_user(con, user_name)
    t = con.execute("SELECT * FROM topics WHERE slug=?", (slug,)).fetchone()
    if not t:
        if not name:
            raise SystemExit(json.dumps(
                {"error": f"topic '{slug}' unknown; pass name/scope to create it"}))
        max_order = con.execute("SELECT COALESCE(MAX(sort_order),0) FROM topics").fetchone()[0]
        con.execute("INSERT INTO topics(slug,name,scope,sort_order,custom)"
                    " VALUES(?,?,?,?,1)", (slug, name, scope, max_order + 1))
        t = con.execute("SELECT * FROM topics WHERE slug=?", (slug,)).fetchone()
    _new_item(con, user["id"], "topic", t["id"])
    con.commit()
    item = con.execute("SELECT id FROM items WHERE user_id=? AND kind='topic' AND ref_id=?",
                       (user["id"], t["id"])).fetchone()
    return {"item_id": item[0], "slug": t["slug"], "name": t["name"], "scope": t["scope"]}


# ---------- placement seeding ----------

def seed_bulk(con, user_name, entries, stability=3.0):
    """entries: [{kind:'word',lemma,pos?} | {kind:'topic',slug}]. Marks as known
    with conservative stability; FSRS self-corrects from there."""
    user = get_user(con, user_name)
    now = now_utc()
    seeded, missing = [], []
    for e in entries:
        if e["kind"] == "word":
            q = "SELECT id FROM words WHERE lemma=?" + (" AND pos=?" if e.get("pos") else "")
            args = (e["lemma"], e["pos"]) if e.get("pos") else (e["lemma"],)
            row = con.execute(q, args).fetchone()
        else:
            row = con.execute("SELECT id FROM topics WHERE slug=?", (e["slug"],)).fetchone()
        if not row:
            missing.append(e)
            continue
        card = Card()
        card.state = State.Review
        card.stability = stability
        card.difficulty = 5.0
        card.last_review = now
        card.due = now + timedelta(days=stability)
        con.execute(
            "INSERT OR IGNORE INTO items(user_id,kind,ref_id,state,card_json,due_at,"
            "introduced_at) VALUES(?,?,?,?,?,?,?)",
            (user["id"], e["kind"], row[0], "review", json.dumps(card.to_dict()),
             iso(card.due), iso(now)))
        seeded.append(e)
    con.commit()
    return {"seeded": len(seeded), "missing": missing}


# ---------- stats ----------

def stats(con, user_name):
    user = get_user(con, user_name)
    uid = user["id"]
    now = now_utc()
    counts = {}
    for r in con.execute(
            "SELECT kind, state, COUNT(*) c FROM items WHERE user_id=?"
            " GROUP BY kind, state", (uid,)):
        counts.setdefault(r["kind"], {})[r["state"]] = r["c"]
    due_now = con.execute("SELECT COUNT(*) FROM items WHERE user_id=? AND due_at<=?",
                          (uid, iso(now))).fetchone()[0]
    week_ago = iso(now - timedelta(days=7))
    logs = con.execute(
        "SELECT rating, verdict FROM review_log rl JOIN items i ON i.id=rl.item_id"
        " WHERE i.user_id=? AND rl.ts>=?", (uid, week_ago)).fetchall()
    perfect = sum(1 for l in logs if l["verdict"] == "perfect")
    return {"user": user_name, "items": counts, "due_now": due_now,
            "reviews_7d": len(logs),
            "accuracy_7d": round(perfect / len(logs), 3) if logs else None,
            "topics_introduced": introduced_topics(con, uid),
            "words_known": len(whitelist(con, uid))}
