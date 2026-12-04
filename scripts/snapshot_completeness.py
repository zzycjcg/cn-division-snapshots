"""行政区划发布前的分支覆盖与逐编码差异校验。"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit


def children_by_parent(rows):
    children = defaultdict(dict)
    for row in rows.values():
        children[row.parent_code][row.code] = row
    return children


def branch_targets(rows):
    return sorted(row.code for row in rows.values()
                  if row.level == 2 or (row.level == 3 and rows[row.parent_code].level == 1))


def read_branch(fetch, collect, row):
    full_code = row.code.ljust(12, '0')
    tree = fetch(full_code, 4)
    if tree.get('code') != full_code or int(tree.get('level', -1)) != row.level:
        raise ValueError(f'上游返回了错误的区划树 {row.code}')
    if tree.get('children') is not None and not isinstance(tree['children'], list):
        raise ValueError(f'上游分支的下级字段无效 {row.code}')
    nodes = {}
    conflicts = {}
    collect(tree, row.parent_code, nodes, conflicts)
    return nodes, conflicts


def collect_branches(fetch, collect):
    """以全国浅层目录为清单，逐支核对上级和县级覆盖。"""
    directory = {}
    conflicts = {}
    collect(fetch('', 3), '', directory, conflicts)
    children = children_by_parent(directory)
    current = dict(directory)
    for code in branch_targets(directory):
        row = directory[code]
        nodes, variants = read_branch(fetch, collect, row)
        expected = {code: row.parent_code}
        expected.update({child.code: code for child in children[code].values() if child.level == 3})
        actual = {item.code: item.parent_code for item in nodes.values() if item.level in (2, 3)}
        if actual != expected:
            missing = sorted(expected.keys() - actual.keys())
            unexpected = sorted(actual.keys() - expected.keys())
            moved = sorted(item for item in actual.keys() & expected.keys() if actual[item] != expected[item])
            raise ValueError(f'分支 {code} 与全国目录不一致，缺失 {missing}，额外 {unexpected}，上级不符 {moved}')
        for item in nodes.values():
            existing = current.setdefault(item.code, item)
            if existing != item:
                conflicts.setdefault(item.code, {existing}).add(item)
        for key, values in variants.items():
            conflicts.setdefault(key, set()).update(values)
    return current, conflicts


def resolve_conflicts(
    current,
    conflicts,
    same_date_snapshot,
    resolutions,
    division_type,
):
    if unexpected := resolutions.keys() - conflicts.keys():
        raise ValueError(f"指定的解决方案没有对应冲突 {sorted(unexpected)}")
    report = []
    for code, variants in sorted(conflicts.items()):
        selected = same_date_snapshot.get(code)
        if code in resolutions:
            selected = division_type(code=code, **resolutions[code])
        if selected not in variants:
            if code in resolutions:
                raise ValueError(f"指定结果不在官方返回的候选中 {code}")
            selected = None
        candidates = sorted(variants, key=lambda item: (item.name, item.parent_code, item.level))
        report.append({
            "code": code,
            "candidates": [asdict(candidate) for candidate in candidates],
            "selected": asdict(selected) if selected is not None else None,
        })
        if selected is not None:
            current[code] = selected
    return report


def describe_changes(previous, current):
    """逐编码保留节点变动前后的名称、上级和层级。"""
    changes = []
    for code in sorted(previous.keys() | current.keys()):
        before, after = previous.get(code), current.get(code)
        if before == after:
            continue
        entry = {'code': code}
        for label, row in (('before', before), ('after', after)):
            if row is not None:
                entry[label] = {key: value for key, value in asdict(row).items() if key != 'code'}
        changes.append(entry)
    return changes


def direct_targets(current, changes):
    """检查空分支，以及乡级条目消失或迁出后仍存在的父节点。"""
    children = children_by_parent(current)
    targets = {row.code for row in current.values() if row.level in (2, 3) and not children[row.code]}
    for change in changes:
        before, after = change.get('before'), change.get('after')
        if before and before['level'] == 4 and (not after or before['parent_code'] != after['parent_code']):
            if before['parent_code'] in current:
                targets.add(before['parent_code'])
    return sorted(targets)


def verify_direct_branches(fetch, collect, current, targets):
    """单独请求目标分支；空响应、缺失或改名均可追溯到上级编码。"""
    children = children_by_parent(current)
    checks = {}
    for code in targets:
        expected = children[code]
        nodes, conflicts = read_branch(fetch, collect, current[code])
        actual = children_by_parent(nodes)[code]
        different = sorted(key for key in expected.keys() & actual.keys()
                           if actual[key] != expected[key] and expected[key] not in conflicts.get(key, ()))
        relocated = sorted(key for key, values in conflicts.items()
                           if key in expected and any(row.parent_code != code or row.level != expected[key].level
                                                      for row in values))
        missing = sorted(expected.keys() - actual.keys())
        extra = sorted(actual.keys() - expected.keys())
        checks[code] = {'childCount': len(actual), 'missing': missing, 'extra': extra,
                        'different': sorted(set(different + relocated))}
    return checks


def branch_summaries(rows):
    children = children_by_parent(rows)
    summaries = {}
    for code in branch_targets(rows):
        descendants = list(children[code].values())
        counties = [row for row in descendants if row.level == 3]
        towns = [row for row in descendants if row.level == 4]
        for county in counties:
            towns.extend(children[county.code].values())
        ordered_codes = sorted(row.code for row in counties + towns)
        summaries[code] = {'countyCount': len(counties), 'townCount': len(towns),
                           'codesSha256': hashlib.sha256('\n'.join(ordered_codes).encode()).hexdigest()}
    return summaries


def review_issues(changes, reviews):
    """已存在编码的移除和改动须与逐条核对记录完全一致。"""
    required = {row['code']: row for row in changes if 'before' in row}
    issues = [f'复核记录无对应变更 {code}' for code in sorted(reviews.keys() - required.keys())]
    for code, change in required.items():
        review = reviews.get(code, {})
        try:
            raw_source = review.get('source') if isinstance(review, dict) else None
            source = urlsplit(raw_source if isinstance(raw_source, str) else '')
        except ValueError:
            issues.append(f'复核来源无效 {code}')
            continue
        if (not isinstance(review, dict) or set(review) != {'change', 'source', 'reason'}
                or review['change'] != change or source.scheme != 'https' or not source.hostname
                or not (source.hostname.endswith('.gov.cn') or source.hostname == 'gov.cn')
                or source.username or source.password
                or not isinstance(review['reason'], str) or not review['reason'].strip()):
            issues.append(f'编码变更缺少匹配的官方复核 {code}')
    return issues


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def read_reviews(path):
    reviews = json.loads(path.read_text(encoding='utf-8')) if path else {}
    if not isinstance(reviews, dict):
        raise ValueError('复核文件必须为按编码索引的 JSON 对象')
    return reviews


def verify_and_record(output, source_url, date, previous, previous_manifest, current, fetch, collect, validate, reviews):
    validate(current)
    changes = describe_changes(previous, current)
    direct = verify_direct_branches(fetch, collect, current, direct_targets(current, changes))
    issues = [f'定向复核与批量分支不一致 {code}' for code, result in direct.items()
              if result['missing'] or result['extra'] or result['different']]
    issues.extend(review_issues(changes, reviews))
    report = {'dataDate': date.isoformat(), 'sourceUrl': source_url,
              'previousSha256': previous_manifest['sha256'], 'previousDataDate': previous_manifest['dataDate'],
              'branches': branch_summaries(current), 'directChecks': direct, 'reviews': reviews,
              'issues': issues}
    write_json(output / 'changes.json', changes)
    write_json(output / 'coverage.json', report)
    if issues:
        raise ValueError(f'{len(issues)} 项完整性校验未通过，候选快照未生成，详见 {output / "coverage.json"}')
    return report


def check_reports(directory: Path, rows, manifest, baseline_sha, previous=None):
    """重验候选 CSV 与采集报告的绑定；旧的已核验基线允许没有报告。"""
    coverage = directory / 'coverage.json'
    changes_path = directory / 'changes.json'
    if not coverage.exists() and not changes_path.exists() and manifest['sha256'] == baseline_sha:
        if previous is None or previous[1]['sha256'] == baseline_sha:
            return
    report = json.loads(coverage.read_text(encoding='utf-8'))
    changes = json.loads(changes_path.read_text(encoding='utf-8'))
    direct = report['directChecks']
    reviews = report['reviews']
    if (report['dataDate'] != manifest['dataDate'] or report['sourceUrl'] != manifest['sourceUrl']
            or report['candidateSha256'] != manifest['sha256'] or report['issues']
            or report['branches'] != branch_summaries(rows) or not isinstance(changes, list)
            or not isinstance(reviews, dict) or set(direct) != set(direct_targets(rows, changes))):
        raise ValueError('覆盖报告与候选快照不一致')
    children = children_by_parent(rows)
    for code, check in direct.items():
        if check != {'childCount': len(children[code]), 'missing': [], 'extra': [], 'different': []}:
            raise ValueError(f'定向复核记录无效 {code}')
    seen = set()
    for item in changes:
        code = item['code']
        row = rows.get(code)
        after = {key: value for key, value in asdict(row).items() if key != 'code'} if row else None
        if code in seen or item.get('after') != after or item.get('before') == after:
            raise ValueError(f'编码差异与候选数据不一致 {code}')
        seen.add(code)
    if review_issues(changes, reviews):
        raise ValueError('编码变更的官方复核记录不完整')
    if previous is not None:
        old_rows, old_manifest = previous
        if (report['previousSha256'] != old_manifest['sha256']
                or report['previousDataDate'] != old_manifest['dataDate']
                or changes != describe_changes(old_rows, rows)):
            raise ValueError('编码差异与上一已发布快照不一致')
