"""Back up the local scanner or verify a saved backup without changing the Pi."""

import argparse
import json
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "data/pokescan.sqlite3"
LOCAL_FOLDERS = ("data/reference_library", "data/modern_library", "data/card_references", "data/scans")


def check_database(path: Path) -> None:
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("The SQLite integrity check failed.")


def create_backup(destination: Path) -> None:
    if not DATABASE.is_file():
        raise FileNotFoundError("No local scanner database was found.")
    destination = destination.resolve()
    if destination.exists() or any(destination.is_relative_to(ROOT / folder) for folder in LOCAL_FOLDERS):
        raise ValueError("Choose a new backup file outside the scanner data folders.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        copy = Path(temporary) / "pokescan.sqlite3"
        with sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True) as source:
            with sqlite3.connect(copy) as target:
                source.backup(target)
        check_database(copy)
        with tarfile.open(destination, "x:gz") as archive:
            archive.add(copy, arcname="data/pokescan.sqlite3")
            for folder in LOCAL_FOLDERS:
                root = ROOT / folder
                if root.is_dir():
                    for path in sorted(root.rglob("*")):
                        if path.is_file() and not path.is_symlink():
                            archive.add(path, arcname=path.relative_to(ROOT).as_posix(), recursive=False)
    verify_backup(destination)


def verify_backup(backup: Path) -> None:
    with tarfile.open(backup, "r:gz") as archive:
        names = archive.getnames()
        if "data/pokescan.sqlite3" not in names:
            raise ValueError("The backup has no scanner database.")
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "check.sqlite3"
            with archive.extractfile("data/pokescan.sqlite3") as source:
                copy.write_bytes(source.read())
            check_database(copy)
        print(f"Backup verified. {len(names)} files, including a readable database.")


def restore_test_copy(backup: Path, destination: Path) -> None:
    """Restore into a new folder only. Never overwrite the live scanner."""
    destination = destination.resolve()
    if destination.exists() or destination == ROOT or destination.is_relative_to(ROOT):
        raise ValueError("Choose a new folder outside the project for the test restore.")
    verify_backup(backup)
    with tarfile.open(backup, "r:gz") as archive:
        members = archive.getmembers()
        allowed = ("data/pokescan.sqlite3", *LOCAL_FOLDERS)
        for member in members:
            path = Path(member.name)
            if (not member.isfile() or path.is_absolute() or ".." in path.parts
                or not any(member.name == root or member.name.startswith(root + "/") for root in allowed)):
                raise ValueError("The backup contains an unexpected path.")
        destination.mkdir(parents=True)
        for member in members:
            target = destination / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open("xb") as output:
                import shutil
                shutil.copyfileobj(source, output)
    check_database(destination / "data/pokescan.sqlite3")
    print(f"Test copy restored to {destination}. The live scanner was not changed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--verify", type=Path, default=None)
    parser.add_argument("--restore-test", type=Path, help="Backup to restore into a new test folder")
    parser.add_argument("--to", type=Path, help="New folder for the test restore")
    args = parser.parse_args()
    if args.restore_test:
        if not args.to:
            parser.error("--restore-test requires --to")
        restore_test_copy(args.restore_test, args.to)
    elif args.verify:
        verify_backup(args.verify)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = args.output or Path.home() / "pokescan-backups" / f"pokescan-{stamp}.tar.gz"
        create_backup(destination)
        print(f"Saved backup to {destination}")


if __name__ == "__main__":
    main()
