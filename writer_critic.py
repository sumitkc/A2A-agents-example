"""
A first multi-agent system: Writer + Critic
===========================================

Subject: writing a 200-word essay on a topic and grading it ("Why libraries matter").

    ┌──────────┐   draft    ┌──────────┐
    │  WRITER  │ ─────────▶ │  CRITIC  │
    │  agent   │ ◀───────── │  agent   │
    └──────────┘  feedback  └──────────┘
          repeat until approved or MAX_ROUNDS reached

Key ideas this example shows:
  1. An "agent" here = an LLM + its own system prompt (role) + its own memory.
  2. The two agents never talk directly; an orchestrator (the loop in main)
     passes messages between them.
  3. The Writer keeps its history (it remembers earlier drafts and feedback).
     The Critic starts fresh every round so it judges each draft independently.
  4. The Critic answers in JSON, so the code can read "approved: true/false"
     and decide whether to stop.

Run:
    pip install openai
    export OPENAI_API_KEY=sk-...
    python writer_critic.py                       # prompts you for a topic
    python writer_critic.py --mock                # no API key needed, canned replies
"""

import argparse
import json
import re
import time

# A small Writer and a stronger, stricter Critic, so that drafts are sent back for revision.
WRITER_MODEL = "gpt-5.4-nano"
CRITIC_MODEL = "gpt-5.4-mini"
MAX_ROUNDS = 5
MAX_OUTPUT_TOKENS = 800
# Three attempts of 30s plus the waits stay under the A2A orchestrator's 120s limit.
LLM_TIMEOUT_SECONDS = 30
LLM_MAX_RETRIES = 2

# --------------------------------------------------------------------------
# 1. The roles: each agent is defined mostly by its system prompt
# --------------------------------------------------------------------------
WRITER_SYSTEM = """You are the WRITER. You write essays on a given topic.
Rules:
- About 200 words (180 to 220), including the title.
- A title, an introduction with a clear thesis, 2 short body paragraphs and a conclusion.
- Support each point with a reason or a concrete example.
- Do not invent facts, quotations or statistics.
If you are given feedback, rewrite the essay so it fixes every point.
Return only the essay, nothing else."""

CRITIC_SYSTEM = """You are the CRITIC. You grade essays written on a given topic.
Judge five things:
1. Thesis - is there a clear position, and does the essay answer the topic?
2. Argument and evidence - is each point supported, and is everything accurate?
3. Structure - introduction, body and conclusion that flow logically.
4. Language - clear, precise and free of errors.
5. Length - About 200 words (180 to 220), including the title.

Reply with JSON only, in exactly this shape:
{"score": <1-10>, "grade": "<A|B|C|D|F>", "approved": <true|false>, "feedback": ["specific fix 1", "specific fix 2"]}
Grade honestly and strictly. Match the letter to the score: A is 9-10, B is 7-8, C is 5-6, D is 3-4, F is 1-2.
Set approved to true only if score >= 9 and there are no accuracy problems.
On later drafts, approve only if every earlier point was truly fixed.
If approved, feedback may be an empty list."""


# --------------------------------------------------------------------------
# 2. A tiny Agent class: name + role + memory + a way to call the LLM
# --------------------------------------------------------------------------
class Agent:
    def __init__(self, name, system_prompt, llm, keep_memory=True):
        self.name = name
        self.system_prompt = system_prompt
        self.llm = llm                  # function(system, messages) -> str
        self.keep_memory = keep_memory
        self.history = []               # list of {"role": ..., "content": ...}

    def ask(self, message):
        if not self.keep_memory:
            self.history = []           # fresh start every time
        self.history.append({"role": "user", "content": message})
        reply = self.llm(self.system_prompt, self.history)
        self.history.append({"role": "assistant", "content": reply})
        return reply


# --------------------------------------------------------------------------
# 3. LLM backends: the real OpenAI API, and a mock for offline practice
# --------------------------------------------------------------------------
def make_openai_llm(model=None, on_response=None, on_retry=None):
    """on_response receives the model version and token usage of each call, on_retry each retry."""
    from openai import APIConnectionError, InternalServerError, OpenAI, RateLimitError
    # Retries are done below rather than inside the client, so that they can be reported.
    client = OpenAI(timeout=LLM_TIMEOUT_SECONDS, max_retries=0)  # reads OPENAI_API_KEY

    def create(**request):
        for attempt in range(1, LLM_MAX_RETRIES + 1):
            try:
                return client.chat.completions.create(**request)
            except (APIConnectionError, RateLimitError, InternalServerError) as error:  # includes timeouts
                headers = getattr(getattr(error, "response", None), "headers", {})
                try:
                    wait = min(float(headers.get("retry-after")), 10)
                except (TypeError, ValueError):
                    wait = 2 ** (attempt - 1)
                if on_retry:
                    on_retry(attempt, wait, f"{type(error).__name__}: {error}")
                time.sleep(wait)
        return client.chat.completions.create(**request)  # last attempt: let errors through

    def call(system, messages):
        response = create(
            model=model or (CRITIC_MODEL if system is CRITIC_SYSTEM else WRITER_MODEL),
            max_completion_tokens=MAX_OUTPUT_TOKENS,
            # OpenAI takes the system prompt as the first message
            messages=[{"role": "system", "content": system}, *messages],
        )
        if on_response:
            usage = response.usage
            details = usage.prompt_tokens_details
            on_response({
                "model": response.model,
                "response_id": response.id,
                "system_fingerprint": response.system_fingerprint,
                "finish_reason": response.choices[0].finish_reason,
                "max_completion_tokens": MAX_OUTPUT_TOKENS,
                "input_tokens": usage.prompt_tokens,
                "cached_tokens": (details.cached_tokens if details else 0) or 0,
                "output_tokens": usage.completion_tokens,
            })
        return response.choices[0].message.content

    return call


def make_mock_llm():
    """Canned replies: one essay that is sent back, then one that passes."""
    drafts = [
        "Why Libraries Matter\n\nLibraries are good. They have books and people like them. "
        "In conclusion, libraries are good.",
        "Why Libraries Still Matter\n\nPublic libraries remain worth funding because they give "
        "everyone access to knowledge, whatever their income.\n\nA library card lets a reader "
        "borrow books that would be costly to buy, and use a computer they may not have at home."
        "\n\nLibraries are also shared space: students study there and newcomers find local "
        "information without having to buy anything.\n\nA town that keeps its library open keeps "
        "a door open to all of its people.",
    ]
    reviews = [
        {"score": 3, "grade": "D", "approved": False, "feedback": [
            "State a clear thesis in the introduction.",
            "Support the claim with concrete examples.",
            "Write a conclusion that does more than repeat the first line."]},
        {"score": 9, "grade": "A", "approved": True, "feedback": []},
    ]
    counter = {"writer": 0, "critic": 0}

    def call(system, messages):
        role = "writer" if system is WRITER_SYSTEM else "critic"
        replies = drafts if role == "writer" else [json.dumps(r) for r in reviews]
        reply = replies[min(counter[role], len(replies) - 1)]
        counter[role] += 1
        return reply

    return call


# --------------------------------------------------------------------------
# 4. Helper: read the Critic's JSON safely
# --------------------------------------------------------------------------
def parse_review(text):
    match = re.search(r"\{.*\}", text, re.DOTALL)   # tolerate ```json fences
    try:
        return json.loads(match.group(0))
    except (AttributeError, json.JSONDecodeError):
        return {"score": 0, "approved": False,
                "feedback": ["Critic reply was not valid JSON: " + text[:200]]}


# --------------------------------------------------------------------------
# 5. The orchestrator: passes work back and forth
# --------------------------------------------------------------------------
def run(topic, llm):
    writer = Agent("Writer", WRITER_SYSTEM, llm, keep_memory=True)
    critic = Agent("Critic", CRITIC_SYSTEM, llm, keep_memory=False)

    draft = writer.ask(f"Write an essay on: {topic}")

    for round_no in range(1, MAX_ROUNDS + 1):
        print(f"\n===== Round {round_no} =====")
        print(f"[Writer]\n{draft}")

        review = parse_review(critic.ask(f"Topic: {topic}\n\nEssay to grade:\n{draft}"))
        print(f"\n[Critic] grade={review.get('grade', '-')} score={review.get('score')}/10 approved={review.get('approved')}")
        for point in review.get("feedback", []):
            print(f"  - {point}")

        if review.get("approved"):
            print("\nApproved by the Critic.")
            return draft

        if round_no == MAX_ROUNDS:
            print("\nStopped: reached the round limit without approval.")
            return draft

        feedback = "\n".join(f"- {p}" for p in review.get("feedback", []))
        draft = writer.ask(f"The critic gave this feedback. Rewrite your essay:\n{feedback}")

    return draft


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Writer + Critic multi-agent demo")
    parser.add_argument("--mock", action="store_true", help="use canned replies, no API key needed")
    args = parser.parse_args()

    llm = make_mock_llm() if args.mock else make_openai_llm()

    while True:
        try:
            topic = input("\nEnter an essay topic (e.g. Why libraries matter) ('quit' to exit): ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not topic or topic.lower() in ("quit", "exit", "q"):
            break

        final = run(topic, llm)
        print("\n===== FINAL =====\n" + final)

    print("Goodbye!")
