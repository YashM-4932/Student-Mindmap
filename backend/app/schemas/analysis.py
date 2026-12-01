"""AI analysis output contract (roadmap Step 1, consumed in Steps 6–7).

Kept separate from the raw input schema on purpose:
  * ``RoughWorkAnalysis`` — what Claude Vision must return for one question.
  * ``QuestionDiagnosis`` — the fused, auditable diagnosis (telemetry + rough work),
    produced by deterministic Python rules, not by the LLM.
"""

from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ANALYSIS_SCHEMA_VERSION = "1.0.0"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ErrorType(str, Enum):
    NONE = "none"
    CONCEPTUAL = "conceptual"  # wrong principle / formula
    COMPUTATIONAL = "computational"  # arithmetic / algebra slip
    PROCEDURAL = "procedural"  # right idea, wrong execution order / missed case
    MISREAD = "misread"  # misread the question or data
    INCOMPLETE = "incomplete"  # work stops before an answer
    SUBMISSION = "submission"  # work reaches X, submitted Y
    UNDETERMINED = "undetermined"  # evidence insufficient to say


class Efficiency(str, Enum):
    OPTIMAL = "optimal"
    ACCEPTABLE = "acceptable"
    INEFFICIENT = "inefficient"
    UNKNOWN = "unknown"


class RoughWorkAnalysis(_Strict):
    """Structured output requested from Claude Vision for one question."""

    schema_version: str = ANALYSIS_SCHEMA_VERSION
    question_id: str
    legibility: float = Field(..., ge=0, le=1, description="0 = unreadable, 1 = fully legible")
    approach_used: Optional[str] = Field(
        None, description="snake_case approach id, ideally from the curated list; null if unclear"
    )
    solution_steps: List[str] = Field(
        default_factory=list, description="Ordered steps actually visible in the work. Never inferred."
    )
    first_wrong_step: Optional[int] = Field(
        None, ge=0, description="0-based index into solution_steps; null if none or unknown"
    )
    error_type: ErrorType
    efficiency: Efficiency
    abandoned_attempts: int = Field(0, ge=0, description="Visible crossed-out / restarted approaches")
    better_approach: Optional[str] = Field(
        None, description="Known approach that would have been faster, when efficiency is not optimal; else null"
    )
    final_answer_in_work: Optional[str] = Field(
        None, description="Answer the work arrives at (to detect submission errors)"
    )
    confidence: float = Field(..., ge=0, le=1)
    notes: Optional[str] = Field(None, max_length=500)

    @model_validator(mode="after")
    def _consistent(self) -> "RoughWorkAnalysis":
        if self.first_wrong_step is not None and self.first_wrong_step >= len(self.solution_steps):
            raise ValueError("first_wrong_step must index into solution_steps")
        if self.error_type == ErrorType.NONE and self.first_wrong_step is not None:
            raise ValueError("error_type 'none' cannot have a first_wrong_step")
        return self


class Diagnosis(str, Enum):
    """Fused per-question label (see roadmap Step 7 evidence table)."""

    CORRECT_EFFICIENT = "correct_efficient"
    METHOD_INEFFICIENCY = "method_inefficiency"
    CONCEPTUAL_GAP = "conceptual_gap"
    COMPUTATIONAL_SLIP = "computational_slip"
    APPROACH_THRASHING = "approach_thrashing"
    RISKY_GUESS = "risky_guess"
    SUBMISSION_ERROR = "submission_error"
    SKIPPED = "skipped"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class EvidenceSource(str, Enum):
    TELEMETRY = "telemetry"
    ROUGH_WORK = "rough_work"


class QuestionDiagnosis(_Strict):
    """Derived diagnosis. Raw evidence stays in its own records so this is auditable."""

    schema_version: str = ANALYSIS_SCHEMA_VERSION
    assessment_id: str
    question_id: str
    diagnosis: Diagnosis
    secondary: List[Diagnosis] = Field(default_factory=list)
    is_correct: Optional[bool] = None
    rule_id: str = Field(..., description="Which deterministic rule fired, e.g. R3_slow_correct_nonoptimal")
    evidence_sources: List[EvidenceSource] = Field(..., min_length=1)
    confidence: float = Field(..., ge=0, le=1)
    eligible_for_memory: bool = Field(
        ..., description="False when confidence is below threshold; then it must not update L3 memory"
    )
    rationale: str = Field(..., max_length=500)
