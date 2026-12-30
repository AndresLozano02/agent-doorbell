# agent-doorbell

Two small ways to wake an AI agent **only when there is something to do**, without letting anything
that rings the bell decide what the agent does.

1. **A tag.** Touch an NFC tag with a phone and one saved order runs.
2. **A cheap watcher.** A small model looks at an inbox every few minutes. A script with no model
   wakes the expensive agent only if a thread you asked to follow has something new.

```mermaid
flowchart LR
  T[NFC tag + phone] -- order name + phone key --> N[n8n: list, hours,<br/>repeats]
  W[Cheap agent<br/>reads the inbox] --> F[(inbox.json)]
  F --> S[wake.py, every minute<br/>no model]
  U[(followups.json)] --> S
  N -- runs a saved order --> A[Agent server]
  S -- runs a saved order --> A
```

I built this for the personal agents on my own server. This repo is a cleaned-up version: the
workflow is the same one with names, addresses and orders replaced, and `wake.py` is a tidier
rewrite of the script I run.

## Decisions worth explaining

- **The phone never sends instructions.** It sends an order name. What the agent does lives on the
  server, so a leaked phone key can only run orders on the list, during their hours.
- **The agent server token never reaches the phone.** It stays in n8n's credentials.
- **Retries cannot act twice.** The request id is derived from the previous run (tag) or from the
  messages themselves (watcher), and the server runs each id once. If the reply gets lost, trying
  again is safe.
- **A scan by accident does nothing.** Each tag has hours, which may cross midnight, and a cooldown.
  A failed run can be retried at once.
- **The phone always gets a plain answer**, such as "Already on its way. I did not repeat it."
- **One switch stops everything.** Pausing the watcher also stops automatic answers, and old inbox
  data is ignored.

## What it costs to wait

Measured on my setup in December 2026, in USD:

| | Cost |
|---|---|
| Watcher looks at the inbox (small model) | 0.005 to 0.01 |
| Main agent wakes up and finds nothing to do | 0.08 |
| `wake.py` decides whether to wake it | 0 |

That gap is the reason for splitting the job in two.

## Run the tests

```sh
npm ci && npm test                       # the tag workflow
python -m unittest discover -s test -v   # the watcher, against a fake agent server
```

The workflow tests run the expression stored inside [`n8n/doorbell.json`](n8n/doorbell.json), not a
copy, so they cannot drift apart. `wake.py` needs only Python 3.11+ (on Windows, also `tzdata`).

## Use it

**Agent server.** Any server with these three calls works. I use [Nod](https://github.com/n8n-io/nod).

| Call | Expected |
|---|---|
| `GET /api/schedules` | list with `id`, `enabled`, `revision`, `activeRun`, `lastRun` |
| `POST /api/schedules/:id/run` | body `requestId`, `expectedRevision`; runs each `requestId` once; 409 if busy |
| `PATCH /api/schedules/:id` | body `enabled`, `expectedRevision` |

**Tag.** Import `n8n/doorbell.json`, edit the *Tags* node and create the two credentials named in the
note. In iOS Shortcuts, add an NFC automation that sends a POST to `/webhook/agent-doorbell` with the
header `X-Doorbell-Key` and the JSON body `{"order": "test"}`, then shows the response.

**Watcher.** Copy `watcher/config.example.json` to `watcher/config.json` and run it from cron:

```
* * * * * cd /opt/agent-doorbell && AGENT_SERVER_TOKEN=... python3 watcher/wake.py watcher/config.json
```

Your cheap agent writes `inbox.json`. `followups.json` says which threads you want answered:

```json
{ "messages": [{ "thread": "Supplier", "id": "msg-81" }] }
```
```json
[{ "id": "f1", "thread": "Supplier", "active": true, "until": "2026-01-15T22:00:00-06:00",
   "stop_watcher_when_done": true }]
```

## Limits

- The agent itself is not included. This only decides when to wake it.
- It relies on the server honouring `requestId`. Without that, a retry could act twice.
- Waking an agent grants it whatever the saved order allows. Orders that send messages should say
  exactly what may be sent, and to whom.

Built with [Claude Code](https://claude.com/claude-code).
