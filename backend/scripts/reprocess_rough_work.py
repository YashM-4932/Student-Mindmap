"""Re-run preprocessing for stored rough-work images made by an older pipeline version.

The untouched originals are kept in storage (L0), so improving `image_preprocessing`
(and bumping its PIPELINE_VERSION) never requires students to re-upload anything.

Run from ``backend/``:

    python -m scripts.reprocess_rough_work
"""

from app.core.config import get_settings
from app.db import SessionLocal
from app.services.rough_work import reprocess_outdated
from app.storage import get_storage


def main() -> None:
    with SessionLocal() as db:
        counts = reprocess_outdated(db, get_storage(), get_settings())
    print(f"rough-work images: {counts or 'none stored'}")


if __name__ == "__main__":
    main()
