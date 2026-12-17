"""Optimistic concurrency for a dedicated, versioned research file."""
import base64
import binascii
import copy
import hashlib
import json
import random
import re
import secrets
import time
from datetime import date, timedelta

from benchmark import parse
from transport import BRANCH, Stop, remaining, request, today

from registry import DAILY, CAPS, V5_ORDER, slot_id, split_slot

RUN_CAP = 12
RETENTION = 35
REASONS = frozenset(("reserved", "ok", "values", "inconsistent", "invalid_choices",
                     "empty_content", "missing_content", "max_tokens", "duplicate_key",
                     "nonfinite", "content_type", "wrong_type", "field_set", "not_object",
                     "unfinished", "markdown", "truncated_json", "invalid_json", "unknown"))
CLOSURES = {"confirmed_sent", "confirmed_unsent", "abandoned_unknown"}
STATES = ("PENDING", "PASS", "FAIL", "NOT_EVALUATED", "CLOSED")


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


def migrate_v5(state):
    for rid, slots in state["runs"].items():
        moved = {}
        for old, entries in slots.items():
            if not re.fullmatch(r"[012]:(math|full)", old):
                raise ValueError
            key = slot_id(V5_ORDER[int(old[0])], old.split(":")[1])
            for i, item in enumerate(entries):
                if set(item) != {"day", "status", "hits", "reason"} or item["status"] == "CLOSED":
                    raise ValueError
                item["id"] = hashlib.sha256(canonical([rid, old, i, item])).hexdigest()[:32]
            moved[key] = entries
        state["runs"][rid] = moved
    state["version"] = 6


def product_used(state, day, product):
    return sum(item["day"] == day for slots in state["runs"].values()
               for key, entries in slots.items() if split_slot(key)[0] == product
               for item in entries)


def check_entry(e, stage, seen):
    closed = e["status"] == "CLOSED"
    keys = {"id", "day", "status", "hits", "reason"}
    if set(e) != (keys | {"resolution"} if closed else keys) or e["status"] not in STATES:
        raise ValueError
    if not re.fullmatch("[0-9a-f]{32}", e["id"]) or e["id"] in seen:
        raise ValueError
    seen.add(e["id"])
    if e["reason"] not in REASONS or ((closed or e["status"] == "PENDING") != (e["reason"] == "reserved")):
        raise ValueError
    if closed:
        audit = e["resolution"]
        if set(audit) != {"day", "reason", "evidence_sha256"} or audit["reason"] not in CLOSURES:
            raise ValueError
        check_date(audit["day"])
        if audit["day"] < e["day"] or not re.fullmatch("[0-9a-f]{64}", audit["evidence_sha256"]):
            raise ValueError
    hits = e["hits"]
    limit = {"math":5, "full":20, "canary":1, "shadow":1}[stage]
    if e["status"] in ("PASS", "FAIL"):
        if type(hits) is not int or not 0 <= hits <= limit or (e["status"] == "PASS" and hits != limit):
            raise ValueError
    elif hits is not None:
        raise ValueError


def load_state(raw):
    try:
        state = parse(raw)
        if not isinstance(state, dict) or state.pop("checksum", None) != hashlib.sha256(canonical(state)).hexdigest():
            raise ValueError
        if set(state) != {"version", "days", "runs"} or type(state["version"]) is not int:
            raise ValueError
        if state["version"] == 5:
            migrate_v5(state)
        if state["version"] != 6:
            raise ValueError
        days = state["days"]
        for d, n in days.items():
            check_date(d)
            if type(n) is not int or not 0 <= n <= DAILY:
                raise ValueError
        counts, seen = {}, set()
        for rid, slots in state["runs"].items():
            check_date(rid)
            if not slots or sum(len(v) for k,v in slots.items() if split_slot(k)[0] == "research") > RUN_CAP:
                raise ValueError
            for slot, entries in slots.items():
                product, model, stage = split_slot(slot)
                max_tries = 2 if stage in ("math", "full") else 1
                if type(entries) is not list or not 1 <= len(entries) <= max_tries:
                    raise ValueError
                if len(entries) == 2 and entries[0]["status"] != "NOT_EVALUATED":
                    raise ValueError
                if stage == "full" and slots[slot_id(model,"math")][-1]["status"] != "PASS":
                    raise ValueError
                for e in entries:
                    check_entry(e, stage, seen)
                    d = e["day"]
                    if d not in days or d < rid:
                        raise ValueError
                    counts[d] = counts.get(d, 0) + 1
                    if counts[d] > days[d]:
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
        self.claims = {}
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
        if self.rid > day or (self.rid < floor and self.rid not in self.state["runs"]) or max(self.state["days"], default=day) > day:
            raise Stop("run_date")
        return day, floor

    def entries(self, slot):
        return self.state["runs"].get(self.rid, {}).get(slot, [])

    def transact(self, edit):
        for attempt in range(64):
            remaining(self.end)
            day, floor = self.window()
            state = copy.deepcopy(self.state)
            # Preserve every unresolved attempt and its counters, even across retention.
            def keep(rid, slots):
                return rid >= floor or any(e["status"] == "PENDING" or e["day"] >= floor
                                           or e.get("resolution", {}).get("day", "") >= floor
                                           for history in slots.values() for e in history)
            state["runs"] = {k:v for k,v in state["runs"].items() if keep(k, v)}
            retained = {e["day"] for slots in state["runs"].values()
                        for hist in slots.values() for e in hist}
            state["days"] = {k:v for k,v in state["days"].items() if k >= floor or k in retained}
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
        product, model, stage = split_slot(slot)
        attempt = secrets.token_hex(16)

        def edit(state, slots, day):
            if self.rid < (date.fromisoformat(day)-timedelta(days=RETENTION-1)).isoformat():
                raise Stop("expired")
            entries = slots.setdefault(slot, [])
            if entries and (stage not in ("math", "full") or entries[-1]["status"] != "NOT_EVALUATED"
                            or len(entries) >= 2):
                raise Stop("already_claimed")
            if product == "research" and sum(len(v) for k,v in slots.items()
                                             if split_slot(k)[0] == product) >= RUN_CAP:
                raise Stop("run_cap")
            used = state["days"].get(day, 0)
            if used >= DAILY:
                raise Stop("quota")
            if product_used(state, day, product) >= CAPS[product]:
                raise Stop("product_quota")
            state["days"][day] = used+1
            entries.append(dict(id=attempt, day=day, status="PENDING", hits=None, reason="reserved"))

        day = self.transact(edit)
        self.claims[slot] = attempt
        if day != self.clock():
            raise Stop("utc_changed")
        return day

    def finish(self, slot, metrics):
        def edit(state, slots, day):
            item = slots[slot][-1]
            if item["status"] != "PENDING" or item["id"] != self.claims.get(slot):
                raise Stop("checkpoint_conflict")
            reason = metrics.get("reason", "unknown")
            if reason.startswith("wrong_type_"):
                reason = "wrong_type"
            item.update(status=metrics["status"], hits=metrics["hits"],
                        reason=reason if reason in REASONS else "unknown")

        self.transact(edit)

    def resolve(self, slot, attempt, reason, evidence_sha256):
        """Explicit terminal closure only. Never reclaim a reservation or grant a retry."""
        if reason not in CLOSURES or not re.fullmatch("[0-9a-f]{64}", evidence_sha256):
            raise Stop("evidence_required")

        def edit(state, slots, day):
            history = slots.get(slot)
            if not history or history[-1]["id"] != attempt or history[-1]["status"] != "PENDING":
                raise Stop("checkpoint_conflict")
            history[-1].update(status="CLOSED", resolution=dict(
                day=day, reason=reason, evidence_sha256=evidence_sha256))

        self.transact(edit)
