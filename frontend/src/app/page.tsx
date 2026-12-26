"use client";

import { useRef, useState } from "react";
import { readEvents, type Round, type Summary } from "./events";

const SAMPLE_TOPICS = [
  "The role of black holes in the universe",
  "The role of education in the AI era",
  "How people will survive and thrive in the AI era",
  "Why libraries still matter",
  "Can cities become carbon neutral?",
];

export default function Home() {
  const [topic, setTopic] = useState("");
  const [rounds, setRounds] = useState<Round[]>([]);
  const [settings, setSettings] = useState({ max_rounds: 5, passing_score: 9 });
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [running, setRunning] = useState(false);
  const controller = useRef<AbortController | null>(null);

  async function start(event: React.FormEvent) {
    event.preventDefault();
    setRounds([]);
    setSummary(null);
    setError("");
    setRunning(true);
    setStatus("Connecting to the agents");
    controller.current = new AbortController();
    try {
      const response = await fetch("/api/essays", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ topic }),
        signal: controller.current.signal,
      });
      if (!response.ok || !response.body) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.error ?? `Request failed (${response.status})`);
      }
      let finished = false;
      for await (const item of readEvents(response.body)) {
        if (item.type === "start") setSettings(item);
        if (item.type === "status") {
          setStatus(item.agent === "writer" ? `Writer is writing round ${item.round}` : `Critic is grading round ${item.round}`);
        }
        if (item.type === "draft") setRounds((old) => [...old, { round: item.round, draft: item.text }]);
        if (item.type === "review") {
          setRounds((old) => old.map((r) => (r.round === item.round ? { ...r, review: item } : r)));
        }
        if (item.type === "error") setError(item.message);
        if (item.type === "summary") setSummary(item);
        if (item.type === "final" || item.type === "error") finished = true;
      }
      if (!finished) throw new Error("The connection closed before the run finished.");
    } catch (problem) {
      if (!controller.current?.signal.aborted) setError(problem instanceof Error ? problem.message : String(problem));
    } finally {
      setRunning(false);
      setStatus("");
    }
  }

  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-10">
      <h1 className="text-2xl font-bold">Writer + Critic</h1>
      <p className="mt-1 text-sm opacity-70">Two AI agents draft, grade and revise an essay over A2A.</p>

      <form onSubmit={start} className="mt-6 flex gap-2">
        <input
          value={topic}
          onChange={(e) => setTopic(e.target.value)}
          maxLength={300}
          required
          aria-label="Essay topic"
          placeholder="Enter an essay topic"
          className="flex-1 rounded-md border border-current/20 bg-transparent px-3 py-2"
        />
        {running ? (
          <button type="button" onClick={() => controller.current?.abort()} className="rounded-md border border-current/30 px-4">
            Stop
          </button>
        ) : (
          <button type="submit" className="rounded-md bg-blue-600 px-4 font-medium text-white">
            Write
          </button>
        )}
      </form>
      <div className="mt-3 flex flex-wrap gap-2">
        {SAMPLE_TOPICS.map((sample) => (
          <button
            key={sample}
            type="button"
            disabled={running}
            onClick={() => setTopic(sample)}
            className="rounded-full border border-current/20 px-3 py-1 text-xs disabled:opacity-40"
          >
            {sample}
          </button>
        ))}
      </div>

      {error && <p role="alert" className="mt-6 rounded-md border border-red-500 p-3 text-red-600">{error}</p>}

      <div className="mt-8 grid gap-6 md:grid-cols-[1fr_16rem]">
        <section className="space-y-4">
          {rounds.map((r) => (
            <article key={r.round} className="rounded-lg border border-current/15 p-4">
              <h2 className="font-semibold">Round {r.round}</h2>
              <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed">{r.draft}</p>
              {r.review && (
                <div className={`mt-4 rounded-md border-l-4 p-3 text-sm ${r.review.approved ? "border-green-500" : "border-amber-500"}`}>
                  <p className="font-medium">
                    Critic: {r.review.score}/10 (grade {r.review.grade}), {r.review.approved ? "approved" : "not approved"}
                  </p>
                  <ul className="mt-1 list-disc pl-5">
                    {r.review.feedback.map((point, i) => (
                      <li key={i}>{point}</li>
                    ))}
                  </ul>
                </div>
              )}
            </article>
          ))}
          <p aria-live="polite" className="animate-pulse text-sm opacity-70">{status}</p>
        </section>

        <aside className="space-y-4 md:sticky md:top-4 md:self-start">
          <ScoreChart rounds={rounds} maxRounds={settings.max_rounds} passing={settings.passing_score} />
          {summary && <RunSummary summary={summary} />}
        </aside>
      </div>
    </main>
  );
}

function ScoreChart({ rounds, maxRounds, passing }: { rounds: Round[]; maxRounds: number; passing: number }) {
  return (
    <div className="rounded-lg border border-current/15 p-4">
      <h2 className="text-sm font-semibold">Score per round</h2>
      <div className="relative mt-3 flex h-32 items-end gap-2">
        <div className="absolute inset-x-0 border-t border-dashed border-green-600" style={{ bottom: `${passing * 10}%` }} />
        {Array.from({ length: maxRounds }, (_, i) => {
          const review = rounds[i]?.review;
          return (
            <div key={i} className="flex h-full flex-1 items-end">
              <div
                title={review ? `Round ${i + 1}: ${review.score}/10` : `Round ${i + 1}`}
                className={`w-full rounded-t ${review?.approved ? "bg-green-500" : "bg-amber-500"}`}
                style={{ height: `${(review?.score ?? 0) * 10}%` }}
              />
            </div>
          );
        })}
      </div>
      <p className="mt-2 text-xs opacity-70">Dashed line: passing score {passing}</p>
    </div>
  );
}

function RunSummary({ summary }: { summary: Summary }) {
  const tokens = (summary.input_tokens ?? 0) + (summary.output_tokens ?? 0);
  return (
    <div className="rounded-lg border border-current/15 p-4 text-sm">
      <h2 className="font-semibold">{summary.approved ? "Approved" : "Not approved"}</h2>
      {summary.not_approved_reason && <p className="mt-1">{summary.not_approved_reason}</p>}
      <dl className="mt-2 grid grid-cols-2 gap-1">
        <dt>Rounds</dt>
        <dd>{summary.rounds ?? 0}</dd>
        <dt>Time</dt>
        <dd>{(summary.duration_ms / 1000).toFixed(1)}s</dd>
        <dt>Tokens</dt>
        <dd>{tokens}</dd>
        <dt>Cost (est.)</dt>
        <dd>{summary.cost_usd == null ? "unknown" : `$${summary.cost_usd.toFixed(4)}`}</dd>
      </dl>
      {summary.issues.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-xs">
          {summary.issues.map((issue, i) => (
            <li key={i}>{issue}</li>
          ))}
        </ul>
      )}
      <p className="mt-2 break-all text-xs opacity-60">trace {summary.trace_id}</p>
    </div>
  );
}
