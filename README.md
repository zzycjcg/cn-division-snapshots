# 中国大陆行政区划地址库

中国大陆行政区划地址库基于民政部中国·国家地名信息库的公开数据整理。项目提供省级、地级、县级、乡级区划的编码、名称和实际父子关系，可用于地区选择器、地址表单和行政区划编码查询。数据覆盖中国大陆 31 个省级行政区，最细到镇、乡、街道等乡级单位。

## 当前数据版本

<!-- snapshot:start -->
| 项目 | 当前快照 |
| --- | --- |
| 数据同步至 | **2025-12-31**（官方数据截止日） |
| 数据版本 | `20251231` |
| 发布 Tag | [`20251231`](https://github.com/zzycjcg/cn-division-snapshots/releases/tag/20251231) |
| 区划节点数 | 42,033 |

| 层级 | 数量 |
| --- | ---: |
| 省级 | 31 |
| 地级 | 333 |
| 县级 | 2,847 |
| 乡级 | 38,822 |
<!-- snapshot:end -->

[在线体验中国大陆地址选择器](https://zzycjcg.github.io/cn-division-snapshots/) · [下载地址库 CSV](data/administrative-divisions.csv) · [数据清单](data/manifest.json) · [历史版本](https://github.com/zzycjcg/cn-division-snapshots/releases)

## 数据字段

| 字段 | 含义 |
| --- | --- |
| `code` | 区划短码。省级 2 位、地级 4 位、县级 6 位、乡级 9 位。 |
| `name` | 来源平台公布的区划名称。 |
| `parent_code` | 直接上级的短码。省级为空。 |
| `level` | 1 省级、2 地级、3 县级、4 乡级。 |
| `full_code` | 完整区划编码。省、地、县级均为 6 位，乡级为 9 位。 |
| `parent_full_code` | 直接上级的完整编码。省级为空。 |

CSV 使用 UTF-8 编码，编码字段应按字符串读取。省级短码末尾补四个零，地级短码末尾补两个零。例如杭州市的 `code` 为 `3301`，`full_code` 为 `330100`，`parent_full_code` 为 `330000`。上级编码按数据中的实际父子关系生成，支持直辖市直接下辖区县、地级市直接下辖街道。

`20251231` 已根据民政部中国·国家地名信息库全量复采并逐码核验。与上一公开快照相比，新增 109 条、移除 220 条、变更 7 条。 [本次区划变更](data/changes.json) · [采集与校验记录](data/coverage.json)

Release 提供六列 CSV 和兼容原字段的四列 CSV，两种格式包含相同的区划记录。 [六列 CSV](https://github.com/zzycjcg/cn-division-snapshots/releases/download/20251231/administrative-divisions-full.csv) · [六列校验清单](https://github.com/zzycjcg/cn-division-snapshots/releases/download/20251231/manifest-full.json) · [四列 CSV](https://github.com/zzycjcg/cn-division-snapshots/releases/download/20251231/administrative-divisions.csv) · [四列校验清单](https://github.com/zzycjcg/cn-division-snapshots/releases/download/20251231/manifest.json)

## 更新方法

从仓库根目录运行，需 Python 3.10 或更高版本，使用标准库。全国数据按民政部发布节奏更新，通常每年 1 月发布截至上一年末的全量数据。先在[行政区划代码发布页](https://dmfw.mca.gov.cn/XzqhVersionPublish.html)查看实际截止日，再将该日期传给脚本。下例使用首版日期。

```bash
python3 scripts/update_snapshot.py fetch --data-date 2025-12-31 --output-dir .snapshot-candidate
```

脚本按全国省、地、县目录逐支验收覆盖，定向复查空分支和发生乡级编码缺失的上级。`coverage.json` 记录数据截止日、各分支子节点数量、编码摘要和定向复查结果。`changes.json` 逐编码记录前后的名称、上级和层级。未通过时保留已生成的诊断报告，候选 CSV 不会生成。

已有编码被移除、改名、改级或变更上级时，逐条核对民政部接口。将 `changes.json` 中该编码的完整差异对象作为 `change`，连同民政部单码或直接上级接口 `source` 和说明 `reason` 写入以编码为键的 JSON。例如：

```json
{
  "610628607": {
    "change": {"code": "610628607", "before": {"name": "交道镇（撤销）", "parent_code": "610628", "level": 4}},
    "source": "https://dmfw.mca.gov.cn/9095/xzqh/getList?code=610628607000&maxLevel=4",
    "reason": "民政部单码查询无记录，富县下级列表也已移除"
  }
}
```

加 `--reviews 复核文件.json` 换一个新候选目录重跑。定向接口与批量结果不一致时，须等源数据一致后再采集。校验通过后，将 CSV、清单及两份校验文件一并提交。

```bash
cp .snapshot-candidate/{administrative-divisions.csv,manifest.json,coverage.json,changes.json} data/
python3 scripts/update_snapshot.py sync-readme
python3 scripts/update_snapshot.py check
python3 -m unittest discover -s tests
```

全量采集以民政部中国·国家地名信息库的本次返回为准。名称明确标记「撤销」或「废止」的记录不进入现行快照。历史数据仅用于差异对照。同码冲突须由民政部单码查询确认唯一候选，否则保留 `conflicts.json` 并停止生成快照。

同一截止日下已标明撤销的乡级记录，也可用 `fetch --remove-retired 编码…` 定向修正。脚本回查民政部单码及上级列表，仅允许移除确认已撤销的指定记录。

GitHub Actions 会重验快照和覆盖报告。数据更新时，流水线还会用上一提交的快照重新计算差异。数据更新提交合并后，用官方数据截止日的 `YYYYMMDD` 创建 Git Tag，并发布对应的 GitHub Release，附上 CSV、JSON 清单和差异摘要。例如数据截止到 2025 年 12 月 31 日时，发布 Tag `20251231`。同一截止日需要保留独立修订版时，可使用 `YYYYMMDD-rN` 发布完整快照。在 `data/manifest.json` 设置 `releaseTag` 后运行 `sync-readme`，`version` 继续使用官方截止日。内容一致时无需发版。

## 本地预览

体验页直接读取本仓库快照，主分支上的数据更新会同步发布到 GitHub Pages。也可以在本地生成并预览静态页面，输出目录须尚不存在。

```bash
python3 scripts/build_demo.py --output-dir /tmp/cn-division-demo
python3 -m http.server 8000 --bind 127.0.0.1 --directory /tmp/cn-division-demo
```

打开 [GitHub Pages 在线体验页](https://zzycjcg.github.io/cn-division-snapshots/)。

## 数据来源与许可

- **数据来源**为中国·国家地名信息库（民政部）。本仓库依据公开查询结果整理字段和编码，保留区划名称与父子关系。引用和再分发时请注明来源，遵守平台对商业性原版原式转载及内容真实性的要求。 [行政区划代码发布页](https://dmfw.mca.gov.cn/XzqhVersionPublish.html) · [平台版权声明](https://dmfw.mca.gov.cn/version.html)
- **更新脚本、测试和体验页源码**使用 [MIT 许可证](LICENSE)。数据使用遵循上游平台版权声明。
