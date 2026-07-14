from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load(path: str | Path) -> dict[str, Any]:
    path = Path(path).expanduser().resolve()
    return json.loads(path.read_text(encoding="utf-8"))


def _fmt(v: float) -> str:
    return f"{v:.4f}"


def _print_delta(label: str, base: float | None, cand: float | None):
    if base is None or cand is None:
        print(f"{label}: n/a")
        return
    print(f"{label}: { _fmt(base) } -> { _fmt(cand) }  (Δ { _fmt(cand - base) })")


def main():
    parser = argparse.ArgumentParser(description="Compare two prompt-eval runs.")
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args()

    b = _load(args.baseline)
    c = _load(args.candidate)

    b_ag = b.get("aggregate") or {}
    c_ag = c.get("aggregate") or {}

    print("=== Baseline ===")
    print(args.baseline)
    print("=== Candidate ===")
    print(args.candidate)

    print("\n=== Aggregate deltas ===")
    b_rouge = (b_ag.get("rouge") or {}) if isinstance(b_ag, dict) else {}
    c_rouge = (c_ag.get("rouge") or {}) if isinstance(c_ag, dict) else {}
    if b_rouge and c_rouge:
        _print_delta("ROUGE-1 F1 mean", b_rouge.get("rouge1_f1_mean"), c_rouge.get("rouge1_f1_mean"))
        _print_delta("ROUGE-2 F1 mean", b_rouge.get("rouge2_f1_mean"), c_rouge.get("rouge2_f1_mean"))
        _print_delta("ROUGE-L F1 mean", b_rouge.get("rougeL_f1_mean"), c_rouge.get("rougeL_f1_mean"))
    else:
        print("ROUGE: n/a")

    b_bert = (b_ag.get("bert") or {}) if isinstance(b_ag, dict) else {}
    c_bert = (c_ag.get("bert") or {}) if isinstance(c_ag, dict) else {}
    if b_bert and c_bert:
        _print_delta("BERTScore F1 mean", b_bert.get("f1_mean"), c_bert.get("f1_mean"))
        _print_delta("BERTScore P mean", b_bert.get("precision_mean"), c_bert.get("precision_mean"))
        _print_delta("BERTScore R mean", b_bert.get("recall_mean"), c_bert.get("recall_mean"))
    else:
        print("BERTScore: n/a")

    print("\n=== Per-case deltas (ROUGE-L F1) ===")
    b_cases = {row.get("id"): row for row in (b.get("cases") or [])}
    c_cases = {row.get("id"): row for row in (c.get("cases") or [])}

    common = sorted(set(b_cases.keys()) & set(c_cases.keys()))
    for case_id in common:
        br = ((b_cases[case_id].get("metrics") or {}).get("rouge") or {})
        cr = ((c_cases[case_id].get("metrics") or {}).get("rouge") or {})
        if not br or not cr:
            continue
        base = float(br.get("rougeL_f1", 0.0))
        cand = float(cr.get("rougeL_f1", 0.0))
        delta = cand - base
        if abs(delta) >= 0.02:  # only print meaningful changes
            print(f"{case_id}: { _fmt(base) } -> { _fmt(cand) }  (Δ { _fmt(delta) })")


if __name__ == "__main__":
    main()

