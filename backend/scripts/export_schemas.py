"""Export the Pydantic contracts as versioned JSON Schema files.

Run from ``backend/``:

    python -m scripts.export_schemas

Writes ``../docs/schemas/*.v<version>.json`` so the frontend / other tools can
validate payloads without importing Python.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.schemas import (
    ANALYSIS_SCHEMA_VERSION,
    SCHEMA_VERSION,
    Assessment,
    QuestionDiagnosis,
    RoughWorkAnalysis,
)

OUT_DIR = Path(__file__).resolve().parents[2] / "docs" / "schemas"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    targets = [
        ("assessment", SCHEMA_VERSION, Assessment),
        ("rough_work_analysis", ANALYSIS_SCHEMA_VERSION, RoughWorkAnalysis),
        ("question_diagnosis", ANALYSIS_SCHEMA_VERSION, QuestionDiagnosis),
    ]
    for name, version, model in targets:
        schema = model.model_json_schema()
        schema["$id"] = f"student-mindmap/{name}.v{version}.json"
        path = OUT_DIR / f"{name}.v{version}.json"
        path.write_text(json.dumps(schema, indent=2), encoding="utf-8")
        print(f"wrote {path.relative_to(OUT_DIR.parents[1])}")


if __name__ == "__main__":
    main()
