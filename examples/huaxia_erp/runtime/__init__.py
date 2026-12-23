"""华夏进销存财一体化企业运行态与外周适配器包（RFC-0004 PSM 透明架构）。"""

from .huaxia_erp_runtime import (
    FakeHuaxiaErpClient,
    HuaxiaErpClientProtocol,
    HuaxiaErpHttpClient,
    PushIdempotencyStore,
    build_offline_runtime,
    build_reconciliation_probe,
    build_runtime,
    fetch_live_erp_balances,
    fetch_live_erp_stock,
    register_default_actors,
    sync_all_master_data,
)

__all__ = [
    "FakeHuaxiaErpClient",
    "HuaxiaErpClientProtocol",
    "HuaxiaErpHttpClient",
    "PushIdempotencyStore",
    "build_offline_runtime",
    "build_reconciliation_probe",
    "build_runtime",
    "fetch_live_erp_balances",
    "fetch_live_erp_stock",
    "register_default_actors",
    "sync_all_master_data",
]
