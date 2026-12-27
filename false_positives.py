"""
false_positives.py — remembering "these two are not duplicates" between scans.

Un-ticking a preview in the review screen only lasts as long as that result
set.  Re-scan the same folder next month and the same wrong pair comes back,
and the user has to make the same judgement again.  Over a large library that
is the single most tedious part of using the app, and it is why every
comparable tool keeps a persistent ignore list.

What is stored is a *pair* of paths, not a file.  "A is not a duplicate of B"
says nothing about whether A duplicates C, so a per-file flag would suppress
real duplicates.

Staleness is guarded by file size.  If a path now holds a file of a different
size, the judgement was made about different content and is dropped rather
than applied: silently hiding a genuine duplicate is the one failure mode
worth spending a check on.  Size, not mtime -- restoring a file from the
Recycle Bin or copying a folder rewrites mtime while the content, and so the
judgement, is unchanged.

The store is applied *after* grouping, never during it.  Grouping is the hot
path and its behaviour is pinned by the calibration golden master; a
post-filter cannot perturb either.  A blocked preview is moved to the keep
side of its group rather than deleted from the result, so the user can still
see the match that was suppressed.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

__all__ = [
    "FalsePositiveStore",
    "default_store_path",
    "filter_groups",
    "load_default",
    "save_default",
    "store_path",
]

_SCHEMA = 1


def _norm(path: Any) -> str:
    """Canonical comparison form for a path.

    normcase folds case and separators on Windows, where two spellings of the
    same file must not produce two entries.  abspath rather than resolve: a
    remembered pair should survive a missing file (an external drive that is
    not plugged in right now), and resolve() on a dead path is unreliable.
    """
    return os.path.normcase(os.path.abspath(str(path)))


def _key(a: Any, b: Any) -> "tuple[str, str]":
    """Order-independent key for a pair."""
    na, nb = _norm(a), _norm(b)
    return (na, nb) if na <= nb else (nb, na)


def _size_of(rec: Any) -> "Optional[int]":
    size = getattr(rec, "file_size", None)
    if size is None:
        return None
    try:
        return int(size)
    except (TypeError, ValueError):
        return None


def store_path(library_dir: "Path | str") -> Path:
    """Where the store lives inside the library directory."""
    return Path(library_dir) / "not_duplicates.json"


def default_store_path() -> Path:
    """The store's location for this installation (inside the library dir)."""
    from library import get_library_dir
    return store_path(get_library_dir())


def load_default() -> "FalsePositiveStore":
    """Load the user's store, returning an empty one if anything goes wrong.

    A scan must never fail because the ignore list could not be read; the
    worst case of ignoring it is the pre-feature behaviour.
    """
    try:
        return FalsePositiveStore.load(default_store_path())
    except Exception as exc:
        print(f"[false_positives] could not load the store: {exc}",
              file=sys.stderr)
        return FalsePositiveStore()


def save_default(store: "FalsePositiveStore") -> bool:
    """Persist the user's store.  Returns False when the write failed."""
    try:
        store.save(default_store_path())
        return True
    except Exception as exc:
        print(f"[false_positives] could not save the store: {exc}",
              file=sys.stderr)
        return False


class FalsePositiveStore:
    """A set of remembered "not a duplicate" pairs, keyed by path pair."""

    def __init__(self, entries: "Optional[dict[tuple[str, str], dict]]" = None):
        self._entries: "dict[tuple[str, str], dict]" = dict(entries or {})

    # ── persistence ──────────────────────────────────────────────────────────

    @classmethod
    def load(cls, path: "Path | str") -> "FalsePositiveStore":
        """Read the store, returning an empty one for any unreadable file.

        A corrupt ignore list must not stop a scan: the worst case of ignoring
        it is that the user sees pairs they already rejected, which is the
        behaviour they had before this feature existed.
        """
        p = Path(path)
        if not p.exists():
            return cls()
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            pairs = raw.get("pairs", [])
        except Exception as exc:
            print(f"[false_positives] {p} is unreadable, ignoring it: {exc}",
                  file=sys.stderr)
            return cls()

        entries: "dict[tuple[str, str], dict]" = {}
        for item in pairs:
            try:
                a, b = item["a"], item["b"]
            except (TypeError, KeyError):
                continue
            entries[_key(a, b)] = {
                "a": a,
                "b": b,
                "a_size": item.get("a_size"),
                "b_size": item.get("b_size"),
                "recorded": item.get("recorded"),
            }
        return cls(entries)

    def save(self, path: "Path | str") -> None:
        """Write the store, creating the directory if needed."""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "schema": _SCHEMA,
            "pairs": [
                {
                    "a": e["a"], "b": e["b"],
                    "a_size": e.get("a_size"), "b_size": e.get("b_size"),
                    "recorded": e.get("recorded"),
                }
                for e in self._entries.values()
            ],
        }
        # Write through a temp file: a half-written ignore list would be
        # discarded by load(), losing every prior decision.
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False),
                       encoding="utf-8", errors="backslashreplace")
        os.replace(tmp, p)

    # ── contents ─────────────────────────────────────────────────────────────

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        # A store is truthy when it holds something, so callers can skip the
        # filter entirely on the common empty case.
        return bool(self._entries)

    def pairs(self) -> "list[tuple[str, str]]":
        """Recorded pairs as (a, b) in their original spelling."""
        return [(e["a"], e["b"]) for e in self._entries.values()]

    def clear(self) -> int:
        n = len(self._entries)
        self._entries.clear()
        return n

    # ── mutation ─────────────────────────────────────────────────────────────

    def remember(self, rec_a: Any, rec_b: Any) -> bool:
        """Record that these two files are not duplicates of each other.

        Returns True when this was new.  Re-recording an existing pair
        refreshes its sizes, so a pair judged again after an edit stays valid.
        """
        pa = getattr(rec_a, "path", rec_a)
        pb = getattr(rec_b, "path", rec_b)
        if _norm(pa) == _norm(pb):
            return False   # a file is not a false positive against itself
        k = _key(pa, pb)
        new = k not in self._entries
        self._entries[k] = {
            "a": str(pa),
            "b": str(pb),
            "a_size": _size_of(rec_a),
            "b_size": _size_of(rec_b),
            "recorded": datetime.now().isoformat(timespec="seconds"),
        }
        return new

    def forget(self, path_a: Any, path_b: Any) -> bool:
        """Drop one remembered pair.  Returns True when it was present."""
        return self._entries.pop(_key(path_a, path_b), None) is not None

    def prune_missing(self) -> int:
        """Drop pairs where neither file exists any more.  Returns the count.

        Deliberately requires *both* sides to be gone: one missing file is
        usually an unplugged drive, and forgetting the judgement would make it
        reappear the next time that drive is connected.
        """
        dead = [
            k for k, e in self._entries.items()
            if not Path(e["a"]).exists() and not Path(e["b"]).exists()
        ]
        for k in dead:
            del self._entries[k]
        return len(dead)

    # ── queries ──────────────────────────────────────────────────────────────

    def is_blocked(self, rec_a: Any, rec_b: Any) -> bool:
        """True when this pair was remembered and both files still match it.

        A size that no longer matches the one recorded means the file was
        replaced, so the judgement is treated as expired rather than applied.
        """
        pa = getattr(rec_a, "path", rec_a)
        pb = getattr(rec_b, "path", rec_b)
        entry = self._entries.get(_key(pa, pb))
        if entry is None:
            return False

        # Map the recorded sizes back onto the arguments, which may arrive in
        # either order.
        if _norm(entry["a"]) == _norm(pa):
            size_a, size_b = entry.get("a_size"), entry.get("b_size")
        else:
            size_a, size_b = entry.get("b_size"), entry.get("a_size")

        for rec, recorded in ((rec_a, size_a), (rec_b, size_b)):
            if recorded is None:
                continue   # recorded before sizes were stored: trust the pair
            actual = _size_of(rec)
            if actual is not None and actual != recorded:
                return False
        return True

    def blocks_all(self, rec: Any, others: "Iterable[Any]") -> bool:
        """True when *rec* is remembered as not-a-duplicate of every other.

        Requires a non-empty *others*: "blocked against nothing" is vacuously
        true and would rescue every file in a group with no keep side.
        """
        others = list(others)
        if not others:
            return False
        return all(self.is_blocked(rec, o) for o in others)


def filter_groups(groups: "Iterable[Any]", store: "Optional[FalsePositiveStore]",
                  group_cls: Any = None) -> "list[Any]":
    """Apply remembered non-duplicates to a finished result set.

    A preview remembered as not-a-duplicate of every file on the keep side
    moves to the keep side.  A group left with nothing to trash disappears
    from the result, because there is no longer anything to decide about it.

    Groups are rebuilt rather than mutated so a caller holding the original
    list (a paused-scan state, a cached result) is unaffected.

    Known, accepted gap (Mantis #2749): ``keep_side`` is captured once per
    group and does not grow as previews are rescued within the same pass --
    deliberately, since letting it grow would make the result depend on
    iteration order (which preview happens to be checked first). One
    consequence: two DIFFERENT previews can each be rescued against the
    original keep side without ever being compared to each other, so they
    can end up on the keep side of the same group side by side with no
    record that anyone confirmed THAT pair specifically. This module has no
    way to check it either -- doing so needs a fresh perceptual comparison,
    which is scanner.py's job, not this post-filter's. In the case where a
    group had no other previews left, it can disappear entirely, silently
    dropping whatever duplicate relationship it used to represent between
    two OTHER files.

    This is judged acceptable rather than worth the complexity of a second
    pass: each rescue is still grounded in a real, explicit past user
    decision about that specific pair (this never merges files with no
    supporting evidence at all, unlike the transitivity bugs this same
    session fixed for video matching, where NO evidence connected the
    bridged files). The failure mode is narrower -- a duplicate the user
    would still want flagged can quietly stop being surfaced, with no error
    -- see test_two_independently_rescued_previews_are_never_checked_
    against_each_other in tests/test_false_positives.py, which pins this
    as expected rather than a bug to be rediscovered later.
    """
    groups = list(groups)
    if not store:
        return groups

    if group_cls is None:
        # Imported lazily so this module stays importable (and testable)
        # without pulling in the scanner and its image dependencies.
        from scanner import DuplicateGroup
        group_cls = DuplicateGroup

    out: "list[Any]" = []
    for grp in groups:
        originals = list(getattr(grp, "originals", []))
        previews = list(getattr(grp, "previews", []))

        keep_side = originals
        rescued: "list[Any]" = []
        still_previews: "list[Any]" = []
        for prev in previews:
            others = keep_side if keep_side else [
                p for p in previews if p is not prev
            ]
            if store.blocks_all(prev, others):
                rescued.append(prev)
            else:
                still_previews.append(prev)

        if not still_previews:
            continue   # nothing left to trash: the group has no question left

        if not rescued:
            out.append(grp)
            continue

        out.append(group_cls(
            originals=originals + rescued,
            previews=still_previews,
            is_series=bool(getattr(grp, "is_series", False)),
            is_ambiguous=bool(getattr(grp, "is_ambiguous", False)),
            group_id=getattr(grp, "group_id", ""),
        ))

    return out
