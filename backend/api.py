"""Web API for the frontend. Start the Writer and Critic first, then:  python -m api

POST /api/essays with {"topic": "..."} runs the loop and streams its steps as
server-sent events: start, status, draft, review, final or error, then summary.
Interactive documentation is at http://127.0.0.1:8000/docs
"""

import asyncio
import contextlib
import json
import logging

import httpx
import uvicorn
from a2a.client import ClientConfig
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

import orchestrator
from a2a_demo import telemetry
from a2a_demo.common import CRITIC_PORT, HOST, MAX_ROUNDS, PASSING_SCORE, WRITER_PORT

API_PORT = 8000
MAX_TOPIC_CHARS = 300


@contextlib.asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(timeout=orchestrator.AGENT_TIMEOUT_SECONDS) as http:
        app.state.config = ClientConfig(httpx_client=http, streaming=False)
        yield


def summarise(span):
    totals = span.attrs
    keys = ("approved", "stop_reason", "rounds", "not_approved_reason", "open_feedback",
            "input_tokens", "output_tokens", "cost_usd", "agents")
    return {
        "type": "summary",
        "trace_id": span.trace_id,
        "duration_ms": span.duration_ms,
        "issues": span.issues,
        **{key: totals[key] for key in keys if key in totals},
    }


async def events(topic, config):
    queue = asyncio.Queue()

    async def work():
        report = {}
        try:
            writer = await orchestrator.connect("writer", f"http://{HOST}:{WRITER_PORT}", config, timeout=5)
            critic = await orchestrator.connect("critic", f"http://{HOST}:{CRITIC_PORT}", config, timeout=5)
            final = await orchestrator.run(topic, writer, critic, report, emit=queue.put_nowait)
            queue.put_nowait({"type": "final", "text": final})
        except Exception as error:
            telemetry.log("api.error", logging.ERROR, error=f"{type(error).__name__}: {error}")
            queue.put_nowait({"type": "error", "message": str(error)})
        finally:
            if "span" in report:
                queue.put_nowait(summarise(report["span"]))
            queue.put_nowait(None)

    task = asyncio.create_task(work())
    try:
        yield {"type": "start", "max_rounds": MAX_ROUNDS, "passing_score": PASSING_SCORE}
        while (event := await queue.get()) is not None:
            yield event
    finally:
        task.cancel()  # stop spending if the browser goes away


class EssayRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    topic: str = Field(min_length=1, max_length=MAX_TOPIC_CHARS, examples=["Why libraries still matter"])


def require_json(request: Request):
    # Requiring JSON stops other websites from starting paid runs with a plain form post.
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Send application/json.")


app = FastAPI(title="Writer + Critic API", version="1.0.0", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.exception_handler(RequestValidationError)
async def invalid_topic(request, error):
    message = f"Enter a topic of up to {MAX_TOPIC_CHARS} characters."
    return JSONResponse({"error": message}, status_code=400)


@app.post(
    "/api/essays",
    summary="Write and grade an essay",
    dependencies=[Depends(require_json)],
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "Events: start, status, draft, review, final or error, summary"},
        400: {"description": "Missing, empty or overlong topic"},
        415: {"description": "The body was not sent as JSON"},
    },
)
async def create_essay(essay: EssayRequest, request: Request):
    """Runs the Writer and Critic loop. Unless they were started with --mock, this calls OpenAI and costs money."""

    async def stream():
        async for event in events(essay.topic, request.app.state.config):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform"})


if __name__ == "__main__":
    telemetry.setup("api")
    telemetry.log_start()
    uvicorn.run(app, host=HOST, port=API_PORT)
