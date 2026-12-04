"""Version provenance for published prediction journals."""
from datetime import datetime


VERSION = "V33.1"
STRICT_CSV_VERSIONS = ("V33", VERSION)
# UTC merge timestamps of PRs #7 and #8 on the publishing branch.
V30_START = datetime.fromisoformat("2026-11-28T18:48:27+00:00")
V31_START = datetime.fromisoformat("2026-11-29T17:21:12+00:00")
V32_START = datetime.fromisoformat("2026-11-29T18:43:21+00:00")
VERSIONS = ("V30", "V31", "V32", *STRICT_CSV_VERSIONS, "legacy")


def tag_legacy(journal):
    """Tag existing main publications once, before writing explicit versioned records."""
    from bookmaker import timestamp

    for row in journal.values():
        if "model_version" not in row:
            created = timestamp(row.get("created"))
            row["model_version"] = (
                "V32" if created and created >= V32_START else
                "V31" if created and created >= V31_START else
                "V30" if created and created >= V30_START else "legacy"
            )
