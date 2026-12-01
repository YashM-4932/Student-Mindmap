"""Built-in exam blueprints. Used for CSV uploads (which carry no blueprint) and samples."""

from app.schemas.assessment import Blueprint

SUBJECT_ORDER = ["Physics", "Chemistry", "Mathematics"]
SUBJECT_CODES = {"Mathematics": "MATH", "Physics": "PHY", "Chemistry": "CHEM"}


def jee_main_2025() -> Blueprint:
    """Per subject: 20 MCQ + 5 numerical, all compulsory, +4/-1, 180 min, 300 marks."""
    sections = []
    for subj in SUBJECT_ORDER:
        code = SUBJECT_CODES[subj]
        for suffix, qtype, n in (("A", "mcq_single", 20), ("B", "numerical", 5)):
            sections.append(
                {
                    "section_id": f"{code}_{suffix}",
                    "subject": subj,
                    "question_type": qtype,
                    "num_questions": n,
                    "max_attempts": None,
                    "marking": {"correct": 4, "incorrect": -1, "unattempted": 0},
                }
            )
    return Blueprint.model_validate({"exam_type": "JEE_MAIN", "duration_minutes": 180, "sections": sections})


def jee_main_homework() -> Blueprint:
    """JEE Main sections and marking for a homework set: untimed, any number of questions up to
    the section sizes. The duration is nominal (homework time is not checked against it)."""
    bp = jee_main_2025().model_dump(mode="json")
    return Blueprint.model_validate({**bp, "kind": "homework", "duration_minutes": 600})


BLUEPRINTS = {"JEE_MAIN_2025": jee_main_2025, "JEE_MAIN_HOMEWORK": jee_main_homework}
