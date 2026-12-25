"""Structured logging shared by the orchestrator, Writer and Critic.

Each process writes one JSON object per line to logs/<service>.jsonl and a short
version of it to stderr. All records of one essay run share a trace_id. Each timed
step is a span, logged when it starts and ends.

Spans are also OpenTelemetry spans. They are exported when OTEL_EXPORTER_OTLP_ENDPOINT
is set. Set LOG_CONTENT=0 to keep topics, essays and reviews out of the log files.
"""

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import subprocess
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from importlib.metadata import version
from logging.handlers import RotatingFileHandler
from pathlib import Path

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"

# USD per 1 million tokens. Check https://openai.com/api/pricing before relying on it.
PRICING_AS_OF = "2026-12-25"
PRICES = {
    "gpt-5.4-nano": {"input": 0.20, "cached_input": 0.02, "output": 1.25},
    "gpt-5.4-mini": {"input": 0.75, "cached_input": 0.075, "output": 4.50},
    "gpt-4o-mini": {"input": 0.15, "cached_input": 0.075, "output": 0.60},
}

USAGE_KEYS = ("input_tokens", "cached_tokens", "output_tokens", "cost_usd")
# Counted for failed calls too. One call takes several attempts when it is retried.
COUNT_KEYS = ("llm_calls", "llm_attempts")

# Each log file is rotated at this size, and only this many old files are kept.
LOG_MAX_BYTES = 5_000_000
LOG_BACKUPS = 5

# Log fields that carry essay text, left out when LOG_CONTENT=0.
CONTENT_KEYS = ("topic", "request", "response", "reply")

# Span attributes sent to OpenTelemetry. Essay text is never among them.
OTEL_ATTRIBUTES = {
    "requested_model": "gen_ai.request.model",
    "model": "gen_ai.response.model",
    "input_tokens": "gen_ai.usage.input_tokens",
    "output_tokens": "gen_ai.usage.output_tokens",
    **{key: f"a2a_demo.{key}" for key in (
        "cached_tokens", "cost_usd", "llm_attempts", "prompt_sha256", "retries", "agent", "task_id",
        "context_id", "rounds", "final_score", "approved", "stop_reason",
    )},
}

_logger = logging.getLogger("a2a_demo")
_propagator = TraceContextTextMapPropagator()
_tracer = None
_current = contextvars.ContextVar("current_span", default=None)
_service = {}


def load_env():
    """Read KEY=value lines from the project's .env, without overriding set variables."""
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def _git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True, timeout=5
    ).stdout.strip()


def _app_version():
    """Commit id, marked -dirty if anything (including untracked files) differs from it."""
    try:
        return _git("rev-parse", "--short", "HEAD") + ("-dirty" if _git("status", "--porcelain") else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class _JsonFormatter(logging.Formatter):
    def format(self, record):
        return json.dumps(record.data, default=str)


class _ConsoleFormatter(logging.Formatter):
    def format(self, record):
        d = record.data
        line = f"{d['timestamp'][11:19]} {d['level']} [{d['service']}] {d['event']}"
        if d.get("trace_id"):
            line += f" trace={d['trace_id']}"
        for key in ("status", "duration_ms", "model", "input_tokens", "output_tokens", "cost_usd", "error"):
            if d.get(key) is not None:
                line += f" {key}={d[key]}"
        return line


def setup(service):
    """Call once per process, before the first log()."""
    global _tracer
    load_env()
    # instance_id ties every record to the service.start record of the same process.
    _service.update(service=service, instance_id=uuid.uuid4().hex[:12], app_version=_app_version())

    provider = TracerProvider(resource=Resource.create({
        "service.name": f"a2a-{service}",
        "service.version": _service["app_version"],
        "service.instance.id": _service["instance_id"],
    }))
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        # Send every second, because servers are usually stopped by killing them.
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(), schedule_delay_millis=1000))
    # Not registered globally, so the a2a-sdk's internal spans are not collected.
    _tracer = provider.get_tracer("a2a_demo")

    LOG_DIR.mkdir(exist_ok=True)
    log_file = RotatingFileHandler(
        LOG_DIR / f"{service}.jsonl", maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    for handler, formatter in ((log_file, _JsonFormatter()), (logging.StreamHandler(sys.stderr), _ConsoleFormatter())):
        handler.setFormatter(formatter)
        _logger.addHandler(handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False


def log(event, level=logging.INFO, **fields):
    span_ = _current.get()
    data = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "level": logging.getLevelName(level),
        **_service,
        "event": event,
    }
    if span_:
        data["trace_id"] = span_.trace_id
    if os.environ.get("LOG_CONTENT") == "0":
        fields = {
            key: {"omitted": True, "chars": len(str(value))} if key in CONTENT_KEYS else value
            for key, value in fields.items()
        }
    data.update(fields)
    # Remember warnings and errors for the run summary. An exception passing through
    # outer spans has no stack there, so it is only counted once.
    if span_ and level >= logging.WARNING and ("error" not in fields or "stack" in fields):
        detail = fields.get("error") or " ".join(
            f"{key}={str(fields[key])[:120]}" for key in ("finish_reason", "attempt", "reason", "reply", "score") if key in fields
        )
        span_.issues.append(f"{data['level']} [{data.get('service')}] {event} {detail}".rstrip())
    _logger.log(level, event, extra={"data": data})


def log_start(**fields):
    """Record which versions of everything this process is running."""
    log(
        "service.start",
        python_version=sys.version.split()[0],
        a2a_sdk_version=version("a2a-sdk"),
        openai_version=version("openai"),
        pricing_as_of=PRICING_AS_OF,
        prices_usd_per_1m=PRICES,
        **fields,
    )


def prompt_hash(prompt):
    """Short fingerprint that changes whenever the prompt text changes."""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]


class Span:
    def __init__(self, name, trace_id, attrs, issues):
        self.name = name
        self.trace_id = trace_id
        self.attrs = attrs  # written out when the span ends
        self.issues = issues  # warnings and errors, shared with the parent span

    def context(self):
        """What another process needs in order to continue this trace."""
        carrier = {}
        _propagator.inject(carrier)  # the W3C traceparent of the current span
        return carrier


@contextlib.contextmanager
def span(name, remote=None, **attrs):
    """Time a step. `remote` is another process's Span.context()."""
    parent = _current.get()
    context = _propagator.extract(remote) if remote else None
    with _tracer.start_as_current_span(
        name, context=context, record_exception=False, set_status_on_exception=False
    ) as otel:
        trace_id = format(otel.get_span_context().trace_id, "032x")
        current = Span(name, trace_id, attrs, parent.issues if parent else [])
        token = _current.set(current)
        started = time.perf_counter()
        status, level, error = "ok", logging.INFO, {}
        log(f"{name}.start")
        try:
            yield current
        except Exception as exc:
            status, level = "error", logging.ERROR
            error = {"error": f"{type(exc).__name__}: {exc}", "error_type": type(exc).__name__}
            otel.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            # Keep the stack trace only on the innermost span that saw the exception.
            if not getattr(exc, "_stack_logged", False):
                error["stack"] = "".join(traceback.format_exception(exc))
                exc._stack_logged = True
            raise
        except BaseException:
            status, level = "cancelled", logging.WARNING
            raise
        finally:
            duration = round((time.perf_counter() - started) * 1000)
            log(f"{name}.end", level, status=status, duration_ms=duration, **current.attrs, **error)
            for key, value in current.attrs.items():
                if key in OTEL_ATTRIBUTES and value is not None:
                    otel.set_attribute(OTEL_ATTRIBUTES[key], value)
            _current.reset(token)


def cost_usd(model, input_tokens, cached_tokens, output_tokens):
    """Estimated cost, or None for a model that is not in PRICES."""
    # The API returns dated names such as gpt-4o-mini-2024-07-18.
    price = next((p for name, p in PRICES.items() if model == name or model.startswith(f"{name}-20")), None)
    if price is None:
        return None
    total = (
        (input_tokens - cached_tokens) * price["input"]
        + cached_tokens * price["cached_input"]
        + output_tokens * price["output"]
    )
    return round(total / 1_000_000, 8)


def add_usage(totals, usage):
    """Add one call's tokens and cost into a dict of running totals."""
    for key in USAGE_KEYS:
        if usage.get(key) is None:
            totals[key] = None if key == "cost_usd" else totals.get(key, 0)
        elif key != "cost_usd":
            totals[key] = totals.get(key, 0) + int(usage[key])
        elif totals.get(key, 0) is not None:  # one unknown price makes the total unknown
            totals[key] = round(totals.get(key, 0) + usage[key], 8)


def record_usage(info):
    """Callback for the OpenAI backend: attach the response details to the llm span."""
    tokens = (info["input_tokens"], info["cached_tokens"], info["output_tokens"])
    _current.get().attrs.update(info, cost_usd=cost_usd(info["model"], *tokens))


def record_retry(attempt, wait_seconds, reason):
    """Callback for the OpenAI backend: make a retry visible."""
    _current.get().attrs.update(retries=attempt, llm_attempts=attempt + 1)
    log("llm.retry", logging.WARNING, attempt=attempt, wait_seconds=wait_seconds, reason=reason)


def traced_llm(llm, model):
    """Wrap a (system, messages) -> str backend so that every call is a span."""

    def call(system, messages):
        parent = _current.get()
        current = None
        succeeded = False
        try:
            with span(
                "llm.chat",
                requested_model=model,
                model=model,
                prompt_sha256=prompt_hash(system),
                message_count=len(messages),
                input_chars=sum(len(m["content"]) for m in messages),
                input_tokens=0,
                cached_tokens=0,
                output_tokens=0,
                llm_calls=1,
                llm_attempts=1,
                retries=0,
                cost_usd=0.0 if model == "mock" else None,
            ) as current:
                reply = llm(system, messages)
                current.attrs["output_chars"] = len(reply or "")
                if current.attrs.get("finish_reason") not in (None, "stop"):
                    log("llm.incomplete", logging.WARNING, finish_reason=current.attrs["finish_reason"])
                succeeded = True
            return reply
        finally:
            if parent and current:
                for key in COUNT_KEYS:
                    parent.attrs[key] = parent.attrs.get(key, 0) + current.attrs[key]
                if succeeded:
                    add_usage(parent.attrs, current.attrs)

    return call
