"""Importing this package registers every table on ``Base.metadata`` (used by Alembic)."""

from app.models.core import (
    Assessment,
    Question,
    QuestionAttempt,
    RoughWork,
    RoughWorkStatus,
    Sitting,
    Student,
)
from app.models.events import ExamEvent, ExamEventType
from app.models.memory import (
    BehaviorProfile,
    InsightCard,
    InsightStatus,
    SessionDigest,
    SkillLevel,
    SkillState,
)
from app.models.paper_import import (
    DifficultySource,
    DocumentKind,
    DocumentStatus,
    ImportStatus,
    KeyStatus,
    PageQuality,
    PaperImport,
    QuestionDraft,
    QuestionMeta,
    ReviewStatus,
    SourceDocument,
    SourcePage,
)
from app.models.pipeline import FeedbackReport, QuestionDiagnosisRecord, Strategy, TokenUsage

__all__ = [
    "DifficultySource",
    "DocumentKind",
    "DocumentStatus",
    "ImportStatus",
    "KeyStatus",
    "PageQuality",
    "PaperImport",
    "QuestionDraft",
    "QuestionMeta",
    "ReviewStatus",
    "SourceDocument",
    "SourcePage",
    "Assessment",
    "BehaviorProfile",
    "ExamEvent",
    "ExamEventType",
    "FeedbackReport",
    "QuestionDiagnosisRecord",
    "Strategy",
    "TokenUsage",
    "InsightCard",
    "InsightStatus",
    "Question",
    "QuestionAttempt",
    "RoughWork",
    "RoughWorkStatus",
    "SessionDigest",
    "Sitting",
    "SkillLevel",
    "SkillState",
    "Student",
]
