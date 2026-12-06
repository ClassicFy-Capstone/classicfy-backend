"""Initial eraKeyword for existing users, from their stored taste input. Never touches embeddings.

Default is a dry-run (reads only). `--apply` writes eraKeyword per user under the profile lock,
only while requestVersion still equals the version the keywords were computed from; a user whose
version moved meanwhile is skipped (the normal embedding pass will write it). Uses the same
snapshot reader and aggregation as the running service. No user IDs are printed.

    CLASSICFY_DATABASE_URL=... python scripts/backfill/era_keywords.py [--apply]
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from classicfy_backend.config import Settings  # noqa: E402
from classicfy_backend.db import read_connection  # noqa: E402
from classicfy_backend.era_taste import merge_era_keywords, snapshot_keywords  # noqa: E402
from classicfy_backend.repositories.embeddings import EmbeddingRepository, SnapshotDataError  # noqa: E402
from classicfy_backend.repositories.likes import ProfileNotFound  # noqa: E402


def stored_keywords(settings: Settings, user_id):
    with read_connection(settings) as connection:
        row = connection.execute('SELECT "eraKeyword" FROM public.user_profile WHERE "userID" = %s',
                                 (user_id,)).fetchone()
    return None if row is None else row["eraKeyword"]


def run(apply: bool, settings: Settings | None = None) -> dict:
    settings = settings or Settings()
    repository = EmbeddingRepository(settings)
    with read_connection(settings) as connection:
        users = [row["userID"] for row in connection.execute(
            'SELECT "userID" FROM public.user_profile ORDER BY "userID"').fetchall()]
    counts = Counter()
    for user_id in users:
        try:
            snapshot = repository.load_snapshot(user_id)
        except ProfileNotFound:
            counts["gone"] += 1
            continue
        except SnapshotDataError:
            counts["invalid_taste_data"] += 1
            continue
        updates = snapshot_keywords(snapshot)
        if any(value is None for value in updates.values()):
            counts["eras_left_unchanged"] += sum(value is None for value in updates.values())
        current = stored_keywords(settings, user_id)
        try:
            merged = merge_era_keywords(current, {k: v for k, v in updates.items() if v is not None})
        except ValueError:
            counts["malformed_stored_value"] += 1
            continue
        if merged == current or (current is None and all(all(i is None for i in era) for era in merged)):
            counts["unchanged"] += 1
            continue
        counts["would_change"] += 1
        if apply:
            outcome = repository.save_era_keywords(snapshot, updates)
            counts["written" if outcome.stored else "skipped_version_changed"] += 1
    return {"mode": "applied" if apply else "dry-run", "users": len(users), **dict(sorted(counts.items()))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write eraKeyword (default: dry-run)")
    args = parser.parse_args()
    print(json.dumps(run(args.apply), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
