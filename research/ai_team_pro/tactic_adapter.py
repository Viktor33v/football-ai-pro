"""TACTIC AI PRO synthetic corner and card lines. No positional guessing."""
from decimal import Decimal
from adapter_input import number, read, verify_snapshot
from quality import require, shape


def _pick(row, line, index):
    shape(row, "line", "expected", "p")
    require(type(row["line"]) is Decimal and row["line"] == Decimal(line), "adapter_line")
    return {"picks": {index: [{"expected": number(row["expected"], 30), "p": number(row["p"])}]}}


def adapt(raw):
    fixture, feed, v = read(raw, "tactic.snapshot.v1", "corners", "cards")
    feed["corners"] = _pick(v["corners"], "8.5", "0")
    feed["cards"] = _pick(v["cards"], "3.5", "1")
    verify_snapshot(raw, "tactic.snapshot.v1")
    return fixture, feed
