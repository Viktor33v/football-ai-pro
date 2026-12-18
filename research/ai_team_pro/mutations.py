"""Run first-order mutations on isolated copies of the audited local source."""
from pathlib import Path
import subprocess
import sys
import tempfile

CASES = (
    ("tolerance", "TOLERANCE = 5e-7", "TOLERANCE = 5e-4"),
    ("DC sign", "1.6, 1.1, -0.05", "1.6, 1.1, 0.05"),
    ("win vs draw", "i > j)", "i >= j)"),
    ("BTTS", "i*j > 0", "i+j > 0"),
    ("handicap push", "i-j == 1", "i-j == 2"),
    ("DNB refund", "win*.8-loss", "win*.8-loss-draw"),
    ("corners", "over(9.5, 9.5)", "over(9.5, 8.5)"),
    ("equality regression", "abs(v) <= TOLERANCE for v in identities", "v == 0 for v in identities"),
)


def run():
    here = Path(__file__).resolve().parent
    source = (here/"benchmark.py").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(dir=here) as tmp:
        path = Path(tmp)
        (path/"test_team.py").write_bytes((here/"test_team.py").read_bytes())
        (path/"numeric.py").write_bytes((here/"numeric.py").read_bytes())
        for label, target, fault in (("baseline", "", ""),) + CASES:
            if target and source.count(target) != 1:
                raise RuntimeError("mutation target changed")
            changed = source.replace(target, fault, 1) if target else source
            (path/"benchmark.py").write_text(changed, encoding="utf-8")
            # Score only an assertion in a designated test. Other tests can
            # raise secondary exceptions when the mutant breaks an identity.
            method = {"tolerance":"test_tolerance",
                      "equality regression":"test_inconsistent_inside_tolerance"}.get(
                          label, "test_markets")
            selected = "test_team.Math." + method if target else "test_team"
            result = subprocess.run([sys.executable, "-B", "-S", "-m", "unittest", selected],
                                    cwd=tmp, capture_output=True, timeout=10)
            if not target:
                if result.returncode or b"Ran 0 tests" in result.stderr or b"OK" not in result.stderr:
                    raise RuntimeError("baseline failed")
                print("baseline test_team OK", flush=True)
            if target:
                if (result.returncode != 1 or ("FAIL: " + method).encode() not in result.stderr
                        or b"AssertionError" not in result.stderr or b"ERROR:" in result.stderr):
                    raise RuntimeError(label)
                print(label, "detected", selected)


if __name__ == "__main__":
    run()
