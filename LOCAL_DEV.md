# Local development

Where this page and the scripts differ, the scripts are right: `scripts/stack.sh status` prints the ports really in use.

## Commands

| Command | What it does |
|---|---|
| `scripts/setup.sh` | Goes through everything that can be installed or signed in to, one question at a time |
| `scripts/stack.sh doctor` | Says what this machine has and lacks. Starts and installs nothing |
| `scripts/stack.sh up` | Starts what is not running yet: Relate, its read-only MCP server, Redis, Dapr, the supplier. Each must answer a real question before `up` calls it ready |
| `scripts/stack.sh status` | What runs, on which port, and whether it answers |
| `scripts/stack.sh restart-dapr` | Restarts only Dapr. Runs that wait are kept and carry on |
| `scripts/stack.sh seed` | Puts one example order's parts list in Relate |
| `python -m lookagain.web` | The console on http://127.0.0.1:8700 |
| `scripts/stack.sh down` | Stops what `up` started and checks that the ports are closed. The graph and the order book stay; a run that waits is lost |
| `scripts/stack.sh reset --yes` | Stops, then deletes the graph and the workflow state |
| `scripts/crash_run.sh` | One whole run with a crash, on a separate stack in a temporary folder, and stops it again |

The order is: `doctor`, `up`, then a harness command or the console from [docs/run-it.md](docs/run-it.md), then `down`.

## Ports

All on 127.0.0.1. `LA_PORT_OFFSET=100` moves every default port by 100, so a second checkout can run beside the first; `up` then writes the ports to `runs/ports.sh`:

```bash
LA_PORT_OFFSET=100 scripts/stack.sh up
. runs/ports.sh                       # points the other commands at them
```

| Port | Service | Setting |
|---|---|---|
| 7687, 7474 | Relate, for the buyer (Bolt, HTTP) | `NEO4J_URI`, `LA_RELATE_HTTP` |
| 7688 | Relate's read-only MCP server | `LA_RELATE_MCP` |
| 8701 | The simulated supplier | `LA_DISTRIBUTOR_URL` |
| 6380 | Redis | `LA_REDIS_PORT` |
| 50005, 50006 | Dapr placement and scheduler | `LA_PLACEMENT_PORT`, `LA_SCHEDULER_PORT` |
| 50001, 3500 | Dapr's sidecar (gRPC, HTTP) | `DAPR_GRPC_PORT`, `DAPR_HTTP_PORT` |
| 8700 | The console, when you start it | `LA_WEB_PORT` |

A local run refuses to start when one of these settings names another machine. `up` never touches a program it did not start: when a port is taken it names the process that holds it and stops.

Before a live run, `scripts/stack.sh status` shows whether an old worker is still there; it would take work from the new run. Stop only what you started, by its process id, and see with `status` that the ports are free.

## Pinned programs

Relate 1.5.0 and Dapr 1.17.21 are pinned with their SHA-256 in `scripts/pins.py`. `up` compares the installed files before it starts them.

```bash
python scripts/pins.py check
python scripts/pins.py install relate      # into .tools/bin, nothing outside this checkout
python scripts/pins.py install dapr
```

## Who can reach what

Every program on this computer is trusted. The services listen on 127.0.0.1 only, so another machine cannot reach them, but another program or user on this machine can: Dapr's API and Redis have no password. Do not run the stack on a shared computer. The console is the one part that can be opened to the network (`LA_WEB_HOST`); from another machine it asks for an inbox key.

## Secrets

Generated logins are in `runs/secrets/` (mode 0700, files 0600). Your own keys go into `.env` (mode 0600), made from [`.env.example`](.env.example). Neither is in Git. Only `scripts/nasiko.sh converter` reads `.env` by itself; for the other commands load it into the shell: `set -a; . ./.env 2>/dev/null; set +a`.

| What | Where | How to change it |
|---|---|---|
| The buyer's login to Relate, which can write | `runs/secrets/relate.auth` | `stack.sh down`, delete the file, `stack.sh up` |
| The read-only login to Relate's MCP server | `runs/secrets/relate-read.auth` | `stack.sh down`, delete the file, `stack.sh up` |
| Nasiko's admin password | `runs/secrets/nasiko.auth` | Change it in Nasiko, then in the file |
| The converter's secret for Nasiko | `runs/secrets/fal-openai.secret` | `nasiko.sh stop`, delete the file, `nasiko.sh converter`, `python -m lookagain.nasiko setup --apply` |
| The agent's Nasiko tokens | `runs/secrets/nasiko-llm.json`, `nasiko-mcp.json` | `python -m lookagain.nasiko setup --apply` |
| Model keys | The environment, or `.env` once it is [loaded](#secrets) | Make a new one at the provider, replace it, delete the old one there |

## When something does not work

| What you see | What to do |
|---|---|
| `port N for ... is held by ...` | The named process is not ours. Stop it yourself, or use `LA_PORT_OFFSET` |
| A service does not come up | Its log is in `runs/logs/`; `up` prints which one, and stops the service again |
| `... is not the pinned version` | `python scripts/pins.py install relate` or `dapr` |
| `NEO4J_URI points off this machine`, `DAPR_API_TOKEN is set` and the like | The shell still has the settings of a hosted service: `unset` them. For Dapr's, or use `LA_TARGET=catalyst` |
| `The Dapr sidecar does not list this worker` | `scripts/stack.sh restart-dapr`, then start the worker again ([why](docs/how-it-works.md#6-known-limit-the-local-dapr-sidecar)) |
| Everything is in use after a crash of the machine | `scripts/stack.sh down` clears notes of processes that are gone; then `up` |
| Tests skip the database | Relate is not on the PATH: add `.tools/bin`, or install it |

## Your own notes

`CLAUDE.local.md` and `AGENTS.local.md` are ignored by Git. Put personal overrides for coding agents, scratch commands and editor notes there.
