"""
selection_rules.py — bulk "which copy do I keep?" rules for the review screen.

The scanner decides originals vs previews from image quality (resolution,
format, preview-ratio).  That is the right default, but it is not the only
policy a user wants: "keep the newest", "keep the one with the shortest path",
"keep the biggest file" are all reasonable and every comparable tool offers
them.  This module holds those policies as pure functions so they can be
tested without a Tk window, and so the review screen only has to deal with
wiring and confirmation.

Design notes that matter:

* Nothing here touches the filesystem or mutates its input.  A rule returns a
  new (keep, trash) split; the caller decides whether to adopt it.  The review
  screen keeps the scanner's split so "Reset" is always available.

* ``respect_formats`` mirrors ``Settings.keep_all_formats``: with it on, a rule
  picks one keeper per file extension, so applying "keep newest" to a
  RAW + JPEG pair does not silently propose trashing the RAW.  Extension is the
  same notion of "format family" that scanner._split_by_format uses.

* Every rule has a deterministic tiebreak on the path string.  Two files with
  the same mtime must not produce a different answer run to run, or the review
  screen appears to shuffle itself.

Inputs are duck-typed: anything with ``path``, ``mtime``, ``file_size``,
``width`` and ``height`` works.  In the app these are scanner.ImageRecord.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

__all__ = [
    "RULES",
    "rule_label",
    "pick_keepers",
    "apply_rule",
    "would_change",
    "invert_split",
]


# Rule id -> label shown in the UI.  Order is the order they appear in the menu.
RULES: "dict[str, str]" = {
    "newest": "Keep newest",
    "oldest": "Keep oldest",
    "largest": "Keep largest file",
    "highest_res": "Keep highest resolution",
    "shortest_path": "Keep shortest path",
}


def rule_label(rule: str) -> str:
    """Human label for *rule*, or the raw id when unknown."""
    return RULES.get(rule, rule)


def _path_str(rec: Any) -> str:
    return str(getattr(rec, "path", ""))


def _pixels(rec: Any) -> int:
    # ImageRecord exposes .pixels, but videos and cache-restored records can
    # carry 0x0; read the raw fields so a missing property is not fatal.
    return int(getattr(rec, "width", 0) or 0) * int(getattr(rec, "height", 0) or 0)


# Each key returns a tuple sorted DESCENDING; the first element after sorting
# is the keeper.  The final element is always the negated-order path tiebreak,
# expressed by sorting on the path separately (see _sort_members).
_KEYS: "dict[str, Callable[[Any], Any]]" = {
    "newest": lambda r: float(getattr(r, "mtime", 0.0) or 0.0),
    "oldest": lambda r: -float(getattr(r, "mtime", 0.0) or 0.0),
    "largest": lambda r: int(getattr(r, "file_size", 0) or 0),
    "highest_res": lambda r: _pixels(r),
    "shortest_path": lambda r: -len(_path_str(r)),
}


def _sort_members(members: "Sequence[Any]", rule: str) -> "list[Any]":
    """Members ordered best-first for *rule*, ties broken by path ascending."""
    try:
        key = _KEYS[rule]
    except KeyError:
        raise ValueError(
            f"unknown selection rule {rule!r}; expected one of {sorted(_KEYS)}"
        ) from None
    # Two passes: sort by the tiebreak first, then stably by the rule key.
    # This gives "best by rule, then lowest path" without building a mixed-type
    # composite key (paths and floats do not compare).
    by_path = sorted(members, key=_path_str)
    return sorted(by_path, key=key, reverse=True)


def _format_family(rec: Any) -> str:
    """The format bucket a record belongs to: its lowercased extension.

    Matches scanner._split_by_format, so "keep all formats" means the same
    thing here as it does during the scan.
    """
    p = getattr(rec, "path", None)
    if p is None:
        return ""
    return Path(str(p)).suffix.lower()


def pick_keepers(members: "Iterable[Any]", rule: str,
                 respect_formats: bool = False) -> "list[Any]":
    """Return the records *rule* would keep.

    With ``respect_formats`` the rule runs once per extension, so one copy of
    each format survives.  Without it a single record wins the whole group.
    Order follows the input order, so callers can render a stable list.
    """
    members = list(members)
    if not members:
        return []

    if respect_formats:
        buckets: "dict[str, list[Any]]" = {}
        for rec in members:
            buckets.setdefault(_format_family(rec), []).append(rec)
        winners = {id(_sort_members(b, rule)[0]) for b in buckets.values()}
    else:
        winners = {id(_sort_members(members, rule)[0])}

    return [rec for rec in members if id(rec) in winners]


def apply_rule(group: Any, rule: str,
               respect_formats: bool = False) -> "tuple[list[Any], list[Any]]":
    """Re-split *group* by *rule*.

    Returns ``(keep, trash)`` without mutating the group.  Membership order is
    preserved: originals first, then previews, exactly as the group presents
    them, so the review screen redraws in a predictable order.
    """
    members = list(getattr(group, "originals", [])) + list(getattr(group, "previews", []))
    keepers = pick_keepers(members, rule, respect_formats)
    keep_ids = {id(r) for r in keepers}
    keep = [r for r in members if id(r) in keep_ids]
    trash = [r for r in members if id(r) not in keep_ids]
    return keep, trash


def would_change(group: Any, rule: str, respect_formats: bool = False) -> bool:
    """True when applying *rule* moves at least one file between keep and trash.

    Used to report "12 of 40 groups changed" rather than making the user hunt
    for the difference.
    """
    keep, _trash = apply_rule(group, rule, respect_formats)
    before = [_path_str(r) for r in getattr(group, "originals", [])]
    after = [_path_str(r) for r in keep]
    return sorted(before) != sorted(after)


def invert_split(group: Any) -> "tuple[list[Any], list[Any]]":
    """Swap a group's keep and trash sets.

    The one operation the scanner's heuristics cannot express: sometimes the
    user simply disagrees about which copy is the good one.  Returns
    ``(keep, trash)``; an empty result on either side is possible only for a
    malformed group and is left for the caller to reject.
    """
    return list(getattr(group, "previews", [])), list(getattr(group, "originals", []))
