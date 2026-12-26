export type Review = {
  score: number;
  grade: string;
  approved: boolean;
  feedback: string[];
};

export type Round = { round: number; draft: string; review?: Review };

export type Summary = {
  trace_id: string;
  duration_ms: number;
  approved?: boolean;
  rounds?: number;
  not_approved_reason?: string;
  input_tokens?: number;
  output_tokens?: number;
  cost_usd?: number | null;
  issues: string[];
};

export type ServerEvent =
  | { type: "start"; max_rounds: number; passing_score: number }
  | { type: "status"; round: number; agent: "writer" | "critic" }
  | { type: "draft"; round: number; text: string }
  | ({ type: "review"; round: number } & Review)
  | { type: "final"; text: string }
  | { type: "error"; message: string }
  | ({ type: "summary" } & Summary);

/** Read a server-sent event stream, one event at a time. */
export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<ServerEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      if (block.startsWith("data: ")) yield JSON.parse(block.slice(6)) as ServerEvent;
    }
  }
}
