# Writer + Critic: a multi-agent essay system over A2A

Two AI agents work together on a short essay. The **Writer** drafts it, the **Critic** grades it, and the Writer revises until the Critic approves or the attempts run out.

The agents run as separate servers. An **orchestrator** talks to them over the [A2A (Agent2Agent) protocol](https://a2a-protocol.org), and every step is logged with a trace ID, token usage, cost and latency.

## Contents

- [What is A2A?](#what-is-a2a)
- [Architecture](#architecture)
- [Flow](#flow)
- [Getting started](#getting-started)
- [Web app](#web-app)
- [View the agent cards](#view-the-agent-cards)
- [Essay topics to try](#essay-topics-to-try)
- [Configuration](#configuration)
- [Observability](#observability)
- [Project layout](#project-layout)
- [Limitations](#limitations)

## What is A2A?

A2A (Agent2Agent) is an open protocol that lets AI agents in separate programs work together over HTTP, whatever language or framework each one is built with. In any exchange, one side is the **client** that asks for work and the other is the **server** agent that does it. The client first reads the server's **Agent Card** to learn what it can do and where to reach it. It then sends a **message**, the server handles it as a **task**, and the result comes back as an **artifact**. A shared `context_id` links related messages into one conversation.

```mermaid
sequenceDiagram
    participant A as Client agent
    participant B as Server agent
    A->>B: 1. Get the Agent Card
    B-->>A: Name, skills, address
    A->>B: 2. Send a message
    Note over B: 3. Run it as a task
    B-->>A: 4. Completed task with an artifact
```

In this project the Writer and Critic do not call each other. The orchestrator is the client of both: it takes the Writer's draft to the Critic, and the Critic's feedback back to the Writer.

## Architecture

```mermaid
flowchart TB
    User([User])
    Orch["Orchestrator<br/>A2A client, runs the loop"]

    subgraph WriterServer["Writer server, port 9001"]
        Writer["Writer agent<br/>remembers drafts for each topic"]
    end

    subgraph CriticServer["Critic server, port 9002"]
        Critic["Critic agent<br/>judges each draft afresh"]
    end

    LLM[("OpenAI API<br/>or mock")]
    Obs[("JSON logs<br/>and optional OpenTelemetry")]

    User -- topic --> Orch
    Orch -- final essay and summary --> User
    Orch <-- "A2A: request and draft" --> Writer
    Orch <-- "A2A: draft and review" --> Critic
    Writer --> LLM
    Critic --> LLM
    Orch -.-> Obs
    Writer -.-> Obs
    Critic -.-> Obs
```

| Component | Role | Code |
| --- | --- | --- |
| Orchestrator | Takes the topic, carries messages between the agents, decides when to stop and prints the summary | [orchestrator.py](backend/orchestrator.py) |
| Writer server | Writes and revises essays | [writer_server.py](backend/writer_server.py) |
| Critic server | Grades a draft and returns a structured review | [critic_server.py](backend/critic_server.py) |
| Shared code | Settings, prompts, `Agent` class, LLM backends and A2A server setup | [common.py](backend/a2a_demo/common.py) |

The Writer and Critic never talk to each other directly.

### How A2A is used

| A2A concept | In this project |
| --- | --- |
| Agent Card | Each server publishes its name, skills and address at `/.well-known/agent-card.json` |
| Message | The orchestrator sends the topic, feedback or draft |
| `context_id` | One per topic, so the Writer remembers its earlier drafts |
| Task | Each request moves from submitted to working, then completed or failed |
| Artifact | The Writer returns text, the Critic returns data (score, grade, approved, feedback) |
| Metadata | Carries the trace context to the agents, and usage figures back |

## Flow

```mermaid
flowchart TD
    Start([Enter a topic]) --> Draft[Writer writes a draft]
    Draft --> Grade[Critic grades it]
    Grade --> Passed{"Score at least passing_score<br/>and no accuracy problems?"}
    Passed -- Yes --> Approved([Print the approved essay])
    Passed -- No --> Left{Attempts left?}
    Left -- Yes --> Revise[Writer revises using the feedback]
    Revise --> Grade
    Left -- No --> Rejected([Print the last draft, marked NOT APPROVED, with the reason])
    Approved --> Summary([Print the run summary])
    Rejected --> Summary
```

The same run as messages between the components:

```mermaid
sequenceDiagram
    actor U as User
    participant O as Orchestrator
    participant W as Writer
    participant C as Critic

    O->>W: Fetch Agent Card
    O->>C: Fetch Agent Card
    U->>O: Topic
    O->>W: Write an essay on the topic
    W-->>O: Draft
    loop Up to max_rounds reviews
        O->>C: Grade this draft
        C-->>O: Score, grade, approved, feedback
        opt Not approved and attempts left
            O->>W: Rewrite using this feedback
            W-->>O: New draft
        end
    end
    O-->>U: Final essay and summary
```

A review looks like this:

```json
{"score": 7, "grade": "B", "accuracy_problems": false, "approved": false,
 "feedback": ["Add a concrete example to the second paragraph."]}
```

The code, not the model, sets `approved` from the score and `accuracy_problems`.

## Getting started

You need Python 3.11 or newer, and an [OpenAI API key](https://platform.openai.com/api-keys) for real replies.

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file in the `backend` folder. It is listed in `.gitignore`.

```
OPENAI_API_KEY=sk-...
```

### Run from VS Code

Open Run and Debug (Ctrl+Shift+D) and start **A2A: all 3 components**. Type your topic in the orchestrator's terminal. The launch configuration uses the Windows path to `backend/.venv`; change it in [.vscode/launch.json](.vscode/launch.json) on macOS or Linux.

### Run from a terminal

Start each component in its own terminal, in the `backend` folder with the virtual environment activated:

```powershell
python -m writer_server
python -m critic_server
python -m orchestrator
```

Type `quit`, or press Enter on an empty line, to leave the orchestrator.

### Try it without an API key

Add `--mock` to both server commands. The replies are fixed text about libraries, whatever topic you type: one rejected draft, then an approved one. Restart the servers to see that sequence again.

## Web app

A Next.js page shows each draft and review as it happens, with a score chart and the run summary. You need Node.js.

```powershell
cd frontend
npm.cmd install   # macOS/Linux: npm install
```

In VS Code, start **A2A: web app** and open <http://127.0.0.1:3000>. From terminals, start the Writer and Critic servers, then in two more:

```powershell
python -m api     # in backend, with the virtual environment activated
npm.cmd run dev   # in frontend; macOS/Linux: npm run dev
```

The API has interactive documentation at <http://127.0.0.1:8000/docs>. Trying a request there runs a real essay unless the Writer and Critic use `--mock`.

The browser talks to Next.js, which forwards to [api.py](backend/api.py), which runs the same loop as the terminal orchestrator. The API key stays in the Python processes. Both servers listen on your machine only and have no login, so do not expose them to a network.

## View the agent cards

Each agent publishes an Agent Card describing its name, skills and address. The orchestrator reads it to learn how to talk to the agent. With the servers running (`--mock` works too), open these in a browser:

| Agent | Agent Card |
| --- | --- |
| Writer | <http://127.0.0.1:9001/.well-known/agent-card.json> |
| Critic | <http://127.0.0.1:9002/.well-known/agent-card.json> |

Or from PowerShell (on macOS or Linux, use `curl`):

```powershell
Invoke-RestMethod http://127.0.0.1:9001/.well-known/agent-card.json | ConvertTo-Json -Depth 5
Invoke-RestMethod http://127.0.0.1:9002/.well-known/agent-card.json | ConvertTo-Json -Depth 5
```

The Critic's card looks like this:

```json
{
  "name": "Critic",
  "description": "Grades essays and says how to improve them.",
  "version": "1.0.0",
  "supportedInterfaces": [
    {"url": "http://127.0.0.1:9002/", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
  ],
  "capabilities": {"streaming": true},
  "defaultInputModes": ["text/plain"],
  "defaultOutputModes": ["text/plain", "application/json"],
  "skills": [
    {
      "id": "grade_essay",
      "name": "Grade an essay",
      "description": "Grade a draft and return JSON with score, grade, approved and feedback.",
      "tags": ["review"]
    }
  ]
}
```

The cards are not files. Each server builds its card at startup from the name and skill in [writer_server.py](backend/writer_server.py) or [critic_server.py](backend/critic_server.py), and the settings in `serve()` in [common.py](backend/a2a_demo/common.py).

## Essay topics to try

**Science and space**
- The role of black holes in the universe
- Why space exploration is worth the cost
- What we can learn from the oceans

**AI and the future**
- The role of education in the AI era
- How people will survive and thrive in the AI era
- Which human skills will matter most alongside AI
- Should AI be allowed to make medical decisions?

**Society**
- Why libraries still matter
- Should schools ban mobile phones?
- Is remote work good for society?

**Environment**
- Can cities become carbon neutral?
- Why biodiversity matters to everyday life

A clear question or claim gives the Writer a sharper thesis than a single word. The Critic cannot look anything up, so check the facts yourself, especially on scientific or recent topics.

## Configuration

Limits are in [config.toml](backend/config.toml). Restart the components after a change.

| Setting | Default | Effect |
| --- | --- | --- |
| `max_rounds` | `5` | Maximum number of reviews per topic |
| `passing_score` | `9` | Lowest score out of 10 that approves an essay. Raise it to see more revisions |
| `max_output_tokens` | `800` | Longest reply from either model |
| `llm_timeout_seconds` | `30` | Time limit for each LLM attempt |
| `llm_max_retries` | `2` | Retries after a timeout, rate limit or server error |

Models and prompts are in [common.py](backend/a2a_demo/common.py).

| Setting | Default | Effect |
| --- | --- | --- |
| `WRITER_MODEL` | `gpt-5.4-nano` | Model that writes |
| `CRITIC_MODEL` | `gpt-5.4-mini` | Model that grades |
| `WRITER_SYSTEM` | About 200 words | Length and structure of essays |
| `CRITIC_SYSTEM` | Strict grader | Grading criteria |

## Observability

The orchestrator, Writer and Critic each write one JSON object per line to `backend/logs/<service>.jsonl`, and print the same lines in their terminals.

| Field | Meaning |
| --- | --- |
| `trace_id` | One per topic, shared by all three processes |
| `event`, `duration_ms` | Timed steps: `essay.run`, `agent.call`, `agent.execute`, `llm.chat` |
| `request`, `response` | What each agent received and sent back |
| `model`, `requested_model`, `prompt_sha256` | Which model and prompt version produced a reply |
| `app_version`, `instance_id` | Git commit of the code, and which process wrote the line |
| `input_tokens`, `cached_tokens`, `output_tokens`, `cost_usd` | Usage and estimated cost |
| `status`, `error`, `error_type`, `stack` | Outcome of a step |
| `stop_reason`, `warnings_errors` | Why a run ended and what went wrong |

After each topic the orchestrator prints a summary: trace ID, rounds, calls, attempts and latency per agent, tokens, estimated cost, and warnings or errors. Token and cost totals leave out usage from failed agent calls.

To follow one run (from the `backend` folder, like the other commands here):

```powershell
Select-String -Path logs\*.jsonl -Pattern "<trace_id>"
```

To compare runs by code, model and prompt version:

```powershell
python -m a2a_demo.report
```

In VS Code, the run configurations **Report: all runs** and **Report: one run, step by step** do the same.

### Trace viewer (optional)

The timed steps are also OpenTelemetry spans. To view them as timelines, run a collector such as Jaeger:

```powershell
docker run --rm -p 16686:16686 -p 4318:4318 jaegertracing/all-in-one
```

Without Docker, on Windows, download Jaeger from <https://www.jaegertracing.io/download/>, put `jaeger.exe` in `tools/jaeger/` and start **Traces: Jaeger viewer** in VS Code.

Add `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318` to `.env`, restart all three components and open <http://localhost:16686>. Topics and essay text are not exported.

### Cost, privacy and retention

- **Cost** is an estimate from the `PRICES` table in [telemetry.py](backend/a2a_demo/telemetry.py). Update it when prices or models change.
- **Content:** logs include topics, essays, reviews and system prompts. Add `LOG_CONTENT=0` to `.env` to leave out topics, essays and reviews. Error messages and stack traces can still quote some text.
- **Retention:** each log file is rotated at 5 MB, and five old files are kept.

## Project layout

```
backend/
  orchestrator.py      A2A client and the write-and-grade loop
  api.py               Web API for the frontend
  writer_server.py     Writer agent
  critic_server.py     Critic agent
  a2a_demo/
    common.py          Settings, prompts, agents, LLM backends, server setup
    telemetry.py       Logging, tracing and cost
    report.py          Summary of past runs
  config.toml          Limits
  requirements.txt     Dependencies
frontend/              Next.js web app
```

## Limitations

This is a learning example, not a production service.

- The servers listen on `127.0.0.1` only and have no authentication.
- Tasks and the Writer's memory are held in memory and grow until the server restarts.
- There are no automated tests or evaluations yet.

Diagrams on this page use Mermaid. GitHub displays them; some editors need a Mermaid preview extension.
