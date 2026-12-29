# A distributed AI agent swarm with Redis

## The idea

Run independent AI workers side by side. Give them a common place to record discoveries, a way to announce changes, and queues from which they can claim work. A worker can finish and disappear while its findings remain available to the rest of the team.

Consider a database agent that changes an invoice schema. It saves version 4 in Redis and announces the change. The backend agent reads the new schema, the test agent checks compatibility, and the documentation agent updates examples. Each worker can act independently because they agree on where to find the schema and how to identify its version.

This design is most useful when work can proceed concurrently and one worker's discoveries change what others should do. For a fixed sequence of steps, a single workflow is usually simpler to operate.

## What runs where

An **agent** is a program with an identity, instructions, tools, a model configuration, and an execution loop. Spawning one usually starts a process or container that calls a hosted model. Several workers can use the same model with different instructions, or each can use a different provider.

| Component | Responsibility |
|---|---|
| Agent runtime | Read tasks, select context, call models, execute permitted tools, record results |
| Redis | Store shared state, route events, distribute tasks, track worker availability |
| OpenRouter or direct model APIs | Provide inference across models such as GPT, Claude, and Gemini |
| Supervisor | Start and stop workers, enforce budgets, recover abandoned work |
| Git or object storage | Keep source code, large artifacts, and versioned outputs |

[OpenRouter's subagent tool](https://openrouter.ai/docs/guides/features/server-tools/subagent) lets a parent model delegate a self-contained assignment to another model. The worker receives the assignment and retains no memory between tasks by default. A long-running worker can use that feature internally while Redis maintains continuity across assignments.

Async tasks are a lightweight way to prototype. Separate processes allow independent restarts. Containers let workers have different dependencies and permissions. A supervisor can enforce limits without deciding which agent should solve every problem.

## Three ways agents coordinate

| Need | Mechanism | Example |
|---|---|---|
| What do we know? | Shared blackboard in Redis | Current schema, decisions, evidence, and artifact references |
| What just changed? | Pub/Sub | Notify online agents that schema version 4 is ready |
| What still needs doing? | Queue or Stream | Assign a compatibility check that must survive a worker restart |

Pub/Sub subscribers miss messages while disconnected. Write the shared state first. If a reaction is mandatory, enqueue it as work as well. A reconnecting agent can read current state and resume pending tasks.

This combines the **actor model**, where independent workers exchange messages, with a **blackboard**, where specialists contribute to shared knowledge. Agents can also coordinate indirectly by reacting to changes in that shared environment, a pattern called *stigmergy*.

## Redis key design

These names are illustrative. Scope keys and channels by project or tenant where access boundaries differ.

| Key or channel | Redis primitive | Purpose |
|---|---|---|
| `swarm:agents` | Set | Registered worker IDs |
| `capability:python` | Set | Workers eligible for Python tasks |
| `agent:{id}` | Hash | Role, model, status, and limits |
| `agent:{id}:heartbeat` | String with TTL | Recent sign of life |
| `agent:{id}:inbox` | Stream | Private messages that can be replayed |
| `project:{id}:events` | Pub/Sub channel | Live notifications |
| `project:{id}:memory` | Hash | Shared facts and pointers to versioned artifacts |
| `agent:{id}:history` | Bounded list | Recent private conversation turns |
| `tasks:ready` | List | Simple FIFO work queue using RPUSH and BLPOP |
| `tasks:scheduled` | Sorted set | Delayed work scored by due time |
| `tasks:review` | Stream | Review jobs distributed among reviewers |
| `task:{id}` | Hash | Status, owner, attempts, and result reference |
| `swarm:spawn` | Stream | Requests for additional workers |
| `locks:{resource}` | String with TTL | Temporary ownership using SET NX PX |

Use sets for membership or deduplication. They do not preserve FIFO order. A basic list pop removes a job before processing finishes. For recoverable work, use Streams with consumer groups or implement a processing list and recovery logic. The table shows alternatives, so a prototype can start with one queue mechanism.

### Example notification

```json
{
  "event": "schema.created",
  "event_id": "invoice-schema-4",
  "from": "database-agent-03",
  "project": "invoice-saas",
  "memory_key": "project:invoice-saas:schema:4",
  "version": 4
}
```

Keep the event small. Store the schema separately with its source, author, timestamp, and version. A worker that needs reproducible results can fetch that exact revision. Record hypotheses separately from verified facts so another agent can challenge them.

## Worker lifecycle and recovery

1. Register the worker and its capabilities. Refresh its heartbeat while it runs.
2. Listen for live notifications and read eligible jobs with XREADGROUP.
3. Check whether the task already has a completed result. Load only relevant shared facts and private history.
4. Call the selected model and execute allowed tools within the task budget.
5. Save the result and enqueue required follow-up work. Make these writes atomic where possible. Publish optional notifications after the writes succeed.
6. Acknowledge the original job with XACK. On shutdown, finish or release outstanding work and remove stale registrations.

Workers in **one consumer group** divide jobs. If testing and documentation must both process every schema change, give them separate groups or enqueue separate jobs. This distinction prevents a single consumer from accidentally satisfying only half the requirement.

Use XPENDING and XAUTOCLAIM to recover abandoned jobs after an appropriate idle period. Long-running jobs need a way to signal progress. A crash can cause redelivery, so use stable task IDs and check for existing external actions before retrying. For example, look for a pull request tied to the task before opening another one.

Configure Redis persistence and retention for the recovery window you need. A heartbeat expiring does not remove a worker from registry sets. Reconcile those sets periodically. If using expiring locks, verify the ownership token atomically before releasing a lock.

## First project — GitHub repository maintenance

Start with a small backlog of reproducible issues, three worker processes, Redis, and a model endpoint. Use Docker Compose for local execution. Give each development task an isolated Git worktree.

| Worker | Input | Output |
|---|---|---|
| Triage | Issue and repository context | Acceptance criteria, affected files, task ID |
| Developer | Claimed task and relevant prior decisions | Patch, commit reference, and explanation |
| Reviewer | Commit and acceptance criteria | Test results, revision request, or draft pull request |

For example, triage turns an invoice rounding bug into a failing test case. The developer prepares a patch. The reviewer runs the regression suite and records evidence against the exact commit. If the check fails, the developer receives a revision job containing the failure. Cap revisions and send unresolved cases to a human.

### Experiments worth running

- **Concurrency** — Add a second developer and compare throughput and merge conflicts on independent issues.
- **Recovery** — Stop a worker after it writes a result but before acknowledgment. Verify that another worker recovers the job without creating a duplicate pull request.
- **Memory** — Compare similar issues with and without access to earlier decisions. Track repeated investigations and incorrect reuse of stale facts.
- **Scaling** — Let workers request specialists through the spawn stream. Have the supervisor approve requests based on queue age, available budget, and worker limits. Retire idle workers after their jobs finish.

Measure accepted fixes per day, median time to resolution, cost per accepted fix, review acceptance rate, duplicate actions, and regressions. Use the same issue set and budget for a single-agent baseline.

### Operating limits

Set maximum concurrent workers, spawn depth, retries, runtime, and total model spend. Scope credentials by role. Treat repository content and agent messages as untrusted input. Keep merges, deployments, and other consequential actions behind explicit authorization. Log task IDs, model usage, tool calls, and artifact versions without storing secrets.

## Other applications

| Application | How shared memory helps |
|---|---|
| Competitive intelligence | Correlate public hiring activity, pricing changes, and product announcements. Preserve links and label speculative conclusions. |
| Incident investigation | Combine deployment history, logs, metrics, and database observations into a timeline for human review. |
| Research | Let independent workers explore hypotheses, record evidence, and ask other workers to reproduce results. |
| Personal assistance | Let calendar, travel, and budget workers prepare a conference proposal using only the facts each role is allowed to see. |
| Product development | Share API contracts across backend, frontend, testing, and documentation workers as the product evolves. |

## Existing projects to study

This comparison is based on repository documentation reviewed for the discussion. The projects were not installed or runtime-tested. The proposed key layout and recovery design above are independent recommendations.

| Repository | What to study | Scope |
|---|---|---|
| [Orion Runtime](https://github.com/LeightonManning/orion-runtime) | Independent TypeScript processes, Pub/Sub, per-task Redis hashes, readiness handshake | Closest match for the basic coordination pattern. Verify queue recovery and dynamic provisioning separately. |
| [Event-Driven Multi-Agent System](https://github.com/peshotan/event-driven-multi-agent-system) | Redis event bus and blackboard, Docker Compose, LiteLLM, tracing | Simulation environment with mock and real model options. Useful Python starting point. |
| [Swarmbot](https://github.com/lalolv/swarmbot) | Task-scoped Redis Streams, worker lifecycle, crash recovery | Useful for studying reliable messaging and Python/Rust workers. |
| [memX](https://github.com/MehulG/memX) | Shared structured state, validation, Pub/Sub notifications | Memory layer for an existing runtime. |
| [Hivemind MCP](https://github.com/marcosrrez/hivemind-mcp) | Discovery, messaging, shared context, and task boards | Coordinates independently launched Claude Code instances. |
| [NEXUS](https://github.com/yannabadie/NEXUS) | Specialized agent creation and distributed coordination | Redis is optional for multi-instance operation. Its role as primary shared knowledge storage was unconfirmed. |
| [Deep Agents](https://github.com/langchain-ai/deepagents) and [LangGraph Redis](https://github.com/redis-developer/langgraph-redis) | Subagent delegation, Redis checkpoints, key-value memory, optional vector search | Building blocks requiring integration and a deliberate shared-memory namespace. |

**Where to start.** Read Orion for the process model and Swarmbot for recovery. For a Python demonstration, try the event-driven simulation with its mock provider. Introduce live model calls after verifying that two workers can share a result and recover an interrupted job.
