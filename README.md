```text
               ########### ########                       ##########
              ############  ########                     ###########
             ##############  ########                  #############
            ################  ########                ##############
           ########  ########  ########              ###############
          ########    ########  ########            ################
         ########      ########  ########          ######## ########
        #########       ########  ########        ########  ########
        #########################  ########      #######    ########
       ###########################  ########    #######     ########
      #############################  ######## ########      ########
     ###############################  ###############       ########
    #########               #########  #############        ########
   #########                 #########  ###########         ########
  #########                   #########  #########          ########

                         A G E N T   M E S H
```

# Agent Mesh

A swarm of AI agents that works on software tasks. Agents (triage, developer,
reviewer, security reviewer, and roles you define) take jobs from Redis queues,
a supervisor starts and stops them within your limits, and a live dashboard shows
what they are doing. Work is approved only when the project's checks pass.

![3D view: a developer agent working on a task, linked to its queue, model and repository](docs/screenshots/overview-3d.png)

- [Dependencies](#dependencies)
- [Install](#install)
- [Run](#run)
- [Using it](#using-it)
- [Models and logins](#models-and-logins)
- [Containers](#containers)
- [Operating it](#operating-it)
- [Limitations](#limitations)

## Dependencies

Developed and tested on macOS. Linux is expected to work but has only been used
inside the containers; Windows has not been tried.

### Required

| Tool | Minimum | Tested with | Purpose |
|---|---|---|---|
| Python | 3.13 | 3.13.16 | the swarm itself |
| uv | 0.5.0 | 0.14.0 | Python environment and packages |
| Git | 2.17.0 | 2.51.0 | a worktree per job |
| Docker | 20.10.0 | 28.4.0 | runs Redis |
| Docker Compose | 2.1.1 | 2.39.2 | starts the services |
| Redis server | 7.0.0 | 8 (image in `compose.yaml`) | queues and shared memory; Docker provides it |

### Model CLIs (only for the providers you use)

None is needed for the default `mock` provider, which calls no model.

| Provider | CLI | Minimum | Install |
|---|---|---|---|
| Anthropic | `claude` | 2.1.358 | `npm install -g @anthropic-ai/claude-code` |
| OpenAI | `codex` | 0.160.0 | `npm install -g @openai/codex` |
| Google | `gemini` | 0.74.1 | `npm install -g @google/gemini-cli` |
| xAI | `grok` | 1.0.25 | follow xAI's instructions |

These minimums are recent baselines, not proven lower limits.

### Optional

- `gh` or `glab`: importing issues and opening draft pull requests.
- Node.js (tested with 24.10.0): the `npm` installs above and the dashboard's
  JavaScript tests.

### Python packages

Installed by `uv` at the versions locked in `uv.lock`: redis 8.2.1, pydantic
2.14.4, fastapi 0.170.2, uvicorn 0.58.0, psutil 7.2.2, pytest 9.2.0, ruff 0.17.8,
and httpx 0.29.0 for tests. The dashboard has no JavaScript dependencies.

## Install

1. Install the required tools. On macOS with [Homebrew](https://brew.sh):

       brew install git uv
       brew install --cask docker-desktop   # then open Docker Desktop once

   `uv` downloads Python 3.13 if you do not have it.

2. In the project folder, install the packages and create the passwords:

       uv sync
       uv run swarm init                # random Redis and dashboard passwords in .env

3. Start Redis and check the setup:

       docker compose up -d --wait
       uv run swarm doctor

   `doctor` lists each tool with its minimum version. `FAIL` must be fixed;
   `warn` is a CLI that no role uses.

## Run

In two terminals:

    uv run swarm dashboard              # terminal 1
    uv run swarm up                     # terminal 2

Open http://127.0.0.1:8799 and sign in as `swarm` with `DASHBOARD_PASSWORD` from
`.env`. Then press **New task**, or from a third terminal:

    uv run swarm submit                 # a sample bug on the sample project

Stop with Ctrl+C in both terminals (running jobs get up to 110 seconds to finish), then
`docker compose stop`.

| Address | What |
|---|---|
| http://127.0.0.1:8799 | Dashboard |
| http://127.0.0.1:5541 | Redis Insight (add `redis:6379` with `REDIS_PASSWORD`) |
| 127.0.0.1:6411 | Redis |

Mock agents finish in about a second. To watch them work, slow them down, and add
the security audit:

    SWARM_MOCK_DELAY=10 SWARM_MOCK_SECURITY=1 uv run swarm up

## Using it

### Creating tasks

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

![New task form with repository and starting role](docs/screenshots/new-task.png)

### Dashboard

A 3D view of queues, agents and resources (drag to rotate, scroll to zoom,
Shift-drag to pan, click to inspect, double-click to focus), a flat node view,
a task list, infrastructure tables, an activity panel and a task inspector.
Keys: Cmd/Ctrl+K new task, F fit, 0 reset, / search, Esc clear.

It has no build step and no third-party scripts: the 3D view is drawn in SVG,
so it needs no WebGL. Updates arrive over server-sent events, one snapshot a
second, paused while the tab is hidden. Geist fonts are used if installed.
`?fixture=100` shows made-up agents for testing layout and speed.

Under **Tasks**, the arrow on a row unfolds that run's history: each agent step
with its start, finish, duration and outcome.

![Flat view of queues, agents and resources](docs/screenshots/overview-flat.png)

![Task list with one run unfolded into its agent steps](docs/screenshots/tasks-run-history.png)

### Settings

The gear button edits agents (model, login, count, grants), budget, limits,
repositories and credentials, each with a connection test. It writes
`swarm.toml` (comments kept) and `.env`; the supervisor restarts the affected
agents after their current job. Credentials can be set or cleared, never read
back. Check commands, Redis and the dashboard password can only be edited by
hand. Saving requires `DASHBOARD_PASSWORD`. Worker containers are not
restarted by this: recreate them with `docker compose`.

Each role has one provider and optional model name (`model` in `swarm.toml`),
passed as `--model` to its CLI. A task's text does not choose it. The name is
only checked when a job runs.

Settings live in `swarm.toml` and secrets in `.env`.

![Agent settings, with the New role control](docs/screenshots/settings-agents.png)

### Your own roles

Settings → Agents → **New role**: give it a name, instructions and a type,
either *edits files* or *approves or rejects*. Choose its model, how many agents,
and who it hands work to. It gets its own queue without a restart. Tick "Triage
may choose this role", or pick it under **Start with** in New task (that skips
triage, and with it the security-review decision). A verdict role can also run
after the checks: set it on the Reviewer. Nothing is approved unless the checks
passed on that revision. Only people create roles, never agents. Worker
containers in `compose.yaml` exist for the built-in roles only.

### Issues and pull requests

    uv run swarm import owner/repo --label swarm     # uses your gh login
    uv run swarm publish owner/repo task-1234abcd    # draft PR, only for approved tasks

`--forge gitlab` uses `glab`. Use a separate `SWARM_PREFIX` per repository.

## Models and logins

Set each role's **Provider** and **Login** in Settings → Agents. The reviewer
calls no model: it runs `[checks]`.

**`subscription`** uses the account the CLI is signed in to, including a company
seat. Sign in once per tool, as the OS user that runs the swarm:

    claude auth login           # add --sso for single sign-on
    codex login
    gemini                      # choose Google sign-in
    grok login

Without a browser, `claude setup-token` gives a token to save as
`CLAUDE_CODE_OAUTH_TOKEN`. Company Gemini licences usually also need
`GOOGLE_CLOUD_PROJECT`, which agents only receive through a grant (untested).

**`api_key`** reads `ANTHROPIC_API_KEY`, `CODEX_API_KEY`, `GEMINI_API_KEY` or
`XAI_API_KEY`, set under Settings → Credentials or in `.env`.

Cloud contracts (AWS Bedrock, Google Vertex AI, Azure) are not supported.

`[budget]` caps time, cost and calls. Codex and Gemini report no cost, so only the
call cap limits them.

## Containers

Optional: run agents with hard CPU and memory limits, one CLI per image, instead of `swarm up`. There is no Grok image.

    DEVELOPER_IMAGE=worker-claude TRIAGE_IMAGE=worker-claude SECURITY_IMAGE=worker-codex \
      docker compose --profile workers up -d --build
    docker compose --profile workers run --rm developer submit --skip-checks

Containers use API keys (or `CLAUDE_CODE_OAUTH_TOKEN`). Their number is fixed
(`--scale developer=2`): `swarm up` manages host processes only. To give a
container a grant, also add the variable to its service in `compose.yaml`.

## Operating it

### Restarts

Tasks, queues, task history, agent names and shared memory live in Redis, which
writes to disk every second; repositories and artifacts live in `.swarm/`.
After restarting the dashboard or `swarm up`, nothing needs redoing: an open
page reconnects, and unfinished jobs are picked up again (each interruption
uses one of a task's three attempts). Stopping `swarm up` normally gives running
jobs up to 110 seconds to finish, then puts them back in the queue without using
an attempt; what the stopped model call cost is not counted. Workers left behind
by a killed supervisor are stopped by the next one.

Optionally, `swarm service install` starts both at login and restarts them if
they exit (`--dry-run` shows what it writes; `uninstall` removes it). Docker
must also start at login. The Linux (systemd) variant has not been tried.

### What happens when

- A worker dies: its job is taken over; results are saved only by the current owner.
- A rate limit: the job waits without using an attempt. API key fallback is opt-in.
- Over a soft resource limit: no new work. Over a hard limit: the newest job is requeued.
- An agent proposes a next step: code allows only the roles listed in `next`.

### Troubleshooting

| Symptom | Fix |
|---|---|
| `redis server ... not reachable` | `docker compose up -d --wait` |
| Redis rejects the password | `.env` changed after Redis was created: `docker compose up -d` |
| Dashboard shows "No supervisor" | start `uv run swarm up` |
| A task is refused when submitted | the message names the failed connection check |
| `swarm up` exits at once | a role's CLI or key is unusable: `uv run swarm doctor` |

### Development

    uv run swarm memory list | set NAME VALUE | verify NAME
    uv run swarm eval --mode both       # needs `swarm up` for the swarm side
    uv run pytest && uv run ruff check .

The tests need Redis running. They also enforce the house style: lines of at
most 80 columns, and functions of at most 40 lines.

## Limitations

### Security

- Grants decide which variables a role receives. They are **not a sandbox**: on the
  host an agent can read your home folder, and inside a container it runs as the
  same user as its worker, which holds the Redis password.
- Claude gets no shell tool. Codex has a shell inside its own sandbox.
- Run untrusted repositories only in containers. There is no credential broker yet.

### Not verified

- Gemini adapter (installed CLI too old) and Grok adapter (not signed in).
- `import`/`publish` against real GitHub or GitLab (tested with a stand-in).
- A full multi-agent run on real models, and your own roles on a real model.
- A meaningful comparison in `eval`: the mock solves one of the three `evals/` cases.
- Company (SSO) logins.

## Licence

[MIT](LICENSE)
