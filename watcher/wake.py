#!/usr/bin/env python3
"""Wake an expensive agent only when a cheap one has seen something worth answering.

Run it from cron every minute. It calls no model: it reads two small files and, if a thread
with an open follow-up has something new, runs one saved order on the agent server.

    AGENT_SERVER_TOKEN=... python3 wake.py config.json [--dry-run]
"""

import argparse
import hashlib
import json
import os
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


class Server:
    def __init__(self, base, token):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method, path, body=None):
        request = urllib.request.Request(
            self.base + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read() or b"null")


def read_json(path, default=None):
    """Missing or half-written files are normal: the watcher agent may be writing them now."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path, data):
    temporary = Path(f"{path}.tmp")
    temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def is_open(followup, now):
    return followup["active"] and datetime.fromisoformat(followup["until"]) >= now


def pending(config, followups, now):
    """New messages in threads that have an open follow-up, unless the inbox file is stale."""
    path = config["inbox"]
    inbox = read_json(path)
    if not inbox or now.timestamp() - os.path.getmtime(path) > config["inbox_max_age_seconds"]:
        return []
    threads = {f["thread"].casefold() for f in followups if is_open(f, now)}
    return [m for m in inbox["messages"] if m["thread"].casefold() in threads]


def tick(config, server, now=None, dry_run=False):
    """One pass. Returns a short word saying what happened."""
    now = now or datetime.now(ZoneInfo(config["time_zone"]))
    followups = read_json(config["followups"])
    if followups is None:
        return "no-followups-file"
    state = read_json(config["state"], {})
    if now.timestamp() - state.get("last_attempt", 0) < config["min_gap_seconds"]:
        return "too-soon"

    messages = pending(config, followups, now)
    finished = [
        f["id"]
        for f in followups
        if f.get("stop_watcher_when_done") and f["id"] not in state.get("stopped_for", [])
    ]
    stop = bool(finished) and not any(is_open(f, now) for f in followups)
    if not messages and not stop:
        return "nothing-new"

    # The same messages always give the same id, so retrying after a timeout cannot answer twice.
    fingerprint = json.dumps(sorted([m["thread"], m["id"]] for m in messages))
    batch = hashlib.sha256(fingerprint.encode()).hexdigest()
    if messages and state.get("batch") == batch:
        return "already-answered"

    today = now.date().isoformat()
    count = state.get("count", 0) if state.get("day") == today else 0
    if messages and count >= config["max_per_day"]:
        return "daily-limit"
    if dry_run:
        return "would-stop-watcher" if stop else "would-wake"

    state["last_attempt"] = now.timestamp()
    save_json(config["state"], state)
    schedules = {s["id"]: s for s in server.call("GET", "/api/schedules")}
    watcher = schedules[config["watcher_schedule"]]

    if stop:
        if watcher["enabled"]:
            server.call(
                "PATCH",
                f"/api/schedules/{watcher['id']}",
                {"enabled": False, "expectedRevision": watcher["revision"]},
            )
        state["stopped_for"] = (state.get("stopped_for", []) + finished)[-50:]
        save_json(config["state"], state)
        return "stopped-watcher"

    # One switch for everything: pausing the watcher also stops automatic answers.
    if not watcher["enabled"]:
        return "watcher-off"

    responder = schedules[config["responder_schedule"]]
    try:
        server.call(
            "POST",
            f"/api/schedules/{responder['id']}/run",
            {
                "requestId": str(uuid.uuid5(uuid.NAMESPACE_URL, batch)),
                "expectedRevision": responder["revision"],
            },
        )
    except urllib.error.HTTPError as error:
        if error.code == 409:
            return "busy"  # still answering the previous batch; try again later
        raise
    state.update(batch=batch, day=today, count=count + 1)
    save_json(config["state"], state)
    return "woke"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args()
    config = json.loads(Path(options.config).read_text(encoding="utf-8"))
    token = os.environ.get("AGENT_SERVER_TOKEN", "")
    if not token and not options.dry_run:
        parser.error("set AGENT_SERVER_TOKEN")
    stamp = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
    try:
        print(stamp, tick(config, Server(config["server"], token), dry_run=options.dry_run))
    except (OSError, KeyError) as error:
        raise SystemExit(f"{stamp} failed, will retry: {error!r}") from error


if __name__ == "__main__":
    main()
