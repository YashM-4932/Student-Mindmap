"""Canonical concept ids: resolve free-text chapter / topic / subtopic names to taxonomy nodes.

Memory keys are id paths, e.g. ``Mathematics/integral-calculus/integration/integration-by-parts``
(the subject is its enum value). Names are matched case- and punctuation-insensitively against
each node's name, aliases and id, within the parent node. If the path does not match level by
level, the deepest name given is looked up across the whole subject and used when it is unique
(so "Calculus / Integration / IBP" still lands on Integral Calculus / Integration / Integration
by Parts).

Names that match nothing are still accepted. They get a provisional id ``x:<slug>`` (so
"Improper Integrals" and "improper integrals" share history) and are reported as unmapped, so
ingestion can flag them for a teacher to add to the taxonomy or as an alias. Adding the alias
later and replaying memory (``scripts.rebuild_memory``) folds that history into the real node.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple

from app.data.taxonomy import CONCEPTS, Node

LEVELS = ("subject", "chapter", "topic", "subtopic")
UNMAPPED_PREFIX = "x:"


def norm(name: str) -> str:
    """Matching form: accents, case, '&', spaces and punctuation ignored."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().casefold()
    s = s.replace("&", " and ")
    return re.sub(r"[^a-z0-9]", "", s)


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().casefold()
    s = s.replace("&", " and ").replace("'", "")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "unnamed"


def _humanize(segment: str) -> str:
    text = segment[len(UNMAPPED_PREFIX):].replace("-", " ")
    return text[:1].upper() + text[1:]


# ------------------------------------------------------------------------------- the index


class _Index:
    def __init__(self, concepts: Dict[str, List[Node]]):
        self.children: Dict[Tuple[str, ...], Dict[str, Node]] = {}  # parent id path → norm → node
        self.names: Dict[Tuple[str, ...], str] = {}  # id path → canonical name
        self.by_level: Dict[Tuple[str, int], Dict[str, List[Tuple[str, ...]]]] = {}  # (subject, depth) → norm → paths
        seen_ids: Dict[str, Tuple[str, ...]] = {}
        for subject, chapters in concepts.items():
            self.names[(subject,)] = subject
            self._add(subject, (subject,), chapters, seen_ids)

    def _add(self, subject: str, parent: Tuple[str, ...], nodes: Sequence[Node], seen_ids) -> None:
        table = self.children.setdefault(parent, {})
        for n in nodes:
            if n.id != slug(n.id) or n.id.startswith(UNMAPPED_PREFIX):
                raise ValueError(f"concept id {n.id!r} must be a lowercase slug")
            if n.id in seen_ids:
                raise ValueError(f"concept id {n.id!r} used twice ({seen_ids[n.id]})")
            path = parent + (n.id,)
            seen_ids[n.id] = path
            self.names[path] = n.name
            for label in (n.id, n.name, *n.aliases):
                k = norm(label)
                if k in table and table[k] is not n:
                    raise ValueError(f"{label!r} under {'/'.join(parent)} matches both {table[k].id} and {n.id}")
                table[k] = n
                self.by_level.setdefault((subject, len(path) - 1), {}).setdefault(k, [])
                if path not in self.by_level[(subject, len(path) - 1)][k]:
                    self.by_level[(subject, len(path) - 1)][k].append(path)
            self._add(subject, path, n.children, seen_ids)


_INDEX = _Index(CONCEPTS)


@dataclass(frozen=True)
class Resolved:
    """A question's place in the taxonomy. ``ids[i]`` / ``names[i]`` are the subject, chapter,
    topic and subtopic (as many levels as were given)."""

    ids: Tuple[str, ...]
    names: Tuple[str, ...]
    unmapped: Tuple[str, ...]  # levels that matched nothing in the taxonomy
    note: Optional[str] = None  # set when the path was corrected via a subject-wide lookup

    def key(self, level: str) -> str:
        return "/".join(self.ids[: LEVELS.index(level) + 1])

    def label(self, level: str) -> str:
        return "/".join(self.names[: LEVELS.index(level) + 1])

    @property
    def known(self) -> bool:
        return not self.unmapped


@lru_cache(maxsize=4096)
def resolve(subject: str, *names: str) -> Resolved:
    """Resolve ``names`` (chapter, topic, subtopic: any prefix of them) under ``subject``."""
    ids, out_names = [subject], [subject]
    path: Tuple[str, ...] = (subject,)
    for i, raw in enumerate(names):
        node = _INDEX.children.get(path, {}).get(norm(raw)) if path in _INDEX.names else None
        if node is None:
            break
        path = path + (node.id,)
        ids.append(node.id)
        out_names.append(node.name)
    else:
        return Resolved(tuple(ids), tuple(out_names), ())

    # Level-by-level failed at names[i]: try the deepest given name across the whole subject.
    for depth in range(len(names), i, -1):
        hits = _INDEX.by_level.get((subject, depth), {}).get(norm(names[depth - 1]), [])
        if len(hits) == 1:
            found = hits[0]
            ids = list(found)
            out_names = [_INDEX.names[found[: j + 1]] for j in range(len(found))]
            rest = names[depth:]
            unmapped = tuple(LEVELS[depth + 1 + j] for j in range(len(rest)))
            ids += [UNMAPPED_PREFIX + slug(r) for r in rest]
            out_names += list(rest)
            note = (f"{names[depth - 1]!r} matched {'/'.join(out_names[: depth + 1])} "
                    f"although the given path was {' / '.join(names[:depth])}")
            return Resolved(tuple(ids), tuple(out_names), unmapped, note)

    rest = names[i:]
    ids += [UNMAPPED_PREFIX + slug(r) for r in rest]
    out_names += list(rest)
    return Resolved(tuple(ids), tuple(out_names), tuple(LEVELS[i + 1 + j] for j in range(len(rest))))


def resolve_question(q) -> Resolved:
    """For anything with subject/chapter/topic/subtopic attributes (model or schema)."""
    subject = q.subject.value if hasattr(q.subject, "value") else q.subject
    return resolve(subject, q.chapter, q.topic, q.subtopic)


def label_for_key(key: str) -> str:
    """Display path for a memory key: canonical names for known ids, the slug for unmapped ones.
    Segments that are neither (keys from before ids existed) are shown as they are."""
    parts = key.split("/")
    out, path, known = [parts[0]], (parts[0],), True
    for seg in parts[1:]:
        if seg.startswith(UNMAPPED_PREFIX):
            out.append(_humanize(seg))
            known = False
            continue
        if known and path + (seg,) in _INDEX.names:
            path = path + (seg,)
            out.append(_INDEX.names[path])
        else:
            known = False
            out.append(seg)
    return "/".join(out)


def name_for_key(key: str) -> str:
    return label_for_key(key).split("/")[-1]


def key_for_path(path: str) -> str:
    """Memory key for a stored path: accepts an id path, a name path, or a mix (for plans and
    rows written before ids existed). Provisional ``x:`` segments are kept as they are."""
    if path == "global":
        return path
    parts = path.split("/")
    cut = next((i for i, p in enumerate(parts[1:], 1) if p.startswith(UNMAPPED_PREFIX)), len(parts))
    return "/".join(list(resolve(parts[0], *parts[1:cut]).ids) + parts[cut:])


def find_subtopic(name: str, subject: Optional[str] = None) -> Optional[Resolved]:
    """A known subtopic by name or alias (optionally within one subject), or None when the name
    is unknown or ambiguous."""
    hits = []
    for subj in ([subject] if subject else list(CONCEPTS)):
        hits += _INDEX.by_level.get((subj, 3), {}).get(norm(name), [])
    if len(hits) != 1:
        return None
    path = hits[0]
    return Resolved(path, tuple(_INDEX.names[path[: j + 1]] for j in range(len(path))), ())


def canonical_subtopic(name: str) -> str:
    """The canonical name of a subtopic given by name or alias; the input when unknown."""
    r = find_subtopic(name)
    return r.names[-1] if r else name


def tree() -> List[dict]:
    """The taxonomy as nested {id, name, key, children} nodes, in file order, for the mindmap."""
    def walk(path: Tuple[str, ...], nodes: Sequence[Node]) -> List[dict]:
        return [{"id": n.id, "name": n.name, "key": "/".join(path + (n.id,)), "children": walk(path + (n.id,), n.children)}
                for n in nodes]

    return [{"id": s, "name": s, "key": s, "children": walk((s,), chapters)} for s, chapters in CONCEPTS.items()]
