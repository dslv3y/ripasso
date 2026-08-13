"""ripasso CLI. Every command prints JSON to stdout.

Run from the repo root:  python3 -m lingo.cli <command> ...
"""
import argparse
import json
import sys

from . import core


def _json_arg(s):
    if s == "-":
        return json.load(sys.stdin)
    return json.loads(s)


def main(argv=None):
    p = argparse.ArgumentParser(prog="ripasso")
    p.add_argument("--db", default=None, help="override db path")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create db and load content pack")

    sp = sub.add_parser("user-add")
    sp.add_argument("name")
    sp.add_argument("--new-words-per-day", type=int, default=7)

    sub.add_parser("user-list")

    sp = sub.add_parser("plan", help="open a session, get due/new items + whitelist")
    sp.add_argument("--user", required=True)
    sp.add_argument("--sentences", type=int, default=core.DEFAULT_SENTENCES)

    sp = sub.add_parser("record", help="record one judged sentence")
    sp.add_argument("--json", required=True,
                    help="payload JSON, or '-' to read stdin")

    sp = sub.add_parser("end", help="close a session, get summary")
    sp.add_argument("--session", type=int, required=True)

    sp = sub.add_parser("add-words", help="on-demand words (e.g. furniture set)")
    sp.add_argument("--user", required=True)
    sp.add_argument("--json", required=True, help="[{lemma,pos,gloss,tags?}] or '-'")

    sp = sub.add_parser("introduce", help="force-introduce a topic (e.g. imperative)")
    sp.add_argument("--user", required=True)
    sp.add_argument("--topic", required=True, help="topic slug")
    sp.add_argument("--name", default=None, help="required if slug is new")
    sp.add_argument("--scope", default="")

    sp = sub.add_parser("seed", help="bulk placement seeding")
    sp.add_argument("--user", required=True)
    sp.add_argument("--json", required=True, help="[{kind,lemma|slug}] or '-'")
    sp.add_argument("--stability", type=float, default=3.0)

    sp = sub.add_parser("stats")
    sp.add_argument("--user", required=True)

    args = p.parse_args(argv)
    con = core.connect(args.db)

    if args.cmd == "init":
        out = core.load_content(con)
    elif args.cmd == "user-add":
        out = core.add_user(con, args.name, args.new_words_per_day)
    elif args.cmd == "user-list":
        out = [dict(r) for r in con.execute("SELECT * FROM users")]
    elif args.cmd == "plan":
        out = core.plan_session(con, args.user, args.sentences)
    elif args.cmd == "record":
        payload = _json_arg(args.json)
        if isinstance(payload, list):
            out = [core.record_sentence(con, p) for p in payload]
        else:
            out = core.record_sentence(con, payload)
    elif args.cmd == "end":
        out = core.end_session(con, args.session)
    elif args.cmd == "add-words":
        out = core.add_words(con, args.user, _json_arg(args.json))
    elif args.cmd == "introduce":
        out = core.introduce_topic(con, args.user, args.topic, args.name, args.scope)
    elif args.cmd == "seed":
        out = core.seed_bulk(con, args.user, _json_arg(args.json), args.stability)
    elif args.cmd == "stats":
        out = core.stats(con, args.user)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
