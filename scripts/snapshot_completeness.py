"""行政区划发布前的分支覆盖与逐编码差异校验。"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit


MINISTRY_API = 'https://dmfw.mca.gov.cn/9095/xzqh/getList'
RETIRED_SUFFIX = re.compile(r'[（(]\s*(?:已)?(?:撤销|废止)\s*[）)]$')


def is_retired(name):
    return bool(RETIRED_SUFFIX.search(name))


def active_rows(rows):
    retired = {code for code, row in rows.items() if is_retired(row.name)}
    if any(row.parent_code in retired and row.code not in retired for row in rows.values()):
        raise ValueError('民政部已撤销区划下仍有现行节点，须复核父子关系')
    return {code: row for code, row in rows.items() if code not in retired}


def ministry_lookup_url(code):
    return MINISTRY_API + '?' + urlencode({'code': code.ljust(12, '0'), 'maxLevel': 4})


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


def resolve_conflicts(current, conflicts, lookup):
    """同码冲突只接受民政部按单码查询返回的唯一候选。"""
    report = []
    for code, variants in sorted(conflicts.items()):
        source = lookup(code)
        candidates = sorted(variants, key=lambda row: (row.name, row.parent_code, row.level))
        matches = [row for row in candidates if source is not None and
                   (row.name, row.level) == (source['name'].strip(), int(source['level']))]
        selected = matches[0] if len(matches) == 1 else None
        report.append({'code': code, 'source': ministry_lookup_url(code),
                       'candidates': [asdict(row) for row in candidates],
                       'selected': asdict(selected) if selected is not None else None})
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


def direct_targets(current, changes, *, targeted=False):
    """检查空分支，以及乡级条目消失或迁出后仍存在的父节点。"""
    children = children_by_parent(current)
    targets = set() if targeted else {
        row.code for row in current.values() if row.level in (2, 3) and not children[row.code]
    }
    for change in changes:
        before, after = change.get('before'), change.get('after')
        if before and before['level'] == 4 and (not after or before['parent_code'] != after['parent_code']):
            if before['parent_code'] in current:
                targets.add(before['parent_code'])
        if not targeted and before and after and after['parent_code'] in current:
            targets.add(after['parent_code'])
    return sorted(targets)


def verify_direct_branches(fetch, collect, current, targets):
    """单独请求目标分支；空响应、缺失或改名均可追溯到上级编码。"""
    children = children_by_parent(current)
    checks = {}
    for code in targets:
        expected = children[code]
        nodes, conflicts = read_branch(fetch, collect, current[code])
        actual = children_by_parent(active_rows(nodes))[code]
        different = sorted(key for key in expected.keys() & actual.keys()
                           if actual[key] != expected[key] and expected[key] not in conflicts.get(key, ()))
        relocated = sorted(key for key, values in conflicts.items()
                           if key in expected and any((row.parent_code != code or row.level != expected[key].level)
                                                      and not is_retired(row.name) for row in values))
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
        confirmed_codes = {code, change['before']['parent_code']}
        if 'after' in change:
            confirmed_codes.add(change['after']['parent_code'])
        params = parse_qs(source.query)
        if (not isinstance(review, dict) or set(review) != {'change', 'source', 'reason'}
                or review['change'] != change or source.scheme != 'https' or not source.hostname
                or source.netloc != 'dmfw.mca.gov.cn' or source.path != '/9095/xzqh/getList'
                or params.get('code') not in [[item.ljust(12, '0')] for item in confirmed_codes]
                or params.get('maxLevel') != ['4'] or set(params) != {'code', 'maxLevel'} or source.fragment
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


def verified_retirements(previous, codes, lookup):
    """仅定向删除已标明撤销的乡级节点，并核验民政部单码结果。"""
    current = dict(previous)
    reviews = {}
    for code in sorted(set(codes)):
        row = previous.get(code)
        if row is None or row.level != 4 or not is_retired(row.name):
            raise ValueError(f'目标不是已标明撤销的乡级区划 {code}')
        source = lookup(code)
        if source is not None and not is_retired(source['name'].strip()):
            raise ValueError(f'民政部仍返回现行区划 {code}')
        del current[code]
        change, = describe_changes({code: row}, {})
        reviews[code] = {'change': change, 'source': ministry_lookup_url(code),
                         'reason': '单码查询无记录' if source is None else '民政部单码名称标明撤销或废止'}
    if not reviews:
        raise ValueError('必须指定待复核的撤销编码')
    return current, reviews


def verify_reviewed_nodes(changes, lookup):
    """对每条经人工复核的旧编码变更，再用民政部单码接口核验。"""
    issues = []
    for change in changes:
        if 'before' not in change:
            continue
        code = change['code']
        node = lookup(code)
        after = change.get('after')
        if after is None:
            if node is not None and not is_retired(node['name'].strip()):
                issues.append(f'民政部单码接口仍返回现行区划 {code}')
        elif node is None or (node['name'].strip(), int(node['level'])) != (after['name'], after['level']):
            issues.append(f'民政部单码结果与变更内容不一致 {code}')
    return issues


def verify_and_record(output, source_url, date, previous, previous_manifest, current, fetch, collect, validate,
                      reviews, *, lookup, targeted=False):
    validate(current)
    changes = describe_changes(previous, current)
    direct = verify_direct_branches(fetch, collect, current, direct_targets(current, changes, targeted=targeted))
    issues = [f'定向复核与批量分支不一致 {code}' for code, result in direct.items()
              if result['missing'] or result['extra'] or result['different']]
    reviews_missing = review_issues(changes, reviews)
    issues.extend(reviews_missing)
    if not targeted and not reviews_missing:
        issues.extend(verify_reviewed_nodes(changes, lookup))
    report = {'dataDate': date.isoformat(), 'sourceUrl': source_url,
              'previousSha256': previous_manifest['sha256'], 'previousDataDate': previous_manifest['dataDate'],
              'branches': branch_summaries(current), 'directChecks': direct, 'reviews': reviews,
              'issues': issues}
    if targeted:
        report['mode'] = 'verified-retirements'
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
    targeted = report.get('mode') == 'verified-retirements'
    if report.get('mode') not in (None, 'verified-retirements') or (targeted and (
            report['previousDataDate'] != manifest['dataDate'] or not changes or
            any(set(change) != {'code', 'before'} or change['before']['level'] != 4 or
                not is_retired(change['before']['name']) for change in changes))):
        raise ValueError('定向移除报告必须只包含同版本已撤销乡级记录')
    if (report['dataDate'] != manifest['dataDate'] or report['sourceUrl'] != manifest['sourceUrl']
            or report['candidateSha256'] != manifest['sha256'] or report['issues']
            or report['branches'] != branch_summaries(rows) or not isinstance(changes, list)
            or not isinstance(reviews, dict) or set(direct) != set(direct_targets(rows, changes, targeted=targeted))):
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
