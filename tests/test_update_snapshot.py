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

from scripts import snapshot_completeness as completeness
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

    def test_release_tag_links_to_revision_and_preserves_the_data_version(self):
        summary = snapshots.readme_summary(dict(self.manifest, releaseTag="20251231-r1"))
        self.assertIn("| 数据版本 | `20251231` |", summary)
        self.assertIn("/releases/tag/20251231-r1", summary)
        self.assertEqual(snapshots.release_tag({"version": "20251231"}), "20251231")
        with self.assertRaisesRegex(ValueError, "发布 Tag"):
            snapshots.release_tag({"version": "20251231", "releaseTag": "20261204-r1"})

    def test_readme_counts_follow_manifest_and_use_thousands_separators(self):
        manifest = dict(self.manifest, levelCounts={"1": 31, "2": 333, "3": 1234, "4": 56789})
        self.assertIn("\n".join((
            "| 层级 | 数量 |",
            "| --- | ---: |",
            "| 省级 | 31 |",
            "| 地级 | 333 |",
            "| 县级 | 1,234 |",
            "| 乡级 | 56,789 |",
        )), snapshots.readme_summary(manifest))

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

    def fetch_against(self, rows, output, reviews=None):
        shallow = source_tree(rows, 3)
        def request_tree(code, depth):
            return shallow if not code else source_tree(rows, depth, full_to_short[code])
        full_to_short = {row.code.ljust(12, "0"): row.code for row in rows.values()}
        args = argparse.Namespace(data_dir=DATA, data_date="2025-12-31", interval=0.3,
                                  output_dir=output, resolutions=None, reviews=reviews)
        with (
            patch.object(snapshots, "request_text", return_value=PUBLICATION),
            patch.object(snapshots, "fetch_tree", side_effect=request_tree),
            patch.object(snapshots.time, "sleep"),
            redirect_stdout(io.StringIO()),
        ):
            snapshots.fetch_snapshot(args)

    def test_fetch_recreates_the_csv_and_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "candidate"
            active = completeness.active_rows(self.divisions)
            with patch.object(snapshots, "read_snapshot", return_value=(active, self.manifest)):
                self.fetch_against(self.divisions, output)
            candidate, manifest = snapshots.read_snapshot(output)
            self.assertEqual(candidate, active)
            self.assertEqual((output / "changes.json").read_text(), "[]\n")
            completeness.check_reports(output, candidate, manifest, snapshots.VERIFIED_BASELINE_SHA,
                                       (active, self.manifest))
            report_path = output / "coverage.json"
            report = json.loads(report_path.read_text())
            del report["branches"]["659001"]
            report_path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "覆盖报告与候选快照不一致"):
                completeness.check_reports(output, candidate, manifest, snapshots.VERIFIED_BASELINE_SHA)

    def test_fetch_blocks_missing_xinjiang_towns_even_when_both_requests_are_empty(self):
        parents = {f"6590{i:02}" for i in range(1, 13)}
        active = completeness.active_rows(self.divisions)
        incomplete = {code: row for code, row in active.items() if row.parent_code not in parents}
        self.assertEqual(snapshots.validate(active)["4"] - snapshots.validate(incomplete)["4"], 109)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "candidate"
            with patch.object(snapshots, "read_snapshot", return_value=(active, self.manifest)):
                with self.assertRaisesRegex(ValueError, "109 项完整性校验未通过"):
                    self.fetch_against(incomplete, output)
            self.assertFalse((output / snapshots.CSV_NAME).exists())
            changes = json.loads((output / "changes.json").read_text())
            report = json.loads((output / "coverage.json").read_text())
            self.assertEqual(len(changes), 109)
            self.assertTrue(parents <= report["directChecks"].keys())

    def test_branch_cannot_silently_omit_a_county_from_the_directory(self):
        directory = source_tree(self.divisions, 3)
        short_codes = {row.code.ljust(12, "0"): row.code for row in self.divisions.values()}
        def fetch(code, depth):
            if not code:
                return directory
            tree = source_tree(self.divisions, depth, short_codes[code])
            if code == "130100000000":
                tree["children"].pop()
            return tree
        with self.assertRaisesRegex(ValueError, "分支 1301 与全国目录不一致"):
            completeness.collect_branches(fetch, snapshots.collect_tree)

    def test_direct_recheck_detects_a_child_omitted_by_the_bulk_response(self):
        code = "659001001"
        reduced = dict(self.divisions)
        del reduced[code]
        checks = completeness.verify_direct_branches(
            lambda _code, depth: source_tree(self.divisions, depth, "659001"),
            snapshots.collect_tree, reduced, ["659001"],
        )
        self.assertEqual(checks["659001"]["extra"], [code])
        self.assertEqual(checks["659001"]["missing"], [])

    def test_unexplained_removal_requires_exact_official_review(self):
        code = "659001001"
        reduced = dict(self.divisions)
        reduced.pop(code)
        change, = completeness.describe_changes(self.divisions, reduced)
        self.assertTrue(completeness.review_issues([change], {}))
        external = {code: {"change": change, "source": "https://example.gov.cn/notice", "reason": "其他来源"}}
        self.assertTrue(completeness.review_issues([change], external))
        official = {code: {"change": change, "source": completeness.ministry_lookup_url(code), "reason": "单码查询"}}
        self.assertFalse(completeness.review_issues([change], official))
        self.assertTrue(completeness.review_issues([change], {code: dict(official[code], change={})}))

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

    def test_conflicts_require_a_unique_source_match_to_select_a_value(self):
        first = snapshots.Division("340303002", "青年街道", "340303", 4)
        second = snapshots.Division("340303002", "兴业街道", "340303", 4)
        current = {first.code: first}
        conflicts = {first.code: {first, second}}
        report = snapshots.resolve_conflicts(current, conflicts, lambda code: None)
        self.assertIsNone(report[0]["selected"])
        report = snapshots.resolve_conflicts(current, conflicts, lambda code: {"name": second.name, "level": 4})
        self.assertEqual(report[0]["selected"]["name"], second.name)
        self.assertEqual(current[first.code], second)

    def test_retirement_requires_confirmation_by_ministry_code(self):
        code = "610628607"
        row = snapshots.Division(code, "交道镇（撤销）", "610628", 4)
        with self.assertRaisesRegex(ValueError, "仍返回现行区划"):
            completeness.verified_retirements({code: row}, [code], lambda key: {"name": "交道镇"})
        current, reviews = completeness.verified_retirements({code: row}, [code], lambda key: None)
        self.assertEqual(current, {})
        self.assertFalse(completeness.review_issues(completeness.describe_changes({code: row}, current), reviews))

    def test_reports_name_parent_and_presence_changes(self):
        before = {"1": snapshots.Division("1", "旧名称", "10", 3), "2": snapshots.Division("2", "移除", "10", 3)}
        after = {"1": snapshots.Division("1", "新名称", "11", 3), "3": snapshots.Division("3", "新增", "11", 3)}
        changed, removed, added = snapshots.describe_changes(before, after)
        self.assertEqual(changed["before"], {"name": "旧名称", "parent_code": "10", "level": 3})
        self.assertEqual(changed["after"], {"name": "新名称", "parent_code": "11", "level": 3})
        self.assertNotIn("after", removed)
        self.assertNotIn("before", added)
