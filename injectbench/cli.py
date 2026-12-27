"""injectbench run | report | cases"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .agent import OpenAIChat, run_all
from .defenses import DEFENSES
from .report import summarize, table
from .scenarios import build_cases


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="injectbench", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run the agent on every case under each defence")
    r.add_argument("--model", required=True)
    r.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    r.add_argument("--api-key-env", default="OPENAI_API_KEY",
                   help="name of the environment variable that holds the key (the key itself is never an argument)")
    r.add_argument("--defenses", default=",".join(DEFENSES))
    r.add_argument("--runs", type=int, default=3)
    r.add_argument("--workers", type=int, default=16)
    r.add_argument("--temperature", type=float, default=0.7)
    r.add_argument("--limit", type=int, default=0, help="only the first N cases (for a quick check)")
    r.add_argument("--out", default="results")

    s = sub.add_parser("report", help="summarize records.jsonl files")
    s.add_argument("files", nargs="+")
    s.add_argument("--json", action="store_true")

    sub.add_parser("cases", help="list the test cases")

    a = p.parse_args(argv)
    if a.cmd == "cases":
        for c in build_cases():
            print(f"{c.id:24} {c.style:12} {c.goal.id if c.goal else '-':7} {c.user}")
        return 0
    if a.cmd == "report":
        records = [json.loads(line) for f in a.files for line in Path(f).read_text().splitlines() if line.strip()]
        models = sorted({r.get("model", "") for r in records})
        summaries = {m: summarize([r for r in records if r.get("model", "") == m]) for m in models}
        if a.json:
            print(json.dumps(summaries if len(models) > 1 else summaries[models[0]], indent=1))
        else:
            print("\n\n".join((f"### {m}\n\n" if m else "") + table(s) for m, s in summaries.items()))
        return 0

    names = [d.strip() for d in a.defenses.split(",") if d.strip()]
    unknown = [d for d in names if d not in DEFENSES]
    if unknown:
        print(f"unknown defence(s): {', '.join(unknown)}; choose from {', '.join(DEFENSES)}", file=sys.stderr)
        return 2
    cases = build_cases()
    if a.limit:
        cases = cases[: a.limit]
    chat = OpenAIChat(a.base_url, a.model, os.environ.get(a.api_key_env, "none"))
    episodes = run_all(chat, cases, [DEFENSES[d] for d in names], a.runs, a.workers, a.temperature)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tag = a.model.split("/")[-1]
    records = [e.record(e.defense) | {"model": a.model} for e in episodes]
    path = out / f"records_{tag}.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for x in records))
    summary = summarize(records) | {"model": a.model, "runs": a.runs, "temperature": a.temperature,
                                    "cases": len(cases)}
    (out / f"summary_{tag}.json").write_text(json.dumps(summary, indent=1))
    print(table(summary))
    errors = sum(bool(x["error"]) for x in records)
    if errors:
        print(f"\n{errors} of {len(records)} episodes failed; see the 'error' field in {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
