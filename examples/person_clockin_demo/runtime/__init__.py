"""极简咖啡店运行态装配与自然人跨世界上岗编排包。"""

from .clockin_demo_runtime import (
    build_runtime,
    register_default_actors,
    run_clockin_demo,
)

__all__ = [
    "build_runtime",
    "register_default_actors",
    "run_clockin_demo",
]
