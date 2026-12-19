"""OFFLINE only. Read separate synthetic snapshots, then enforce V4 and study checks."""
import argparse
import json
from pathlib import Path
from threading import Lock

from adapter_input import LIMIT
import football_adapter
import tactic_adapter
import gol_adapter
from offline import isolated
from panel import MAX_INPUT
import prematch
from quality import Reject, require
import shadow_study


def _assemble(football, tactic, gol):
    fixture, f = football_adapter.adapt(football)
    other, t = tactic_adapter.adapt(tactic)
    last, g = gol_adapter.adapt(gol)
    require(fixture == other == last, "fixture_mismatch")
    doc = dict(schema="feeds.v4", synthetic=True, football=f, tactic=t, gol=g)
    return fixture, json.dumps(doc, allow_nan=False, separators=(",", ":")).encode()


class ShadowRun:
    """Count each verified fixture once in this in-memory evaluation run."""

    def __init__(self, accepted=()):
        self._lock = Lock()
        require(type(accepted) in (list, tuple) and
                all(type(k) is str and len(k) == 64 and
                    all(c in "0123456789abcdef" for c in k) for k in accepted),
                "invalid_receipts")
        self._accepted = set(accepted)

    def receipts(self):
        """For the trusted caller's local checkpoint. No automatic IO."""
        with self._lock:
            return tuple(sorted(self._accepted))

    @isolated()
    def evaluate(self, raw_panel, football, tactic, gol):
        try:
            require(type(raw_panel) is bytes and len(raw_panel) <= MAX_INPUT, "size")
            fixture, feeds = _assemble(football, tactic, gol)
            result = prematch.audit(raw_panel, feeds)
            if result["status"] != "SHADOW_ONLY":
                return dict(status="ABSTAIN", reason=result["reason"])
            key = shadow_study.verify(raw_panel, fixture)
            legacy = shadow_study.digest([fixture.league, fixture.kickoff_ts,
                                          fixture.home_id, fixture.away_id, "1X2"])
            with self._lock:
                require(legacy not in self._accepted and key not in self._accepted, "fixture_already_counted")
                self._accepted.add(key)
            return result
        except Reject as exc:
            return dict(status="ABSTAIN", reason=exc.args[0])
        except (ValueError, TypeError, RecursionError, OverflowError, OSError):
            return dict(status="ABSTAIN", reason="invalid_input")


def _read(path, limit):
    if str(path).startswith(("//", "\\\\")) or path.is_symlink() or not path.is_file():
        raise OSError
    with path.open("rb") as stream:
        return stream.read(limit + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("panel", "football", "tactic", "gol"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        return ShadowRun().evaluate(_read(args.panel, MAX_INPUT), _read(args.football, LIMIT),
                                    _read(args.tactic, LIMIT), _read(args.gol, LIMIT))
    except OSError:
        return dict(status="ABSTAIN", reason="input_file")


if __name__ == "__main__":
    print(json.dumps(main(), sort_keys=True, allow_nan=False))
