"""命令行一键运行 RFC-0010 分形世界跨中继「极简咖啡店 × 自然人」演示。

涵盖五大核心能力：
  1. 对外公开自助点单（CafePublicService / CustomerSelfServiceRole）
  2. 最小权限双岗位隔离（StoreManagerRole vs BaristaRole）
  3. 打卡考勤班次与核薪（clock_in / clock_out / 未打卡禁出杯）
  4. 跨世界三态发薪清算（IN_TRANSIT -> SETTLED，0.00 误差双世界守恒）
  5. 权威吊销表（CRL）零窗口撤权（resign -> ACTOR_DISABLED）

用法：
  /Users/guci/miniforge3/bin/python3.13 -m examples.person_clockin_demo.run_demo
  /Users/guci/miniforge3/bin/python3.13 -m examples.person_clockin_demo.run_demo --db-dir /tmp/cafe_demo
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from examples.person_clockin_demo.runtime import run_clockin_demo


def main() -> None:
    parser = argparse.ArgumentParser(
        description="极简咖啡店 × 自然人 RFC-0010 跨中继演示（对外公开自助点单 / 最小权限双岗位 / 打卡考勤班次 / 跨世界三态发薪清算 / 权威吊销表零窗口撤权）"
    )
    parser.add_argument(
        "--db-dir",
        type=Path,
        default=None,
        help="可选持久化 SQLite 目录（同时保存 mini_cafe.sqlite3、natural_persons.sqlite3 与共享 relay.sqlite3）",
    )
    args = parser.parse_args()
    print("=== 极简咖啡店 × 自然人 RFC-0010 分形世界跨中继闭环演示 ===", flush=True)
    print("演示主线：对外公开自助点单 / 最小权限双岗位 / 打卡考勤班次 / 跨世界三态发薪清算 / 权威吊销表零窗口撤权\n", flush=True)
    summary = run_clockin_demo(db_dir=args.db_dir, verbose=True)
    print("\n=== 结构化验收摘要 ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
