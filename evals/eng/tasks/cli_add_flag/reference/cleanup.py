"""删除目录下指定后缀的临时文件。

用法：python cleanup.py <目录> [--ext .tmp] [--dry-run]
"""

import argparse
import sys
from pathlib import Path


def find_targets(directory, ext):
    """返回 directory 下（递归）后缀为 ext 的文件，按路径排序。"""
    return sorted(p for p in Path(directory).rglob(f"*{ext}") if p.is_file())


def main(argv=None):
    """解析参数并删除（或 --dry-run 时只列出）匹配文件，返回匹配到的文件数。"""
    parser = argparse.ArgumentParser(description="delete temp files")
    parser.add_argument("directory")
    parser.add_argument("--ext", default=".tmp")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    targets = find_targets(args.directory, args.ext)
    for path in targets:
        if args.dry_run:
            print(f"would delete: {path}")
        else:
            path.unlink()
            print(f"deleted: {path}")
    return len(targets)


if __name__ == "__main__":
    sys.exit(0 if main() >= 0 else 1)
