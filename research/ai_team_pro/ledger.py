"""Optimistic concurrency for a dedicated, versioned research file."""
import base64
import binascii
import copy
import hashlib
import json
import random
import re
import time
from datetime import date, timedelta

from benchmark import parse
from transport import BRANCH, Stop, remaining, request, today

DAILY = 32
RUN_CAP = 12
RETENTION = 35
REASONS = frozenset(("reserved", "ok", "values", "inconsistent", "invalid_choices",
                     "empty_content", "missing_content", "max_tokens", "duplicate_key",
                     "nonfinite", "content_type", "wrong_type", "field_set", "not_object",
                     "unfinished", "markdown", "truncated_json", "invalid_json", "unknown"))
STATES = ("PENDING", "PASS", "FAIL", "NOT_EVALUATED")
SLOTS = {f"{i}:{s}" for i in range(3) for s in ("math", "full")}


def canonical(state):
    return (json.dumps(state, separators=(",", ":"), sort_keys=True, allow_nan=False)
            + "\n").encode()


def encode(state):
    return canonical(dict(state, checksum=hashlib.sha256(canonical(state)).hexdigest()))


def blob(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()


def check_date(value):
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError


def load_state(raw):
    try:
        state = parse(raw)
        if not isinstance(state, dict) or state.pop("checksum", None) != hashlib.sha256(canonical(state)).hexdigest():
            raise ValueError
        if set(state) != {"version", "days", "runs"} or type(state["version"]) is not int or state["version"] != 5:
            raise ValueError
        days = state["days"]
        for d, n in days.items():
            check_date(d)
            if type(n) is not int or not 0 <= n <= DAILY:
                raise ValueError
        counts = {}
        for rid, slots in state["runs"].items():
            check_date(rid)
            if not slots or not set(slots) <= SLOTS or sum(map(len, slots.values())) > RUN_CAP:
                raise ValueError
            for slot, entries in slots.items():
                if type(entries) is not list or len(entries) not in (1, 2):
                    raise ValueError
                if len(entries) == 2 and entries[0]["status"] != "NOT_EVALUATED":
                    raise ValueError
                if slot.endswith(":full") and slots[slot[0]+":math"][-1]["status"] != "PASS":
                    raise ValueError
                for e in entries:
                    if set(e) != {"day", "status", "hits", "reason"} or e["status"] not in STATES:
                        raise ValueError
                    if e["reason"] not in REASONS:
                        raise ValueError
                    d = e["day"]
                    if d not in days or d < rid:
                        raise ValueError
                    counts[d] = counts.get(d, 0) + 1
                    if counts[d] > days[d]:
                        raise ValueError
                    n = e["hits"]
                    limit = 5 if slot.endswith(":math") else 20
                    if e["status"] in ("PASS", "FAIL"):
                        if type(n) is not int or not 0 <= n <= limit or (e["status"] == "PASS" and n != limit):
                            raise ValueError
                    elif n is not None:
                        raise ValueError
        return state
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError, OverflowError):
        raise Stop("ledger_invalid") from None


class GitStore:
    def __init__(self, send=request):
        self.send = send

    def read(self, end):
        result = self.send("read", end)
        try:
            raw = base64.b64decode(result["content"].replace("\n", ""), validate=True)
            if result["sha"] != blob(raw):
                raise ValueError
            return raw
        except (KeyError, TypeError, ValueError, AttributeError, binascii.Error):
            raise Stop("ledger_invalid") from None

    def cas(self, old, new, end):
        body = dict(branch=BRANCH, sha=blob(old), content=base64.b64encode(new).decode(),
                    message="[skip ci] [skip render] Record AI Team research progress")
        result = self.send("write", end, body)
        try:
            if result["content"]["sha"] != blob(new) or not re.fullmatch("[0-9a-f]{40}", result["commit"]["sha"]):
                raise ValueError
        except (TypeError, KeyError, ValueError):
            raise Stop("cas_unconfirmed") from None


class Ledger:
    """One qualification per UTC start date. A restart uses the same start date."""
    def __init__(self, store, rid, end, clock=today):
        self.store, self.rid, self.end, self.clock = store, rid, end, clock
        self.raw = store.read(end)
        self.state = load_state(self.raw)
        self.window()

    def window(self):
        day = self.clock()
        floor = (date.fromisoformat(day) - timedelta(days=RETENTION-1)).isoformat()
        try:
            check_date(self.rid)
        except (ValueError, TypeError):
            raise Stop("run_date") from None
        if not floor <= self.rid <= day or max(self.state["days"], default=day) > day:
            raise Stop("run_date")
        return day, floor

    def entries(self, slot):
        return self.state["runs"].get(self.rid, {}).get(slot, [])

    def transact(self, edit):
        for attempt in range(64):
            remaining(self.end)
            day, floor = self.window()
            state = copy.deepcopy(self.state)
            for key in ("days", "runs"):
                state[key] = {k: v for k, v in state[key].items() if k >= floor}
            edit(state, state["runs"].setdefault(self.rid, {}), day)
            new = encode(state)
            load_state(new)
            remaining(self.end)
            try:
                self.store.cas(self.raw, new, self.end)
            except Stop as exc:
                if exc.code != "cas_conflict":
                    raise
                pause = random.uniform(0.001, min(.25, .005 * (attempt+1)))
                if pause >= remaining(self.end):
                    raise Stop("deadline")
                time.sleep(pause)
                self.raw = self.store.read(self.end)
                self.state = load_state(self.raw)
                continue
            self.raw, self.state = new, state
            remaining(self.end)
            return day
        raise Stop("cas_exhausted")

    def reserve(self, slot):
        def edit(state, slots, day):
            entries = slots.setdefault(slot, [])
            if entries and (entries[-1]["status"] != "NOT_EVALUATED" or len(entries) >= 2):
                raise Stop("already_claimed")
            if sum(map(len, slots.values())) >= RUN_CAP:
                raise Stop("run_cap")
            used = state["days"].get(day, 0)
            if used >= DAILY:
                raise Stop("quota")
            state["days"][day] = used+1
            entries.append(dict(day=day, status="PENDING", hits=None, reason="reserved"))

        day = self.transact(edit)
        if day != self.clock():
            raise Stop("utc_changed")
        return day

    def finish(self, slot, metrics):
        def edit(state, slots, day):
            item = slots[slot][-1]
            if item["status"] != "PENDING":
                raise Stop("checkpoint_conflict")
            reason = metrics.get("reason", "unknown")
            if reason.startswith("wrong_type_"):
                reason = "wrong_type"
            item.update(status=metrics["status"], hits=metrics["hits"],
                        reason=reason if reason in REASONS else "unknown")

        self.transact(edit)
