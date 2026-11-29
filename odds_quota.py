"""Durable, fail-closed reservations for the 500-credit The Odds API plan."""
import base64
from hashlib import sha256
import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PLAN = 500
LIMIT = 450
PER_CYCLE = 4
BRANCH = "odds-quota"
PATH = ".odds/ledger.json"


def receipt(headers):
    try:
        values = tuple(int(headers[name]) for name in (
            "x-requests-used", "x-requests-remaining", "x-requests-last"
        ))
    except (KeyError, TypeError, ValueError):
        return None
    used, remaining, last = values
    if min(values) < 0 or used + remaining != PLAN or last > used:
        return None
    return values


class GithubLedger:
    """Compare and swap a non-secret journal on a branch separate from main."""

    def __init__(self, repository, token, commit):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or not token or not re.fullmatch(r"[a-f0-9]{40}", commit):
            raise ValueError("invalid ledger configuration")
        self.url = f"https://api.github.com/repos/{repository}"
        self.token = token
        self.commit = commit

    @classmethod
    def configured(cls):
        return cls(os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("ODDS_LEDGER_TOKEN", ""),
                   os.environ.get("GITHUB_SHA", ""))

    def request(self, path, method="GET", data=None):
        request = Request(f"{self.url}/{path}", method=method,
                          data=json.dumps(data).encode() if data is not None else None,
                          headers={"Accept": "application/vnd.github+json",
                                   "Content-Type": "application/json",
                                   "Authorization": f"Bearer {self.token}",
                                   "X-GitHub-Api-Version": "2022-11-28"})
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    def read(self):
        try:
            content = self.request(f"contents/{PATH}?ref={BRANCH}")
        except HTTPError as error:
            if error.code != 404:
                raise
            try:
                self.request(f"git/ref/heads/{BRANCH}")
            except HTTPError as ref_error:
                if ref_error.code != 404:
                    raise
                self.request("git/refs", "POST", {"ref": f"refs/heads/{BRANCH}", "sha": self.commit})
            return None, {}
        return content["sha"], json.loads(base64.b64decode(content["content"]))

    def write(self, sha, state):
        payload = {"branch": BRANCH, "message": "Reserve odds API credits",
                   "content": base64.b64encode(json.dumps(state, sort_keys=True).encode()).decode()}
        if sha is not None:
            payload["sha"] = sha
        self.request(f"contents/{PATH}", "PUT", payload)


def plan(record, now, used, identity, keys):
    """Calculate a bounded debit without changing the journal."""
    utc = now.utctimetuple()
    month = f"{utc.tm_year:04d}-{utc.tm_mon:02d}"
    absolute = int(now.timestamp())
    slot = absolute // 21600
    if absolute % 21600 >= 21570:
        return [], "cycle_boundary", None
    sha, state = record
    if sha is not None and (not isinstance(state, dict)
            or set(state) != {"month", "slot", "ceiling", "attempts"}
            or not isinstance(state["month"], str) or not re.fullmatch(r"\d{4}-\d{2}", state["month"])
            or type(state["slot"]) is not int or type(state["ceiling"]) is not int
            or not 0 <= state["ceiling"] <= LIMIT
            or not isinstance(state["attempts"], list) or len(state["attempts"]) > PER_CYCLE
            or not all(isinstance(key, str) and re.fullmatch(r"[a-f0-9]{64}", key) for key in state["attempts"])
            or state["month"] > month or state["slot"] > slot):
        raise ValueError("invalid quota ledger")
    spent = state.get("ceiling", 0) if state.get("month") == month else 0
    attempts = state.get("attempts", []) if state.get("slot") == slot else []
    available = min(LIMIT - max(spent, used), PER_CYCLE - len(attempts))
    if available <= 0:
        reason = "monthly_limit" if max(spent, used) >= LIMIT else "cycle_limit"
        return [], reason, None
    hashes = {key: sha256(json.dumps([*identity, key]).encode()).hexdigest() for key in keys}
    selected = [key for key, digest in hashes.items() if digest not in attempts][:available]
    if not selected:
        return [], "already_requested", None
    return selected, None, {"month": month, "slot": slot, "ceiling": max(spent, used) + len(selected),
                            "attempts": attempts + [hashes[key] for key in selected]}


def reserve(ledger, record, now, used, identity, keys):
    """Save a worst-case debit before sending a request; never refund ambiguity."""
    selected, reason, state = plan(record, now, used, identity, keys)
    if state is not None:
        ledger.write(record[0], state)
    return selected, reason
