#!/usr/bin/env python3
"""使用仓库快照构建静态区划选择体验页。"""

import argparse
import json
from pathlib import Path
from shutil import copyfile

from update_snapshot import CSV_NAME, read_snapshot, to_full_code


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True, help="尚不存在的站点输出目录")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    divisions, manifest = read_snapshot(root / "data")
    regions = [
        [row.code, row.name, row.parent_code, row.level, to_full_code(row.code)]
        for row in divisions.values()
    ]
    payload = {field: manifest[field] for field in ("version", "dataDate", "totalCount")}
    payload["regions"] = regions

    output = args.output_dir
    output.mkdir()
    for filename in ("index.html", "styles.css", "demo.js", "sitemap.xml"):
        copyfile(root / "demo" / filename, output / filename)
    copyfile(root / "data" / CSV_NAME, output / CSV_NAME)
    (output / "regions.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
