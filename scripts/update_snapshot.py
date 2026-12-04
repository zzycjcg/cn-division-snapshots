#!/usr/bin/env python3
"""采集、校验和比较中国大陆行政区划快照。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

if __package__:
    from .snapshot_completeness import (
        active_rows, check_reports, collect_branches, describe_changes, read_reviews, resolve_conflicts,
        verify_and_record, verified_retirements, write_json,
    )
else:
    from snapshot_completeness import (
        active_rows, check_reports, collect_branches, describe_changes, read_reviews, resolve_conflicts,
        verify_and_record, verified_retirements, write_json,
    )


SOURCE = "中国·国家地名信息库（民政部）"
SOURCE_URL = "https://dmfw.mca.gov.cn/XzqhVersionPublish.html"
API_URL = "https://dmfw.mca.gov.cn/9095/xzqh/getList"
COPYRIGHT_URL = "https://dmfw.mca.gov.cn/version.html"
SCOPE = "中国大陆31个省级行政区，不含香港、澳门、台湾"
PROVINCES = set((
    "11 12 13 14 15 21 22 23 31 32 33 34 35 36 37 41 "
    "42 43 44 45 46 50 51 52 53 54 61 62 63 64 65"
).split())
CODE_LENGTHS = {1: 2, 2: 4, 3: 6, 4: 9}
MIN_COUNTS = {2: 300, 3: 2800, 4: 35000}
CSV_NAME = "administrative-divisions.csv"
VERIFIED_BASELINE_SHA = "967bcb1f3401333548af79b29c692382658aa20b08fc1557740b4a466792fa4f"
SHORT_FIELDS = ("code", "name", "parent_code", "level")
FIELDS = (*SHORT_FIELDS, "full_code", "parent_full_code")
README_START = "<!-- snapshot:start -->"
README_END = "<!-- snapshot:end -->"


@dataclass(frozen=True)
class Division:
    code: str
    name: str
    parent_code: str
    level: int


def request_text(url: str, content_type: str) -> str:
    request = urllib.request.Request(url, headers={
        "User-Agent": "cn-division-snapshots/1.0",
        "Referer": SOURCE_URL,
        "Accept": content_type,
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read().decode(response.headers.get_content_charset() or "utf-8")
        except OSError as error:
            if isinstance(error, urllib.error.HTTPError) and error.code < 500 and error.code != 429:
                raise
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))
    raise AssertionError("请求应返回内容或抛出异常")


def publication_date(document: str) -> date:
    text = html.unescape(re.sub(r"<[^>]+>", "", document))
    match = re.search(r"数据截止日期\s*(?:为|[:：])?\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    if match is None:
        raise ValueError("发布页未提供可识别的数据截止日期，请在官方页面核实后检查解析规则")
    return date(*(int(part) for part in match.groups()))


def request_tree(code: str, max_level: int) -> dict[str, Any] | None:
    query = urllib.parse.urlencode({"code": code, "maxLevel": max_level})
    payload = json.loads(request_text(f"{API_URL}?{query}", "application/json"))
    if payload.get("status") != 200 or "data" not in payload:
        raise ValueError(f"官方接口返回异常，查询编码为 {code or '全国'}")
    return payload["data"]


def fetch_tree(code: str, max_level: int) -> dict[str, Any]:
    tree = request_tree(code, max_level)
    if not isinstance(tree, dict):
        raise ValueError(f"官方接口未返回区划树，查询编码为 {code or '全国'}")
    return tree


def lookup_node(code: str) -> dict[str, Any] | None:
    full_code = code.ljust(12, "0")
    node = request_tree(full_code, 4)
    if node is not None and (not isinstance(node, dict) or node.get("code") != full_code
                             or not isinstance(node.get("name"), str) or not node["name"].strip()):
        raise ValueError(f"民政部单码响应与查询不符 {code}")
    return node


def collect_tree(
    node: dict[str, Any],
    parent_code: str,
    divisions: dict[str, Division],
    conflicts: dict[str, set[Division]] | None = None,
) -> None:
    level = int(node.get("level", 0))
    if level in CODE_LENGTHS:
        full_code = node.get("code", "")
        name = (node.get("name") or "").strip()
        if level == 1 and full_code == "资料暂缺" and name == "台湾省":
            return
        if not re.fullmatch(r"[0-9]{12}", full_code):
            raise ValueError(f"无法识别的源代码 {full_code!r}")
        code = full_code[:CODE_LENGTHS[level]]
        if code[:2] not in PROVINCES:
            return
        division = Division(code, name, parent_code, level)
        existing = divisions.setdefault(code, division)
        if existing != division:
            if conflicts is None:
                raise ValueError(f"同一编码的名称、层级或上级不一致 {code}")
            conflicts.setdefault(code, {existing}).add(division)
        parent_code = code
    for child in node.get("children") or []:
        collect_tree(child, parent_code, divisions, conflicts)


def validate(divisions: dict[str, Division]) -> dict[str, int]:
    counts = Counter({str(level): 0 for level in CODE_LENGTHS})
    roots = set()
    for row in divisions.values():
        length = CODE_LENGTHS.get(row.level)
        if length is None or not re.fullmatch(rf"[0-9]{{{length}}}", row.code) or not row.name.strip():
            raise ValueError(f"名称、编码或层级无效 {row}")
        counts[str(row.level)] += 1
        if row.level == 1:
            if row.parent_code:
                raise ValueError(f"省级节点包含上级 {row.code}")
            roots.add(row.code)
            continue
        parent = divisions.get(row.parent_code)
        if parent is None or parent.level >= row.level or row.code[:2] != parent.code[:2]:
            raise ValueError(f"上级不存在、层级无效或跨省 {row.code} → {row.parent_code}")
    if roots != PROVINCES or any(counts[str(level)] < minimum for level, minimum in MIN_COUNTS.items()):
        raise ValueError(f"区划覆盖范围或分层数量异常 {dict(counts)}")
    return dict(counts)


def to_full_code(code: str) -> str:
    """将省级和地级短码右补零至六位，保留县级、乡级编码和空上级。"""
    return code.ljust(6, "0") if code else ""


def release_tag(manifest: dict[str, Any]) -> str:
    version = manifest["version"]
    tag = manifest.get("releaseTag", version)
    if not isinstance(tag, str) or not re.fullmatch(rf"{re.escape(version)}(?:-r[1-9][0-9]*)?", tag):
        raise ValueError("发布 Tag 必须为数据版本或 YYYYMMDD-rN")
    return tag


def read_snapshot(directory: Path) -> tuple[dict[str, Division], dict[str, Any]]:
    csv_path = directory / CSV_NAME
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if csv_digest(csv_path) != manifest["sha256"]:
        raise ValueError(f"CSV 的 SHA-256 与清单不一致 {csv_path}")
    with csv_path.open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        fields = tuple(next(reader, []))
        if fields not in (SHORT_FIELDS, FIELDS) or list(fields) != manifest.get("csvFields", list(fields)):
            raise ValueError(f"CSV 字段不匹配 {csv_path}")
        divisions = {}
        for values in reader:
            if len(values) != len(fields):
                raise ValueError(f"CSV 第 {reader.line_num} 行列数不匹配 {csv_path}")
            code, name, parent, level = values[:4]
            if fields == FIELDS and values[4:] != [to_full_code(code), to_full_code(parent)]:
                raise ValueError(f"CSV 完整编码与短码不一致 {code}")
            if code in divisions:
                raise ValueError(f"CSV 存在重复编码 {code}")
            divisions[code] = Division(code, name, parent, int(level))
    counts = validate(divisions)
    if len(divisions) != manifest["totalCount"] or counts != manifest["levelCounts"]:
        raise ValueError("CSV 节点数量与清单不一致")
    if date.fromisoformat(manifest["dataDate"]).strftime("%Y%m%d") != manifest["version"]:
        raise ValueError("快照版本与数据截止日期不一致")
    release_tag(manifest)
    return divisions, manifest


def csv_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_snapshot(
    output: Path, data_date: date, divisions: dict[str, Division], previous_manifest: dict[str, Any] | None = None,
) -> None:
    counts = validate(divisions)
    csv_path = output / CSV_NAME
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(FIELDS)
        for row in sorted(divisions.values(), key=lambda item: int(item.code)):
            writer.writerow((
                row.code, row.name, row.parent_code, row.level,
                to_full_code(row.code), to_full_code(row.parent_code),
            ))
    manifest = {
        "version": data_date.strftime("%Y%m%d"),
        "dataDate": data_date.isoformat(),
        "scope": SCOPE,
        "sourceName": SOURCE,
        "sourceUrl": SOURCE_URL,
        "apiUrl": API_URL,
        "copyrightUrl": COPYRIGHT_URL,
        "sha256": csv_digest(csv_path),
        "csvFields": list(FIELDS),
        "totalCount": len(divisions),
        "levelCounts": counts,
    }
    if (previous_manifest and "releaseTag" in previous_manifest
            and manifest["sha256"] == previous_manifest["sha256"]
            and manifest["version"] == previous_manifest["version"]):
        manifest["releaseTag"] = release_tag(previous_manifest)
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def fetch_snapshot(args: argparse.Namespace) -> None:
    if args.output_dir.exists():
        raise ValueError("请为候选快照指定一个尚不存在的目录")
    if not math.isfinite(args.interval) or args.interval < 0.25:
        raise ValueError("请求间隔须至少为 0.25 秒")
    expected = date.fromisoformat(args.data_date)
    previous, manifest = read_snapshot(args.data_dir)
    data_date = publication_date(request_text(SOURCE_URL, "text/html"))
    previous_date = date.fromisoformat(manifest["dataDate"])
    if data_date != expected or data_date < previous_date:
        raise ValueError(f"官方发布页截止日为 {data_date}，请核对版本后再生成")
    def fetch(code: str, level: int) -> dict[str, Any]:
        time.sleep(args.interval)
        return fetch_tree(code, level)

    def lookup(code: str) -> dict[str, Any] | None:
        time.sleep(args.interval)
        return lookup_node(code)

    args.output_dir.mkdir()
    retire = getattr(args, "remove_retired", None)
    if retire:
        if data_date != previous_date:
            raise ValueError("定向核验只适用于同一官方截止日")
        current, reviews = verified_retirements(previous, retire, lookup)
    else:
        current, conflicts = collect_branches(fetch, collect_tree)
        conflict_report = resolve_conflicts(current, conflicts, lookup)
        if conflict_report:
            write_json(args.output_dir / "conflicts.json", conflict_report)
            if any(item["selected"] is None for item in conflict_report):
                raise ValueError("民政部仍有未能确认的编码冲突，详见 conflicts.json")
        current = active_rows(current)
        reviews = read_reviews(getattr(args, "reviews", None))
    coverage = verify_and_record(args.output_dir, SOURCE_URL, data_date, previous, manifest, current,
                                 fetch, collect_tree, validate, reviews, lookup=lookup, targeted=bool(retire))
    time.sleep(args.interval)
    if publication_date(request_text(SOURCE_URL, "text/html")) != data_date:
        raise ValueError("采集期间官方数据截止日期发生变化，请重新采集")
    write_snapshot(args.output_dir, data_date, current, manifest)
    coverage["candidateSha256"] = csv_digest(args.output_dir / CSV_NAME)
    write_json(args.output_dir / "coverage.json", coverage)
    changes = json.loads((args.output_dir / "changes.json").read_text(encoding="utf-8"))
    print(f"候选版本 {data_date:%Y%m%d}，{len(current):,} 个节点，{len(changes):,} 个编码存在差异。")


def readme_summary(manifest: dict[str, Any]) -> str:
    tag = release_tag(manifest)
    counts = manifest["levelCounts"]
    return "\n".join((
        README_START,
        "| 项目 | 当前快照 |",
        "| --- | --- |",
        f"| 数据同步至 | **{manifest['dataDate']}**（官方数据截止日） |",
        f"| 数据版本 | `{manifest['version']}` |",
        f"| 发布 Tag | [`{tag}`](https://github.com/zzycjcg/cn-division-snapshots/releases/tag/{tag}) |",
        f"| 区划节点数 | {manifest['totalCount']:,} |",
        "",
        "| 层级 | 数量 |",
        "| --- | ---: |",
        f"| 省级 | {counts['1']:,} |",
        f"| 地级 | {counts['2']:,} |",
        f"| 县级 | {counts['3']:,} |",
        f"| 乡级 | {counts['4']:,} |",
        README_END,
    ))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch", help="从官方入口生成候选快照及差异")
    fetch.add_argument("--data-date", required=True, help="官方发布页显示的截止日期，YYYY-MM-DD")
    fetch.add_argument("--output-dir", required=True, type=Path, help="尚不存在的候选输出目录")
    fetch.add_argument("--interval", type=float, default=0.3, help="请求间隔秒数")
    scope = fetch.add_mutually_exclusive_group()
    scope.add_argument("--reviews", type=Path, help="现有编码变更的民政部复核记录")
    scope.add_argument("--remove-retired", nargs="+", metavar="CODE", help="按民政部接口定向核验并移除撤销记录")
    check = commands.add_parser("check")
    check.add_argument("--previous-data-dir", type=Path, help="用于重验差异的上一已发布快照目录")
    commands.add_parser("sync-readme")
    for command in commands.choices.values():
        command.add_argument("--data-dir", type=Path, default=Path("data"), help="已发布快照目录")
    args = parser.parse_args()
    try:
        if args.command == "fetch":
            fetch_snapshot(args)
            return
        divisions, manifest = read_snapshot(args.data_dir)
        if args.command == "check":
            previous = read_snapshot(args.previous_data_dir) if args.previous_data_dir else None
            check_reports(args.data_dir, divisions, manifest, VERIFIED_BASELINE_SHA, previous)
        readme = Path("README.md")
        original = readme.read_text(encoding="utf-8")
        updated, count = re.subn(
            re.escape(README_START) + r".*?" + re.escape(README_END),
            lambda _: readme_summary(manifest), original, flags=re.DOTALL,
        )
        if count != 1:
            raise ValueError("README 应包含一个版本摘要区块")
        if args.command == "sync-readme":
            readme.write_text(updated, encoding="utf-8")
        elif original != updated:
            raise ValueError("README 版本摘要与清单不一致，请运行 sync-readme")
        print(f"快照 {manifest['version']} 校验通过，共 {manifest['totalCount']:,} 个节点")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"错误：{error}\n")


if __name__ == "__main__":
    main()
