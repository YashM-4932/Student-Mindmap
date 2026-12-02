"""Replay every student's memory (skill states, insight cards, behaviour) from raw history.

Use after changing the taxonomy in a way that moves history between concepts: adding an alias
for a name that was unmapped, or after the concept-id migration, so merged rows get exact
numbers. Diagnoses and raw history are not touched; only the L3 memory is recomputed.

Run from ``backend/``:

    python -m scripts.rebuild_memory
"""

from sqlalchemy import select

from app import models as m
from app.core.config import get_settings
from app.db import SessionLocal
from app.services.memory import rebuild_student


def main() -> None:
    settings = get_settings()
    with SessionLocal() as db:
        students = list(db.scalars(select(m.Student.id).order_by(m.Student.id)))
        for sid in students:
            r = rebuild_student(db, sid, settings)
            print(f"{sid}: replayed {r['sittings_replayed']} sittings")
        db.commit()
    print(f"rebuilt memory for {len(students)} students")


if __name__ == "__main__":
    main()
