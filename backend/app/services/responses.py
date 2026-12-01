"""Responses-only sitting upload for published papers.

Once a paper exists, a student's upload only needs the answers (plus whatever telemetry is
available). This builds the full v1 ``Assessment`` payload from the stored paper and hands it to
the unchanged ``ingestion.ingest_sitting``, so every existing check, the duplicate guard and the
raw-payload archive behave exactly as for a JSON upload.

Short CSV format (header row required; only ``question_id`` and ``answer`` are mandatory):

    question_id,answer,time_spent_seconds,status,visits,first_seen_order,first_seen_at_seconds,answer_changes,rough_work_filename

Questions missing from the file count as not visited. A blank answer with time spent counts as
seen and left blank.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app import schemas as s
from app.services import grading, ingestion
from app.services.csv_format import CSVFormatError
from app.storage import Storage

RESPONSE_COLUMNS = [
    "question_id", "answer", "time_spent_seconds", "status", "visits", "first_seen_order",
    "first_seen_at_seconds", "answer_changes", "rough_work_filename",
]
_INT = {"time_spent_seconds", "visits", "first_seen_order", "first_seen_at_seconds", "answer_changes"}


class ResponseRow(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: str
    answer: Optional[str] = None
    time_spent_seconds: Optional[int] = Field(None, ge=0)
    status: Optional[s.AttemptStatus] = None
    visits: Optional[int] = Field(None, ge=0)
    first_seen_order: Optional[int] = Field(None, ge=1)
    first_seen_at_seconds: Optional[int] = Field(None, ge=0)
    answer_changes: Optional[int] = Field(None, ge=0)
    rough_work_filename: Optional[str] = None


def parse_csv(text: str) -> List[ResponseRow]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    header = set(reader.fieldnames or [])
    if "student_answer" in header and "answer" not in header:
        header = (header - {"student_answer"}) | {"answer"}
    missing = {"question_id", "answer"} - header
    if missing:
        raise CSVFormatError([{"row": 1, "column": None, "msg": f"missing columns: {sorted(missing)}"}])
    unknown = header - set(RESPONSE_COLUMNS)
    if unknown:
        raise CSVFormatError([{"row": 1, "column": None, "msg": f"unknown columns: {sorted(unknown)}"}])
    rows, errors = [], []
    for row_no, raw in enumerate(reader, start=2):
        if "student_answer" in raw and "answer" not in raw:
            raw["answer"] = raw.pop("student_answer")
        vals = {}
        for k, v in raw.items():
            v = (v or "").strip()
            if v == "":
                continue
            if k in _INT:
                try:
                    vals[k] = int(v)
                except ValueError:
                    errors.append({"row": row_no, "column": k, "msg": f"cannot parse {k}={v!r}"})
                    continue
            else:
                vals[k] = v
        if "question_id" not in vals:
            errors.append({"row": row_no, "column": "question_id", "msg": "question_id is empty"})
            continue
        rows.append(ResponseRow(**vals))
    if errors:
        raise CSVFormatError(errors)
    if not rows:
        raise CSVFormatError([{"row": 2, "column": None, "msg": "CSV has no data rows"}])
    return rows


def _question(q: m.Question) -> dict:
    return {
        "question_id": q.question_id, "section_id": q.section_id, "question_type": q.question_type.value,
        "chapter": q.chapter, "topic": q.topic, "subtopic": q.subtopic, "difficulty": q.difficulty.value,
        "correct_answer": q.correct_answer, "numerical_tolerance": q.numerical_tolerance,
        "expected_time_seconds": q.expected_time_seconds, "question_text": q.question_text,
        "question_image_url": q.question_image_url,
    }


def build_assessment(
    paper: m.Assessment, student_id: str, taken_at: datetime, rows: List[ResponseRow]
) -> s.Assessment:
    by_id = {q.question_id: q for q in paper.questions}
    seen, errors = set(), []
    for r in rows:
        if r.question_id not in by_id:
            errors.append(f"{r.question_id}: not a question of {paper.id}")
        if r.question_id in seen:
            errors.append(f"{r.question_id}: appears twice")
        seen.add(r.question_id)
    if errors:
        raise crud.Conflict("; ".join(errors[:20]))

    given = {r.question_id: r for r in rows}
    used_orders = {r.first_seen_order for r in rows if r.first_seen_order}
    next_order = max(used_orders, default=0) + 1
    items = []
    for q in sorted(paper.questions, key=lambda x: x.question_id):
        r = given.get(q.question_id)
        answer = r.answer if r else None
        time = (r.time_spent_seconds or 0) if r else 0
        status = r.status if r and r.status else None
        if status is None:
            if answer:
                status = s.AttemptStatus.ANSWERED
            elif r is not None and (time or r.visits):
                status = s.AttemptStatus.NOT_ANSWERED
            else:
                status = s.AttemptStatus.NOT_VISITED
        attempt = {"student_answer": answer, "status": status.value, "time_spent_seconds": time,
                   "answer_changes": (r.answer_changes or 0) if r else 0, "answer_history": []}
        if status != s.AttemptStatus.NOT_VISITED:
            order = r.first_seen_order if r and r.first_seen_order else None
            if order is None:
                order, next_order = next_order, next_order + 1
            attempt.update(visits=max(1, (r.visits or 1) if r else 1), first_seen_order=order,
                           first_seen_at_seconds=r.first_seen_at_seconds if r else None)
        else:
            attempt.update(time_spent_seconds=0, visits=0)
        item = {"question": _question(q), "attempt": attempt}
        if r and r.rough_work_filename:
            item["rough_work"] = {"filename": r.rough_work_filename}
        items.append(item)

    return s.Assessment.model_validate({
        "schema_version": paper.schema_version if paper.schema_version.startswith("1.") else s.SCHEMA_VERSION,
        "student_id": student_id, "assessment_id": paper.id, "title": paper.title,
        "taken_at": taken_at.isoformat(), "blueprint": paper.blueprint, "items": items,
    })


def ingest_responses(
    db: Session, assessment_id: str, student_id: str, taken_at: datetime, rows: List[ResponseRow],
    storage: Optional[Storage],
) -> ingestion.IngestResult:
    paper = crud.get_assessment(db, assessment_id)
    payload = build_assessment(paper, student_id, taken_at, rows)
    result = ingestion.ingest_sitting(db, payload, storage=storage)
    if grading.apply_to_sitting(db, result.sitting):  # bonus / dropped / multiple-correct keys
        warnings = result.warnings
        result = ingestion._summarise(db, result.sitting, created=result.created, paper_created=False)
        result.warnings = warnings
    return result
