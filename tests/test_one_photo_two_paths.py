"""A photo that is found under two paths is still one photo.

Compare Scan with one folder inside the other, and Merge with a main folder
opened through a Windows link, both list some files twice.  Such a file was
grouped with itself and its only copy was offered for the trash.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from config import Settings
from merger import MergeExecutor, build_merge_plan, only_new_files
from scan_pipeline import one_record_per_file, reclassify_compare_groups
from scanner import collect_images, find_groups


def _photo(path: Path, seed: int) -> Image.Image:
    path.parent.mkdir(parents=True, exist_ok=True)
    small = np.random.default_rng(seed).integers(0, 255, (12, 16, 3), dtype="uint8")
    img = Image.fromarray(small).resize((800, 600), Image.BICUBIC)
    img.save(path)
    return img


def _link(link: Path, target: Path) -> Path:
    if sys.platform != "win32":
        os.symlink(target, link, target_is_directory=True)
    else:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    return link


def _scan(*folders: Path) -> list:
    return [r for f in folders for r in collect_images(f, set(), Settings())]


def _merge(main: Path, sources: "list[Path]", mode: str = "destructive"):
    records = only_new_files(_scan(main, *sources), main)
    groups, _ = find_groups(records, Settings())
    plan = build_merge_plan(records=records, groups=groups, main_folder=main,
                            source_folders=sources, mode=mode,
                            keep_subfolder=True, keep_strategy="pixels")
    MergeExecutor(plan, None).apply()
    trashed = MergeExecutor(plan, None).trash_duplicates()["trashed"]
    return plan, trashed


def _jpgs(folder: Path) -> "list[str]":
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.jpg"))


def test_records_of_one_file_are_joined(tmp_path):
    real = tmp_path / "real"
    _photo(real / "phone" / "a.jpg", 1)
    _photo(real / "phone" / "b.jpg", 2)
    link = _link(tmp_path / "link", real)
    records = _scan(link, real / "phone")
    assert len(records) == 4
    kept = one_record_per_file(records)
    assert [r.path for r in kept] == [r.path for r in records[:2]]


@pytest.mark.parametrize("mode", ["destructive", "nondestructive"])
def test_merge_through_a_link_leaves_the_only_copy_alone(tmp_path, mode):
    real = tmp_path / "real"
    _photo(real / "phone" / "a.jpg", 1)
    plan, trashed = _merge(_link(tmp_path / "link", real), [real / "phone"], mode)
    assert (plan.n_to_main, plan.n_groups, trashed) == (0, 0, 0)
    assert _jpgs(real) == ["phone/a.jpg"]


def test_a_source_that_is_a_link_into_main(tmp_path):
    real = tmp_path / "real"
    _photo(real / "phone" / "a.jpg", 1)
    plan, trashed = _merge(real, [_link(tmp_path / "link", real / "phone")])
    assert (plan.n_to_main, trashed) == (0, 0)
    assert _jpgs(real) == ["phone/a.jpg"]


def test_source_files_that_main_did_not_list_are_still_main_files(tmp_path):
    """For example when main is scanned without its subfolders."""
    real = tmp_path / "real"
    _photo(real / "phone" / "a.jpg", 1)
    link = _link(tmp_path / "link", real)
    assert only_new_files(_scan(real / "phone"), link) == []


def test_two_sources_of_which_one_is_inside_the_other(tmp_path):
    main, card = tmp_path / "main", tmp_path / "card"
    main.mkdir()
    _photo(card / "dcim" / "a.jpg", 1)
    plan, trashed = _merge(main, [card, card / "dcim"], "nondestructive")
    assert (plan.n_to_main, trashed) == (1, 0)
    assert _jpgs(card) == ["dcim/a.jpg"]


def test_a_normal_merge_is_unchanged(tmp_path):
    main, card = tmp_path / "main", tmp_path / "card"
    _photo(main / "a.jpg", 1)
    _photo(card / "a.jpg", 1)
    _photo(card / "b.jpg", 2)
    records = _scan(main, card)
    assert only_new_files(records, main) == records
    plan, trashed = _merge(main, [card])
    assert (plan.n_to_main, trashed) == (1, 1)
    assert _jpgs(main) == ["a.jpg", "b.jpg"]


@pytest.mark.parametrize("check_inside", [True, False])
def test_compare_scan_with_one_folder_inside_the_other(tmp_path, check_inside):
    outer, inner = tmp_path / "photos", tmp_path / "photos" / "2024"
    _photo(inner / "only.jpg", 1)
    _photo(inner / "twice.jpg", 2)
    _photo(outer / "twice.jpg", 2)
    main, check = (outer, inner) if check_inside else (inner, outer)
    records = one_record_per_file(_scan(main, check))
    groups, _ = find_groups(records, Settings())
    cross, within = reclassify_compare_groups(groups, main, check, True)
    assert within == []
    assert [([r.path for r in g.originals], [r.path for r in g.previews])
            for g in cross] == [([main / "twice.jpg"], [check / "twice.jpg"])]


def test_both_scans_use_it():
    """The two workers live in the window class; make sure they call it."""
    src = (Path(__file__).parent.parent / "main.py").read_text(encoding="utf-8")
    assert "one_record_per_file(main_records + check_records)" in src
    assert "only_new_files(all_records, main_folder)" in src
