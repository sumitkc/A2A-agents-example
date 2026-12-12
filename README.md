# Writer + Critic: a first multi-agent system

A small example of two LLM agents working together to explain everyday science to a 10-year-old. The **Writer** drafts an explanation, the **Critic** reviews it, and the Writer revises until the Critic approves or the round limit is reached.

Everything is in one file, [writer_critic.py](writer_critic.py), with no agent framework.

## Block diagram

```
                        ┌──────────────┐
                        │     USER     │
                        └──┬────────▲──┘
                     topic │        │ final explanation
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
            │    OpenAI API (gpt-4o-mini)  or  --mock       │
            └───────────────────────────────────────────────┘
```

The two agents never talk to each other directly. The orchestrator carries every message between them.

## How a run works

1. You enter a topic.
2. The Writer produces a first draft.
3. The Critic scores it and replies with JSON:
   ```json
   {"score": 4, "approved": false, "feedback": ["Add a comparison to something a child knows."]}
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

The mock replies are fixed text about why the sky is blue, whatever topic you type. They show one rejected draft followed by an approved one. Restart the script to see that sequence again.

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

## Customising

Edit these in [writer_critic.py](writer_critic.py):

| Setting | Default | Effect |
| --- | --- | --- |
| `MODEL` | `gpt-4o-mini` | OpenAI model used by both agents |
| `MAX_ROUNDS` | `5` | Maximum number of reviews per topic |
| `WRITER_SYSTEM` | 10-year-old explainer | Audience, length and style of drafts |
| `CRITIC_SYSTEM` | demanding reviewer | Review criteria and approval bar |
