"""Explicitly commission an existing account schema v2 on a disposable copy."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import gettempdir

from app.security.audit.storage import install_account_ledger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--confirm-quiesced-synthetic", action="store_true", required=True)
    args = parser.parse_args()
    path = args.database.resolve()
    if not path.is_file() or not path.is_relative_to(Path(gettempdir()).resolve()):
        parser.error("Use a disposable synthetic account copy beneath the temporary root.")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] != 2:
                raise ValueError("Unsupported account schema.")
            db.execute("SELECT id FROM accounts LIMIT 1")
            db.execute("SELECT account_id FROM sessions LIMIT 1")
            install_account_ledger(db)
            db.commit()
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        parser.exit(1, "Audit setup failed. No account contents were emitted.\n")
    print("Account audit ledger commissioned.")


if __name__ == "__main__":
    main()
