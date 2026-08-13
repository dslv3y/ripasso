# Lingo — LLM-driven spaced-repetition language app

## Plan v1 · 2026-08-13

Decisions locked: shareable multi-profile app, no level assumptions (onboarding decides); base language English; exercise type = English→Italian sentence translation only; Cowork/Claude-driven runtime (deterministic Python core + SQLite, Claude composes/judges in chat); Italian is the first *content pack* — the core is language-agnostic.

---

## 1. Architecture

```
lingo/
├── lingo/                  # Python package (deterministic core — no LLM calls)
│   ├── db.py               # SQLite schema + migrations
│   ├── scheduler.py        # FSRS wrapper (py-fsrs), grade mapping
│   ├── queue.py            # due-item selection, new-item introduction policy
│   ├── curriculum.py       # topic DAG, prerequisite gating
│   ├── session.py          # session lifecycle, verdict recording
│   └── cli.py              # entry point: `lingo <command> --json`
├── content/it/             # Italian content pack
│   ├── words.json          # ~1000 lemmas: lemma, POS, EN gloss, CEFR, freq rank
│   └── topics.json         # ~70 topics: id, name, CEFR, prereq ids, 2-4 sentence explanation
├── skills/session/SKILL.md # instructions for Claude to run a session (the "app UI")
├── data/                   # gitignored: lingo.db per installation
├── tests/
└── README.md               # setup for a new user (clone, pip install, connect folder to Cowork)
```

**Division of labor (hard rule):** all scheduling math, state writes, item selection, and randomness live in Python. The LLM does exactly two jobs: (1) compose sentences under constraints given by the CLI, (2) judge translations into structured per-item verdicts. Every CLI command speaks JSON on stdin/stdout so the Claude↔core contract is machine-checkable.

**Shareability:** the app is a repo. Any user clones it, runs `lingo init`, connects the folder to Cowork (or Claude Code), and says "start a session" — the SKILL.md drives everything. Multiple profiles per install (`users` table); no shared server, no API key.

## 2. Data model (SQLite)

```sql
users(id, name, base_lang DEFAULT 'en', target_lang DEFAULT 'it',
      new_words_per_day INT DEFAULT 7, created_at);

words(id, lang, lemma, pos, gloss_en, cefr, freq_rank, example);        -- from content pack
topics(id, lang, slug, name, cefr, explanation, sort_order);            -- from content pack
topic_prereqs(topic_id, prereq_id);                                     -- DAG edges

items(id, user_id, kind CHECK(kind IN ('word','topic')), ref_id,
      state CHECK(state IN ('new','introduced','review','leech')),
      -- FSRS state (nullable until first review):
      stability REAL, difficulty REAL, due_at, last_review_at,
      reps INT, lapses INT,
      UNIQUE(user_id, kind, ref_id));

review_log(id, item_id, session_id, sentence_id, ts,
           grade INT,               -- FSRS 1..4
           verdict TEXT,            -- raw LLM verdict: perfect|minor|broken
           error_note TEXT,         -- e.g. "used avere instead of essere"
           elapsed_days REAL, scheduled_days REAL);   -- enables FSRS optimizer later

sessions(id, user_id, started_at, ended_at, n_sentences, summary_json);

sentences(id, session_id, seq, en_text, it_reference, packed_items_json,
          user_answer, judge_json);
```

`review_log` is append-only from day one — after a few hundred reviews, `lingo optimize` fits personal FSRS parameters from it (py-fsrs supports this).

## 3. Scheduling

- **Library:** py-fsrs (FSRS-6 default parameters until personalized).
- **Grade mapping** from judge verdicts: `perfect → Good(3)`, `minor` (right lemma/structure, small slip on the scheduled dimension) `→ Hard(2)`, `broken` (item failed) `→ Again(1)`. `Easy(4)` only when the item was perfect AND its interval was already ≥ its scheduled interval ×1.3 (i.e., overdue and still perfect) — keeps Easy from inflating.
- **Composite-review policy:** a sentence packs N scheduled items; each gets its own verdict and its own FSRS update. Non-scheduled items that happen to appear: update **only on failure** (Again), never on success — prevents free-review interval inflation.
- **Typos/accents:** judged as `perfect` with a note; zero scheduling effect.
- **Leeches:** `lapses ≥ 6` → state `leech`; leeches get a dedicated isolation sentence (one leech + only high-stability filler) once per session until 2 consecutive passes.

## 4. Queue & introduction policy (`lingo plan-session`)

Input: user id, target sentence count (default 12). Output JSON consumed by Claude:

1. **Due items:** all `due_at ≤ now`, words and topics, oldest-due first, capped at what 12 sentences can pack (words ×3, topics ×2 avg).
2. **New words:** up to `new_words_per_day` minus already-introduced-today, drawn by freq rank, only if due load < threshold (backlog guard: skip new material when >40 due).
3. **New topic:** at most 1/session; eligible when all prereqs have `stability ≥ 4` days; skipped if backlog guard triggers.
4. **Known-vocabulary whitelist:** all lemmas with state ≠ 'new' — the composer's closed vocabulary.

## 5. Session protocol (what SKILL.md instructs Claude to do)

1. `lingo plan-session --user X` → JSON: due words, due topics, new words, new topic (with explanation text), whitelist.
2. If new topic: show its stored explanation (content pack, not improvised — consistency across users), then compose 2–3 easy sentences isolating it with high-stability vocab only.
3. Compose remaining sentences: each packs 2–4 due words + ≤2 due topics; **every Italian word must be on the whitelist or be a packed new word**; natural English prompts, no word-salad. Self-check vocabulary compliance before presenting.
4. Present one sentence at a time; user replies with their Italian translation.
5. Judge: produce JSON `{sentence_id, verdicts: [{item_id, verdict, error_note}], accepted_variant: bool, feedback}`. Accept any correct variant; feedback is 1–2 lines, only on errors.
6. `lingo record --json '<verdict blob>'` after each sentence (crash-safe: state advances incrementally, a dropped session loses nothing recorded).
7. `lingo end-session` → summary (accuracy, items advanced, streaks, tomorrow's forecast). Claude renders it in 3–4 lines.

Contract enforcement: `record` validates that item_ids match what `plan-session` issued; unknown ids are rejected (guards against LLM hallucinating items).

## 6. Onboarding (no level assumptions)

`lingo init-user` sets profile, then in chat:

1. Ask: "zero / some basics / A2+?" — zero skips straight to session 1 (articles + first 10 words).
2. Otherwise **adaptive placement**: Claude composes ~10 probe sentences sweeping A1→A2 topics and frequency bands; after judging, `lingo seed --bulk` marks demonstrated words/topics as `introduced` with conservative initial stability (e.g. S=3d, so everything cycles through review quickly and self-corrects). Placement is deliberately cheap and rough — FSRS fixes miscalibration within a week of reviews.

## 7. Content pack construction (Italian)

- **words.json:** top ~1000 lemmas from a frequency list, cross-tagged with CEFR bands; I generate + spot-check, deduped by lemma+POS. Multi-word essentials (c'è, per favore) included as units.
- **topics.json:** ~70 topics A1→B1 with prereq DAG: articles → gender/number agreement → subject pronouns → essere/avere → regular present (-are/-ere/-ire) → common irregulars → negation → questions → prepositions (+articulated) → possessives → direct clitics → passato prossimo (avere) → pp (essere + agreement) → imperfetto → future → conditional → imperative → indirect clitics → ne/ci → reflexives → comparatives → subjunctive present… Each carries its canonical 2–4 sentence explanation with 2 examples.
- Content-pack format documented so a second language is a pure data drop.

## 8. Milestones

| # | Deliverable | Done-when |
|---|---|---|
| M1 | Core: schema, FSRS wrapper, plan-session/record/end-session CLI, unit tests | tests green; simulated 30-day session script shows sane intervals |
| M2 | Italian content pack (words.json, topics.json + DAG validation) | DAG acyclic, prereqs sane, 1000 words spot-checked |
| M3 | SKILL.md + onboarding + first real session end-to-end with you | full session runs; state persists; judging feels fair |
| M4 | Polish: leech handling, stats/forecast, `lingo optimize`, README for sharing | second profile onboards cleanly from README alone |

M1+M2 build here in the cloud workspace (parallel); M3 needs a connected folder on your Mac so the DB lives on your machine. Est: M1–M2 one working block, M3 same day, M4 after ~a week of real usage data.

## 9. Risks & mitigations

- **LLM vocab leakage** (composer uses off-whitelist words): self-check step + `lingo lint-sentence` (tokenize/lemmatize check via simplemma) before presenting; violations recomposed.
- **Judge leniency drift:** verdict rubric with worked examples pinned in SKILL.md; error_note required for any non-perfect verdict.
- **Grading one skill via another** (sentence needs an un-scheduled hard topic): composer constraint — auxiliary grammar in a sentence must be ≤ the max CEFR of introduced topics.
- **Backlog death-spiral** (classic SRS failure): new-material guard (§4.2) + due-cap per session with overflow ordered by retrievability, lowest first.

## 10. Deferred (explicitly out of v1)

Audio/pronunciation, cloze/other exercise types, Italian→English direction, per-direction SR states, mobile-friendly UI, multi-device sync, gamification.
