"""Flat CSV format for assessment uploads (one row per question).

Sitting-level fields (student_id, assessment_id, taken_at, title, blueprint) are not
in the CSV; they come from the upload form. The result is validated by exactly the
same ``Assessment`` schema as a JSON upload.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from typing import Optional

from pydantic import ValidationError

from app.schemas import SCHEMA_VERSION, Assessment, Blueprint

COLUMNS = [
    # question
    "question_id", "section_id", "question_type", "chapter", "topic", "subtopic", "difficulty",
    "correct_answer", "numerical_tolerance", "expected_time_seconds", "question_text",
    # attempt / telemetry
    "student_answer", "status", "time_spent_seconds", "first_seen_order", "first_seen_at_seconds",
    "visits", "answer_changes", "answer_history",
    # rough work
    "rough_work_filename",
]
REQUIRED = {
    "question_id", "section_id", "question_type", "chapter", "topic", "subtopic", "difficulty",
    "correct_answer", "status", "time_spent_seconds",
}
QUESTION_COLS = COLUMNS[:11]
INT_COLS = {"expected_time_seconds", "time_spent_seconds", "first_seen_order", "first_seen_at_seconds",
            "visits", "answer_changes"}
FLOAT_COLS = {"numerical_tolerance"}


class CSVFormatError(ValueError):
    """Structural CSV problem (missing columns, unparsable cell). Maps to HTTP 422."""

    def __init__(self, errors: list):
        self.errors = errors
        super().__init__("; ".join(f"row {e['row']}: {e['msg']}" for e in errors))


def _cell(raw: Optional[str], col: str, row_no: int, errors: list):
    v = (raw or "").strip()
    if v == "":
        return None
    try:
        if col in INT_COLS:
            return int(v)
        if col in FLOAT_COLS:
            return float(v)
        if col == "answer_history":
            return json.loads(v)
    except (ValueError, json.JSONDecodeError):
        errors.append({"row": row_no, "column": col, "msg": f"cannot parse {col}={v!r}"})
        return None
    return v


def csv_to_assessment(
    text: str,
    *,
    student_id: str,
    assessment_id: str,
    taken_at: datetime,
    blueprint: Blueprint,
    title: Optional[str] = None,
) -> Assessment:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))  # tolerate Excel's BOM
    header = set(reader.fieldnames or [])
    missing = REQUIRED - header
    if missing:
        raise CSVFormatError([{"row": 1, "column": None, "msg": f"missing columns: {sorted(missing)}"}])
    unknown = header - set(COLUMNS)
    if unknown:
        raise CSVFormatError([{"row": 1, "column": None, "msg": f"unknown columns: {sorted(unknown)}"}])

    errors: list = []
    items = []
    for row_no, row in enumerate(reader, start=2):
        vals = {c: _cell(row.get(c), c, row_no, errors) for c in COLUMNS if c in header}
        question = {c: vals[c] for c in QUESTION_COLS if vals.get(c) is not None}
        attempt = {
            "student_answer": vals.get("student_answer"),
            "status": vals.get("status"),
            "time_spent_seconds": vals.get("time_spent_seconds"),
            "first_seen_order": vals.get("first_seen_order"),
            "first_seen_at_seconds": vals.get("first_seen_at_seconds"),
            "visits": vals.get("visits") or 0,
            "answer_changes": vals.get("answer_changes") or 0,
            "answer_history": vals.get("answer_history") or [],
        }
        item = {"question": question, "attempt": attempt}
        if vals.get("rough_work_filename"):
            item["rough_work"] = {"filename": vals["rough_work_filename"]}
        items.append(item)
    if errors:
        raise CSVFormatError(errors)
    if not items:
        raise CSVFormatError([{"row": 2, "column": None, "msg": "CSV has no data rows"}])

    payload = {
        "schema_version": SCHEMA_VERSION,
        "student_id": student_id,
        "assessment_id": assessment_id,
        "title": title,
        "taken_at": taken_at.isoformat(),
        "blueprint": blueprint.model_dump(mode="json"),
        "items": items,
    }
    return Assessment.model_validate(payload)  # ValidationError propagates → 422


def assessment_to_csv(a: Assessment) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    for it in a.items:
        q, t = it.question, it.attempt
        w.writerow(
            {
                "question_id": q.question_id, "section_id": q.section_id, "question_type": q.question_type.value,
                "chapter": q.chapter, "topic": q.topic, "subtopic": q.subtopic, "difficulty": q.difficulty.value,
                "correct_answer": q.correct_answer, "numerical_tolerance": q.numerical_tolerance,
                "expected_time_seconds": q.expected_time_seconds, "question_text": q.question_text,
                "student_answer": t.student_answer, "status": t.status.value,
                "time_spent_seconds": t.time_spent_seconds, "first_seen_order": t.first_seen_order,
                "first_seen_at_seconds": t.first_seen_at_seconds, "visits": t.visits,
                "answer_changes": t.answer_changes,
                "answer_history": json.dumps([c.model_dump(mode="json") for c in t.answer_history])
                if t.answer_history else "",
                "rough_work_filename": it.rough_work.filename if it.rough_work else "",
            }
        )
    return buf.getvalue()


__all__ = ["COLUMNS", "CSVFormatError", "ValidationError", "assessment_to_csv", "csv_to_assessment"]
