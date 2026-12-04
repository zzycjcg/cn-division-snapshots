"""覆盖归档数据、跳级区划和更新流程的离线测试。"""

import argparse
import csv
import io
import json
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
        self.assertEqual(self.divisions["659001"].parent_code, "65")
        self.assertEqual(self.divisions["659001001"].parent_code, "659001")
        self.assertEqual(self.divisions["659002001"].parent_code, "659002")

    def test_full_codes_follow_the_actual_parent(self):
        with (DATA / snapshots.CSV_NAME).open(encoding="utf-8", newline="") as stream:
            rows = {row["code"]: row for row in csv.DictReader(stream)}
        expected = {
            "33": ("330000", ""),
            "3301": ("330100", "330000"),
            "330106": ("330106", "330100"),
            "330106014": ("330106014", "330106"),
            "110101": ("110101", "110000"),
            "429006": ("429006", "420000"),
            "441900004": ("441900004", "441900"),
        }
        for code, full_codes in expected.items():
            row = rows[code]
            self.assertEqual((row["full_code"], row["parent_full_code"]), full_codes)

    def test_reads_legacy_csv_and_rejects_inconsistent_full_codes(self):
        manifest = dict(self.manifest)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            csv_path = output / snapshots.CSV_NAME
            manifest_path = output / "manifest.json"
            with (DATA / snapshots.CSV_NAME).open(encoding="utf-8", newline="") as stream:
                rows = list(csv.reader(stream))
            with csv_path.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream, lineterminator="\n").writerows(row[:4] for row in rows)
            manifest.pop("csvFields")
            manifest["sha256"] = snapshots.csv_digest(csv_path)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(snapshots.read_snapshot(output)[0], self.divisions)

            rows[1][-1] = "110000"
            with csv_path.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream, lineterminator="\n").writerows(rows)
            manifest["csvFields"] = list(snapshots.FIELDS)
            manifest["sha256"] = snapshots.csv_digest(csv_path)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "CSV 完整编码与短码不一致"):
                snapshots.read_snapshot(output)

    def test_extracts_valid_date_from_publication(self):
        self.assertEqual(snapshots.publication_date(PUBLICATION).isoformat(), "2025-12-31")
        with self.assertRaises(ValueError):
            snapshots.publication_date("<p>发布日期为2026年1月5日。</p>")
        with self.assertRaises(ValueError):
            snapshots.publication_date("<p>数据截止日期为2025年2月30日。</p>")

    def test_normalizes_codes_and_excludes_out_of_scope_roots(self):
        nodes = source_tree(self.divisions, max_level=4)
        nodes["children"].extend([
            {"code": "810000000000", "name": "香港特别行政区", "level": 1},
            {"code": "资料暂缺", "name": "台湾省", "level": 1},
        ])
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
            args = argparse.Namespace(
                data_dir=DATA, data_date="2025-12-31", interval=0.3, output_dir=output, resolutions=None
            )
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
            args = argparse.Namespace(
                data_dir=DATA, data_date="2026-01-01", interval=0.3, output_dir=output, resolutions=None
            )
            with patch.object(snapshots, "request_text", return_value=PUBLICATION):
                with self.assertRaisesRegex(ValueError, "官方发布页截止日为"):
                    snapshots.fetch_snapshot(args)
            self.assertFalse(output.exists())

    def test_conflicts_require_a_source_match_to_select_a_value(self):
        first = snapshots.Division("340303002", "青年街道", "340303", 4)
        second = snapshots.Division("340303002", "兴业街道", "340303", 4)
        current = {}
        conflicts = {}
        for row in (second, first):
            snapshots.collect_tree(
                {"code": row.code.ljust(12, "0"), "name": row.name, "level": row.level},
                row.parent_code, current, conflicts,
            )
        report = snapshots.resolve_conflicts(current, conflicts, {}, {})
        self.assertIsNone(report[0]["selected"])
        report = snapshots.resolve_conflicts(current, conflicts, {first.code: first}, {})
        self.assertEqual(report[0]["selected"]["name"], "青年街道")
        self.assertEqual(current[first.code], first)
        approved = {first.code: {"name": "兴业街道", "parent_code": "340303", "level": 4}}
        snapshots.resolve_conflicts(current, conflicts, {}, approved)
        self.assertEqual(current[first.code], second)
        approved[first.code]["name"] = "未出现在官方返回中的名称"
        with self.assertRaises(ValueError):
            snapshots.resolve_conflicts(current, conflicts, {}, approved)

    def test_reports_name_parent_and_presence_changes(self):
        before = {"1": snapshots.Division("1", "旧名称", "10", 3), "2": snapshots.Division("2", "移除", "10", 3)}
        after = {"1": snapshots.Division("1", "新名称", "11", 3), "3": snapshots.Division("3", "新增", "11", 3)}
        changed, removed, added = snapshots.describe_changes(before, after)
        self.assertEqual(changed["before"], {"name": "旧名称", "parent_code": "10", "level": 3})
        self.assertEqual(changed["after"], {"name": "新名称", "parent_code": "11", "level": 3})
        self.assertNotIn("after", removed)
        self.assertNotIn("before", added)
