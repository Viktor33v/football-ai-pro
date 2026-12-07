"""Run and checkpoint one V34.1 collection without accessing any football API."""
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import re
import sqlite3
import subprocess

from v341_collect import load_lock
from v341_evaluation import collect_and_evaluate as run, report as checkpoint_report

CIPHERTEXT = "research.v341-demo.sqlite3.gpg"
MARKER = "daily.json"


def counts(database, day):
    with sqlite3.connect(database.as_uri()+"?mode=ro", uri=True) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid SQLite journal")
        total = db.execute("""SELECT count(DISTINCT fixture), count(*),
                                     count(result), count(DISTINCT CASE WHEN result IS NOT NULL THEN fixture END)
                              FROM forecasts""").fetchone()
        daily = db.execute("""SELECT count(DISTINCT CASE WHEN substr(observed,1,10)=? THEN fixture END),
                                     count(CASE WHEN substr(observed,1,10)=? THEN 1 END),
                                     count(CASE WHEN substr(settled,1,10)=? THEN 1 END),
                                     count(DISTINCT CASE WHEN substr(settled,1,10)=? THEN fixture END)
                              FROM forecasts""", (day, day, day, day)).fetchone()
    fields = ("unique_matches", "predictions", "settled_predictions", "matches_with_settlement")
    return {"daily": dict(zip(fields, daily)), "total": dict(zip(fields, total))}


def checksum(path):
    with path.open("rb") as in_file:
        return sha256(in_file.read()).hexdigest()


def gpg(input_file, output_file, home, passphrase, operation):
    subprocess.run(["gpg", "--homedir", str(home), "--batch", "--quiet", "--pinentry-mode",
                    "loopback", "--passphrase-fd", "0", "--output", str(output_file),
                    *operation, str(input_file)], input=passphrase+b"\n", check=True)


def checkpoint(state, revision, passphrase):
    if len(passphrase) < 32 or b"\n" in passphrase or b"\r" in passphrase:
        raise ValueError("A single-line passphrase of at least 32 bytes is required")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected the full published Git commit SHA")
    day = datetime.now(timezone.utc).date().isoformat()
    state = state.resolve(strict=True)
    encrypted, marker = state/CIPHERTEXT, state/MARKER
    _, lock_hash = load_lock()
    if encrypted.is_symlink() or marker.is_symlink() or encrypted.exists() != marker.exists():
        raise ValueError("Incomplete checkpoint; restore both files from the same commit")
    previous = json.loads(marker.read_text()) if marker.exists() else {}
    if marker.exists() and (not isinstance(previous, dict)
                            or previous.get("model_lock_sha256") != lock_hash
                            or previous.get("ciphertext_sha256") != checksum(encrypted)
                            or not isinstance(previous.get("day_utc"), str)
                            or previous["day_utc"] > day):
        raise ValueError("Checkpoint lock, ciphertext or day does not match")
    if previous.get("day_utc") == day:
        return {"skipped": True, **previous}

    if previous.get("publication") == revision:
        return {"skipped": True, "reason": "publication_already_processed", **previous}

    with TemporaryDirectory(prefix="v341-") as private, TemporaryDirectory(dir=state) as stage:
        home = Path(private)/"gnupg"
        home.mkdir(mode=0o700)
        database = Path(private)/"research.v341-demo.sqlite3"
        if encrypted.exists():
            gpg(encrypted, database, home, passphrase, ["--decrypt"])
            counts(database, day)
        run(database, revision)
        if datetime.now(timezone.utc).date().isoformat() != day:
            raise ValueError("UTC day changed during collection; retry on the new day")
        staged_cipher, staged_marker = Path(stage)/CIPHERTEXT, Path(stage)/MARKER
        gpg(database, staged_cipher, home, passphrase, ["--cipher-algo", "AES256", "--symmetric"])
        report = dict(day_utc=day, publication=revision, model_lock_sha256=lock_hash,
                      ciphertext_sha256=checksum(staged_cipher), **counts(database, day),
                      checkpoints=checkpoint_report(database))
        staged_marker.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
        staged_cipher.replace(encrypted)
        staged_marker.replace(marker)
    return report


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("revision")
    args = parser.parse_args()
    passphrase = os.environ.pop("JOURNAL_PASSPHRASE", "").encode()
    print(json.dumps(checkpoint(args.state, args.revision, passphrase), ensure_ascii=False))
