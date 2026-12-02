"""Verify an audit stream without updating the supplied SQLite database."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.security.audit.schema import GENESIS
from app.security.audit.verification import IntegrityError, verify_stream
from scripts.database_recovery import read_only


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--stream", choices=("account", "workspace"), required=True)
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--predecessor")
    parser.add_argument("--through", type=int)
    parser.add_argument("--checkpoint-sequence", type=int)
    parser.add_argument("--checkpoint-digest")
    args = parser.parse_args()
    if args.after and args.predecessor is None:
        parser.error("A starting sequence requires an independently obtained predecessor.")
    if (args.checkpoint_sequence is None) != (args.checkpoint_digest is None):
        parser.error("Supply both checkpoint fields.")
    checkpoint = None
    if args.checkpoint_sequence is not None:
        checkpoint = args.checkpoint_sequence, args.checkpoint_digest
    try:
        with closing(read_only(args.database)) as db:
            db.execute("BEGIN")
            result = verify_stream(
                db.execute,
                args.stream,
                after=args.after,
                predecessor=args.predecessor or GENESIS,
                through=args.through,
                expected_head=checkpoint,
            )
    except (IntegrityError, sqlite3.Error, OSError, ValueError):
        parser.exit(1, "Audit verification failed. No event contents were emitted.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
