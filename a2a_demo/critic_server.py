"""Critic (essay grader) agent as an A2A server.  Run: python -m a2a_demo.critic_server [--mock]"""

import logging

from a2a.helpers.proto_helpers import new_data_part

from a2a_demo import telemetry
from a2a_demo.common import (
    CRITIC_MODEL,
    CRITIC_PORT,
    CRITIC_SYSTEM,
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_SECONDS,
    MAX_OUTPUT_TOKENS,
    PASSING_SCORE,
    Agent,
    LLMExecutor,
    build_llm,
    parse_review,
    serve,
)


class CriticExecutor(LLMExecutor):
    artifact_name = "review"

    def __init__(self, llm):
        self.llm = llm

    def respond(self, context_id, text):
        # A new Agent every time, so each draft is judged independently.
        critic = Agent("Critic", CRITIC_SYSTEM, self.llm, keep_memory=False)
        # Send the review as structured data rather than text the caller must parse.
        reply = critic.ask(text)
        review = parse_review(reply)
        # parse_review() reports unreadable replies as a score of 0 instead of raising.
        if review.get("score") == 0:
            telemetry.log("review.invalid", logging.WARNING, reply=reply[:200])
        telemetry.log("review", score=review.get("score"), grade=review.get("grade"), approved=review.get("approved"))
        return [new_data_part(review)]


if __name__ == "__main__":
    telemetry.setup("critic")
    telemetry.log_start(
        model=CRITIC_MODEL,
        passing_score=PASSING_SCORE,
        max_output_tokens=MAX_OUTPUT_TOKENS,
        llm_timeout_seconds=LLM_TIMEOUT_SECONDS,
        llm_max_retries=LLM_MAX_RETRIES,
        prompt_name="CRITIC_SYSTEM",
        prompt_sha256=telemetry.prompt_hash(CRITIC_SYSTEM),
        system_prompt=CRITIC_SYSTEM,
    )
    serve(
        name="Critic",
        description="Grades essays and says how to improve them.",
        skill={
            "id": "grade_essay",
            "name": "Grade an essay",
            "description": "Grade a draft and return JSON with score, grade, approved and feedback.",
            "tags": ["review"],
        },
        port=CRITIC_PORT,
        executor=CriticExecutor(build_llm(CRITIC_MODEL)),
    )
