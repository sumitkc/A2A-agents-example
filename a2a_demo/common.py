"""Code shared by the three components: settings, prompts, the Agent class, the LLM
backends and the A2A server plumbing."""

import argparse
import asyncio
import json
import logging
import re
import time
import tomllib
from pathlib import Path

import uvicorn
from a2a.helpers.proto_helpers import new_task_from_user_message, new_text_part
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from google.protobuf.json_format import MessageToDict
from starlette.applications import Starlette

from a2a_demo import telemetry

HOST = "127.0.0.1"
WRITER_PORT = 9001
CRITIC_PORT = 9002

# A small Writer and a stronger, stricter Critic, so that drafts are sent back for revision.
WRITER_MODEL = "gpt-5.4-nano"
CRITIC_MODEL = "gpt-5.4-mini"

# The limits below are set in config.toml, in the project folder.
with open(Path(__file__).resolve().parent.parent / "config.toml", "rb") as config_file:
    CONFIG = tomllib.load(config_file)

MAX_ROUNDS = CONFIG["max_rounds"]
PASSING_SCORE = CONFIG["passing_score"]
MAX_OUTPUT_TOKENS = CONFIG["max_output_tokens"]
LLM_TIMEOUT_SECONDS = CONFIG["llm_timeout_seconds"]
LLM_MAX_RETRIES = CONFIG["llm_max_retries"]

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
{"score": <1-10>, "grade": "<A|B|C|D|F>", "accuracy_problems": <true|false>, "approved": <true|false>, "feedback": ["specific fix 1", "specific fix 2"]}
Grade honestly and strictly. Match the letter to the score: A is 9-10, B is 7-8, C is 5-6, D is 3-4, F is 1-2.
Set accuracy_problems to true if anything in the essay is wrong or invented.
Set approved to true only if score >= PASSING_SCORE and there are no accuracy problems.
On later drafts, approve only if every earlier point was truly fixed.
If approved, feedback may be an empty list.""".replace("PASSING_SCORE", str(PASSING_SCORE))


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
def make_openai_llm(model, on_response=None, on_retry=None):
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
            model=model,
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
        review = json.loads(match.group(0))
        # Decide approval here, so the passing score is applied the same way every time.
        review["approved"] = review["score"] >= PASSING_SCORE and not review.get("accuracy_problems")
        return review
    except (AttributeError, KeyError, TypeError, json.JSONDecodeError):
        return {"score": 0, "approved": False,
                "feedback": ["Critic reply was not valid JSON: " + text[:200]]}


def build_llm(model):
    parser = argparse.ArgumentParser()
    parser.add_argument("--mock", action="store_true", help="canned replies, no API key needed")
    if parser.parse_args().mock:
        return telemetry.traced_llm(make_mock_llm(), "mock")
    llm = make_openai_llm(model, on_response=telemetry.record_usage, on_retry=telemetry.record_retry)
    return telemetry.traced_llm(llm, model)


class LLMExecutor(AgentExecutor):
    """Turns one incoming A2A message into one completed task with an artifact.

    Subclasses only implement respond(), which returns a list of A2A Parts.
    """

    artifact_name = "reply"

    def respond(self, context_id, text):
        raise NotImplementedError

    async def execute(self, context, event_queue):
        # A2A requires the Task to be published before any updates to it.
        task = context.current_task
        if task is None:
            task = new_task_from_user_message(context.message)
            await event_queue.enqueue_event(task)

        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.start_work()
        usage, issues = {}, []
        try:
            # The caller's trace context arrives in the message metadata.
            with telemetry.span(
                "agent.execute",
                remote=MessageToDict(context.message.metadata),
                task_id=task.id,
                context_id=task.context_id,
            ) as span:
                usage, issues = span.attrs, span.issues
                request = context.get_user_input()
                telemetry.log("agent.request", task_id=task.id, context_id=task.context_id, request=request)
                # The LLM client is blocking, so run it in a worker thread.
                parts = await asyncio.to_thread(self.respond, task.context_id, request)
                telemetry.log(
                    "agent.response",
                    task_id=task.id,
                    context_id=task.context_id,
                    response=[MessageToDict(part) for part in parts],
                )
        except Exception as error:
            message = updater.new_agent_message(
                [new_text_part(f"{type(error).__name__}: {error}")],
                # Attempts and warnings that led up to the failure.
                metadata={"issues": issues, **{k: usage[k] for k in telemetry.COUNT_KEYS if k in usage}},
            )
            await updater.failed(message)
            return
        # Send tokens, cost and warnings back so the orchestrator can report on the whole run.
        metadata = {key: usage[key] for key in telemetry.USAGE_KEYS + telemetry.COUNT_KEYS if key in usage}
        if issues:
            metadata["issues"] = issues
        await updater.add_artifact(parts, name=self.artifact_name, metadata=metadata)
        await updater.complete()

    async def cancel(self, context, event_queue):
        telemetry.log("agent.cancel", logging.WARNING, task_id=context.task_id)
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def serve(name, description, skill, port, executor):
    """Publish the agent card and the JSON-RPC endpoint, then run the server."""
    card = AgentCard(
        name=name,
        description=description,
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(url=f"http://{HOST}:{port}/", protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=True),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        skills=[AgentSkill(**skill)],
    )
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore(), agent_card=card)
    app = Starlette(routes=[*create_agent_card_routes(card), *create_jsonrpc_routes(handler, rpc_url="/")])
    uvicorn.run(app, host=HOST, port=port)
