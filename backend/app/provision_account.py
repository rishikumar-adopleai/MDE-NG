import os
import sqlite3
import sys
from argparse import ArgumentParser
from contextlib import closing
from getpass import getpass
from pathlib import Path

from app.core.config import settings
from app.security.errors import PublicError
from app.services.accounts import (
    ACCOUNT_ROLES,
    AccountMigrationRequired,
    create_account,
    initialize_accounts,
    preview_account_migration,
)


def backup_accounts(destination: Path) -> None:
    source = settings.auth_database_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source, uri=True)) as database:
        os.close(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(destination)) as backup:
            database.backup(backup)


def main() -> None:
    parser = ArgumentParser(
        description="Provision development accounts or migrate the local account database."
    )
    parser.add_argument("--role", choices=sorted(ACCOUNT_ROLES), default="admin")
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--preview-migration", action="store_true")
    parser.add_argument(
        "--backup", type=Path, help="New file for the pre-migration account database backup"
    )
    args = parser.parse_args()
    if args.preview_migration and (args.migrate or args.backup):
        parser.error("--preview-migration cannot be combined with migration or backup options")
    if args.migrate != bool(args.backup):
        parser.error("--migrate and --backup must be used together")
    if settings.app_env != "dev" or not sys.stdin.isatty():
        raise SystemExit("Run this command from an interactive terminal in development mode.")
    try:
        if args.preview_migration:
            preview = preview_account_migration()
            print("Read-only account migration preview:")
            for key, value in sorted(preview.items()):
                print(f"{key}: {value}")
            return
        if args.migrate:
            backup_accounts(args.backup)
            initialize_accounts(migrate_legacy=True)
            print("Account migration complete. Any legacy sessions must sign in again.")
            return
        if settings.auth_registration_mode == "disabled":
            raise SystemExit("Account provisioning is disabled by configuration.")
        initialize_accounts()
        email = getpass("Account email (hidden): ")
        password = getpass("Account password (hidden): ")
        if password != getpass("Confirm password (hidden): "):
            raise SystemExit("Passwords do not match.")
        account_id = create_account(email, password, role=args.role)
    except (ValueError, AccountMigrationRequired) as exc:
        raise SystemExit(str(exc)) from None
    except sqlite3.IntegrityError:
        raise SystemExit("An account already exists for that email.") from None
    except (PublicError, sqlite3.Error, OSError):
        raise SystemExit(
            "The account database or backup could not be accessed. Check the paths and permissions."
        ) from None
    print(f"Development account created. Role {args.role}. Account ID {account_id}.")


if __name__ == "__main__":
    main()
