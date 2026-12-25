# Writer + Critic: a first multi-agent system

A small example of two LLM agents working together to write and grade a 200-word essay. The **Writer** drafts an essay, the **Critic** grades it, and the Writer revises until the Critic approves or the round limit is reached.

Everything is in one file, [writer_critic.py](writer_critic.py), with no agent framework.

## Block diagram

```
                        ┌──────────────┐
                        │     USER     │
                        └──┬────────▲──┘
                     topic │        │ final essay      
                           ▼        │
            ┌───────────────────────┴───────────────────────┐
            │              ORCHESTRATOR  run()              │
            │   passes messages, stops on approval or after │
            │   MAX_ROUNDS (5) reviews                      │
            └──┬─────────▲───────────────────┬─────────▲────┘
      topic or │         │ draft       topic │         │ JSON review
      feedback │         │           + draft │         │
               ▼         │                   ▼         │
            ┌────────────┴───┐            ┌────────────┴───┐
            │  WRITER agent  │            │  CRITIC agent  │
            │  WRITER_SYSTEM │            │  CRITIC_SYSTEM │
            │  keeps memory  │            │  fresh each    │
            │                │            │  round         │
            └───────┬────▲───┘            └───────┬────▲───┘
                    │    │                        │    │
                    ▼    │                        ▼    │
            ┌────────────┴─────────────────────────────┴────┐
            │                  LLM backend                  │
            │    OpenAI API (see Customising)  or  --mock       │
            └───────────────────────────────────────────────┘
```

The two agents never talk to each other directly. The orchestrator carries every message between them.

## How a run works

1. You enter a topic.
2. The Writer produces a first draft.
3. The Critic scores it and replies with JSON:
   ```json
   {"score": 3, "grade": "D", "approved": false, "feedback": ["State a clear thesis in the introduction."]}
   ```
4. If `approved` is `true`, the draft is printed as the final answer.
5. Otherwise the feedback goes back to the Writer, and steps 3 and 4 repeat.
6. After 5 reviews without approval, the last reviewed draft is returned.

## Key ideas

| Idea | Where to look |
| --- | --- |
| An agent is an LLM, a role (system prompt) and its own memory | `Agent` class |
| The Writer remembers earlier drafts and feedback | `keep_memory=True` |
| The Critic judges each draft independently | `keep_memory=False` |
| Structured output lets code decide when to stop | `parse_review()` |
| The model is a swappable function, `(system, messages) -> str` | `make_openai_llm()`, `make_mock_llm()` |

## Getting started

You need Python 3. An [OpenAI API key](https://platform.openai.com/api-keys) is needed only for real replies.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### Try it without an API key

```powershell
python writer_critic.py --mock
```

The mock replies are fixed text about libraries, whatever topic you type. They show one rejected draft followed by an approved one. Restart the script to see that sequence again.

### Run with OpenAI

Set the key in your terminal, then run the script:

```powershell
$env:OPENAI_API_KEY = "sk-..."    # macOS/Linux: export OPENAI_API_KEY=sk-...
python writer_critic.py
```

Enter a topic at the prompt. Type `quit` (or press Enter on an empty line) to exit. A single topic can make up to 10 API calls: 5 from the Writer and 5 from the Critic.

### Run from VS Code

Open Run and Debug (Ctrl+Shift+D) and start **Draft-critic agents Example**. It uses the interpreter in `.venv` (the path in [.vscode/launch.json](.vscode/launch.json) is for Windows).

For this route you can put the key in a `.env` file in the project folder, which the VS Code Python debugger loads by default:

```
OPENAI_API_KEY=sk-...
```

The script does not read `.env` itself, so running it from a terminal still needs the variable set as shown above. `.env` is listed in `.gitignore`.

## Logging (A2A version)

The orchestrator, Writer server and Critic server each write JSON lines to `logs/<service>.jsonl` and a short form to the terminal.

| Field | Meaning |
| --- | --- |
| `trace_id` | One per essay topic, shared by all three processes |
| `event`, `duration_ms` | Each timed step (span) logs `.start` and `.end`: `essay.run` > `agent.call` > `agent.execute` > `llm.chat` |
| `app_version` | Git commit of the code that is running, with `-dirty` if there are uncommitted or untracked files |
| `instance_id` | One per process start, matching that process's `service.start` record |
| `stop_reason`, `warnings_errors` | On `essay.run.end`: why the run stopped and what went wrong |
| `model`, `requested_model`, `prompt_sha256` | Model version returned, model asked for, and a fingerprint of the system prompt (the full text is in `service.start`) |
| `input_tokens`, `cached_tokens`, `output_tokens`, `cost_usd` | Per call, and totalled on `agent.call` and `essay.run` |
| `status`, `error`, `error_type`, `stack` | Outcome of a span |
| `request`, `response` | What the Writer and Critic received and sent back, in full (`agent.request`, `agent.response`, in the files only) |

Cost is an estimate from the `PRICES` table in [a2a_demo/telemetry.py](a2a_demo/telemetry.py). Update it when prices or models change; unknown models log `cost_usd` as `null`. The logs contain topics, system prompts, every essay and review, and error text.

After each topic the orchestrator prints a summary with the `trace_id`, rounds, calls and attempts per agent, tokens, estimated cost and any warnings or errors. Usage from a failed agent call is not included.

To follow one run:

```powershell
Select-String -Path logs\*.jsonl -Pattern "<trace_id>"
```

### Comparing runs

```powershell
python -m a2a_demo.report
```

Lists each run with its outcome, scores per round, time, tokens and cost, then totals them by code version, model and prompt.

### Viewing traces (optional)

The steps are also OpenTelemetry spans. To see them as timelines, run a collector that accepts OTLP over HTTP, such as Jaeger:

```powershell
docker run --rm -p 16686:16686 -p 4318:4318 jaegertracing/all-in-one
```

Add `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318` to `.env`, restart all three components and open http://localhost:16686. Essay text and topics are not exported.

### Retention and privacy

Each log file is rotated at 5 MB and five old files are kept. To keep topics, essays and reviews out of the logs, add `LOG_CONTENT=0` to `.env`. Error messages and stack traces are still logged in full and could quote some text.

Each LLM attempt times out after 30 seconds and is retried up to twice (`llm.retry`). The orchestrator waits 120 seconds for an agent.

## Customising

Edit these in [writer_critic.py](writer_critic.py):

| Setting | Default | Effect |
| --- | --- | --- |
| `WRITER_MODEL` | `gpt-5.4-nano` | OpenAI model that writes |
| `CRITIC_MODEL` | `gpt-5.4-mini` | OpenAI model that grades. A stronger grader sends more drafts back |
| `MAX_ROUNDS` | `5` | Maximum number of reviews per topic |
| `WRITER_SYSTEM` | 200-word essay writer | Length and structure of essays |
| `CRITIC_SYSTEM` | strict grader | Grading criteria and approval bar |
