"""Summarise past runs from the log files.  Run: python -m a2a_demo.report"""

import json
from collections import defaultdict
from statistics import mean

from a2a_demo.telemetry import LOG_DIR


def read_records():
    records = []
    for path in LOG_DIR.glob("*.jsonl*"):  # includes rotated files
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                pass  # a line cut short by a killed process
    return sorted(records, key=lambda r: r["timestamp"])


def build_runs(records):
    """One dict per essay.run, joined with what the agents logged under its trace_id."""
    scores, versions = defaultdict(list), defaultdict(set)
    for r in records:
        if r["event"] == "round.reviewed":
            scores[r["trace_id"]].append(r["score"])
        elif r["event"] == "llm.chat.end":
            versions[r["trace_id"]].add(f"{r['service']}={r['model']}/{r['prompt_sha256']}")
    return [
        {**r, "scores": scores[r["trace_id"]], "setup": (r["app_version"], *sorted(versions[r["trace_id"]]))}
        for r in records
        if r["event"] == "essay.run.end"
    ]


def format_cost(cost):
    return "unknown" if cost is None else f"${cost:.6f}"


def main():
    runs = build_runs(read_records())
    if not runs:
        print(f"No finished runs in {LOG_DIR}")
        return

    print("RUNS")
    for r in runs:
        print(
            f"{r['timestamp'][:19]}  {r['trace_id']}  {r.get('stop_reason', '-'):<11} "
            f"rounds={r.get('rounds', 0)} "
            f"llm_attempts={sum(a['llm_attempts'] for a in r.get('agents', {}).values())} scores={[int(s) for s in r['scores']]} "
            f"{r['duration_ms'] / 1000:.1f}s tokens={r.get('input_tokens', 0) + r.get('output_tokens', 0)} "
            f"cost={format_cost(r.get('cost_usd', 0))} issues={len(r.get('warnings_errors', []))}"
        )

    # Compare code, model and prompt versions.
    groups = defaultdict(list)
    for r in runs:
        groups[r["setup"]].append(r)
    print("\nBY VERSION (code, then agent=model/prompt hash)")
    for setup, group in groups.items():
        approved = [r for r in group if r.get("approved")]
        costs = [r.get("cost_usd", 0) for r in group]
        print("  ".join(setup))
        print(
            f"  runs={len(group)} approved={len(approved)} failed={sum(r['status'] != 'ok' for r in group)} "
            f"avg_rounds_to_approval={f'{mean(r['rounds'] for r in approved):.1f}' if approved else '-'} "
            f"avg_seconds={mean(r['duration_ms'] for r in group) / 1000:.1f} "
            f"total_cost={format_cost(None if None in costs else sum(costs))}"
        )


if __name__ == "__main__":
    main()
