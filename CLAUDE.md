# ripasso

Language-learning app: deterministic FSRS core (Python/SQLite), Claude as
composer/judge. To run a learning session, follow
`skills/ripasso-session/SKILL.md` exactly — it defines the CLI contract,
verdict rubric, and hard constraints (whitelist-only vocabulary, per-item
verdicts, record after every sentence).

Never modify scheduling state except through `python3 -m lingo.cli`.
DB: `data/ripasso.db` (gitignored). Design rationale: `README.md`.
