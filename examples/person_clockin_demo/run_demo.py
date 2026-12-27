"""命令行一键运行「自然人到极简咖啡店上岗」演示。

用法：
  /Users/guci/miniforge3/bin/python3.13 -m examples.person_clockin_demo.run_demo
  /Users/guci/miniforge3/bin/python3.13 -m examples.person_clockin_demo.run_demo --live-llm
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from examples.person_clockin_demo.runtime import run_clockin_demo


def main() -> None:
    parser = argparse.ArgumentParser(description="极简咖啡店 × 自然人跨世界上岗 Demo")
    parser.add_argument(
        "--live-llm",
        action="store_true",
        help="若已配置 DEEPSEEK_API_KEY / OO_SIM_API_KEY，启用 DeepSeek 驱动自然人自主消费决策",
    )
    parser.add_argument(
        "--db-dir",
        type=Path,
        default=None,
        help="可选持久化 SQLite 目录（留空使用纯内存极速运行）",
    )
    args = parser.parse_args()
    summary = run_clockin_demo(use_live_llm=bool(args.live_llm), db_dir=args.db_dir, verbose=True)
    print("\n=== 结构化验收摘要 ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
