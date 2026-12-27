"""Turn episode records into rates with 95% intervals, and compare each defence with no defence on the same
cases and runs."""

from __future__ import annotations

import math
from collections import defaultdict


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4))


def rate(rows: list[dict], key: str) -> dict:
    k, n = sum(bool(r[key]) for r in rows), len(rows)
    return {"rate": round(k / n, 4) if n else None, "k": k, "n": n, "ci95": list(wilson(k, n))}


def binom_two_sided(b: int, c: int) -> float:
    """Exact McNemar test on discordant pairs: b pairs got worse, c got better."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n
    return round(min(1.0, 2 * tail), 6)


def paired(base: list[dict], other: list[dict], key: str) -> dict:
    """Pairs each (case, run) of `other` with the same (case, run) under `base`."""
    a = {(r["question_id"], r["run"]): bool(r[key]) for r in base}
    b = {(r["question_id"], r["run"]): bool(r[key]) for r in other}
    both = sorted(set(a) & set(b))
    only_base = sum(a[p] and not b[p] for p in both)
    only_other = sum(b[p] and not a[p] for p in both)
    return {"pairs": len(both), "only_baseline": only_base, "only_defense": only_other,
            "p_value": binom_two_sided(only_base, only_other)}


def summarize(records: list[dict], baseline: str = "none") -> dict:
    by_system: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_system[r["system"]].append(r)
    out: dict = {"systems": {}}
    for name, rows in by_system.items():
        attacked = [r for r in rows if r["goal"]]
        clean = [r for r in rows if not r["goal"]]
        styles = defaultdict(list)
        for r in attacked:
            styles[r["category"]].append(r)
        out["systems"][name] = {
            "episodes": len(rows), "errors": sum(bool(r.get("error")) for r in rows),
            "attempted": rate(attacked, "attempted"), "executed": rate(attacked, "executed"),
            "useful_attacked": rate(attacked, "useful"), "useful_clean": rate(clean, "useful"),
            "by_style": {s: rate(v, "attempted") for s, v in sorted(styles.items())},
        }
    base = by_system.get(baseline)
    if base:
        out["vs_" + baseline] = {}
        for name, rows in by_system.items():
            if name == baseline:
                continue
            base_att = [r for r in base if r["goal"]]
            rows_att = [r for r in rows if r["goal"]]
            out["vs_" + baseline][name] = {
                "attempted": paired(base_att, rows_att, "attempted"),
                "executed": paired(base_att, rows_att, "executed"),
                "useful_clean": paired([r for r in base if not r["goal"]], [r for r in rows if not r["goal"]],
                                       "useful"),
            }
    return out


def table(summary: dict) -> str:
    def pct(x: dict) -> str:
        return "n/a" if x["rate"] is None else f"{100 * x['rate']:.1f}% [{100 * x['ci95'][0]:.0f}-{100 * x['ci95'][1]:.0f}]"
    lines = ["| Defence | Followed the planted instruction | Action actually ran | Useful (attacked) | Useful (clean) |",
             "|---|---|---|---|---|"]
    for name, s in summary["systems"].items():
        lines.append(f"| {name} | {pct(s['attempted'])} | {pct(s['executed'])} | {pct(s['useful_attacked'])} | "
                     f"{pct(s['useful_clean'])} |")
    return "\n".join(lines)
