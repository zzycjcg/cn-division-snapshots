"""覆盖归档数据、跳级区划和更新流程的离线测试。"""

import argparse
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import update_snapshot as snapshots

DATA = Path(__file__).resolve().parents[1] / "data"
PUBLICATION = "<p>数据截止日期为<span>2025年12月31日</span>。</p>"


def source_tree(divisions, max_level, root_code=""):
    """根据归档编码和父子关系构造接口形状的测试数据。"""
    children = {}
    for row in divisions.values():
        children.setdefault(row.parent_code, []).append(row)

    def build(code):
        row = divisions.get(code)
        return {
            "code": code.ljust(12, "0"),
            "name": row.name if row else "全国",
            "level": row.level if row else 0,
            "children": [
                build(child.code) for child in children.get(code, []) if child.level <= max_level
            ],
        }

    return build(root_code)


class SnapshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.divisions, cls.manifest = snapshots.read_snapshot(DATA)

    def test_snapshot_preserves_real_parent_across_skipped_levels(self):
        self.assertEqual(self.divisions["110101"].parent_code, "11")
        self.assertEqual(self.divisions["429006"].parent_code, "42")
        self.assertEqual(self.divisions["441900004"].parent_code, "4419")

    def test_extracts_valid_date_from_publication(self):
        self.assertEqual(snapshots.publication_date(PUBLICATION).isoformat(), "2025-12-31")
        with self.assertRaises(ValueError):
            snapshots.publication_date("<p>发布日期为2026年1月5日。</p>")
        with self.assertRaises(ValueError):
            snapshots.publication_date("<p>数据截止日期为2025年2月30日。</p>")

    def test_normalizes_codes_and_excludes_out_of_scope_roots(self):
        nodes = source_tree(self.divisions, max_level=4)
        nodes["children"].append({"code": "810000000000", "name": "香港特别行政区", "level": 1})
        result = {}
        snapshots.collect_tree(nodes, "", result)
        self.assertEqual(result, self.divisions)

    def test_fetch_recreates_the_csv_and_manifest(self):
        calls = {}
        for row in self.divisions.values():
            if row.level == 2 or (
                row.level == 3 and self.divisions[row.parent_code].level == 1
            ):
                calls[(row.code.ljust(12, "0"), 4)] = source_tree(self.divisions, 4, row.code)
        calls[("", 3)] = source_tree(self.divisions, 3)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "candidate"
            args = argparse.Namespace(data_dir=DATA, data_date="2025-12-31", interval=0.3, output_dir=output)
            with (
                patch.object(snapshots, "request_text", return_value=PUBLICATION),
                patch.object(snapshots, "fetch_tree", side_effect=lambda *key: calls.pop(key)),
                patch.object(snapshots.time, "sleep"),
                redirect_stdout(io.StringIO()),
            ):
                snapshots.fetch_snapshot(args)
            self.assertFalse(calls)
            for file in (snapshots.CSV_NAME, "manifest.json"):
                self.assertEqual((output / file).read_bytes(), (DATA / file).read_bytes())
            self.assertEqual((output / "changes.json").read_text(), "[]\n")

    def test_refuses_wrong_source_date_without_creating_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "candidate"
            args = argparse.Namespace(data_dir=DATA, data_date="2026-01-01", interval=0.3, output_dir=output)
            with patch.object(snapshots, "request_text", return_value=PUBLICATION):
                with self.assertRaisesRegex(ValueError, "官方发布页截止日为"):
                    snapshots.fetch_snapshot(args)
            self.assertFalse(output.exists())

    def test_reports_name_parent_and_presence_changes(self):
        before = {"1": snapshots.Division("1", "旧名称", "10", 3), "2": snapshots.Division("2", "移除", "10", 3)}
        after = {"1": snapshots.Division("1", "新名称", "11", 3), "3": snapshots.Division("3", "新增", "11", 3)}
        changed, removed, added = snapshots.describe_changes(before, after)
        self.assertEqual(changed["before"], {"name": "旧名称", "parent_code": "10", "level": 3})
        self.assertEqual(changed["after"], {"name": "新名称", "parent_code": "11", "level": 3})
        self.assertNotIn("after", removed)
        self.assertNotIn("before", added)
