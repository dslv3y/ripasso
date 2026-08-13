import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lingo import core  # noqa: E402


def fresh(tmp_path):
    con = core.connect(tmp_path / "t.db")
    core.load_content(con)
    core.add_user(con, "u", new_words_per_day=5)
    return con


def test_bootstrap_plan(tmp_path):
    con = fresh(tmp_path)
    plan = core.plan_session(con, "u")
    assert len(plan["new_words"]) == 5
    assert plan["new_topic"]["slug"] == "subj-pronouns-drop"  # no prereqs, sort 1
    assert plan["due_words"] == [] and plan["due_topics"] == []
    assert set(plan["whitelist"]) == {w["lemma"] for w in plan["new_words"]}
    # second plan same day: no more new words, no second topic
    plan2 = core.plan_session(con, "u")
    assert plan2["new_words"] == [] and plan2["new_topic"] is None


def test_record_and_validation(tmp_path):
    con = fresh(tmp_path)
    plan = core.plan_session(con, "u")
    wid = plan["new_words"][0]["item_id"]
    tid = plan["new_topic"]["item_id"]
    out = core.record_sentence(con, {
        "session_id": plan["session_id"], "seq": 1, "en": "a house",
        "it_ref": "una casa", "answer": "una casa",
        "verdicts": [{"item_id": wid, "verdict": "perfect"},
                     {"item_id": tid, "verdict": "broken", "note": "used 'un'"}],
    })
    ups = {u["item_id"]: u for u in out["updates"]}
    assert ups[wid]["rating"] == 3 and ups[tid]["rating"] == 1
    assert ups[wid]["interval_days"] > ups[tid]["interval_days"]
    # hallucinated id rejected
    out2 = core.record_sentence(con, {
        "session_id": plan["session_id"], "seq": 2,
        "verdicts": [{"item_id": 99999, "verdict": "perfect"}]})
    assert out2["updates"][0]["error"] == "not in session plan"
    summary = core.end_session(con, plan["session_id"])
    assert summary["reviews"] == 2 and summary["perfect"] == 1


def test_topic_gating_and_introduce(tmp_path):
    con = fresh(tmp_path)
    # pres-essere requires subj-pronouns-drop at stability >= 4: first eligible is sort 1
    t = core._eligible_new_topic(con, core.get_user(con, "u")["id"])
    assert t["slug"] == "subj-pronouns-drop"
    # force-introduce imperative as custom rubric
    out = core.introduce_topic(con, "u", "imperative", name="Imperative (tu/voi)",
                               scope="Affirmative tu/voi imperative of regular verbs.")
    assert out["slug"] == "imperative"
    assert "imperative" in core.introduced_topics(con, core.get_user(con, "u")["id"])


def test_add_words_and_seed(tmp_path):
    con = fresh(tmp_path)
    core.add_words(con, "u", [{"lemma": "divano", "pos": "noun",
                               "gloss": "sofa", "tags": "theme:furniture"}])
    uid = core.get_user(con, "u")["id"]
    assert "divano" in core.whitelist(con, uid)
    out = core.seed_bulk(con, "u", [{"kind": "word", "lemma": "casa"},
                                    {"kind": "topic", "slug": "pres-essere"},
                                    {"kind": "word", "lemma": "nope"}])
    assert out["seeded"] == 2 and out["missing"][0]["lemma"] == "nope"
    row = con.execute("SELECT * FROM items i JOIN words w ON w.id=i.ref_id"
                      " WHERE w.lemma='casa'").fetchone()
    assert row["state"] == "review"


def test_leech_and_easy(tmp_path):
    con = fresh(tmp_path)
    plan = core.plan_session(con, "u")
    wid = plan["new_words"][0]["item_id"]
    for i in range(core.LEECH_LAPSES):
        core.record_sentence(con, {
            "session_id": plan["session_id"], "seq": i,
            "verdicts": [{"item_id": wid, "verdict": "broken", "note": "x"}]})
    row = con.execute("SELECT state, lapses FROM items WHERE id=?", (wid,)).fetchone()
    assert row["state"] == "leech" and row["lapses"] == core.LEECH_LAPSES


def test_dag_valid(tmp_path):
    con = fresh(tmp_path)
    slugs = {r[0] for r in con.execute("SELECT slug FROM topics")}
    edges = con.execute("SELECT topic_slug, prereq_slug FROM topic_prereqs").fetchall()
    for t, p in edges:
        assert p in slugs, f"dangling prereq {p}"
    # acyclicity via Kahn
    from collections import defaultdict
    indeg = {s: 0 for s in slugs}
    adj = defaultdict(list)
    for t, p in edges:
        indeg[t] += 1
        adj[p].append(t)
    q = [s for s in slugs if indeg[s] == 0]
    seen = 0
    while q:
        s = q.pop()
        seen += 1
        for n in adj[s]:
            indeg[n] -= 1
            if indeg[n] == 0:
                q.append(n)
    assert seen == len(slugs), "cycle in topic DAG"
