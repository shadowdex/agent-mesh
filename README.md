# agents-mesh

First milestone of the design in `redis-agent-swarm.md`: a developer and a reviewer
worker passing jobs through Redis Streams, with mock models.

## Requirements

Python 3.13, Git, Docker with Compose, and `uv`. Nothing installs these or the
model CLIs for you. `swarm doctor` checks commands and minimum versions (listed in
`swarm/requirements.py`) and exits with an error if something needed is missing.
CLIs that no worker is configured to use only produce a warning.

## Run

    docker compose up -d --wait
    uv sync
    uv run swarm doctor
    uv run swarm dashboard          # http://127.0.0.1:8799
    uv run swarm worker developer   # in another terminal
    uv run swarm worker reviewer    # in another terminal
    uv run swarm submit

Redis Insight is on http://127.0.0.1:5541 (add the database `redis:6379`).

## Scaling and limits

    uv run swarm up     # instead of starting workers by hand

It starts and retires workers according to `min`, `max` and `[limits]` in
`workers.toml` (restart it after a change).

| Situation | What happens |
|---|---|
| Over a soft CPU or memory limit | Drain: no new workers or jobs, idle extras retire in `retire_order` |
| Below both `resume_below_*` values | Back to normal |
| Over a hard limit for `hard_samples` checks | `requeue_newest`: the newest job's process group is killed and the job requeued without using an attempt. `drain`: nothing more |

The last running job is never stopped, so the swarm keeps making progress. A
stopped job starts again from the beginning; its partial work is lost. These are
sampled limits, not a hard cap, and Redis (in Docker) is not counted. A true cap
needs containers with CPU and memory limits. Run only one supervisor.

## Test

    uv run pytest
    uv run ruff check .

## How recovery works

- A job stays pending until `XACK`. After `SWARM_IDLE_MS` another worker takes it over.
- The result and the follow-up job are saved in one Lua script, only if the worker
  still owns the task.
- A live worker resets the idle time of its job while it works.
- A rate-limited job is parked in a sorted set without using up an attempt.

## Simulate trouble (mock only)

`SWARM_MOCK_DELAY`, `SWARM_MOCK_RATE_LIMIT`, `SWARM_MOCK_RETRY_AFTER`,
`SWARM_MOCK_BAD_FIRST`, `SWARM_CRASH_AT=before_save|after_save`

## Not done yet

- CLI adapters (Claude, Codex, Gemini, Grok) and fallback to an API key
- Triage worker and GitHub pull requests
- Worker containers and per-task virtual environments. The reviewer runs the
  repository's tests directly on your machine: only use the sample repository.
- Pinned image digests (`uv.lock` pins the Python packages)
