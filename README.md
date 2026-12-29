# agents-mesh

Agents (triage, developer, reviewer, security reviewer) coordinating through Redis
Streams, with a supervisor, shared memory and a live dashboard. Design notes:
`redis-agent-swarm.md`.

## Start

Needs Python 3.13, Git, Docker with Compose and `uv`; model CLIs are not installed for you.

    uv run swarm init               # random Redis and dashboard passwords in .env
    docker compose up -d --wait
    uv run swarm doctor
    uv run swarm dashboard          # http://127.0.0.1:8799, user "swarm", password in .env
    uv run swarm up                 # another terminal
    uv run swarm submit

Settings are in `swarm.toml`, secrets in `.env`. Redis Insight: http://127.0.0.1:5541
(add `redis:6379` with `REDIS_PASSWORD`).

## Real models

Set a role's `provider` to `claude`, `codex`, `gemini` or `grok` and `auth` to
`subscription` or `api_key`. The reviewer calls no model: it runs `[checks]`.
`[budget]` caps time, cost and calls. Codex and Gemini report no cost, so only the
call cap limits them.

## Containers

Hard CPU and memory limits, one CLI per image:

    DEVELOPER_IMAGE=worker-claude TRIAGE_IMAGE=worker-claude SECURITY_IMAGE=worker-codex \
      docker compose --profile workers up -d --build
    docker compose --profile workers run --rm developer submit

Containers use API keys (or `CLAUDE_CODE_OAUTH_TOKEN`). Their number is fixed
(`--scale developer=2`): `swarm up` manages host processes only. To give a
container a grant, also add the variable to its service in `compose.yaml`.

## Creating tasks

Use the **New task** form on the dashboard, or the command line:

    uv run swarm submit "Add a --dry-run flag"                 # on the sample project
    uv run swarm submit "Add a --dry-run flag" --repo my-app   # on your repository

Add your repositories to `swarm.toml` as `[repositories.<name>]` with either
`path = "..."` (a local git repository; only committed code is copied) or
`forge` and `project`. Each gets its own copy under `.swarm/projects/`.
Checks install the project's dependencies and run its tests on your machine,
so add only code you trust.

Before a task is queued, the swarm checks Redis, the repository, each model
login or API key, and each granted token or database address. A failure queues
nothing; `--skip-checks` overrides it on the command line. No model is called.
`swarm doctor` shows the same model and grant checks.

Limits of these checks: they run on the host, not inside worker containers; a
Gemini subscription login cannot be verified; database logins are not tried,
only whether the server answers; and a credential can still expire later.

## Issues and pull requests

    uv run swarm import owner/repo --label swarm     # uses your gh login
    uv run swarm publish owner/repo task-1234abcd    # draft PR, only for approved tasks

`--forge gitlab` uses `glab`. Use a separate `SWARM_PREFIX` per repository.

## Shared memory, evaluation, tests

    uv run swarm memory list | set NAME VALUE | verify NAME
    uv run swarm eval --mode both    # needs `swarm up` for the swarm side
    uv run pytest && uv run ruff check .

## What happens when

- A worker dies: its job is taken over; results are saved only by the current owner.
- A rate limit: the job waits without using an attempt. API key fallback is opt-in.
- Over a soft resource limit: no new work. Over a hard limit: the newest job is requeued.
- An agent proposes a next step: code allows only the roles listed in `next`.

## Security limits

- Grants decide which variables a role receives. They are **not a sandbox**: on the
  host an agent can read your home folder, and inside a container it runs as the
  same user as its worker, which holds the Redis password.
- Claude gets no shell tool. Codex has a shell inside its own sandbox.
- Run untrusted repositories only in containers. There is no credential broker yet.

## Not verified

- Gemini adapter (installed CLI too old) and Grok adapter (not signed in).
- `import`/`publish` against real GitHub or GitLab (tested with a stand-in).
- A full multi-agent run on real models, and a meaningful comparison: the mock only
  solves one of the three `evals/` cases.
