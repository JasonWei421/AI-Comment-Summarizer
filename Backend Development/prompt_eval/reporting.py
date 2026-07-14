from __future__ import annotations

from statistics import mean
from typing import Any


def _mean_safe(values: list[float]) -> float:
    values = [v for v in values if v is not None]
    return float(mean(values)) if values else 0.0


def aggregate_metrics(per_case: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate metrics from per-case records.

    Expected per_case item format:
    {
      'id': ...,
      'metrics': {
         'rouge': {'rouge1_f1':..., 'rouge2_f1':..., 'rougeL_f1':...} | None,
         'bert': {'precision':..., 'recall':..., 'f1':...} | None
      }
    }
    """
    rouge1 = []
    rouge2 = []
    rougeL = []
    bert_p = []
    bert_r = []
    bert_f1 = []

    for row in per_case:
        m = row.get("metrics") or {}
        r = m.get("rouge")
        b = m.get("bert")
        if r:
            rouge1.append(float(r.get("rouge1_f1", 0.0)))
            rouge2.append(float(r.get("rouge2_f1", 0.0)))
            rougeL.append(float(r.get("rougeL_f1", 0.0)))
        if b:
            bert_p.append(float(b.get("precision", 0.0)))
            bert_r.append(float(b.get("recall", 0.0)))
            bert_f1.append(float(b.get("f1", 0.0)))

    return {
        "count": len(per_case),
        "rouge": {
            "rouge1_f1_mean": _mean_safe(rouge1),
            "rouge2_f1_mean": _mean_safe(rouge2),
            "rougeL_f1_mean": _mean_safe(rougeL),
        }
        if rouge1
        else None,
        "bert": {
            "precision_mean": _mean_safe(bert_p),
            "recall_mean": _mean_safe(bert_r),
            "f1_mean": _mean_safe(bert_f1),
        }
        if bert_p
        else None,
    }


