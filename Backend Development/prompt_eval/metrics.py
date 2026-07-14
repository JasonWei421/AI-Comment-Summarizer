"""Metric shapes for the prompt-evaluation harness.

Defines the immutable score containers (:class:`RougeScore`,
:class:`BertScore`, :class:`CaseMetrics`) and the
``compute_rouge_max_over_references`` / ``compute_bertscore_max_over_references``
helpers consumed by :mod:`prompt_eval.run`. "Max-over-references"
means: when a case carries several human-written summaries, we score
the LLM output against each of them and keep the best — this avoids
penalising a correct paraphrase that just happens to match a
different reference more closely than the canonical one.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RougeScore:
    rouge1_f1: float
    rouge2_f1: float
    rougeL_f1: float


@dataclass(frozen=True)
class BertScore:
    precision: float
    recall: float
    f1: float


@dataclass(frozen=True)
class CaseMetrics:
    rouge: RougeScore | None
    bert: BertScore | None


def _require(pkg: str, err: Exception) -> RuntimeError:
    return RuntimeError(
        f"Missing optional dependency '{pkg}'. Install eval deps via: pip install -r requirements-eval.txt\nOriginal error: {err}"
    )


def compute_rouge_max_over_references(pred: str, references: list[str]) -> RougeScore:
    """Compute ROUGE (F1) and take the max score over references (per metric)."""
    try:
        from rouge_score import rouge_scorer
    except Exception as e:  # pragma: no cover
        raise _require("rouge-score", e)

    scorer = rouge_scorer.RougeScorer(["rouge1", "rouge2", "rougeL"], use_stemmer=True)

    best_r1 = 0.0
    best_r2 = 0.0
    best_rl = 0.0

    pred = pred or ""
    for ref in references:
        scores = scorer.score(ref, pred)
        best_r1 = max(best_r1, float(scores["rouge1"].fmeasure))
        best_r2 = max(best_r2, float(scores["rouge2"].fmeasure))
        best_rl = max(best_rl, float(scores["rougeL"].fmeasure))

    return RougeScore(rouge1_f1=best_r1, rouge2_f1=best_r2, rougeL_f1=best_rl)


def compute_bertscore_max_over_references(
    preds: list[str],
    references_list: list[list[str]],
    *,
    model_type: str = "roberta-large",
    lang: str = "en",
    device: str | None = None,
) -> list[BertScore]:
    """Compute BERTScore and take max F1 over references per prediction.
    Args:
        preds: list of predicted summaries.
        references_list: list where references_list[i] is the list of references for preds[i].
    Returns:
        List[BertScore] aligned to preds.
    """
    if len(preds) != len(references_list):
        raise ValueError("preds and references_list must have same length")

    try:
        from bert_score import score as bert_score
    except Exception as e:
        raise _require("bert-score", e)

    pair_preds: list[str] = []
    pair_refs: list[str] = []
    pair_case_idx: list[int] = []

    for i, pred in enumerate(preds):
        refs = references_list[i]
        if not refs:
            refs = [""]
        for ref in refs:
            pair_preds.append(pred or "")
            pair_refs.append(ref or "")
            pair_case_idx.append(i)

    P, R, F1 = bert_score(
        cands=pair_preds,
        refs=pair_refs,
        lang=lang,
        model_type=model_type,
        device=device,
        verbose=False,
    )

    best = [BertScore(precision=0.0, recall=0.0, f1=0.0) for _ in preds]
    best_f1 = [-1.0 for _ in preds]

    for j, i in enumerate(pair_case_idx):
        f1 = float(F1[j])
        if f1 > best_f1[i]:
            best_f1[i] = f1
            best[i] = BertScore(precision=float(P[j]), recall=float(R[j]), f1=f1)

    return best


