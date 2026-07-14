"""Evaluation dataset loader and case container.

A dataset is a YAML manifest pointing at JSON files; each case
carries the input comments, optional page title, and one or more
human-written reference summaries used to score the LLM output.
:class:`EvalCase` and :class:`EvalDataset` are the immutable shapes
the rest of the eval harness operates on.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class EvalCase:
    id: str
    source: str
    page_title: str
    comments: list[dict[str, Any]]
    references: list[str]
    tags: list[str]


@dataclass(frozen=True)
class EvalDataset:
    name: str
    path: Path
    sha256: str
    cases: list[EvalCase]


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_comment(item: Any) -> dict[str, Any]:
    """Normalize comment to dict shape compatible with the agents."""
    if isinstance(item, str):
        text = item
        likes = 0
        timestamp = None
    elif isinstance(item, dict):
        text = item.get("text", "")
        likes = item.get("likes", 0) or 0
        timestamp = item.get("timestamp")
    else:
        raise TypeError(f"Unsupported comment type: {type(item).__name__}")

    text = str(text or "").strip()
    if not text:
        return {}

    return {
        "text": text,
        "likes": int(likes or 0),
        "timestamp": timestamp,
        "author": None,
        "metadata": {},
    }


def load_dataset(path: str | Path) -> EvalDataset:
    path = Path(path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(path)

    raw: Any
    if path.suffix.lower() in {".yaml", ".yml"}:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    elif path.suffix.lower() == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
    else:
        raise ValueError("Dataset must be .yaml/.yml or .json")

    if isinstance(raw, dict) and "cases" in raw:
        dataset_name = str(raw.get("dataset_name") or path.stem)
        cases_raw = raw["cases"]
    elif isinstance(raw, list):
        dataset_name = path.stem
        cases_raw = raw
    else:
        raise ValueError("Dataset must be a list of cases or a mapping with 'cases'")

    if not isinstance(cases_raw, list) or not cases_raw:
        raise ValueError("Dataset 'cases' must be a non-empty list")

    cases: list[EvalCase] = []
    seen_ids: set[str] = set()

    for idx, case in enumerate(cases_raw):
        if not isinstance(case, dict):
            raise ValueError(f"Case #{idx} must be a mapping")

        case_id = str(case.get("id") or "").strip()
        if not case_id:
            raise ValueError(f"Case #{idx} missing 'id'")
        if case_id in seen_ids:
            raise ValueError(f"Duplicate case id: {case_id}")
        seen_ids.add(case_id)

        source = str(case.get("source") or "generic").strip()
        page_title = str(case.get("page_title") or "").strip()

        comments_raw = case.get("comments")
        if not isinstance(comments_raw, list) or not comments_raw:
            raise ValueError(f"Case '{case_id}' missing non-empty 'comments'")

        comments: list[dict[str, Any]] = []
        for item in comments_raw:
            normalized = _normalize_comment(item)
            if normalized:
                comments.append(normalized)
        if not comments:
            raise ValueError(f"Case '{case_id}' had no usable comments after normalization")

        refs = case.get("references")
        if not isinstance(refs, list) or not refs:
            raise ValueError(f"Case '{case_id}' missing non-empty 'references'")
        references = [str(r).strip() for r in refs if str(r).strip()]
        if not references:
            raise ValueError(f"Case '{case_id}' has empty references")

        tags_raw = case.get("tags") or []
        if isinstance(tags_raw, str):
            tags = [tags_raw]
        elif isinstance(tags_raw, list):
            tags = [str(t).strip() for t in tags_raw if str(t).strip()]
        else:
            tags = []

        cases.append(
            EvalCase(
                id=case_id,
                source=source,
                page_title=page_title,
                comments=comments,
                references=references,
                tags=tags,
            )
        )

    return EvalDataset(
        name=dataset_name,
        path=path,
        sha256=_file_sha256(path),
        cases=cases,
    )

