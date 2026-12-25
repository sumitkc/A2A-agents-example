"""Writer agent as an A2A server.  Run: python -m a2a_demo.writer_server [--mock]"""

from a2a.helpers.proto_helpers import new_text_part

from a2a_demo import telemetry
from a2a_demo.common import (
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_SECONDS,
    MAX_OUTPUT_TOKENS,
    WRITER_MODEL,
    WRITER_PORT,
    WRITER_SYSTEM,
    Agent,
    LLMExecutor,
    build_llm,
    serve,
)


class WriterExecutor(LLMExecutor):
    artifact_name = "draft"

    def __init__(self, llm):
        self.llm = llm
        self.writers = {}  # context_id -> Agent, so each conversation has its own memory

    def respond(self, context_id, text):
        if context_id not in self.writers:
            telemetry.log("writer.new_conversation", context_id=context_id)
            self.writers[context_id] = Agent("Writer", WRITER_SYSTEM, self.llm)
        return [new_text_part(self.writers[context_id].ask(text))]


if __name__ == "__main__":
    telemetry.setup("writer")
    telemetry.log_start(
        model=WRITER_MODEL,
        max_output_tokens=MAX_OUTPUT_TOKENS,
        llm_timeout_seconds=LLM_TIMEOUT_SECONDS,
        llm_max_retries=LLM_MAX_RETRIES,
        prompt_name="WRITER_SYSTEM",
        prompt_sha256=telemetry.prompt_hash(WRITER_SYSTEM),
        system_prompt=WRITER_SYSTEM,
    )
    serve(
        name="Writer",
        description="Writes essays on a topic and revises them from feedback.",
        skill={
            "id": "write_essay",
            "name": "Write an essay",
            "description": "Write or revise a 200 word essay.",
            "tags": ["writing"],
            "examples": ["Write an essay on: why libraries still matter"],
        },
        port=WRITER_PORT,
        executor=WriterExecutor(build_llm(WRITER_MODEL)),
    )
