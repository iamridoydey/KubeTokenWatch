# KubeTokenWatch

**An AI agent that thoroughly scans a Kubernetes namespace for failed objects, tells you exactly what's wrong and how to fix it — while tracing every dollar it costs to do so.**

Built for the [Agents of SigNoz Hackathon](https://www.wemakedevs.org/hackathons/signoz) (SigNoz x WeMakeDevs), implementing [project #11658 — LLM cost tracer](https://github.com/orgs/SigNoz/projects/65/views/1?pane=issue&itemId=198997531&issue=SigNoz%7Csignoz%7C11658).

Available as both a **CLI** and an **HTTP API**, sharing one core agent implementation.

## The problem

Two problems, actually:
1. Reading raw `kubectl describe` output across many object types to figure out *why* something failed is slow, especially under pressure.
2. AI agents make LLM calls constantly, and almost nobody can see, in real time, which request or which user is quietly running up the cost.

## What it does

**1. Thorough Kubernetes diagnosis — every resource kind, not a hardcoded list**
Kubernetes has 30+ built-in resource kinds plus unlimited custom resources (CRDs). Hardcoding per-kind checks for all of them doesn't scale. Instead, KubeTokenWatch discovers problems the same way `kubectl get events`, K9s, and Lens do:

- **Layer 1 — comprehensive event discovery.** Whenever anything goes wrong on any object, regardless of kind, Kubernetes emits a Warning event tied to that object. One API call pulls every Warning event in the namespace, covering Pods, Deployments, Services, Ingresses, ConfigMaps, HPAs, custom resources, anything, no enumeration required.
- **Layer 2 — structured readiness checks.** For the common workload types (Pods, Deployments, StatefulSets, DaemonSets, Jobs, PVCs), it adds clean numeric readiness info (e.g. "2/3 replicas ready") on top of the event data, since that reads better in a diagnosis than a raw event message alone.

The two layers are merged and de-duplicated, so you get full-namespace coverage with the readable detail of structured checks where available. The result is handed to the LLM, which returns a short, numbered, actionable fix list, not just a description of the problem.

**2. Cost tracing — traces, metrics, and logs, all in SigNoz**
Every LLM call the agent makes is wrapped in an OpenTelemetry span tagged with:
- `llm.model` — which model handled the call
- `llm.user_id` — who asked
- `llm.input_tokens` / `llm.output_tokens` — token usage
- `llm.cost_usd` — the real dollar cost of that exact call

On top of traces, KubeTokenWatch also emits:
- **Metrics** — `kubetokenwatch.diagnoses.total` (count of diagnosis requests), `kubetokenwatch.cost.total_usd` (cumulative spend), and `kubetokenwatch.tool_calls.total` (Kubernetes tool invocations), each broken down by labels like model, user, and namespace. These give an aggregate trend view that complements the per-request detail in traces.
- **Logs** — plain, readable events for diagnosis start/completion, individual LLM calls, and tool call successes/failures, shipped to SigNoz's Logs tab and correlated by service name (`kube-token-watch`).

These traces, metrics, and logs flow into a self-hosted SigNoz instance, where a dashboard shows cost per user, cost over time, and a budget alert that fires if any single diagnosis costs more than a set threshold.

## Architecture

![Architectural Diagram](./diagrams/KubeTokenWatch.png)

```
CLI (cli.py)  ─┐
               ├──▶  agent.py (shared core)
API (app.py)  ─┘            │
                             ▼
              Groq LLM decides to call get_failed_resources
                             │
                             ▼
         Kubernetes API (via active kubeconfig — any cluster type)
                             │
                             ▼
         Real object status + events returned to the LLM
                             │
                             ▼
         LLM writes diagnosis + fix list ── OTel span: model, user, tokens, cost
                             │
                             ▼
              OTel Collector (part of self-hosted SigNoz)
                             │
                             ▼
              SigNoz — dashboards + budget-spike alert
```

`cli.py` and `app.py` are thin wrappers — all the real logic (calling the LLM, running the Kubernetes tool, tracing cost) lives once in `agent.py`.

## Setup

### 1. Prerequisites
- Python 3.10+
- A running self-hosted SigNoz instance (OTel collector reachable at `localhost:4317`)
- A free Groq API key from [console.groq.com](https://console.groq.com) — no credit card required
- Access to a Kubernetes cluster via a working kubeconfig (`kubectl get pods` should already work — `kind`, minikube, or any cloud cluster all work identically)

### 2. Install dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure environment
```bash
cp .env.example .env
# edit .env and add your GROQ_API_KEY
export $(cat .env | xargs)
```

## Reproducing the SigNoz deployment

This repo includes `casting.yaml` and `casting.yaml.lock`, the Foundry configuration used to deploy SigNoz for this project. To reproduce the exact same self-hosted SigNoz setup on another machine:

```bash
curl -fsSL https://signoz.io/foundry.sh | bash
foundryctl cast -f casting.yaml
```

## Usage

### CLI
```bash
python cli.py diagnose --namespace default
python cli.py diagnose --namespace kube-system --user-id alice
```

### HTTP API
```bash
python app.py
```
```bash
curl -X POST http://localhost:5000/diagnose \
  -H "Content-Type: application/json" \
  -d '{"user_id": "u1", "namespace": "default"}'
```

### View traces in SigNoz
Open your SigNoz dashboard (typically `http://localhost:8080`), go to **Traces**, and look for the `kube-token-watch` service. Each diagnosis produces an `llm_call` span (and an `llm_call_followup` span once the Kubernetes tool is used) tagged with cost, tokens, model, user, and namespace.

## Project structure

```
KubeTokenWatch/
├── agent.py           # Shared core: LLM orchestration + cost tracing (used by both CLI and API)
├── cli.py             # CLI entry point
├── app.py             # HTTP API entry point (Flask)
├── tools.py           # Kubernetes scanner — Warning events (all kinds) + structured workload readiness
├── tracing.py         # OpenTelemetry setup for traces, metrics, and logs + cost calculation
├── requirements.txt   # Python dependencies
├── .env.example        # Environment variable template
├── casting.yaml        # Foundry config used to deploy SigNoz for this project
├── casting.yaml.lock   # Locked Foundry deployment state, for reproducibility
└── README.md
```

## Built with
- [Flask](https://flask.palletsprojects.com/)
- [Groq](https://console.groq.com/) (Llama 3.3 70B Versatile)
- [Kubernetes Python client](https://github.com/kubernetes-client/python)
- [OpenTelemetry](https://opentelemetry.io/)
- [SigNoz](https://signoz.io/) (self-hosted, via Foundry)

## AI assistance disclosure

This project was built with assistance from an AI assistant (Claude, by Anthropic), used for architecture discussion, code implementation, debugging, and documentation. All requirements, design decisions (e.g. event-based Kubernetes discovery instead of hardcoding resource types, the CLI+API shared-core structure, the switch to a more tool-call-reliable model, delta temporality for short-lived CLI metric exports), and testing against a real cluster were done by me.

## Notes / future extensions
- Add a `--all-namespaces` flag to the CLI for cluster-wide scans
- Add Services/Ingress health checks (no matching endpoints, etc.)
- Add a per-user daily budget cap that blocks further diagnosis requests once exceeded