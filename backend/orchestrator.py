"""Runs the write-and-grade loop by calling the two agents over A2A.

Start both servers first, then:  python -m orchestrator
"""

import asyncio
import logging
import uuid

import httpx
from a2a.client import AgentCardResolutionError, ClientConfig, create_client
from a2a.helpers.proto_helpers import get_data_parts, get_message_text, get_text_parts, new_text_message
from a2a.types.a2a_pb2 import Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict

from a2a_demo import telemetry
from a2a_demo.common import (
    CRITIC_PORT,
    HOST,
    MAX_ROUNDS,
    PASSING_SCORE,
    WRITER_PORT,
)

# Longer than an agent's worst case (LLM timeouts and retries), so it does not give up first.
AGENT_TIMEOUT_SECONDS = 120


def add_counts(totals, metadata):
    for key in telemetry.COUNT_KEYS:
        totals[key] = totals.get(key, 0) + int(metadata.get(key, 0))


async def send(client, agent, text, context_id, totals, issues):
    """Send one message and return the parts of the finished task's artifacts."""
    span = None
    try:
        with telemetry.span("agent.call", agent=agent, context_id=context_id) as span:
            message = new_text_message(text, context_id=context_id, role=Role.ROLE_USER)
            message.metadata.update(span.context())
            task = None
            stats = totals.setdefault("agents", {}).setdefault(
                agent, {"calls": 0, "failed": 0, "call_ms": 0, **dict.fromkeys(telemetry.COUNT_KEYS, 0)}
            )
            stats["calls"] += 1
            stats["failed"] += 1  # taken back below once the call succeeds
            async for response in client.send_message(SendMessageRequest(message=message)):
                task = response.task
            if task is None or task.status.state != TaskState.TASK_STATE_COMPLETED:
                reason = get_message_text(task.status.message) if task else "no response"
                if task:
                    # The agent's own error entry is left out: it repeats the one raised here.
                    metadata = MessageToDict(task.status.message.metadata)
                    add_counts(stats, metadata)
                    details = metadata.get("issues", [])
                    issues.extend(i for i in details if i.startswith("WARNING"))
                raise RuntimeError(f"agent task failed: {reason}")
            span.attrs["task_id"] = task.id
            stats["failed"] -= 1
            for artifact in task.artifacts:
                usage = MessageToDict(artifact.metadata)
                telemetry.add_usage(span.attrs, usage)
                telemetry.add_usage(totals, usage)
                add_counts(stats, usage)
                add_counts(span.attrs, usage)
                issues.extend(usage.get("issues", []))
            return [part for artifact in task.artifacts for part in artifact.parts]
    finally:
        if span:
            totals["agents"][agent]["call_ms"] += span.duration_ms


async def connect(agent, url, config, timeout=30):
    """Create a client, waiting for the server if it is still starting up."""
    deadline = asyncio.get_running_loop().time() + timeout
    attempts = 0
    while True:
        attempts += 1
        try:
            # create_client downloads the agent card to learn how to talk to the agent.
            client = await create_client(url, config)
            telemetry.log("agent.connected", agent=agent, attempts=attempts)
            return client
        except AgentCardResolutionError:
            if asyncio.get_running_loop().time() > deadline:
                raise
            await asyncio.sleep(0.5)


def print_summary(span):
    """Show what the run used and anything that went wrong."""
    totals = span.attrs
    input_tokens, output_tokens = totals.get("input_tokens", 0), totals.get("output_tokens", 0)
    cost = totals.get("cost_usd", 0)
    print("\n===== SUMMARY =====")
    print(f"trace_id: {span.trace_id}")
    agents = totals.get("agents", {})
    print(
        f"Orchestrator: {totals.get('rounds', 0)} of {MAX_ROUNDS} rounds completed, "
        f"{sum(a['calls'] for a in agents.values())} agent calls, {span.duration_ms / 1000:.1f}s total"
    )
    for name, a in agents.items():
        print(
            f"  {name}: {a['calls']} calls ({a['failed']} failed), "
            f"{a['llm_calls']} LLM calls, {a['llm_attempts']} LLM attempts, "
            f"{a['call_ms'] / 1000:.1f}s ({a['llm_ms'] / 1000:.1f}s in the LLM)"
        )
    print(
        f"Tokens:   {input_tokens + output_tokens} total "
        f"({input_tokens} input, of which {totals.get('cached_tokens', 0)} cached; {output_tokens} output)"
    )
    print("Cost:     " + ("unknown (model not in PRICES)" if cost is None else f"${cost:.6f} (estimate)"))
    if not span.issues:
        print("Warnings/errors: none")
        return
    print(f"Warnings/errors: {len(span.issues)}")
    for issue in span.issues:
        print(f"  - {issue}")


def print_event(event):
    """Show a step of the loop in the terminal."""
    if event["type"] == "draft":
        print(f"\n===== Round {event['round']} =====\n[Writer]\n{event['text']}")
    elif event["type"] == "review":
        print(f"\n[Grader] grade={event['grade']} score={event['score']:g}/10 approved={event['approved']}")
        for point in event["feedback"]:
            print(f"  - {point}")
        if event["approved"]:
            print("\nApproved by the grader.")


async def run(topic, writer, critic, report, emit=print_event):
    """Run the loop for one topic as a single trace."""
    with telemetry.span(
        "essay.run", topic=topic, max_rounds=MAX_ROUNDS, passing_score=PASSING_SCORE, approved=False, stop_reason="interrupted"
    ) as span:
        report["span"] = span  # so the caller can summarise even a failed run
        span.attrs["warnings_errors"] = span.issues  # saved in essay.run.end
        try:
            draft = await write_and_grade(topic, writer, critic, span, emit)
        except Exception:
            span.attrs["stop_reason"] = "error"
            raise
        span.attrs["stop_reason"] = "approved" if span.attrs["approved"] else "round_limit"
        return draft


async def write_and_grade(topic, writer, critic, span, emit):
    totals, issues = span.attrs, span.issues
    # One context_id per topic: it is how the Writer recalls earlier drafts.
    context_id = str(uuid.uuid4())
    request = f"Write an essay on: {topic}"

    for round_no in range(1, MAX_ROUNDS + 1):
        emit({"type": "status", "round": round_no, "agent": "writer"})
        draft = "\n".join(get_text_parts(await send(writer, "writer", request, context_id, totals, issues)))
        emit({"type": "draft", "round": round_no, "text": draft})

        emit({"type": "status", "round": round_no, "agent": "critic"})
        parts = await send(critic, "critic", f"Topic: {topic}\n\nEssay to grade:\n{draft}", context_id, totals, issues)
        review = get_data_parts(parts)[0]
        totals.update(rounds=round_no, final_score=review.get("score"), approved=bool(review.get("approved")))
        telemetry.log("round.reviewed", round=round_no, score=review.get("score"), approved=review.get("approved"))
        emit({
            "type": "review",
            "round": round_no,
            "score": review.get("score"),
            "grade": review.get("grade", "-"),
            "approved": bool(review.get("approved")),
            "feedback": review.get("feedback", []),
        })

        if review.get("approved"):
            return draft

        feedback = "\n".join(f"- {point}" for point in review.get("feedback", []))
        request = f"The grader gave this feedback. Rewrite your essay:\n{feedback}"

    reason = (
        f"The essay is NOT approved: all {MAX_ROUNDS} attempts are used up. "
        f"The last score was {totals['final_score']:g}/10 and approval needs at least {PASSING_SCORE} with no accuracy problems."
    )
    totals["not_approved_reason"] = reason  # saved in essay.run.end
    totals["open_feedback"] = review.get("feedback", [])
    telemetry.log("run.not_approved", logging.WARNING, reason=reason, score=totals["final_score"])
    return draft


async def main():
    telemetry.setup("orchestrator")
    telemetry.log_start()
    async with httpx.AsyncClient(timeout=AGENT_TIMEOUT_SECONDS) as http:
        # streaming=False: each call returns the finished task in one response.
        config = ClientConfig(httpx_client=http, streaming=False)
        with telemetry.span("agents.connect"):
            writer = await connect("writer", f"http://{HOST}:{WRITER_PORT}", config)
            critic = await connect("critic", f"http://{HOST}:{CRITIC_PORT}", config)

        while True:
            try:
                topic = input("\nEnter an essay topic ('quit' to exit): ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not topic or topic.lower() in ("quit", "exit", "q"):
                break
            report = {}
            try:
                final = await run(topic, writer, critic, report)
                totals = report["span"].attrs
                if totals["approved"]:
                    print("\n===== FINAL =====\n" + final)
                else:
                    print("\n===== FINAL (NOT APPROVED) =====\n" + final)
                    print("\nReason: " + totals["not_approved_reason"])
                    for point in totals["open_feedback"]:
                        print(f"  - still open: {point}")
            except Exception as error:  # already logged with its trace_id
                print(f"\nRun failed: {error}\nSee the files in {telemetry.LOG_DIR}")
            print_summary(report["span"])

    print("Goodbye!")


if __name__ == "__main__":
    asyncio.run(main())
