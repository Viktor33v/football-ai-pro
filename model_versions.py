"""Version provenance for published prediction journals."""
from bookmaker import timestamp

VERSION = "V32"
# UTC merge timestamps of PRs #7 and #8 on the publishing branch.
V30_START = timestamp("2026-11-28T18:48:27+00:00")
V31_START = timestamp("2026-11-29T17:21:12+00:00")
VERSIONS = ("V30", "V31", VERSION, "legacy")


def tag_legacy(journal):
    """Tag existing main publications once, before writing explicit V32 records."""
    for row in journal.values():
        if "model_version" not in row:
            created = timestamp(row.get("created"))
            row["model_version"] = (
                "V31" if created and created >= V31_START else
                "V30" if created and created >= V30_START else "legacy"
            )
