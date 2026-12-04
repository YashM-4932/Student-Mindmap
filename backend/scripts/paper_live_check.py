"""Live check of paper reading against the configured AI provider (Groq or Anthropic).

From backend/:

    python -m scripts.paper_live_check QUESTION_PAPER.pdf [ANSWER_KEY.pdf] [--blueprint FROM_PAPER]

Reads the scans into a throw-away database and storage folder (your data is not touched), the
same way the app does (page by page, in parts when a reply would be too long), then prints per
page what was read, the sections and question numbers found, how many answers the key matched,
the import's issues and the tokens used. Exits non-zero if any page failed or a question has no
answer. When the PDF has a text layer, the printed question numbers per section are checked
against it as well.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app import models as m
from app.ai.claude import credentials_available, get_claude, model_name
from app.core.config import get_settings
from app.db import Base, make_engine
from app.schemas.blueprints import BLUEPRINTS
from app.services import paper_import as pi
from app.storage import LocalStorage

_HEADING = re.compile(r"^\s*([A-Z]{2,6}_[A-Z0-9]+)\b")
_QNUM = re.compile(r"^\s*(\d{1,3})\.\s")


def printed_layout(pdf: Path) -> list:
    """[(heading, [numbers...])] from the PDF's text layer, if it has one."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    doc = pdfium.PdfDocument(str(pdf))
    out: list = []
    for i in range(len(doc)):
        for line in doc[i].get_textpage().get_text_range().splitlines():
            h = _HEADING.match(line)
            if h:
                out.append((h.group(1), []))
                continue
            q = _QNUM.match(line)
            if q and out:
                out[-1][1].append(int(q.group(1)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paper", type=Path)
    ap.add_argument("key", type=Path, nargs="?")
    ap.add_argument("--blueprint", default="FROM_PAPER")
    ap.add_argument("--dump", type=Path, help="write every page's extraction to this JSON file")
    args = ap.parse_args()

    settings = get_settings()
    if not settings.claude_enabled or not credentials_available(settings):
        print("No AI credentials found (LLM_PROVIDER / GROQ_API_KEY in student-mindmap/.env).")
        return 2
    claude = get_claude()
    print(f"provider {settings.llm_provider}, model {model_name(settings)}")

    tmp = Path(tempfile.mkdtemp(prefix="paper_live_check_"))
    try:
        engine = make_engine(f"sqlite:///{(tmp / 'check.db').as_posix()}")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
        storage = LocalStorage(tmp / "storage")
        mode = "from_paper" if args.blueprint == "FROM_PAPER" else "fixed"
        bp = BLUEPRINTS["JEE_MAIN_2025" if mode == "from_paper" else args.blueprint]()
        imp = pi.create_import(db, "LIVE_CHECK", "live check", bp, mode)
        st = pi.import_settings()
        pi.add_document(db, storage, imp, m.DocumentKind.QUESTION_PAPER, args.paper.name, args.paper.read_bytes(), st)
        if args.key:
            pi.add_document(db, storage, imp, m.DocumentKind.ANSWER_KEY, args.key.name, args.key.read_bytes(), st)
        db.commit()

        started = time.perf_counter()

        def on_page(page):
            print(f"  [{time.perf_counter() - started:6.0f}s] reading {page.document.kind.value} page {page.page_no}",
                  flush=True)

        def on_part(page, n):
            print(f"  [{time.perf_counter() - started:6.0f}s]   part {n}", flush=True)

        pi.run_extraction(db, storage, claude, imp, on_page=on_page, on_part=on_part, commit=db.commit)
        db.commit()
        print(f"read in {time.perf_counter() - started:.0f}s")

        if args.dump:
            import json
            args.dump.write_text(json.dumps([{"kind": d.kind.value, "page": p.page_no, "error": p.error,
                                              "extraction": p.extraction} for d in imp.documents for p in d.pages],
                                             indent=1, ensure_ascii=False), encoding="utf-8")
        bad = 0
        for doc in imp.documents:
            for p in doc.pages:
                ex = p.extraction or {}
                n = len(ex.get("questions") or ex.get("entries") or [])
                flag = "FAILED" if p.error and not ex else ("PART" if ex.get("incomplete") else "ok")
                bad += flag != "ok"
                print(f"{doc.kind.value:15} page {p.page_no}: {flag:6} {n:3} found, {ex.get('calls', '-')} call(s)"
                      + (f"  error: {p.error}" if p.error else ""))
        drafts = sorted(imp.drafts, key=lambda d: d.position)
        print(f"\nblueprint ({imp.blueprint_mode}): "
              + ", ".join(f"{s['section_id']} {s['num_questions']}" for s in imp.blueprint["sections"]))
        by_sec: dict = {}
        for d in drafts:
            by_sec.setdefault(d.section_id, []).append(d)
        for sec, ds in by_sec.items():
            nums = [d.printed_number for d in ds]
            answered = sum(1 for d in ds if d.fields.get("correct_answer"))
            print(f"  {sec}: {len(ds)} questions, printed {', '.join(n or '?' for n in nums)}; "
                  f"{answered} with an answer; ids {ds[0].question_id}-{ds[-1].question_id}")
        no_answer = [d.question_id for d in drafts if not d.fields.get("correct_answer")]
        print(f"total {len(drafts)} questions, {len(drafts) - len(no_answer)} with an answer from the key")

        truth = printed_layout(args.paper)
        if truth:
            print("\nPDF text layer: " + ", ".join(f"{h} {len(ns)}" for h, ns in truth))
            got = [(s["section_id"], s["num_questions"]) for s in imp.blueprint["sections"]]
            if mode == "fixed":
                got = [(h, n) for (_, n), (h, _) in zip(got, truth)]  # fixed ids differ from the headings
            want = [(h, len(ns)) for h, ns in truth]
            print("layout matches the printed paper" if got == want else f"LAYOUT DIFFERS: read {got}, printed {want}")
            bad += got != want
        print("\nissues:")
        for i in imp.issues:
            print(f"  [{i['severity']}] {i['message']}")
        rows = db.query(m.TokenUsage).all()
        print(f"\nAI calls: {len(rows)} ({sum(r.status == 'ok' for r in rows)} ok), "
              f"{sum(r.input_tokens for r in rows)} input + {sum(r.output_tokens for r in rows)} output tokens")
        for r in rows:
            if r.status != "ok":
                print(f"  {r.task} {r.status}: {(r.detail or '')[:160]}")
        db.close()
        engine.dispose()
        return 1 if bad or no_answer else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
