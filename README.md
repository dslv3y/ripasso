# ripasso

LLM-driven spaced-repetition language learning. The only exercise: Claude
composes English sentences, you translate them to Italian; every word and
grammar topic is a separate FSRS-scheduled item updated from per-item verdicts.

## Design

- **Deterministic core / LLM edge.** Python + SQLite own scheduling (FSRS-6,
  vendored py-fsrs), item selection, introduction policy, and validation.
  Claude only composes sentences and judges translations, via a JSON CLI
  contract (`skills/ripasso-session/SKILL.md` is the full runbook).
- **Vocab/grammar split.** Words = lemmas carrying meaning, including simple
  prepositions (di, a, da…) and closed-class function words. Grammar topics =
  atomic rules: article choice, agreement, negation, each tense × conjugation
  class, articulated prepositions. Irregular forms (vado, uomini) are *word*
  knowledge; regular paradigms, tense choice, and agreement are *topic*
  knowledge. Judging attributes each error to the right item kind.
- **Composite reviews.** One sentence packs several items; each scheduled item
  gets its own verdict → own FSRS update. Unscheduled items update only on
  failure. Verdict→grade: perfect→Good, minor→Hard, broken→Again; Easy only
  when perfect while ≥1.3× overdue. Topic explanations are improvised by the
  LLM each time, bounded by the topic's `scope` field.
- **Guards.** No new material when >40 items due; ≥6 lapses → leech (isolation
  sentences); new topic requires all prereqs at stability ≥4 d; `record`
  rejects item ids not in the session plan.

## Setup

```bash
python3 -m lingo.cli init          # create data/ripasso.db, load content pack
python3 -m lingo.cli user-add dmitry
```

Then, in Cowork/Claude Code with this folder connected: "start an Italian
session" — Claude follows `skills/ripasso-session/SKILL.md`.

## CLI

| command | purpose |
|---|---|
| `init` | create db, load `content/it/` |
| `user-add NAME [--new-words-per-day N]` | new profile |
| `plan --user NAME [--sentences N]` | open session: due + new items, whitelist |
| `record --json '…'` | record one judged sentence (validated) |
| `end --session N` | close session, summary |
| `add-words --user NAME --json '…'` | on-demand words ("furniture words") |
| `introduce --user NAME --topic SLUG` | force-introduce a rubric ("imperative") |
| `seed --user NAME --json '…'` | bulk placement seeding |
| `stats --user NAME` | inventory, due counts, 7-day accuracy |

All output is JSON. State lives in `data/ripasso.db` (gitignored). `review_log`
is append-only → later `fsrs.optimizer` can fit personal parameters.

## Adding a language

Drop `content/<lang>/words.json` + `topics.json` (same fields; topics form a
prereq DAG via `prereqs`). The core is language-agnostic.

## Tests

```bash
python3 -m pytest tests/ -q          # unit + roundtrip
python3 tests/simulate.py            # 30-day synthetic learner smoke test
```

`fsrs/` is vendored py-fsrs 6.3.2 (BSD-3) minus the optimizer, so the app runs
offline with zero dependencies beyond Python 3.10+.

## Install as a skill

`python3 tools/build_skill.py` builds `dist/ripasso.skill` — a portable,
LLM-agnostic skill file. Import it into Claude (or any agent that reads
SKILL.md bundles); on first use it clones this repo, runs `init`, creates a
profile, and then follows the session runbook. Set the repo URL in
`tools/build_skill.py` after publishing.
