#!/usr/bin/env python3
"""Build the portable ripasso skill: dist/ripasso.skill (zip).

Single source of truth: skills/ripasso-session/SKILL.md (the runbook).
This script prepends an LLM-agnostic bootstrap (locate/clone/init) so the
skill works standalone in any agent that reads SKILL.md files.
"""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNBOOK = ROOT / "skills" / "ripasso-session" / "SKILL.md"
DIST = ROOT / "dist"

REPO_URL = "https://github.com/REPLACE-ME/ripasso"  # set after publishing

FRONTMATTER = f"""---
name: ripasso
description: Learn a language (Italian first) through spaced-repetition conversation. Installs and runs the ripasso app (git repo with FSRS scheduler + SQLite state). Use when the user wants to practice/learn Italian or another ripasso language, start a session, review words, add vocabulary, or says "let's learn ..." naming any topic or theme.
---

# ripasso — setup (run once per machine)

LLM-agnostic bootstrap. All you need is a shell with python3 (3.10+) and git.

1. **Locate an existing install**: look for `lingo/cli.py` under, in order:
   `$RIPASSO_DIR`, `~/Projects/ripasso`, `./ripasso`. Found -> step 4.
2. **Install**: `git clone {REPO_URL} ~/Projects/ripasso`
   (if the URL is unreachable, ask the user for their fork URL or a zip of
   the repo and unpack it there instead).
3. No dependencies: the FSRS scheduler is vendored; pure Python stdlib.
4. **Init (idempotent, also upgrades the content pack after a git pull)**:
   `cd <install-dir> && python3 -m lingo.cli init`
5. **Profile**: `python3 -m lingo.cli user-list`; if the user has no profile,
   `python3 -m lingo.cli user-add <name>`. Multi-profile is supported; state
   lives in `data/ripasso.db` (never edit it directly, only via the CLI).
6. Shell access rule: run the CLI wherever that folder actually lives — local
   shell if local, remote/device shell if the folder is on another machine.

Everything below is the session runbook.

"""


def main():
    runbook = RUNBOOK.read_text()
    # strip the runbook's own frontmatter
    if runbook.startswith("---"):
        runbook = runbook.split("---", 2)[2].lstrip("\n")
    DIST.mkdir(exist_ok=True)
    skill_md = FRONTMATTER + runbook
    (DIST / "SKILL.md").write_text(skill_md)
    out = DIST / "ripasso.skill"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ripasso/SKILL.md", skill_md)
    print(f"built {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
