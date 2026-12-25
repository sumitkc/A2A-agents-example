"""Code shared by the Writer and Critic A2A servers."""

import argparse
import asyncio
import logging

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
from writer_critic import make_mock_llm, make_openai_llm

HOST = "127.0.0.1"
WRITER_PORT = 9001
CRITIC_PORT = 9002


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
