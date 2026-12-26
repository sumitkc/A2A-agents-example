"""Summarise past runs from the log files.

python -m a2a_demo.report                     all runs
python -m a2a_demo.report last                the latest run, step by step
python -m a2a_demo.report <start of trace_id> that run, step by step
"""

import json
import sys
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


def show_run(records, wanted):
    """Print the timed steps, scores and problems of one run in the order they happened."""
    runs = [r for r in records if r["event"] == "essay.run.end"]
    if wanted != "last":
        runs = [r for r in runs if r["trace_id"].startswith(wanted)]
    if not runs:
        print(f"No finished run matches {wanted!r}")
        return
    run = runs[-1]
    print(f"trace {run['trace_id']}  {run.get('stop_reason', '-')}  topic: {run.get('topic')}\n")
    print(f"{'time (UTC)':<14}{'service':<14}{'step':<18}{'seconds':>8}{'tokens':>8}{'cost':>11}")
    for r in records:
        if r.get("trace_id") != run["trace_id"]:
            continue
        time = r["timestamp"][11:23]
        if r["event"] == "round.reviewed":
            print(f"{time:<14}{r['service']:<14}round {r['round']}: score {r['score']:g}, {'approved' if r['approved'] else 'not approved'}")
        elif r["event"].endswith(".end"):
            tokens = r.get("input_tokens", 0) + r.get("output_tokens", 0)
            print(
                f"{time:<14}{r['service']:<14}{r['event'][:-4]:<18}{r['duration_ms'] / 1000:>8.2f}"
                f"{tokens:>8}{format_cost(r.get('cost_usd', 0)):>11}"
            )
    for issue in run.get("warnings_errors", []):
        print(f"\n{issue}")


def main():
    records = read_records()
    if len(sys.argv) > 1 and sys.argv[1].strip():
        show_run(records, sys.argv[1].strip())
        return
    runs = build_runs(records)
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
