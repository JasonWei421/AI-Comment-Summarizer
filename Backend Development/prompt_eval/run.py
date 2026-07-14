"""Prompt-evaluation harness entry point.

CLI that scores the project's summary pipeline against one or more
human-written reference summaries. For each case in the evaluation
dataset it computes ROUGE-1/2/L F1 (word/phrase overlap) and
BERTScore precision/recall/F1 (semantic similarity) via
:mod:`prompt_eval.metrics`, aggregates the results with
:mod:`prompt_eval.reporting`, and writes a timestamped run record
plus a summary table. Used to track regressions when LLM prompts or
the orchestrator change.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from tqdm import tqdm

from .dataset import load_dataset
from .metrics import compute_rouge_max_over_references, compute_bertscore_max_over_references
from .reporting import aggregate_metrics


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _ensure_import_paths():
    root = _repo_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))


def _git_commit(root: Path) -> str:
    try:
        return (
            subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(root))
            .decode("utf-8")
            .strip()
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _summarize_basic(comments: list[dict[str, Any]], source: str, page_title: str) -> str:
    from Model.agents.basic_summary_agent import run_basic_summary_agent

    out = run_basic_summary_agent(comments=comments, source=source, page_url=page_title, cancel_event=None)
    return getattr(out, "summary", "")


def _summarize_deep(comments: list[dict[str, Any]], source: str, page_title: str, page_url: str | None) -> str:
    from Model.agents.orchestrator import orchestrate
    from Model.models.schemas import RawComment, SummarizeRequest, CommentSource

    # Convert to RawComment list
    raw_comments = []
    for c in comments:
        raw_comments.append(
            RawComment(
                text=c.get("text", ""),
                likes=int(c.get("likes", 0) or 0),
                timestamp=c.get("timestamp"),
                author=c.get("author"),
                is_reply=bool(c.get("is_reply", False)),
                reply_depth=int(c.get("reply_depth", 0) or 0),
                parent_comment_id=c.get("parent_comment_id"),
                source_comment_id=c.get("source_comment_id"),
                metadata=dict(c.get("metadata") or {}),
            )
        )

    try:
        source_enum = CommentSource(source)
    except Exception:
        source_enum = CommentSource.GENERIC

    req = SummarizeRequest(
        comments=raw_comments,
        source=source_enum,
        analysis_mode="deep_comments",
        page_url=page_url,
        page_title=page_title or None,
    )
    out = orchestrate(req, cancel_event=None)
    return getattr(out, "summary", "")


def main():
    _ensure_import_paths()
    root = _repo_root()

    load_dotenv(root / ".env")

    parser = argparse.ArgumentParser(description="Prompt evaluation runner (ROUGE + BERTScore).")
    parser.add_argument("--dataset", required=True, help="Path to dataset YAML/JSON.")
    parser.add_argument("--mode", choices=["basic", "deep_comments"], default="basic")
    parser.add_argument("--prompt-tag", default="", help="Freeform label to identify the prompt version.")
    parser.add_argument("--out", default="", help="Optional output JSON path. Defaults to prompt_eval/runs/... .")

    parser.add_argument("--no-rouge", action="store_true", help="Skip ROUGE computation.")
    parser.add_argument("--no-bertscore", action="store_true", help="Skip BERTScore computation.")
    parser.add_argument("--bertscore-model", default="roberta-large", help="BERTScore model_type.")
    parser.add_argument("--bertscore-device", default=None, help="Device for BERTScore (e.g., 'cpu', 'cuda').")

    parser.add_argument(
        "--use-references-as-predictions",
        action="store_true",
        help="Debug option: don't call the LLM; use the first reference as the prediction (metrics should be high).",
    )

    args = parser.parse_args()

    dataset = load_dataset(args.dataset)

    run_ts = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    commit = _git_commit(root)

    per_case: list[dict[str, Any]] = []

    preds: list[str] = []
    refs_list: list[list[str]] = []

    for case in tqdm(dataset.cases, desc="Generating summaries", unit="case"):
        if args.use_references_as_predictions:
            pred = case.references[0]
        else:
            if args.mode == "basic":
                pred = _summarize_basic(case.comments, case.source, case.page_title)
            else:
                pred = _summarize_deep(case.comments, case.source, case.page_title, page_url=None)

        preds.append(pred)
        refs_list.append(case.references)
        per_case.append(
            {
                "id": case.id,
                "source": case.source,
                "page_title": case.page_title,
                "comment_count": len(case.comments),
                "reference_count": len(case.references),
                "prediction": pred,
                "references": case.references,
                "tags": case.tags,
                "metrics": {"rouge": None, "bert": None},
            }
        )

    # Metrics
    if not args.no_rouge:
        for i, row in enumerate(per_case):
            rouge = compute_rouge_max_over_references(preds[i], refs_list[i])
            row["metrics"]["rouge"] = {
                "rouge1_f1": rouge.rouge1_f1,
                "rouge2_f1": rouge.rouge2_f1,
                "rougeL_f1": rouge.rougeL_f1,
            }

    if not args.no_bertscore:
        bert_scores = compute_bertscore_max_over_references(
            preds,
            refs_list,
            model_type=args.bertscore_model,
            lang="en",
            device=args.bertscore_device,
        )
        for row, bert in zip(per_case, bert_scores):
            row["metrics"]["bert"] = {
                "precision": bert.precision,
                "recall": bert.recall,
                "f1": bert.f1,
            }

    aggregates = aggregate_metrics(per_case)

    out_obj = {
        "run": {
            "timestamp": run_ts,
            "mode": args.mode,
            "prompt_tag": args.prompt_tag,
            "git_commit": commit,
            "dataset": {"name": dataset.name, "path": str(dataset.path), "sha256": dataset.sha256, "case_count": len(dataset.cases)},
            "metrics": {"rouge": (not args.no_rouge), "bertscore": (not args.no_bertscore), "bertscore_model": args.bertscore_model},
        },
        "cases": per_case,
        "aggregate": aggregates,
    }

    # Output
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
    else:
        safe_tag = (args.prompt_tag or "untagged").replace(" ", "_")
        ts_name = run_ts.replace(":", "-")
        out_path = root / "prompt_eval" / "runs" / f"{ts_name}__{args.mode}__{safe_tag}.json"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== Run saved ===")
    print(out_path)
    print("=== Aggregate ===")
    print(json.dumps(aggregates, indent=2))


if __name__ == "__main__":
    main()


