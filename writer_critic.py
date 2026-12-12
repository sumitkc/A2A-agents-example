"""
A first multi-agent system: Writer + Critic
===========================================

Subject: explaining everyday science to a 10-year-old ("Why is the sky blue?").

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

MODEL = "gpt-4o-mini"
MAX_ROUNDS = 5

# --------------------------------------------------------------------------
# 1. The roles: each agent is defined mostly by its system prompt
# --------------------------------------------------------------------------
WRITER_SYSTEM = """You are the WRITER. You explain topics to a curious 10-year-old.
Rules:
- Under 120 words.
- Simple, everyday words. No jargon (or explain it immediately).
- Include one comparison to something a child knows.
- Be scientifically accurate.
If you are given feedback, rewrite the explanation so it fixes every point.
Return only the explanation text, nothing else."""

CRITIC_SYSTEM = """You are the CRITIC. You review explanations written for a 10-year-old.
Check four things:
1. Accuracy - is anything wrong or misleading?
2. Simplicity - would a 10-year-old understand every word?
3. Length - under 120 words?
4. Relatable - is there a comparison to everyday life?

Reply with JSON only, in exactly this shape:
{"score": <1-10>, "approved": <true|false>, "feedback": ["specific fix 1", "specific fix 2"]}
Be a demanding reviewer. Score honestly and harshly: 10 is almost never deserved.
- Look for oversimplifications that would leave a child with a wrong mental model.
- Any word a 10-year-old might not know, even one, must be listed in feedback.
- The comparison must actually fit the idea, not just exist.
- Always give at least one specific, concrete improvement in feedback on a first draft.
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
def make_openai_llm():
    from openai import OpenAI
    client = OpenAI()  # reads OPENAI_API_KEY from the environment

    def call(system, messages):
        response = client.chat.completions.create(
            model=MODEL,
            max_completion_tokens=800,
            # OpenAI takes the system prompt as the first message
            messages=[{"role": "system", "content": system}, *messages],
        )
        return response.choices[0].message.content

    return call


def make_mock_llm():
    """Canned replies so you can see the flow without an API key."""
    drafts = [
        "The sky is blue because of Rayleigh scattering. Sunlight contains all "
        "wavelengths, and shorter wavelengths scatter more off atmospheric molecules.",
        "Sunlight looks white, but it's really all the colours of the rainbow mixed "
        "together. When sunlight hits the tiny bits of air above us, the blue light "
        "gets bounced around the most, like a pinball zipping all over the machine. "
        "So wherever you look in the sky, blue light is coming at your eyes. "
        "That's why the sky looks blue!",
    ]
    reviews = [
        {"score": 4, "approved": False, "feedback": [
            "'Rayleigh scattering', 'wavelengths' and 'atmospheric molecules' are too hard for a 10-year-old.",
            "Add a comparison to something a child knows.",
            "Explain that sunlight is made of many colours."]},
        {"score": 9, "approved": True, "feedback": []},
    ]
    counter = {"writer": 0, "critic": 0}

    def call(system, messages):
        if system is WRITER_SYSTEM:
            i = min(counter["writer"], len(drafts) - 1)
            counter["writer"] += 1
            return drafts[i]
        i = min(counter["critic"], len(reviews) - 1)
        counter["critic"] += 1
        return json.dumps(reviews[i])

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

    draft = writer.ask(f"Explain this to a 10-year-old: {topic}")

    for round_no in range(1, MAX_ROUNDS + 1):
        print(f"\n===== Round {round_no} =====")
        print(f"[Writer]\n{draft}")

        review = parse_review(critic.ask(f"Topic: {topic}\n\nExplanation to review:\n{draft}"))
        print(f"\n[Critic] score={review.get('score')} approved={review.get('approved')}")
        for point in review.get("feedback", []):
            print(f"  - {point}")

        if review.get("approved"):
            print("\nApproved by the Critic.")
            return draft

        if round_no == MAX_ROUNDS:
            print("\nStopped: reached the round limit without approval.")
            return draft

        feedback = "\n".join(f"- {p}" for p in review.get("feedback", []))
        draft = writer.ask(f"The critic gave this feedback. Rewrite your explanation:\n{feedback}")

    return draft


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Writer + Critic multi-agent demo")
    parser.add_argument("--mock", action="store_true", help="use canned replies, no API key needed")
    args = parser.parse_args()

    llm = make_mock_llm() if args.mock else make_openai_llm()

    while True:
        try:
            topic = input("\nEnter a topic to explain(e.g.  Why does time slow down near a black hole?) ('quit' to exit): ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not topic or topic.lower() in ("quit", "exit", "q"):
            break

        final = run(topic, llm)
        print("\n===== FINAL =====\n" + final)

    print("Goodbye!")
