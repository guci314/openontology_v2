"""极简咖啡店纯 PIM 领域模型包。"""

from .mini_cafe_domain import (
    BaristaRole,
    CafeCounterService,
    CafeRegister,
    CoffeeOrder,
    mini_cafe,
)

__all__ = [
    "mini_cafe",
    "CafeRegister",
    "CoffeeOrder",
    "CafeCounterService",
    "BaristaRole",
]
