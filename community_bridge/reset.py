"""Setup/reset command: python -m community_bridge.reset

Deletes all requests and payments and restores the seed data.
"""

import sys

from . import db
from .errors import StartupError


def main() -> int:
    path = db.configured_path()
    try:
        db.reset(path)
    except (StartupError, OSError) as exc:
        print(f"Reset failed: {exc}", file=sys.stderr)
        return 1
    print(f"Database reset with seed data: {path}")
    for staff_id, _, _, role in db.SEED["staff"]:
        print(f"  CB_STAFF_ID={staff_id}  ({role})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
