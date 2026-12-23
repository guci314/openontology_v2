"""华夏进销存与财务一体化企业运行态装配（AI-FDE 外周层 · RFC-0004 纯净模块化 + PSM 透明架构）。

将纯净多模块领域蓝图（``examples.huaxia_erp.domain``，0 外部同步字段、0 同步孪生动作、0 ``ExternalErpGateway``）
真实对接至本机 Docker 华夏 ERP（jshERP-boot，默认 ``http://127.0.0.1:19999/jshERP-boot``，Web UI ``http://127.0.0.1:18080``）：

1. **零孪生主数据与分仓库存防回声同步（``BidirectionalSyncAdapter`` + ``bind_sync_channel``）**：
   - 全部 4 类主数据适配器（仓库、商品、往来单位、结算账户）均直接调用纯业务动作
     （``MasterDataService.register_*`` 建档 / ``<Entity>.update_profile`` 更新资料），
     分仓库存台账直接调用纯业务盘点校准动作 ``MasterDataService.record_stock_count``；
   - Crosswalk 与 LastSyncedShadow 物理隔离持久化在 ``adapter_state_dir/adapters.sqlite3``，并自动镜像至 PSM 私有 ``ontology_sync_links``，对纯业务模型与 M0 一线操作员完全透明。
2. **声明式事务同步引擎（13 条 ``SyncRule`` + ``huaxia_erp_sync`` 通道 · 宪法 #6 PSM 透明）**：
   - 6 类核心单据正向推送规则（采购订单 ``CGDD``、采购入库/退货 ``CGRK``/``CGTH``、销售订单 ``XSDD``、
     销售出库/退货 ``XSCK``/``XSTH``、仓间调拨 ``DBCK``、财务收款/付款/内部转账 ``SK``/``FK``/``ZZ``）；
   - 6 类单据反审核回滚规则（``on_acknowledged="mark_unsynced"``，自动保留原外部单号，重审直接复审原单绝不建双单）；
   - 1 条往来单位联系人双向写回规则（仅由业务人员修改联系人/电话时触发写回华夏 ERP，自动更新 Shadow 严防回声）；
   - 所有同步 Outbox 均为 ``origin="psm_sync"``，业务人员 ``dry_run`` 预览与 M0 四卡片零技术泄露。
3. **外部审批主管收件箱与自动回执中继（``AgentAdapter`` + Post-Commit Relay）**：
   - 绑定 ``ApprovalDirectorOrgan`` 至外部异步收件箱终端（对应工作台第 4 张外部收件箱卡片）；
   - 审批主管提交同意（``complete``）或驳回（``reject``）后，Post-Commit 自动调用
     ``OperationsService.apply_approval_receipt`` 推进原采购订单或销售订单状态，进而自动触发 PSM ``SyncRule`` 推单。
4. **波普尔双世界同态对账探针（``build_reconciliation_probe``）**：
   - 独立回读华夏 ERP 已审核单据状态、实时分仓库存合计与实时资金账户余额合计，通过 PSM Crosswalk 与大脑核对，
     供 ``verify_differential_falsification(..., require_probe=True)`` 严格证伪。
5. **沙盘外写熔断（``mode="sandbox"``）**：
   - 沙盘模式下自动静默拦截所有外部写操作并标记 ``SANDBOX_INTERCEPTED``，绝不污染真实华夏 ERP。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from openontology import Actor
from openontology.runtime import (
    AgentAdapter,
    BidirectionalSyncAdapter,
    CallableSnapshotProbe,
    OntologyRuntime,
    SQLiteAdapterStateStore,
    ServiceAdapter,
    SyncContext,
    SyncRule,
)

from examples.huaxia_erp import domain as dom

_TWO_DP = Decimal("0.01")
_ZERO = Decimal("0.00")
_DEFAULT_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


# =====================================================================
# 0. 工具与净化辅助函数
# =====================================================================
def _load_local_env(env_path: Path = _DEFAULT_ENV_FILE) -> None:
    """加载本体目录下 .env（不覆盖已显式设置的进程环境变量）。"""
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            k = key.strip()
            v = val.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        return


def _to_decimal(val: Any, default: Decimal = _ZERO) -> Decimal:
    if val is None or val == "":
        return default
    try:
        return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return default


def _fmt_2dp(val: Any) -> str:
    return f"{_to_decimal(val, _ZERO):.2f}"


def _extract_numeric_id(raw: Any, prefixes: tuple[str, ...] = ()) -> int | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    for pfx in prefixes:
        if s.startswith(pfx):
            s = s[len(pfx) :]
            break
    try:
        return int(s)
    except ValueError:
        return None


def _doc_content_fingerprint(doc_category: str, doc_type: str, total_amount: str, detail: Mapping[str, Any]) -> str:
    """计算确定性 10 位内容指纹，防止跨库 ID 复用误绑定并保障重试幂等。"""
    clean_detail = {k: v for k, v in detail.items() if k != "external_doc_no"}
    canon = {
        "cat": doc_category,
        "type": doc_type,
        "total": _fmt_2dp(total_amount),
        "detail": clean_detail,
    }
    raw = json.dumps(canon, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]


# =====================================================================
# 1. 推送与反审核幂等持久化存储（与 Crosswalk/Shadow 同住 adapters.sqlite3，零污染大脑库）
# =====================================================================
class PushIdempotencyStore:
    """外部单据推送与反审核幂等映射表（严格位于 adapter_state_dir/adapters.sqlite3）。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS adapter_push_idempotency (
                        idempotency_key TEXT PRIMARY KEY,
                        doc_category TEXT NOT NULL,
                        doc_id TEXT NOT NULL,
                        external_doc_no TEXT NOT NULL,
                        response_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )

    def get(self, idempotency_key: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT external_doc_no, response_json FROM adapter_push_idempotency WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        if row is None:
            return None
        ext_no, resp_json = row
        data = json.loads(resp_json) if resp_json else {}
        if isinstance(data, dict):
            data.setdefault("external_doc_no", str(ext_no))
            data["deduped"] = True
            return data
        return {"external_doc_no": str(ext_no), "deduped": True}

    def save(
        self,
        idempotency_key: str,
        *,
        doc_category: str,
        doc_id: str,
        external_doc_no: str,
        response: Mapping[str, Any],
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(dict(response), ensure_ascii=False, sort_keys=True, default=str)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO adapter_push_idempotency (
                        idempotency_key, doc_category, doc_id, external_doc_no, response_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(idempotency_key) DO UPDATE SET
                        external_doc_no = excluded.external_doc_no,
                        response_json = excluded.response_json
                    """,
                    (idempotency_key, doc_category, doc_id, external_doc_no, payload, now),
                )


# =====================================================================
# 2. 华夏 ERP 客户端协议 + 真实 HTTP 客户端 + 离线内存模拟桩
# =====================================================================
class HuaxiaErpClientProtocol(Protocol):
    def ping(self) -> bool: ...
    def list_depots(self) -> list[dict[str, Any]]: ...
    def list_materials(self) -> list[dict[str, Any]]: ...
    def get_material_by_barcode(self, barcode: str) -> dict[str, Any] | None: ...
    def list_depot_stocks(
        self,
        depot_id: int,
        *,
        material_param: str = "",
        include_zero: bool = False,
    ) -> list[dict[str, Any]]: ...
    def list_suppliers(self) -> list[dict[str, Any]]: ...
    def list_customers(self) -> list[dict[str, Any]]: ...
    def list_partners(self) -> list[dict[str, Any]]: ...
    def get_partner(self, ext_id: int) -> dict[str, Any] | None: ...
    def update_partner_contact(self, ext_id: int, *, contact_name: str, contact_phone: str = "") -> dict[str, Any]: ...
    def list_accounts(self) -> list[dict[str, Any]]: ...
    def list_persons(self) -> list[dict[str, Any]]: ...
    def create_depot_bill(
        self,
        *,
        bill_type: str,
        sub_type: str,
        prefix: str,
        organ_id: int | None,
        account_id: int | None,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str,
        marker: str,
        deposit: str = "0.00",
        discount_rate: str = "0.00",
        discount_money: str = "0.00",
        discount_last_money: str | None = None,
    ) -> dict[str, Any]: ...
    def list_depot_bills(self, *, bill_type: str, sub_type: str, number: str = "") -> list[dict[str, Any]]: ...
    def get_depot_bill_by_number(self, number: str) -> dict[str, Any] | None: ...
    def set_depot_bill_status(self, head_id: int, status: str) -> dict[str, Any]: ...
    def create_account_bill(
        self,
        *,
        bill_type: str,
        prefix: str,
        organ_id: int | None,
        account_id: int,
        target_account_id: int | None,
        amount: str,
        remark: str,
        marker: str,
        hands_person_id: int | None = None,
        bill_number: str = "",
    ) -> dict[str, Any]: ...
    def list_account_bills(self, *, bill_type: str, bill_no: str = "") -> list[dict[str, Any]]: ...
    def get_account_bill_by_number(self, bill_no: str) -> dict[str, Any] | None: ...
    def set_account_bill_status(self, head_id: int, status: str) -> dict[str, Any]: ...


class HuaxiaErpHttpClient:
    """直连本机 Docker 华夏 ERP（jshERP-boot）的无头 REST 客户端。"""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:19999/jshERP-boot",
        username: str = "jsh",
        password: str = "123456",
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password_md5 = hashlib.md5(password.encode("utf-8")).hexdigest()
        self.timeout = timeout
        self._token: str | None = None
        # 显式禁用系统 HTTP_PROXY，避免访问 127.0.0.1 被本地代理截走
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # jshERP LogService 对同一操作模块存在 1 秒级防重提交校验，按通道节流避免连续推单/反审触发 500
        self._last_write_monotonic: dict[str, float] = {}

    def _pace_write(self, channel: str, min_interval: float = 1.25) -> None:
        now = time.monotonic()
        last = self._last_write_monotonic.get(channel)
        if last is not None:
            wait = min_interval - (now - last)
            if wait > 0:
                time.sleep(wait)

    def _mark_write_done(self, channel: str) -> None:
        self._last_write_monotonic[channel] = time.monotonic()

    def _raw_request(self, method: str, url: str, body: Any = None) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._token:
            headers["X-Access-Token"] = self._token
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.URLError as exc:
            if isinstance(exc, urllib.error.HTTPError):
                raise
            raise ConnectionError(f"无法连接华夏 ERP ({url}): {exc}") from exc
        return json.loads(raw) if raw.strip() else {}

    def login(self) -> str:
        out = self._raw_request(
            "POST",
            f"{self.base_url}/user/login",
            {"loginName": self.username, "password": self.password_md5},
        )
        data = out.get("data") if isinstance(out, dict) else None
        token = data.get("token") if isinstance(data, dict) else None
        if not token:
            raise RuntimeError(f"华夏 ERP 登录失败: {out}")
        self._token = str(token)
        return self._token

    def call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        retry: bool = True,
    ) -> dict[str, Any]:
        if not self._token:
            self.login()
        url = f"{self.base_url}{path}"
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        try:
            out = self._raw_request(method, url, body)
        except urllib.error.HTTPError as exc:
            if retry and exc.code in (401, 403):
                self.login()
                return self.call(method, path, params=params, body=body, retry=False)
            if retry and exc.code >= 500 and method.upper() == "GET":
                time.sleep(0.3)
                self.login()
                return self.call(method, path, params=params, body=body, retry=False)
            if exc.code >= 500:
                raise ConnectionError(f"华夏 ERP 服务端暂时异常 HTTP {exc.code}") from exc
            raise
        if isinstance(out, dict) and out.get("code") == 401 and retry:
            self.login()
            return self.call(method, path, params=params, body=body, retry=False)
        return out

    def ping(self) -> bool:
        try:
            req = urllib.request.Request(
                f"{self.base_url}/platformConfig/getPlatform/name",
                method="GET",
            )
            with self._opener.open(req, timeout=3.0) as resp:
                return resp.status == 200 and bool(resp.read())
        except Exception:
            return False

    # -- 主数据与分仓库存读取 --
    def list_depots(self) -> list[dict[str, Any]]:
        out = self.call("GET", "/depot/getAllList")
        rows = out.get("data") or []
        return [r for r in rows if isinstance(r, dict) and str(r.get("deleteFlag", "0")) != "1"]

    def list_materials(self) -> list[dict[str, Any]]:
        out = self.call(
            "GET",
            "/material/list",
            params={"currentPage": 1, "pageSize": 500, "search": "{}"},
        )
        rows = (out.get("data") or {}).get("rows") or []
        return [r for r in rows if isinstance(r, dict) and str(r.get("deleteFlag", "0")) != "1"]

    def get_material_by_barcode(self, barcode: str) -> dict[str, Any] | None:
        out = self.call(
            "GET",
            "/material/getMaterialByBarCode",
            params={"barCode": barcode, "mpList": ""},
        )
        rows = out.get("data") or []
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return rows[0]
        return None

    def list_depot_stocks(
        self,
        depot_id: int,
        *,
        material_param: str = "",
        include_zero: bool = False,
    ) -> list[dict[str, Any]]:
        """与华夏 ERP 网页端「报表查询 -> 商品库存」100% 同口径的分仓库存查询接口。"""
        out = self.call(
            "GET",
            "/material/getListWithStock",
            params={
                "currentPage": 1,
                "pageSize": 500,
                "depotIds": str(int(depot_id)),
                "materialParam": str(material_param or ""),
                "zeroStock": "1" if include_zero else "0",
                "mpList": "",
            },
        )
        data = out.get("data")
        if not isinstance(data, dict):
            return []
        rows = data.get("rows") or []
        return [r for r in rows if isinstance(r, dict)]

    def _list_supplier_by_type(self, supplier_type: str) -> list[dict[str, Any]]:
        out = self.call(
            "GET",
            "/supplier/list",
            params={
                "currentPage": 1,
                "pageSize": 500,
                "search": json.dumps({"type": supplier_type}, ensure_ascii=False),
            },
        )
        rows = (out.get("data") or {}).get("rows") or []
        return [r for r in rows if isinstance(r, dict) and str(r.get("deleteFlag", "0")) != "1"]

    def list_suppliers(self) -> list[dict[str, Any]]:
        return self._list_supplier_by_type("供应商")

    def list_customers(self) -> list[dict[str, Any]]:
        return self._list_supplier_by_type("客户")

    def list_partners(self) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for row in self.list_suppliers():
            rid = str(row.get("id"))
            item = dict(row)
            item["_partner_type"] = "supplier"
            merged[rid] = item
        for row in self.list_customers():
            rid = str(row.get("id"))
            if rid in merged:
                merged[rid]["_partner_type"] = "both"
                if row.get("allNeedGet") is not None:
                    merged[rid]["allNeedGet"] = row.get("allNeedGet")
            else:
                item = dict(row)
                item["_partner_type"] = "customer"
                merged[rid] = item
        return list(merged.values())

    def get_partner(self, ext_id: int) -> dict[str, Any] | None:
        for row in self.list_partners():
            if int(row.get("id", -1)) == int(ext_id):
                return row
        return None

    def update_partner_contact(self, ext_id: int, *, contact_name: str, contact_phone: str = "") -> dict[str, Any]:
        cur = self.get_partner(ext_id)
        if cur is None:
            raise RuntimeError(f"华夏 ERP 未找到往来单位 id={ext_id}")
        payload = {k: v for k, v in cur.items() if not k.startswith("_")}
        payload["contacts"] = contact_name
        if contact_phone:
            payload["telephone"] = contact_phone
        out = self.call("PUT", "/supplier/update", body=payload)
        if int(out.get("code", 0)) != 200:
            raise RuntimeError(f"华夏 ERP 更新往来单位失败: {out}")
        return out

    def list_accounts(self) -> list[dict[str, Any]]:
        """优先调用 /account/list 获取华夏 ERP 动态计算的实时账户余额，与「账户统计」完全一致。"""
        try:
            out = self.call("GET", "/account/list", params={"currentPage": 1, "pageSize": 100})
            data = out.get("data")
            if isinstance(data, dict) and isinstance(data.get("rows"), list):
                return [r for r in data["rows"] if isinstance(r, dict) and str(r.get("deleteFlag", "0")) != "1"]
        except Exception:
            pass
        # 仅在 /account/list 不可用时降级兜底
        out = self.call("GET", "/account/getAccount")
        data = out.get("data") or {}
        rows = data.get("accountList") if isinstance(data, dict) else []
        return [r for r in (rows or []) if isinstance(r, dict) and str(r.get("deleteFlag", "0")) != "1"]

    def list_persons(self) -> list[dict[str, Any]]:
        out = self.call("GET", "/person/getAllList")
        rows = out.get("data") or []
        return [r for r in rows if isinstance(r, dict) and str(r.get("deleteFlag", "0")) != "1"]

    def _next_sequence_number(self) -> str:
        seq_out = self.call("GET", "/sequence/buildNumber")
        return str(((seq_out.get("data") or {}).get("defaultNumber")) or int(time.time() * 1000))

    # -- 进销存与调拨单据推送与状态切换 (/depotHead/*) --
    def list_depot_bills(self, *, bill_type: str, sub_type: str, number: str = "") -> list[dict[str, Any]]:
        search: dict[str, Any] = {"type": bill_type, "subType": sub_type}
        if number:
            search["number"] = number
        out = self.call(
            "GET",
            "/depotHead/list",
            params={
                "currentPage": 1,
                "pageSize": 100,
                "search": json.dumps(search, ensure_ascii=False),
            },
        )
        rows = (out.get("data") or {}).get("rows") or []
        return [r for r in rows if isinstance(r, dict)]

    def get_depot_bill_by_number(self, number: str) -> dict[str, Any] | None:
        clean = str(number or "").strip()
        if not clean:
            return None
        out = self.call("GET", "/depotHead/getDetailByNumber", params={"number": clean})
        data = out.get("data")
        if isinstance(data, dict) and data.get("id") is not None:
            return data
        return None

    def set_depot_bill_status(self, head_id: int, status: str) -> dict[str, Any]:
        self._pace_write("depot_head")
        try:
            out = self.call(
                "POST",
                "/depotHead/batchSetStatus",
                body={"status": str(status), "ids": str(int(head_id))},
            )
        finally:
            self._mark_write_done("depot_head")
        if int(out.get("code", 0)) != 200:
            raise RuntimeError(f"华夏 ERP 切换进销存单据(id={head_id})状态至 {status!r} 失败: {out}")
        return out

    def create_depot_bill(
        self,
        *,
        bill_type: str,
        sub_type: str,
        prefix: str,
        organ_id: int | None,
        account_id: int | None,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str,
        marker: str,
        deposit: str = "0.00",
        discount_rate: str = "0.00",
        discount_money: str = "0.00",
        discount_last_money: str | None = None,
    ) -> dict[str, Any]:
        # 远端内容指纹幂等查重
        for existing in self.list_depot_bills(bill_type=bill_type, sub_type=sub_type):
            if marker and marker in str(existing.get("remark") or ""):
                return {
                    "external_doc_no": str(existing.get("number") or ""),
                    "erp_head_id": existing.get("id"),
                    "deduped": True,
                }

        serial = self._next_sequence_number()
        bill_no = f"{prefix}{serial}"
        oper_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tot_float = float(_to_decimal(total_amount, _ZERO))
        dep_float = float(_to_decimal(deposit, _ZERO))
        disc_rate_f = float(_to_decimal(discount_rate, _ZERO))
        disc_money_f = float(_to_decimal(discount_money, _ZERO))
        disc_last_f = (
            float(_to_decimal(discount_last_money, _ZERO))
            if discount_last_money is not None
            else tot_float
        )

        jsh_rows: list[dict[str, Any]] = []
        for idx, ln in enumerate(lines, start=1):
            barcode = str(ln.get("barcode") or "").strip()
            mat = self.get_material_by_barcode(barcode)
            if mat is None:
                raise RuntimeError(f"华夏 ERP 中未找到条码为 {barcode!r} 的商品")
            qty_f = float(_to_decimal(ln.get("qty"), _ZERO))
            price_f = float(_to_decimal(ln.get("unit_price"), _ZERO))
            amt_f = float(_to_decimal(ln.get("line_amount"), Decimal(str(qty_f * price_f))))
            row_obj: dict[str, Any] = {
                "id": f"oo_row_{idx}",
                "materialId": int(mat["id"]),
                "materialExtendId": int(mat["meId"]),
                "barCode": str(mat.get("mBarCode") or barcode),
                "name": str(mat.get("name") or ln.get("product_name") or ""),
                "unit": str(mat.get("unit") or ln.get("unit") or "件"),
                "depotId": int(ln["depot_id"]),
                "operNumber": qty_f,
                "unitPrice": price_f,
                "allPrice": amt_f,
                "taxRate": 0,
                "taxMoney": 0,
                "taxLastMoney": amt_f,
                "remark": str(ln.get("remark") or ""),
            }
            if ln.get("another_depot_id") is not None:
                row_obj["anotherDepotId"] = int(ln["another_depot_id"])
            jsh_rows.append(row_obj)

        info_obj: dict[str, Any] = {
            "type": bill_type,
            "subType": sub_type,
            "defaultNumber": bill_no,
            "number": bill_no,
            "operTime": oper_time,
            "totalPrice": tot_float,
            "discount": disc_rate_f,
            "discountMoney": disc_money_f,
            "discountLastMoney": disc_last_f,
            "changeAmount": 0,
            "debt": disc_last_f if sub_type in ("采购", "采购退货", "销售", "销售退货") else 0,
            "status": "1",
            "remark": f"{remark} {marker}".strip(),
        }
        if organ_id is not None:
            info_obj["organId"] = int(organ_id)
        if account_id is not None:
            info_obj["accountId"] = int(account_id)
        if dep_float > 0:
            info_obj["deposit"] = dep_float

        self._pace_write("depot_head")
        try:
            res = self.call(
                "POST",
                "/depotHead/addDepotHeadAndDetail",
                body={
                    "info": json.dumps(info_obj, ensure_ascii=False),
                    "rows": json.dumps(jsh_rows, ensure_ascii=False),
                },
            )
        finally:
            self._mark_write_done("depot_head")
        if int(res.get("code", 0)) != 200:
            raise RuntimeError(f"华夏 ERP 写入单据({sub_type})失败: {res}")

        detail = self.get_depot_bill_by_number(bill_no)
        head_id = (detail or {}).get("id")
        return {
            "external_doc_no": bill_no,
            "erp_head_id": head_id,
            "deduped": False,
        }

    # -- 财务收付款与转账单推送与状态切换 (/accountHead/*) --
    def list_account_bills(self, *, bill_type: str, bill_no: str = "") -> list[dict[str, Any]]:
        search: dict[str, Any] = {}
        if bill_type:
            search["type"] = bill_type
        if bill_no:
            search["billNo"] = bill_no
        out = self.call(
            "GET",
            "/accountHead/list",
            params={
                "currentPage": 1,
                "pageSize": 100,
                "search": json.dumps(search, ensure_ascii=False),
            },
        )
        rows = (out.get("data") or {}).get("rows") or []
        return [r for r in rows if isinstance(r, dict)]

    def get_account_bill_by_number(self, bill_no: str) -> dict[str, Any] | None:
        clean = str(bill_no or "").strip()
        if not clean:
            return None
        rows = self.list_account_bills(bill_type="", bill_no=clean)
        for r in rows:
            if str(r.get("billNo") or "").strip() == clean:
                return r
        return None

    def set_account_bill_status(self, head_id: int, status: str) -> dict[str, Any]:
        self._pace_write("account_head")
        try:
            out = self.call(
                "POST",
                "/accountHead/batchSetStatus",
                body={"status": str(status), "ids": str(int(head_id))},
            )
        finally:
            self._mark_write_done("account_head")
        if int(out.get("code", 0)) != 200:
            raise RuntimeError(f"华夏 ERP 切换财务单据(id={head_id})状态至 {status!r} 失败: {out}")
        return out

    def create_account_bill(
        self,
        *,
        bill_type: str,
        prefix: str,
        organ_id: int | None,
        account_id: int,
        target_account_id: int | None,
        amount: str,
        remark: str,
        marker: str,
        hands_person_id: int | None = None,
        bill_number: str = "",
    ) -> dict[str, Any]:
        for existing in self.list_account_bills(bill_type=bill_type):
            if marker and marker in str(existing.get("remark") or ""):
                return {
                    "external_doc_no": str(existing.get("billNo") or ""),
                    "erp_head_id": existing.get("id"),
                    "deduped": True,
                }

        serial = self._next_sequence_number()
        bill_no = f"{prefix}{serial}"
        bill_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        amt_pos = float(_to_decimal(amount, _ZERO))
        # 严格对齐 jshERP AccountMapperEx 余额累加公式：
        # 收款：head.changeAmount = +amt, row 不填 accountId（避免重复计入）
        # 付款：head.changeAmount = -amt, row.eachAmount = +amt（服务端自动取反）且不填 accountId
        # 转账：head.accountId = 转出账户 & changeAmount = -amt, row.accountId = 转入账户 & eachAmount = +amt
        signed_head_amt = amt_pos if bill_type == "收款" else -amt_pos

        info_obj: dict[str, Any] = {
            "type": bill_type,
            "accountId": int(account_id),
            "changeAmount": signed_head_amt,
            "discountMoney": 0,
            "totalPrice": signed_head_amt,
            "billNo": bill_no,
            "billTime": bill_time,
            "status": "1",
            "remark": f"{remark} {marker}".strip(),
        }
        if organ_id is not None:
            info_obj["organId"] = int(organ_id)
        if hands_person_id is not None:
            info_obj["handsPersonId"] = int(hands_person_id)

        row_item: dict[str, Any] = {
            "eachAmount": amt_pos,
            "remark": remark,
        }
        if bill_type == "转账":
            if target_account_id is None:
                raise RuntimeError("账户内部转账缺少转入账户标识")
            row_item["accountId"] = int(target_account_id)
        elif bill_number:
            row_item["billNumber"] = bill_number

        self._pace_write("account_head")
        try:
            res = self.call(
                "POST",
                "/accountHead/addAccountHeadAndDetail",
                body={
                    "info": json.dumps(info_obj, ensure_ascii=False),
                    "rows": json.dumps([row_item], ensure_ascii=False),
                },
            )
        finally:
            self._mark_write_done("account_head")
        if int(res.get("code", 0)) != 200:
            raise RuntimeError(f"华夏 ERP 写入财务单据({bill_type})失败: {res}")

        detail = self.get_account_bill_by_number(bill_no)
        head_id = (detail or {}).get("id")
        return {
            "external_doc_no": bill_no,
            "erp_head_id": head_id,
            "deduped": False,
        }


class FakeHuaxiaErpClient:
    """与真实华夏 ERP 响应结构及动态余额/库存/反审核行为完全一致的离线内存隔离桩。"""

    def __init__(self) -> None:
        self.depots: list[dict[str, Any]] = [
            {"id": 14, "name": "仓库1", "address": "上海浦东主仓", "isDefault": True, "enabled": True, "deleteFlag": "0"},
            {"id": 15, "name": "仓库2", "address": "华东备品仓", "isDefault": False, "enabled": True, "deleteFlag": "0"},
            {"id": 17, "name": "仓库3", "address": "华南分仓", "isDefault": False, "enabled": True, "deleteFlag": "0"},
        ]
        self.materials: list[dict[str, Any]] = [
            {
                "id": 619,
                "meId": 36,
                "mBarCode": "1014",
                "name": "衣服",
                "standard": "",
                "sku": "橙色,M",
                "unit": "件",
                "purchaseDecimal": 12.0,
                "wholesaleDecimal": 14.0,
                "commodityDecimal": 15.0,
                "lowDecimal": None,  # 模拟华夏 ERP 最低售价为空
                "stock": 4.0,
                "enabled": True,
                "deleteFlag": "0",
            },
            {
                "id": 588,
                "meId": 29,
                "mBarCode": "1009",
                "name": "商品200",
                "standard": "300ml",
                "sku": "",
                "unit": "个",
                "purchaseDecimal": 11.0,
                "wholesaleDecimal": 22.0,
                "commodityDecimal": 22.0,
                "lowDecimal": 25.0,  # 模拟脏数据：最低售价高于参考销售价
                "stock": 15.0,
                "enabled": True,
                "deleteFlag": "0",
            },
            {
                "id": 570,
                "meId": 4,
                "mBarCode": "1003",
                "name": "商品3",
                "standard": "",
                "sku": "",
                "unit": "个",
                "purchaseDecimal": 8.0,
                "wholesaleDecimal": 14.0,
                "commodityDecimal": 15.0,
                "lowDecimal": 13.0,
                "stock": 10.0,
                "enabled": True,
                "deleteFlag": "0",
            },
            {
                "id": 568,
                "meId": 10,
                "mBarCode": "1001",
                "name": "商品1",
                "standard": "标准装",
                "sku": "",
                "unit": "个",
                "purchaseDecimal": 11.0,
                "wholesaleDecimal": 15.0,
                "commodityDecimal": 15.0,
                "lowDecimal": 14.0,
                "stock": 5.0,
                "enabled": True,
                "deleteFlag": "0",
            },
        ]
        # 分仓库存表（完整覆盖衣服在仓库1=3、仓库2=1，商品3在仓库1=6、仓库2=4，并保留一笔负库存脏数据验证安全截断）
        self.depot_stocks: dict[tuple[int, str], Decimal] = {
            (14, "1014"): Decimal("3.00"),
            (15, "1014"): Decimal("1.00"),
            (14, "1009"): Decimal("15.00"),
            (15, "1009"): Decimal("-3.00"),  # 脏数据：负库存，适配器须安全截断为 0.00
            (14, "1003"): Decimal("6.00"),
            (15, "1003"): Decimal("4.00"),
            (14, "1001"): Decimal("5.00"),
        }
        self.suppliers: list[dict[str, Any]] = [
            {
                "id": 74,
                "supplier": "供应商5",
                "type": "供应商",
                "contacts": "小季",
                "telephone": "15806283912",
                "phoneNum": "77779999",
                "allNeedGet": 0.0,
                "allNeedPay": 5.0,
                "enabled": True,
                "deleteFlag": "0",
            },
            {
                "id": 68,
                "supplier": "供应商3",
                "type": "供应商",
                "contacts": "晓丽",
                "telephone": "13000000000",
                "phoneNum": "12345678",
                "allNeedGet": 0.0,
                "allNeedPay": None,
                "enabled": True,
                "deleteFlag": "0",
            },
        ]
        self.customers: list[dict[str, Any]] = [
            {
                "id": 71,
                "supplier": "客户3",
                "type": "客户",
                "contacts": "小周",
                "telephone": "13900139071",
                "phoneNum": "",
                "allNeedGet": 0.0,
                "allNeedPay": None,
                "enabled": True,
                "deleteFlag": "0",
            },
            {
                "id": 59,
                "supplier": "客户2",
                "type": "客户",
                "contacts": "小陈",
                "telephone": "13900139059",
                "phoneNum": "",
                "allNeedGet": None,
                "allNeedPay": None,
                "enabled": True,
                "deleteFlag": "0",
            },
        ]
        # 默认对齐 /account/list 实时动态余额口径（全正且随财务单据审/反审动态变化）
        self.accounts: list[dict[str, Any]] = [
            {
                "id": 17,
                "name": "账户1",
                "serialNo": "zzz111",
                "initialAmount": 100.0,
                "currentAmount": 8290.0,
                "isDefault": True,
                "enabled": True,
                "deleteFlag": "0",
            },
            {
                "id": 18,
                "name": "账户2",
                "serialNo": "1234131324",
                "initialAmount": 200.0,
                "currentAmount": 212.0,
                "isDefault": False,
                "enabled": True,
                "deleteFlag": "0",
            },
        ]
        self.persons: list[dict[str, Any]] = [
            {"id": 16, "type": "财务员", "name": "小夏", "enabled": True, "deleteFlag": "0"},
        ]
        self.depot_bills: list[dict[str, Any]] = []
        self.account_bills: list[dict[str, Any]] = []
        self._seq = 900
        self.fail_next_push_times: int = 0
        self.push_attempts: int = 0

    def ping(self) -> bool:
        return True

    def list_depots(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.depots]

    def list_materials(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.materials]

    def get_material_by_barcode(self, barcode: str) -> dict[str, Any] | None:
        for m in self.materials:
            if str(m.get("mBarCode")) == str(barcode):
                return dict(m)
        return None

    def list_depot_stocks(
        self,
        depot_id: int,
        *,
        material_param: str = "",
        include_zero: bool = False,
    ) -> list[dict[str, Any]]:
        q = str(material_param or "").strip()
        rows: list[dict[str, Any]] = []
        for mat in self.materials:
            bcode = str(mat.get("mBarCode") or "")
            name = str(mat.get("name") or "")
            if q and q not in bcode and q not in name:
                continue
            qty = self.depot_stocks.get((int(depot_id), bcode), _ZERO)
            if not include_zero and qty == _ZERO:
                continue
            rows.append(
                {
                    "id": mat["id"],
                    "mBarCode": bcode,
                    "name": name,
                    "unitName": mat.get("unit") or "件",
                    "unit": mat.get("unit") or "件",
                    "currentStock": float(qty),
                    "purchaseDecimal": mat.get("purchaseDecimal", 0.0),
                    "currentUnitPrice": mat.get("purchaseDecimal", 0.0),
                }
            )
        return rows

    def list_suppliers(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.suppliers]

    def list_customers(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.customers]

    def list_partners(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in self.suppliers:
            d = dict(s)
            d["_partner_type"] = "supplier"
            out.append(d)
        for c in self.customers:
            d = dict(c)
            d["_partner_type"] = "customer"
            out.append(d)
        return out

    def get_partner(self, ext_id: int) -> dict[str, Any] | None:
        for p in self.list_partners():
            if int(p["id"]) == int(ext_id):
                return p
        return None

    def update_partner_contact(self, ext_id: int, *, contact_name: str, contact_phone: str = "") -> dict[str, Any]:
        for bucket in (self.suppliers, self.customers):
            for r in bucket:
                if int(r["id"]) == int(ext_id):
                    r["contacts"] = contact_name
                    if contact_phone:
                        r["telephone"] = contact_phone
                    return {"code": 200, "data": {"message": "成功"}}
        raise RuntimeError(f"Fake partner {ext_id} not found")

    def list_accounts(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.accounts]

    def list_persons(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.persons]

    def _adjust_fake_stock(self, depot_id: int, barcode: str, delta: Decimal) -> None:
        key = (int(depot_id), str(barcode))
        self.depot_stocks[key] = (self.depot_stocks.get(key, _ZERO) + delta).quantize(_TWO_DP, rounding=ROUND_HALF_UP)

    def _apply_depot_bill_stock_effect(self, bill: Mapping[str, Any], sign: int) -> None:
        sub_type = str(bill.get("subType") or "")
        for ln in bill.get("lines") or []:
            bcode = str(ln.get("barcode") or "")
            qty = _to_decimal(ln.get("qty"), _ZERO) * sign
            dep = int(ln["depot_id"])
            if sub_type in ("采购", "销售退货"):
                self._adjust_fake_stock(dep, bcode, qty)
            elif sub_type in ("采购退货", "销售"):
                self._adjust_fake_stock(dep, bcode, -qty)
            elif sub_type == "调拨":
                self._adjust_fake_stock(dep, bcode, -qty)
                if ln.get("another_depot_id") is not None:
                    self._adjust_fake_stock(int(ln["another_depot_id"]), bcode, qty)

    def _adjust_fake_account(self, account_id: int, delta: Decimal) -> None:
        for a in self.accounts:
            if int(a["id"]) == int(account_id):
                cur = _to_decimal(a.get("currentAmount"), _ZERO)
                a["currentAmount"] = float((cur + delta).quantize(_TWO_DP, rounding=ROUND_HALF_UP))
                return

    def _apply_account_bill_effect(self, bill: Mapping[str, Any], sign: int) -> None:
        btype = str(bill.get("type") or "")
        amt = abs(_to_decimal(bill.get("totalPrice"), _ZERO)) * sign
        acc_id = int(bill["accountId"])
        if btype == "收款":
            self._adjust_fake_account(acc_id, amt)
        elif btype == "付款":
            self._adjust_fake_account(acc_id, -amt)
        elif btype == "转账":
            self._adjust_fake_account(acc_id, -amt)
            if bill.get("targetAccountId") is not None:
                self._adjust_fake_account(int(bill["targetAccountId"]), amt)

    def create_depot_bill(
        self,
        *,
        bill_type: str,
        sub_type: str,
        prefix: str,
        organ_id: int | None,
        account_id: int | None,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str,
        marker: str,
        deposit: str = "0.00",
        discount_rate: str = "0.00",
        discount_money: str = "0.00",
        discount_last_money: str | None = None,
    ) -> dict[str, Any]:
        self.push_attempts += 1
        if self.fail_next_push_times > 0:
            self.fail_next_push_times -= 1
            raise ConnectionError("模拟华夏 ERP 瞬时网络超时（可重试）")
        # 与真实华夏 ERP DepotItemService 一致：销售/零售出库单明细行单价严禁低于商品 lowDecimal (8500018)
        if sub_type in ("销售", "零售"):
            for ln in lines:
                bcode = str(ln.get("barcode") or "").strip()
                mat = self.get_material_by_barcode(bcode)
                low_raw = (mat or {}).get("lowDecimal")
                if low_raw is not None:
                    low_dec = _to_decimal(low_raw, _ZERO)
                    u_price = _to_decimal(ln.get("unit_price"), _ZERO)
                    if u_price < low_dec:
                        raise RuntimeError(
                            f"华夏 ERP 写入单据({sub_type})失败: {{'code': 8500018, 'data': {{'message': '商品条码{bcode}的单价低于最低售价'}}}}"
                        )
        for b in self.depot_bills:
            if b["type"] == bill_type and b["subType"] == sub_type and marker and marker in str(b.get("remark") or ""):
                return {"external_doc_no": b["number"], "erp_head_id": b["id"], "deduped": True}
        self._seq += 1
        bill_no = f"{prefix}00000000{self._seq}"
        tot_f = float(_to_decimal(total_amount, _ZERO))
        disc_rate_f = float(_to_decimal(discount_rate, _ZERO))
        disc_money_f = float(_to_decimal(discount_money, _ZERO))
        disc_last_f = (
            float(_to_decimal(discount_last_money, _ZERO))
            if discount_last_money is not None
            else tot_f
        )
        rec = {
            "id": self._seq,
            "type": bill_type,
            "subType": sub_type,
            "number": bill_no,
            "organId": organ_id,
            "accountId": account_id,
            "totalPrice": tot_f,
            "discount": disc_rate_f,
            "discountMoney": disc_money_f,
            "discountLastMoney": disc_last_f,
            "debt": disc_last_f if sub_type in ("采购", "采购退货", "销售", "销售退货") else 0.0,
            "deposit": float(_to_decimal(deposit, _ZERO)),
            "lines": [dict(ln) for ln in lines],
            "status": "1",
            "remark": f"{remark} {marker}".strip(),
        }
        self.depot_bills.append(rec)
        self._apply_depot_bill_stock_effect(rec, +1)
        return {"external_doc_no": bill_no, "erp_head_id": self._seq, "deduped": False}

    def list_depot_bills(self, *, bill_type: str, sub_type: str, number: str = "") -> list[dict[str, Any]]:
        out = [b for b in self.depot_bills if b["type"] == bill_type and b["subType"] == sub_type]
        if number:
            out = [b for b in out if b["number"] == number]
        return [dict(b) for b in out]

    def get_depot_bill_by_number(self, number: str) -> dict[str, Any] | None:
        clean = str(number or "").strip()
        for b in self.depot_bills:
            if b["number"] == clean:
                return dict(b)
        return None

    def set_depot_bill_status(self, head_id: int, status: str) -> dict[str, Any]:
        target = str(status)
        for b in self.depot_bills:
            if int(b["id"]) == int(head_id):
                prev = str(b.get("status", "1"))
                if prev != target:
                    b["status"] = target
                    if prev == "1" and target == "0":
                        self._apply_depot_bill_stock_effect(b, -1)
                    elif prev == "0" and target == "1":
                        self._apply_depot_bill_stock_effect(b, +1)
                return {"code": 200, "data": {"message": "成功"}}
        raise RuntimeError(f"Fake depot bill id={head_id} not found")

    def create_account_bill(
        self,
        *,
        bill_type: str,
        prefix: str,
        organ_id: int | None,
        account_id: int,
        target_account_id: int | None,
        amount: str,
        remark: str,
        marker: str,
        hands_person_id: int | None = None,
        bill_number: str = "",
    ) -> dict[str, Any]:
        self.push_attempts += 1
        if self.fail_next_push_times > 0:
            self.fail_next_push_times -= 1
            raise ConnectionError("模拟华夏 ERP 财务接口瞬时超时（可重试）")
        for b in self.account_bills:
            if b["type"] == bill_type and marker and marker in str(b.get("remark") or ""):
                return {"external_doc_no": b["billNo"], "erp_head_id": b["id"], "deduped": True}
        self._seq += 1
        bill_no = f"{prefix}00000000{self._seq}"
        amt = float(_to_decimal(amount, _ZERO))
        rec = {
            "id": self._seq,
            "type": bill_type,
            "billNo": bill_no,
            "organId": organ_id,
            "handsPersonId": hands_person_id,
            "accountId": account_id,
            "targetAccountId": target_account_id,
            "changeAmount": amt if bill_type == "收款" else -amt,
            "totalPrice": amt if bill_type == "收款" else -amt,
            "billNumber": bill_number,
            "status": "1",
            "remark": f"{remark} {marker}".strip(),
        }
        self.account_bills.append(rec)
        self._apply_account_bill_effect(rec, +1)
        return {"external_doc_no": bill_no, "erp_head_id": self._seq, "deduped": False}

    def list_account_bills(self, *, bill_type: str, bill_no: str = "") -> list[dict[str, Any]]:
        out = [b for b in self.account_bills if (not bill_type or b["type"] == bill_type)]
        if bill_no:
            out = [b for b in out if b["billNo"] == bill_no]
        return [dict(b) for b in out]

    def get_account_bill_by_number(self, bill_no: str) -> dict[str, Any] | None:
        clean = str(bill_no or "").strip()
        for b in self.account_bills:
            if b["billNo"] == clean:
                return dict(b)
        return None

    def set_account_bill_status(self, head_id: int, status: str) -> dict[str, Any]:
        target = str(status)
        for b in self.account_bills:
            if int(b["id"]) == int(head_id):
                prev = str(b.get("status", "1"))
                if prev != target:
                    b["status"] = target
                    if prev == "1" and target == "0":
                        self._apply_account_bill_effect(b, -1)
                    elif prev == "0" and target == "1":
                        self._apply_account_bill_effect(b, +1)
                return {"code": 200, "data": {"message": "成功"}}
        raise RuntimeError(f"Fake account bill id={head_id} not found")


# =====================================================================
# 3. 异构主数据字段转换器（严格脏数据安全净化，零外部技术主键字段）
# =====================================================================
def _ext_warehouse_to_onto(ext_row: Mapping[str, Any]) -> dict[str, Any]:
    ext_id = ext_row.get("id")
    if ext_id is None:
        raise ValueError("外部仓库记录缺少 id")
    return {
        "code": f"WH-{ext_id}",
        "name": str(ext_row.get("name") or f"仓库{ext_id}").strip(),
        "address": str(ext_row.get("address") or "").strip(),
        "is_default": bool(ext_row.get("isDefault", False)),
        "status": "active" if bool(ext_row.get("enabled", True)) else "disabled",
    }


def _ext_product_to_onto(
    ext_row: Mapping[str, Any],
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ext_id = ext_row.get("id")
    if ext_id is None:
        raise ValueError("外部商品记录缺少 id")
    barcode = str(ext_row.get("mBarCode") or ext_row.get("barCode") or ext_id).strip()
    name = str(ext_row.get("name") or f"商品{ext_id}").strip()
    spec_parts = [
        str(ext_row.get(k) or "").strip()
        for k in ("standard", "model", "sku", "color")
        if str(ext_row.get(k) or "").strip()
    ]
    spec = " / ".join(dict.fromkeys(spec_parts))
    unit = str(ext_row.get("unit") or ext_row.get("unitName") or "件").strip() or "件"

    raw_purchase = _to_decimal(ext_row.get("purchaseDecimal"), _ZERO)
    purchase_cost = max(_ZERO, raw_purchase)

    raw_wholesale = _to_decimal(ext_row.get("wholesaleDecimal"), _ZERO)
    raw_commodity = _to_decimal(ext_row.get("commodityDecimal"), _ZERO)
    sale_price = max(_ZERO, raw_wholesale if raw_wholesale > _ZERO else raw_commodity)
    if sale_price <= _ZERO and purchase_cost > _ZERO:
        sale_price = purchase_cost

    raw_low = ext_row.get("lowDecimal")
    low_dec = _to_decimal(raw_low, _ZERO)
    if low_dec <= _ZERO:
        if sale_price > _ZERO:
            fallback = (sale_price * Decimal("0.90")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
            min_price = min(sale_price, max(purchase_cost, fallback)) if purchase_cost <= sale_price else fallback
        else:
            min_price = _ZERO
        if warnings is not None:
            warnings.append(
                {
                    "entity": "Product",
                    "external_id": str(ext_id),
                    "name": name,
                    "reason": "MISSING_LOW_DECIMAL",
                    "original": str(raw_low),
                    "sanitized_min_sale_price": str(min_price),
                }
            )
    else:
        min_price = low_dec
        if sale_price > _ZERO and min_price > sale_price:
            if warnings is not None:
                warnings.append(
                    {
                        "entity": "Product",
                        "external_id": str(ext_id),
                        "name": name,
                        "reason": "LOW_DECIMAL_EXCEEDS_SALE_PRICE",
                        "original_low": str(min_price),
                        "ref_sale_price": str(sale_price),
                        "sanitized_min_sale_price": str(sale_price),
                    }
                )
            min_price = sale_price

    return {
        "barcode": barcode,
        "name": name,
        "spec": spec,
        "unit": unit,
        "ref_sale_price": str(sale_price),
        "min_sale_price": str(min_price),
        "ref_purchase_cost": str(purchase_cost),
        "status": "active" if bool(ext_row.get("enabled", True)) else "disabled",
    }


def _ext_partner_to_onto(ext_row: Mapping[str, Any]) -> dict[str, Any]:
    ext_id = ext_row.get("id")
    if ext_id is None:
        raise ValueError("外部往来单位记录缺少 id")
    raw_type = str(ext_row.get("_partner_type") or ext_row.get("type") or "").strip()
    if raw_type in ("供应商", "supplier"):
        partner_type = "supplier"
    elif raw_type in ("客户", "customer"):
        partner_type = "customer"
    elif raw_type in ("兼营", "both"):
        partner_type = "both"
    else:
        partner_type = "customer"

    phone = str(ext_row.get("telephone") or ext_row.get("phoneNum") or "").strip()
    return {
        "code": f"PRT-{ext_id}",
        "name": str(ext_row.get("supplier") or ext_row.get("name") or f"往来单位{ext_id}").strip(),
        "partner_type": partner_type,
        "contact_name": str(ext_row.get("contacts") or "").strip(),
        "contact_phone": phone,
        "receivable_balance": str(_to_decimal(ext_row.get("allNeedGet"), _ZERO)),
        "payable_balance": str(_to_decimal(ext_row.get("allNeedPay"), _ZERO)),
        "status": "active" if bool(ext_row.get("enabled", True)) else "disabled",
    }


def _onto_partner_to_ext(onto_row: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "name" in onto_row:
        out["supplier"] = onto_row["name"]
    if "contact_name" in onto_row:
        out["contacts"] = onto_row["contact_name"]
    if "contact_phone" in onto_row:
        out["telephone"] = onto_row["contact_phone"]
    return out


def _ext_account_to_onto(
    ext_row: Mapping[str, Any],
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ext_id = ext_row.get("id")
    if ext_id is None:
        raise ValueError("外部结算账户记录缺少 id")
    name = str(ext_row.get("name") or f"账户{ext_id}").strip()
    raw_bal = _to_decimal(ext_row.get("currentAmount"), _ZERO)
    if raw_bal < _ZERO:
        if warnings is not None:
            warnings.append(
                {
                    "entity": "SettlementAccount",
                    "external_id": str(ext_id),
                    "name": name,
                    "reason": "NEGATIVE_EXTERNAL_BALANCE_CLAMPED",
                    "external_balance": str(raw_bal),
                    "synced_balance": "0.00",
                }
            )
        safe_bal = _ZERO
    else:
        safe_bal = raw_bal
    return {
        "account_no": str(ext_row.get("serialNo") or f"ACC-{ext_id}").strip(),
        "name": name,
        "current_balance": str(safe_bal),
        "is_default": bool(ext_row.get("isDefault", False)),
        "status": "active" if bool(ext_row.get("enabled", True)) else "disabled",
    }


# =====================================================================
# 4. 外部实时核查辅助（供 AI-FDE 对账探针与运维诊断调用，不污染纯业务蓝图）
# =====================================================================
def fetch_live_erp_stock(runtime: OntologyRuntime, barcode: str = "") -> dict[str, Any]:
    """实时穿透查询华夏 ERP 分仓库存快照（与同步 100% 同口径）。"""
    client: HuaxiaErpClientProtocol = getattr(runtime, "_huaxia_erp_client")
    depots = client.list_depots()
    q_code = barcode.strip()
    items: list[dict[str, Any]] = []
    for dep in depots:
        dep_id = dep.get("id")
        if dep_id is None:
            continue
        dep_name = str(dep.get("name") or f"仓库{dep_id}")
        rows = client.list_depot_stocks(
            int(dep_id),
            material_param=q_code,
            include_zero=bool(q_code),
        )
        if q_code:
            exact = [r for r in rows if str(r.get("mBarCode") or "").strip() == q_code]
            if exact:
                rows = exact
        for r in rows:
            bcode = str(r.get("mBarCode") or r.get("id") or "").strip()
            pname = str(r.get("name") or "")
            unit = str(r.get("unitName") or r.get("unit") or "件").strip() or "件"
            qty = _to_decimal(r.get("currentStock"), _ZERO)
            raw_cost = _to_decimal(r.get("purchaseDecimal"), _ZERO)
            if raw_cost <= _ZERO:
                raw_cost = _to_decimal(r.get("currentUnitPrice"), _ZERO)
            items.append(
                {
                    "barcode": bcode,
                    "product_name": pname,
                    "warehouse_name": dep_name,
                    "unit": unit,
                    "available_qty": f"{qty:.2f}",
                    "ref_purchase_cost": f"{max(_ZERO, raw_cost):.2f}",
                }
            )
    scope = (
        f"按条码 {q_code} 分仓实时库存（与网页端商品库存同口径）"
        if q_code
        else "全部分仓有货实时库存（与网页端商品库存同口径）"
    )
    return {
        "snapshot_scope": scope,
        "total_records": len(items),
        "items": items[:100],
    }


def fetch_live_erp_balances(runtime: OntologyRuntime) -> dict[str, Any]:
    """实时穿透查询华夏 ERP 结算账户动态余额快照（收付款/转账审核后立即可见变动）。"""
    client: HuaxiaErpClientProtocol = getattr(runtime, "_huaxia_erp_client")
    accts = client.list_accounts()
    total = _ZERO
    rows: list[dict[str, Any]] = []
    for a in accts:
        bal = _to_decimal(a.get("currentAmount"), _ZERO)
        total = (total + bal).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        rows.append(
            {
                "account_no": str(a.get("serialNo") or a.get("id") or ""),
                "account_name": str(a.get("name") or ""),
                "current_balance": f"{bal:.2f}",
                "enabled": bool(a.get("enabled", True)),
            }
        )
    return {
        "account_count": len(rows),
        "total_balance": f"{total:.2f}",
        "accounts": rows,
    }


# =====================================================================
# 5. 一键零孪生同步主数据与分仓库存台账（全部走纯业务动作，零外部字段）
# =====================================================================
def sync_all_master_data(runtime: OntologyRuntime) -> dict[str, Any]:
    """从华夏 ERP 幂等拉取仓库、商品、往来单位、结算账户（动态余额）与分仓库存台账进入领域大脑。"""
    client: HuaxiaErpClientProtocol = getattr(runtime, "_huaxia_erp_client")
    wh_sync: BidirectionalSyncAdapter = getattr(runtime, "_huaxia_warehouse_sync")
    prd_sync: BidirectionalSyncAdapter = getattr(runtime, "_huaxia_product_sync")
    prt_sync: BidirectionalSyncAdapter = getattr(runtime, "_huaxia_partner_sync")
    acc_sync: BidirectionalSyncAdapter = getattr(runtime, "_huaxia_account_sync")
    warnings: list[dict[str, Any]] = getattr(runtime, "_huaxia_sync_warnings")
    warnings.clear()

    # 1) 仓库主数据（MasterDataService.register_warehouse / Warehouse.update_profile）
    depots = client.list_depots()
    wh_rep = wh_sync.sync_from_external(runtime, depots, external_id_field="id")

    # 2) 商品主数据（自动净化缺失/倒挂最低售价）
    materials = client.list_materials()
    prd_rep = prd_sync.sync_from_external(runtime, materials, external_id_field="id")

    # 3) 往来单位主数据（供应商 + 客户合并，脱敏联系电话，Crosswalk + Shadow 防回声）
    partners = client.list_partners()
    prt_rep = prt_sync.sync_from_external(runtime, partners, external_id_field="id")

    # 4) 结算账户主数据（调用 /account/list 实时动态余额，严守 NEGATIVE_ACCOUNT_BALANCE 红线）
    accounts = client.list_accounts()
    acc_rep = acc_sync.sync_from_external(runtime, accounts, external_id_field="id")

    # 5) 分仓库存台账（走纯业务盘点校准动作 MasterDataService.record_stock_count）
    erp_sdk = runtime.osdk(Actor(actor_id="adapter:huaxia_erp", role="admin", unmasked=True))
    known_products = {p.product_id for p in erp_sdk.objects(dom.Product).all()}
    existing_stocks = {
        (st.warehouse_id, st.product_id): _to_decimal(st.available_qty, _ZERO)
        for st in erp_sdk.objects(dom.WarehouseStock).all()
    }
    stocks_synced = 0
    stocks_skipped = 0
    for dep in depots:
        dep_id = dep.get("id")
        if dep_id is None:
            continue
        wh_onto_id = wh_sync.crosswalk.to_ontology_id(str(dep_id), prefix="WH-JSHERP-")
        stock_rows = client.list_depot_stocks(int(dep_id), include_zero=True)
        for srow in stock_rows:
            mat_id = srow.get("id")
            if mat_id is None:
                continue
            prd_onto_id = prd_sync.crosswalk.to_ontology_id(str(mat_id), prefix="PRD-JSHERP-")
            if prd_onto_id not in known_products:
                continue
            raw_qty = _to_decimal(srow.get("currentStock"), _ZERO)
            if raw_qty < _ZERO:
                warnings.append(
                    {
                        "entity": "WarehouseStock",
                        "warehouse_id": wh_onto_id,
                        "product_id": prd_onto_id,
                        "barcode": str(srow.get("mBarCode") or ""),
                        "reason": "NEGATIVE_EXTERNAL_STOCK_CLAMPED",
                        "external_stock": str(raw_qty),
                        "synced_stock": "0.00",
                    }
                )
                safe_qty = _ZERO
            else:
                safe_qty = raw_qty

            prev_qty = existing_stocks.get((wh_onto_id, prd_onto_id))
            if prev_qty is None and safe_qty == _ZERO:
                continue
            if prev_qty is not None and prev_qty == safe_qty:
                stocks_skipped += 1
                continue

            raw_cost = _to_decimal(srow.get("purchaseDecimal"), _ZERO)
            if raw_cost <= _ZERO:
                raw_cost = _to_decimal(srow.get("currentUnitPrice"), _ZERO)
            ref_cost = max(_ZERO, raw_cost)
            erp_sdk.services.invoke(
                dom.MasterDataService,
                "record_stock_count",
                warehouse_id=wh_onto_id,
                product_id=prd_onto_id,
                available_qty=str(safe_qty),
                ref_unit_cost=str(ref_cost),
            )
            stocks_synced += 1

    return {
        "warehouses_synced": wh_rep.pushed_to_brain,
        "warehouses_skipped": wh_rep.skipped_echo_or_unchanged,
        "warehouses_failed": len(wh_rep.failed_rows),
        "products_synced": prd_rep.pushed_to_brain,
        "products_skipped": prd_rep.skipped_echo_or_unchanged,
        "products_failed": len(prd_rep.failed_rows),
        "partners_synced": prt_rep.pushed_to_brain,
        "partners_skipped": prt_rep.skipped_echo_or_unchanged,
        "partners_failed": len(prt_rep.failed_rows),
        "accounts_synced": acc_rep.pushed_to_brain,
        "accounts_skipped": acc_rep.skipped_echo_or_unchanged,
        "accounts_failed": len(acc_rep.failed_rows),
        "stocks_synced": stocks_synced,
        "stocks_skipped": stocks_skipped,
        "warnings": list(warnings),
    }


# =====================================================================
# 6. 波普尔双世界同态对账探针（供 openontology_fde 差分证伪自动发现）
# =====================================================================
_DEPOT_DOC_ACTIVE_STATUSES: dict[str, set[str]] = {
    "PurchaseOrder": {"approved", "partially_received", "completed", "force_closed"},
    "PurchaseStockDoc": {"audited"},
    "SalesOrder": {"approved", "partially_shipped", "completed", "force_closed"},
    "SalesStockDoc": {"audited"},
    "StockTransferDoc": {"audited"},
}


def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """构造面向华夏 ERP 的波普尔双世界同态探针（经 PSM Crosswalk 核验单据、实时库存与资金余额）。"""
    client: HuaxiaErpClientProtocol = getattr(runtime, "_huaxia_erp_client")

    def _snapshot_m0() -> dict[str, Any]:
        snap: dict[str, Any] = {}
        synced_doc_links = runtime.sync_links(
            target="huaxia_erp_sync",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )

        # 1) 独立回读每张已同步业务单据在华夏 ERP 中的物理存在性与审核态 (status == "1")
        active_depot_cnt = 0
        active_account_cnt = 0
        doc_rows_by_type: dict[str, list[dict[str, Any]]] = {}
        for link in synced_doc_links:
            etype = str(link.get("entity_type") or "")
            ext_no = str(link.get("external_id") or "").strip()
            if etype == "Partner":
                continue
            if etype not in _DEPOT_DOC_ACTIVE_STATUSES and etype != "FinanceVoucher":
                continue
            doc_rows_by_type.setdefault(etype, [])
            if not ext_no:
                continue
            if etype == "FinanceVoucher":
                bill = client.get_account_bill_by_number(ext_no)
                if bill is not None and str(bill.get("status", "")) == "1":
                    active_account_cnt += 1
                    doc_rows_by_type[etype].append({"external_id": ext_no})
            else:
                bill = client.get_depot_bill_by_number(ext_no)
                if bill is not None and str(bill.get("status", "")) == "1":
                    active_depot_cnt += 1
                    doc_rows_by_type[etype].append({"external_id": ext_no})
        for etype, rows in doc_rows_by_type.items():
            snap[etype] = rows

        # 2) 独立回读已同步结算账户的华夏 ERP 实时余额合计（与安全截断口径对齐）
        acc_links = runtime.sync_links(
            target="huaxia_accounts",
            entity_type="SettlementAccount",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )
        synced_acc_ext_ids = {str(lk.get("external_id") or "").strip() for lk in acc_links if lk.get("external_id")}
        ext_acc_total = _ZERO
        if synced_acc_ext_ids:
            for a in client.list_accounts():
                if str(a.get("id") or "").strip() in synced_acc_ext_ids:
                    ext_acc_total = (ext_acc_total + max(_ZERO, _to_decimal(a.get("currentAmount"), _ZERO))).quantize(
                        _TWO_DP, rounding=ROUND_HALF_UP
                    )

        # 3) 独立回读已同步仓库 × 商品的华夏 ERP 实时分仓库存合计
        wh_links = runtime.sync_links(
            target="huaxia_warehouses",
            entity_type="Warehouse",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )
        prd_links = runtime.sync_links(
            target="huaxia_products",
            entity_type="Product",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )
        synced_wh_ext_ids = {str(lk.get("external_id") or "").strip() for lk in wh_links if lk.get("external_id")}
        synced_prd_ext_ids = {str(lk.get("external_id") or "").strip() for lk in prd_links if lk.get("external_id")}
        ext_stock_total = _ZERO
        if synced_wh_ext_ids and synced_prd_ext_ids:
            for dep_ext in sorted(synced_wh_ext_ids):
                try:
                    dep_int = int(dep_ext)
                except ValueError:
                    continue
                for srow in client.list_depot_stocks(dep_int, include_zero=True):
                    if str(srow.get("id") or "").strip() in synced_prd_ext_ids:
                        ext_stock_total = (
                            ext_stock_total + max(_ZERO, _to_decimal(srow.get("currentStock"), _ZERO))
                        ).quantize(_TWO_DP, rounding=ROUND_HALF_UP)

        snap["__aggregates__"] = {
            "synced_depot_bills_active": active_depot_cnt,
            "synced_account_bills_active": active_account_cnt,
            "synced_accounts_total_balance": f"{ext_acc_total:.2f}",
            "synced_warehouse_total_stock": f"{ext_stock_total:.2f}",
        }
        return snap

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__huaxia_reconcile__", role="admin", unmasked=True))
        synced_doc_links = rt.sync_links(
            target="huaxia_erp_sync",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )
        ent_cls_map: dict[str, type[Any]] = {
            "PurchaseOrder": dom.PurchaseOrder,
            "PurchaseStockDoc": dom.PurchaseStockDoc,
            "SalesOrder": dom.SalesOrder,
            "SalesStockDoc": dom.SalesStockDoc,
            "StockTransferDoc": dom.StockTransferDoc,
            "FinanceVoucher": dom.FinanceVoucher,
        }
        brain_depot_cnt = 0
        brain_account_cnt = 0
        for link in synced_doc_links:
            etype = str(link.get("entity_type") or "")
            eid = str(link.get("entity_id") or "")
            ecls = ent_cls_map.get(etype)
            if ecls is None or not eid:
                continue
            obj = admin_sdk.objects(ecls).get(eid)
            if obj is None:
                continue
            if etype == "FinanceVoucher":
                if str(getattr(obj, "status", "")) == "audited":
                    brain_account_cnt += 1
            elif str(getattr(obj, "status", "")) in _DEPOT_DOC_ACTIVE_STATUSES.get(etype, set()):
                brain_depot_cnt += 1

        acc_links = rt.sync_links(
            target="huaxia_accounts",
            entity_type="SettlementAccount",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )
        synced_acc_ids = {str(lk.get("entity_id") or "") for lk in acc_links if lk.get("entity_id")}
        brain_acc_total = _ZERO
        for acc_id in sorted(synced_acc_ids):
            acc = admin_sdk.objects(dom.SettlementAccount).get(acc_id)
            if acc is not None:
                brain_acc_total = (brain_acc_total + _to_decimal(acc.current_balance, _ZERO)).quantize(
                    _TWO_DP, rounding=ROUND_HALF_UP
                )

        wh_links = rt.sync_links(
            target="huaxia_warehouses",
            entity_type="Warehouse",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )
        prd_links = rt.sync_links(
            target="huaxia_products",
            entity_type="Product",
            sync_status="SYNCED",
            limit=5000,
            unmasked=True,
        )
        synced_wh_ids = {str(lk.get("entity_id") or "") for lk in wh_links if lk.get("entity_id")}
        synced_prd_ids = {str(lk.get("entity_id") or "") for lk in prd_links if lk.get("entity_id")}
        brain_stock_total = _ZERO
        if synced_wh_ids and synced_prd_ids:
            for st in admin_sdk.objects(dom.WarehouseStock).limit(5000).all():
                if st.warehouse_id in synced_wh_ids and st.product_id in synced_prd_ids:
                    brain_stock_total = (brain_stock_total + _to_decimal(st.available_qty, _ZERO)).quantize(
                        _TWO_DP, rounding=ROUND_HALF_UP
                    )

        return {
            "synced_depot_bills_active": brain_depot_cnt,
            "synced_account_bills_active": brain_account_cnt,
            "synced_accounts_total_balance": f"{brain_acc_total:.2f}",
            "synced_warehouse_total_stock": f"{brain_stock_total:.2f}",
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
    )


# =====================================================================
# 7. 默认运行态人员名录（不污染纯领域模型）
# =====================================================================
def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置全岗位与外部审批主管中文名录。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("林采购", "human:buyer_lin", "ProcurementSpecialist", "role"),
        ("周销售", "human:sales_zhou", "SalesSpecialist", "role"),
        ("赵仓管", "human:warehouse_zhao", "WarehouseKeeper", "role"),
        ("孙会计", "human:finance_sun", "FinanceAccountant", "role"),
        ("陈主管", "human:ops_chen", "OperationsManager", "role"),
        ("王总监", "organ:director_wang", "ApprovalDirectorOrgan", "organ"),
    ]
    for display_name, actor_id, target_name, target_kind in roster:
        if runtime.actors.get(actor_id) is None:
            runtime.actors.register(
                display_name=display_name,
                actor_id=actor_id,
                target_name=target_name,
                target_kind=target_kind,
                by_actor=admin,
            )


# =====================================================================
# 8. 统一企业运行态工厂（供 workbench_harness / openontology_m0 / openontology_fde 加载）
# =====================================================================
def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    jsherp_base_url: str | None = None,
    jsherp_username: str | None = None,
    jsherp_password: str | None = None,
    use_live_http: bool | None = None,
    client: HuaxiaErpClientProtocol | None = None,
    auto_sync_master_data: bool = False,
    sync: bool = False,
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配 OpenOntology v4 × 华夏 ERP（jshERP）企业级运行态（宪法 #6 PSM 透明）。"""
    _load_local_env()
    resolved_db = db_url or brain_db_url

    if client is None:
        if use_live_http is None:
            env_mode = (
                os.environ.get("OO_HUAXIA_ERP_MODE")
                or os.environ.get("OO_JSHERP_MODE")
                or "auto"
            ).strip().lower()
            if env_mode == "fake":
                use_live_http = False
            elif env_mode == "live":
                use_live_http = True
            else:
                probe = HuaxiaErpHttpClient(
                    base_url=jsherp_base_url or os.environ.get("JSHERP_BASE_URL", "http://127.0.0.1:19999/jshERP-boot"),
                    username=jsherp_username or os.environ.get("JSHERP_USER", "jsh"),
                    password=jsherp_password or os.environ.get("JSHERP_PASSWORD", "123456"),
                )
                use_live_http = probe.ping()
                if use_live_http:
                    client = probe
        if client is None:
            if use_live_http:
                client = HuaxiaErpHttpClient(
                    base_url=jsherp_base_url or os.environ.get("JSHERP_BASE_URL", "http://127.0.0.1:19999/jshERP-boot"),
                    username=jsherp_username or os.environ.get("JSHERP_USER", "jsh"),
                    password=jsherp_password or os.environ.get("JSHERP_PASSWORD", "123456"),
                )
            else:
                client = FakeHuaxiaErpClient()

    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_huaxia_erp_state_")) / "adapters.sqlite3"
    state_store = SQLiteAdapterStateStore(state_path)
    idempotency_store = PushIdempotencyStore(state_path)

    rt = OntologyRuntime(dom.huaxia_erp, db_url=resolved_db, auto_dispatch=True)

    # 1) 绑定 5 个内部业务岗位（默认人类工作台收件箱模式，支持通过 autonomous_roles=True 切换自主代理）
    internal_roles = (
        dom.ProcurementSpecialist,
        dom.SalesSpecialist,
        dom.WarehouseKeeper,
        dom.FinanceAccountant,
        dom.OperationsManager,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定外部审批主管收件箱（AgentAdapter 异步终端，对应工作台第 4 张外部收件箱卡片）
    rt.bind(
        dom.ApprovalDirectorOrgan,
        AgentAdapter(handler=None, channel="a2a/approval-mailbox"),
    )

    # 审批主管完成（同意/明确否决）或驳回（reject）后，Post-Commit 自动中继核销回执推进原订单
    def _relay_approval_receipt(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        ops_sdk = rt.osdk(Actor(actor_id="system:approval-relay", role="OperationsManager"))
        for diff in getattr(event, "diff", ()):
            if diff.entity_type == "ApprovalTask" and diff.after.get("status") in ("COMPLETED", "REJECTED"):
                ops_sdk.services.invoke(
                    dom.OperationsService,
                    "apply_approval_receipt",
                    task_id=diff.entity_id,
                )

    rt.on_commit(_relay_approval_receipt)

    # 3) 零孪生主数据防回声双向同步适配器（全部走纯业务建档/更新动作，并绑定至 PSM Sync Channels）
    sync_warnings: list[dict[str, Any]] = []
    erp_actor = Actor(actor_id="adapter:huaxia_erp", role="admin", unmasked=True)

    warehouse_sync = BidirectionalSyncAdapter(
        service_name="huaxia_warehouses",
        id_prefix="WH-JSHERP-",
        ext_to_onto_transform=_ext_warehouse_to_onto,
        onto_to_ext_transform=lambda x: dict(x),
        read_external=lambda ext_id: next((d for d in client.list_depots() if str(d.get("id")) == str(ext_id)), None),
        write_external=lambda ext_id, patch: None,
        create_action="MasterDataService.register_warehouse",
        update_action="Warehouse.update_profile",
        pk_param_name="warehouse_id",
        actor=erp_actor,
        state_store=state_store,
    )
    rt.bind_sync_channel("huaxia_warehouses", warehouse_sync)

    product_sync = BidirectionalSyncAdapter(
        service_name="huaxia_products",
        id_prefix="PRD-JSHERP-",
        ext_to_onto_transform=lambda row: _ext_product_to_onto(row, warnings=sync_warnings),
        onto_to_ext_transform=lambda x: dict(x),
        read_external=lambda ext_id: next((m for m in client.list_materials() if str(m.get("id")) == str(ext_id)), None),
        write_external=lambda ext_id, patch: None,
        create_action="MasterDataService.register_product",
        update_action="Product.update_profile",
        pk_param_name="product_id",
        actor=erp_actor,
        state_store=state_store,
    )
    rt.bind_sync_channel("huaxia_products", product_sync)

    partner_sync = BidirectionalSyncAdapter(
        service_name="huaxia_partners",
        id_prefix="PRT-JSHERP-",
        ext_to_onto_transform=_ext_partner_to_onto,
        onto_to_ext_transform=_onto_partner_to_ext,
        read_external=lambda ext_id: client.get_partner(int(ext_id)),
        write_external=lambda ext_id, ext_patch: client.update_partner_contact(
            int(ext_id),
            contact_name=str(ext_patch.get("contacts") or ""),
            contact_phone=str(ext_patch.get("telephone") or ""),
        ),
        create_action="MasterDataService.register_partner",
        update_action="Partner.update_profile",
        pk_param_name="partner_id",
        actor=erp_actor,
        state_store=state_store,
        sensitive_external_fields=("telephone", "phoneNum"),
    )
    rt.bind_sync_channel("huaxia_partners", partner_sync)

    account_sync = BidirectionalSyncAdapter(
        service_name="huaxia_accounts",
        id_prefix="ACC-JSHERP-",
        ext_to_onto_transform=lambda row: _ext_account_to_onto(row, warnings=sync_warnings),
        onto_to_ext_transform=lambda x: dict(x),
        read_external=lambda ext_id: next((a for a in client.list_accounts() if str(a.get("id")) == str(ext_id)), None),
        write_external=lambda ext_id, patch: None,
        create_action="MasterDataService.register_settlement_account",
        update_action="SettlementAccount.update_profile",
        pk_param_name="account_id",
        actor=erp_actor,
        state_store=state_store,
    )
    rt.bind_sync_channel("huaxia_accounts", account_sync)

    # 4) 实体 ID -> 华夏 ERP 外部整数主键解析器（全部走 PSM Crosswalk，零 PIM external_id 依赖）
    def _resolve_ext_partner_id(partner_onto_id: str) -> int:
        candidates: list[Any] = [
            rt.crosswalk_external_id("huaxia_partners", "Partner", partner_onto_id),
        ]
        try:
            candidates.append(partner_sync.crosswalk.to_external_id(partner_onto_id))
        except KeyError:
            pass
        candidates.append(partner_onto_id)
        for cand in candidates:
            num = _extract_numeric_id(cand, ("PRT-JSHERP-", "SUP-JSHERP-", "CUS-JSHERP-"))
            if num is not None:
                return num
        ent = rt.osdk(erp_actor).objects(dom.Partner).get(partner_onto_id)
        if ent is not None:
            for row in client.list_partners():
                if str(row.get("supplier") or "").strip() == ent.name:
                    return int(row["id"])
        raise RuntimeError(f"无法将往来单位 {partner_onto_id!r} 映射为华夏 ERP 单位 ID")

    def _has_ext_partner_mapping(partner_onto_id: str) -> bool:
        """Pure in-memory check safe inside an active DB SAVEPOINT (never opens a second SQLite connection)."""
        if _extract_numeric_id(partner_onto_id, ("PRT-JSHERP-", "SUP-JSHERP-", "CUS-JSHERP-")) is not None:
            return True
        try:
            partner_sync.crosswalk.to_external_id(partner_onto_id)
            return True
        except KeyError:
            return False

    def _resolve_ext_depot_id(warehouse_onto_id: str) -> int:
        candidates: list[Any] = [
            rt.crosswalk_external_id("huaxia_warehouses", "Warehouse", warehouse_onto_id),
        ]
        try:
            candidates.append(warehouse_sync.crosswalk.to_external_id(warehouse_onto_id))
        except KeyError:
            pass
        candidates.append(warehouse_onto_id)
        for cand in candidates:
            num = _extract_numeric_id(cand, ("WH-JSHERP-",))
            if num is not None:
                return num
        ent = rt.osdk(erp_actor).objects(dom.Warehouse).get(warehouse_onto_id)
        if ent is not None:
            for row in client.list_depots():
                if str(row.get("name") or "").strip() == ent.name:
                    return int(row["id"])
        raise RuntimeError(f"无法将仓库 {warehouse_onto_id!r} 映射为华夏 ERP 仓库 ID")

    def _resolve_ext_account_id(account_onto_id: str) -> int:
        candidates: list[Any] = [
            rt.crosswalk_external_id("huaxia_accounts", "SettlementAccount", account_onto_id),
        ]
        try:
            candidates.append(account_sync.crosswalk.to_external_id(account_onto_id))
        except KeyError:
            pass
        candidates.append(account_onto_id)
        for cand in candidates:
            num = _extract_numeric_id(cand, ("ACC-JSHERP-",))
            if num is not None:
                return num
        ent = rt.osdk(erp_actor).objects(dom.SettlementAccount).get(account_onto_id)
        if ent is not None:
            for row in client.list_accounts():
                if str(row.get("serialNo") or "").strip() == ent.account_no or str(row.get("name") or "").strip() == ent.name:
                    return int(row["id"])
        raise RuntimeError(f"无法将结算账户 {account_onto_id!r} 映射为华夏 ERP 账户 ID")

    def _resolve_default_ext_account_id() -> int:
        accts = client.list_accounts()
        for a in accts:
            if bool(a.get("isDefault")) and a.get("id") is not None:
                return int(a["id"])
        if accts and accts[0].get("id") is not None:
            return int(accts[0]["id"])
        raise RuntimeError("华夏 ERP 中未配置可用结算账户")

    def _resolve_finance_person_id() -> int | None:
        persons = client.list_persons()
        for p in persons:
            if str(p.get("type") or "") == "财务员" and p.get("id") is not None:
                return int(p["id"])
        if persons and persons[0].get("id") is not None:
            return int(persons[0]["id"])
        return None

    # 5) PSM 同步通道操作实现：6 类单据推送、反审核回滚、联系人写回（全部自动由内核回绑 ontology_sync_links）
    def _unaudit_document(
        doc_category: str,
        doc_id: str,
        external_doc_no: str,
        reason: str = "",
        sync_key: str = "",
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        ext_no = str(external_doc_no or "").strip()
        idem_key = (sync_key or idempotency_key or f"unaudit:{doc_category}:{doc_id}:{ext_no}").strip()

        cached = idempotency_store.get(idem_key)
        if cached is not None:
            return cached

        is_account = doc_category == "finance_voucher"
        bill = (
            client.get_account_bill_by_number(ext_no)
            if is_account
            else client.get_depot_bill_by_number(ext_no)
        )
        already_unaudited = False
        not_found_externally = False
        head_id: Any = None
        if bill is None:
            not_found_externally = True
        else:
            head_id = bill.get("id")
            if str(bill.get("status", "")) == "0":
                already_unaudited = True
            else:
                if is_account:
                    client.set_account_bill_status(int(head_id), "0")
                else:
                    client.set_depot_bill_status(int(head_id), "0")

        out_payload = {
            "ok": True,
            "doc_category": doc_category,
            "doc_id": doc_id,
            "external_doc_no": ext_no,
            "erp_head_id": head_id,
            "external_status": "0",
            "already_unaudited": already_unaudited,
            "not_found_externally": not_found_externally,
            "reason": reason,
            "deduped": False,
            "idempotency_key": idem_key,
        }
        idempotency_store.save(
            idem_key,
            doc_category=doc_category,
            doc_id=doc_id,
            external_doc_no=ext_no,
            response=out_payload,
        )
        return out_payload

    def _push_document(
        doc_category: str,
        doc_id: str,
        doc_type: str,
        summary: str,
        total_amount: str,
        detail: dict[str, Any],
        sync_key: str = "",
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        fp = _doc_content_fingerprint(doc_category, doc_type, total_amount, detail)
        base_key = (sync_key or idempotency_key or f"{doc_category}:{doc_id}").strip()
        full_idem_key = f"{base_key}:{fp}"
        marker = f"[OO:{doc_id}:{fp}]"

        # 1) 同版本号幂等命中：直接返回已有外部单号
        cached = idempotency_store.get(full_idem_key)
        if cached is not None:
            return cached

        # 2) 重审复审路径：若 PSM Crosswalk 已记录原 external_doc_no，优先在华夏 ERP 复审原单，绝不建双单
        existing_ext_no = str(detail.get("external_doc_no") or "").strip()
        if existing_ext_no:
            is_account = doc_category == "finance_voucher"
            ext_bill = (
                client.get_account_bill_by_number(existing_ext_no)
                if is_account
                else client.get_depot_bill_by_number(existing_ext_no)
            )
            if ext_bill is not None:
                head_id = ext_bill.get("id")
                cur_status = str(ext_bill.get("status", ""))
                reaudited = False
                if cur_status != "1":
                    if is_account:
                        client.set_account_bill_status(int(head_id), "1")
                    else:
                        client.set_depot_bill_status(int(head_id), "1")
                    reaudited = True
                out_payload = {
                    "ok": True,
                    "doc_category": doc_category,
                    "doc_id": doc_id,
                    "doc_type": doc_type,
                    "external_doc_no": existing_ext_no,
                    "erp_head_id": head_id,
                    "reaudited": reaudited,
                    "deduped": not reaudited,
                    "idempotency_key": full_idem_key,
                }
                idempotency_store.save(
                    full_idem_key,
                    doc_category=doc_category,
                    doc_id=doc_id,
                    external_doc_no=existing_ext_no,
                    response=out_payload,
                )
                return out_payload

        # 3) 首次推送（或外部已被人工删除时回退新建）
        remark = str(detail.get("remark") or summary or "").strip()
        if doc_category == "purchase_order":
            organ_id = _resolve_ext_partner_id(str(detail["supplier_id"]))
            depot_id = _resolve_ext_depot_id(str(detail["warehouse_id"]))
            lines = [{**dict(ln), "depot_id": depot_id} for ln in (detail.get("lines") or [])]
            res = client.create_depot_bill(
                bill_type="其它",
                sub_type="采购订单",
                prefix="CGDD",
                organ_id=organ_id,
                account_id=None,
                total_amount=total_amount,
                lines=lines,
                remark=remark,
                marker=marker,
                deposit=str(detail.get("deposit_amount") or "0.00"),
            )
        elif doc_category == "purchase_stock":
            organ_id = _resolve_ext_partner_id(str(detail["supplier_id"]))
            depot_id = _resolve_ext_depot_id(str(detail["warehouse_id"]))
            account_id = _resolve_default_ext_account_id()
            lines = [{**dict(ln), "depot_id": depot_id} for ln in (detail.get("lines") or [])]
            if doc_type == "purchase_in":
                b_type, s_type, pfx = "入库", "采购", "CGRK"
            else:
                b_type, s_type, pfx = "出库", "采购退货", "CGTH"
            po_note = f"关联采购单:{detail['po_id']}" if detail.get("po_id") else ""
            eff_remark = " ".join(x for x in (remark, po_note) if x)
            res = client.create_depot_bill(
                bill_type=b_type,
                sub_type=s_type,
                prefix=pfx,
                organ_id=organ_id,
                account_id=account_id,
                total_amount=total_amount,
                lines=lines,
                remark=eff_remark,
                marker=marker,
            )
        elif doc_category == "sales_order":
            organ_id = _resolve_ext_partner_id(str(detail["customer_id"]))
            depot_id = _resolve_ext_depot_id(str(detail["warehouse_id"]))
            lines = [{**dict(ln), "depot_id": depot_id} for ln in (detail.get("lines") or [])]
            res = client.create_depot_bill(
                bill_type="其它",
                sub_type="销售订单",
                prefix="XSDD",
                organ_id=organ_id,
                account_id=None,
                total_amount=total_amount,
                lines=lines,
                remark=remark,
                marker=marker,
            )
        elif doc_category == "sales_stock":
            organ_id = _resolve_ext_partner_id(str(detail["customer_id"]))
            depot_id = _resolve_ext_depot_id(str(detail["warehouse_id"]))
            account_id = _resolve_default_ext_account_id()
            if doc_type == "sales_out":
                b_type, s_type, pfx = "出库", "销售", "XSCK"
            else:
                b_type, s_type, pfx = "入库", "销售退货", "XSTH"
            so_note = f"关联销售单:{detail['so_id']}" if detail.get("so_id") else ""
            eff_remark = " ".join(x for x in (remark, so_note) if x)

            actual_total = _to_decimal(total_amount, _ZERO)
            special_approved = bool(detail.get("special_price_approved"))
            approval_comment = str(detail.get("approval_comment") or "").strip()

            lines = []
            gross_total = _ZERO
            any_lifted = False
            for raw_ln in (detail.get("lines") or []):
                ln_copy = {**dict(raw_ln), "depot_id": depot_id}
                qty_dec = _to_decimal(ln_copy.get("qty"), _ZERO)
                actual_price = _to_decimal(ln_copy.get("unit_price"), _ZERO)
                reported_price = actual_price
                if doc_type == "sales_out" and special_approved:
                    bcode = str(ln_copy.get("barcode") or "").strip()
                    mat = client.get_material_by_barcode(bcode) if bcode else None
                    low_raw = (mat or {}).get("lowDecimal")
                    if low_raw is not None:
                        low_dec = _to_decimal(low_raw, _ZERO)
                        if low_dec > _ZERO and actual_price < low_dec:
                            reported_price = low_dec
                            any_lifted = True
                            orig_ln_rem = str(ln_copy.get("remark") or "").strip()
                            ln_copy["remark"] = f"{orig_ln_rem} 特批实价 {actual_price:.2f} 元".strip()
                reported_amt = (qty_dec * reported_price).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
                ln_copy["unit_price"] = f"{reported_price:.2f}"
                ln_copy["line_amount"] = f"{reported_amt:.2f}"
                gross_total = (gross_total + reported_amt).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
                lines.append(ln_copy)

            if any_lifted and gross_total > actual_total:
                disc_money = (gross_total - actual_total).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
                disc_rate = (disc_money * Decimal("100") / gross_total).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
                bill_total_str = f"{gross_total:.2f}"
                disc_rate_str = f"{disc_rate:.2f}"
                disc_money_str = f"{disc_money:.2f}"
                disc_last_str = f"{actual_total:.2f}"
                comment_part = f"，审批意见：{approval_comment}" if approval_comment else ""
                special_note = f"【破价特批折让 {disc_money:.2f} 元，特批实成交 {actual_total:.2f} 元{comment_part}】"
                eff_remark = f"{eff_remark} {special_note}".strip()
            else:
                bill_total_str = f"{actual_total:.2f}"
                disc_rate_str = "0.00"
                disc_money_str = "0.00"
                disc_last_str = f"{actual_total:.2f}"

            res = client.create_depot_bill(
                bill_type=b_type,
                sub_type=s_type,
                prefix=pfx,
                organ_id=organ_id,
                account_id=account_id,
                total_amount=bill_total_str,
                lines=lines,
                remark=eff_remark,
                marker=marker,
                discount_rate=disc_rate_str,
                discount_money=disc_money_str,
                discount_last_money=disc_last_str,
            )
        elif doc_category == "stock_transfer":
            from_depot = _resolve_ext_depot_id(str(detail["from_warehouse_id"]))
            to_depot = _resolve_ext_depot_id(str(detail["to_warehouse_id"]))
            product_id = str(detail["product_id"])
            prod = rt.osdk(erp_actor).objects(dom.Product).get(product_id)
            if prod is None:
                raise RuntimeError(f"调拨商品 {product_id!r} 不存在")
            qty_dec = _to_decimal(detail.get("qty"), _ZERO)
            unit_price = _to_decimal(prod.ref_purchase_cost, _ZERO)
            line_amt = (qty_dec * unit_price).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
            res = client.create_depot_bill(
                bill_type="出库",
                sub_type="调拨",
                prefix="DBCK",
                organ_id=None,
                account_id=None,
                total_amount=f"{line_amt:.2f}",
                lines=[
                    {
                        "barcode": prod.barcode,
                        "product_name": prod.name,
                        "unit": prod.unit,
                        "depot_id": from_depot,
                        "another_depot_id": to_depot,
                        "qty": f"{qty_dec:.2f}",
                        "unit_price": f"{unit_price:.2f}",
                        "line_amount": f"{line_amt:.2f}",
                        "remark": remark,
                    }
                ],
                remark=remark or summary,
                marker=marker,
            )
        elif doc_category == "finance_voucher":
            acc_id = _resolve_ext_account_id(str(detail["account_id"]))
            hands_pid = _resolve_finance_person_id()
            if doc_type == "customer_receipt":
                organ_id = _resolve_ext_partner_id(str(detail["partner_id"]))
                res = client.create_account_bill(
                    bill_type="收款",
                    prefix="SK",
                    organ_id=organ_id,
                    account_id=acc_id,
                    target_account_id=None,
                    amount=total_amount,
                    remark=remark or summary,
                    marker=marker,
                    hands_person_id=hands_pid,
                )
            elif doc_type == "supplier_payment":
                organ_id = _resolve_ext_partner_id(str(detail["partner_id"]))
                res = client.create_account_bill(
                    bill_type="付款",
                    prefix="FK",
                    organ_id=organ_id,
                    account_id=acc_id,
                    target_account_id=None,
                    amount=total_amount,
                    remark=remark or summary,
                    marker=marker,
                    hands_person_id=hands_pid,
                )
            elif doc_type == "internal_transfer":
                target_acc_id = _resolve_ext_account_id(str(detail["target_account_id"]))
                res = client.create_account_bill(
                    bill_type="转账",
                    prefix="ZZ",
                    organ_id=None,
                    account_id=acc_id,
                    target_account_id=target_acc_id,
                    amount=total_amount,
                    remark=remark or summary,
                    marker=marker,
                    hands_person_id=hands_pid,
                )
            else:
                raise RuntimeError(f"不支持的财务单据类型: {doc_type!r}")
        else:
            raise RuntimeError(f"不支持的外部单据类别: {doc_category!r}")

        ext_doc_no = str(res.get("external_doc_no") or "")
        out_payload = {
            "ok": True,
            "doc_category": doc_category,
            "doc_id": doc_id,
            "doc_type": doc_type,
            "external_doc_no": ext_doc_no,
            "erp_head_id": res.get("erp_head_id"),
            "deduped": bool(res.get("deduped", False)),
            "idempotency_key": full_idem_key,
        }
        if ext_doc_no:
            idempotency_store.save(
                full_idem_key,
                doc_category=doc_category,
                doc_id=doc_id,
                external_doc_no=ext_doc_no,
                response=out_payload,
            )
        return out_payload

    def _update_partner_contact(
        partner_id: str,
        contact_name: str,
        contact_phone: str = "",
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        del idempotency_key
        ext_id = _resolve_ext_partner_id(partner_id)
        client.update_partner_contact(
            ext_id,
            contact_name=contact_name,
            contact_phone=contact_phone,
        )
        refreshed = client.get_partner(ext_id)
        if refreshed is not None:
            partner_sync._update_shadow(partner_id, _ext_partner_to_onto(refreshed))
        return {
            "ok": True,
            "partner_id": partner_id,
            "external_id": str(ext_id),
            "contact_name": contact_name,
        }

    erp_sync_adapter = ServiceAdapter(
        {
            "push_document": _push_document,
            "unaudit_document": _unaudit_document,
            "update_partner_contact": _update_partner_contact,
        },
        retryable_exceptions=(ConnectionError, TimeoutError),
    )
    rt.bind_sync_channel("huaxia_erp_sync", erp_sync_adapter)

    # 6) 13 条声明式 PSM 事务同步规则（全部在 SAVEPOINT 内求值，零 PIM 污染）
    def _serialize_lines(ctx: SyncContext, lines: list[Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for ln in lines:
            prod = ctx.read_tx.require(dom.Product, ln.product_id)
            out.append(
                {
                    "product_id": ln.product_id,
                    "barcode": prod.barcode,
                    "product_name": prod.name,
                    "unit": prod.unit,
                    "qty": _fmt_2dp(ln.qty),
                    "unit_price": _fmt_2dp(ln.unit_price),
                    "line_amount": _fmt_2dp(ln.line_amount),
                    "remark": str(getattr(ln, "remark", "") or ""),
                }
            )
        return out

    def _extract_doc_no(res: Any) -> str | None:
        if isinstance(res, Mapping):
            v = str(res.get("external_doc_no") or "").strip()
            return v or None
        return None

    # 6.1 采购订单：正向推送 + 反审核回滚
    def _build_po_push(ctx: SyncContext) -> dict[str, Any]:
        po = ctx.read_tx.require(dom.PurchaseOrder, ctx.entity_id)
        lines = ctx.read_tx.query(dom.PurchaseOrderLine, po_id=ctx.entity_id)
        return {
            "doc_category": "purchase_order",
            "doc_id": ctx.entity_id,
            "doc_type": "purchase_order",
            "summary": f"采购订单 {ctx.entity_id}（金额 {_fmt_2dp(po.total_amount)} 元）",
            "total_amount": _fmt_2dp(po.total_amount),
            "detail": {
                "supplier_id": po.supplier_id,
                "warehouse_id": po.warehouse_id,
                "deposit_amount": _fmt_2dp(po.deposit_amount),
                "source_sales_order_id": po.source_sales_order_id or "",
                "remark": po.remark,
                "lines": _serialize_lines(ctx, lines),
                "external_doc_no": ctx.external_id or "",
            },
            "sync_key": f"push:purchase_order:{ctx.entity_id}:r{ctx.sync_revision}",
        }

    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_purchase_order",
            entity=dom.PurchaseOrder,
            on_transition=(("draft", "pending_approval"), ("approved",)),
            target="huaxia_erp_sync",
            operation="push_document",
            build_payload=_build_po_push,
            extract_external_id=_extract_doc_no,
            dead_letter_role="OperationsManager",
            description="采购订单审核生效后自动幂等推送至华夏 ERP（CGDD）",
        )
    )
    rt.bind_sync_rule(
        SyncRule(
            rule_id="unaudit_purchase_order",
            entity=dom.PurchaseOrder,
            on_transition=(("approved",), ("draft",)),
            when=lambda ctx: bool(ctx.external_id),
            target="huaxia_erp_sync",
            operation="unaudit_document",
            build_payload=lambda ctx: {
                "doc_category": "purchase_order",
                "doc_id": ctx.entity_id,
                "external_doc_no": ctx.external_id or "",
                "reason": "业务反审核采购订单",
                "sync_key": f"unaudit:purchase_order:{ctx.entity_id}:r{ctx.sync_revision}",
            },
            on_acknowledged="mark_unsynced",
            dead_letter_role="OperationsManager",
            description="采购订单反审核退回草稿时同步在华夏 ERP 反审原单",
        )
    )

    # 6.2 采购出入库单：正向推送 + 反审核回滚
    def _build_pstock_push(ctx: SyncContext) -> dict[str, Any]:
        doc = ctx.read_tx.require(dom.PurchaseStockDoc, ctx.entity_id)
        lines = ctx.read_tx.query(dom.PurchaseStockLine, purchase_doc_id=ctx.entity_id)
        return {
            "doc_category": "purchase_stock",
            "doc_id": ctx.entity_id,
            "doc_type": str(doc.purchase_doc_type),
            "summary": f"{'采购入库单' if doc.purchase_doc_type == 'purchase_in' else '采购退货单'} {ctx.entity_id}",
            "total_amount": _fmt_2dp(doc.total_amount),
            "detail": {
                "supplier_id": doc.supplier_id,
                "warehouse_id": doc.warehouse_id,
                "po_id": doc.po_id or "",
                "remark": doc.remark,
                "lines": _serialize_lines(ctx, lines),
                "external_doc_no": ctx.external_id or "",
            },
            "sync_key": f"push:purchase_stock:{ctx.entity_id}:r{ctx.sync_revision}",
        }

    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_purchase_stock",
            entity=dom.PurchaseStockDoc,
            on_transition=(("draft",), ("audited",)),
            target="huaxia_erp_sync",
            operation="push_document",
            build_payload=_build_pstock_push,
            extract_external_id=_extract_doc_no,
            dead_letter_role="OperationsManager",
            description="采购入库/退货单审核后自动幂等推送至华夏 ERP（CGRK/CGTH）",
        )
    )
    rt.bind_sync_rule(
        SyncRule(
            rule_id="unaudit_purchase_stock",
            entity=dom.PurchaseStockDoc,
            on_transition=(("audited",), ("draft",)),
            when=lambda ctx: bool(ctx.external_id),
            target="huaxia_erp_sync",
            operation="unaudit_document",
            build_payload=lambda ctx: {
                "doc_category": "purchase_stock",
                "doc_id": ctx.entity_id,
                "external_doc_no": ctx.external_id or "",
                "reason": "业务反审核采购出入库单",
                "sync_key": f"unaudit:purchase_stock:{ctx.entity_id}:r{ctx.sync_revision}",
            },
            on_acknowledged="mark_unsynced",
            dead_letter_role="OperationsManager",
            description="采购出入库单反审核时同步在华夏 ERP 反审原单",
        )
    )

    # 6.3 销售订单：正向推送 + 反审核回滚
    def _build_so_push(ctx: SyncContext) -> dict[str, Any]:
        so = ctx.read_tx.require(dom.SalesOrder, ctx.entity_id)
        lines = ctx.read_tx.query(dom.SalesOrderLine, so_id=ctx.entity_id)
        return {
            "doc_category": "sales_order",
            "doc_id": ctx.entity_id,
            "doc_type": "sales_order",
            "summary": f"销售订单 {ctx.entity_id}（金额 {_fmt_2dp(so.total_amount)} 元）",
            "total_amount": _fmt_2dp(so.total_amount),
            "detail": {
                "customer_id": so.customer_id,
                "warehouse_id": so.warehouse_id,
                "remark": so.remark,
                "lines": _serialize_lines(ctx, lines),
                "external_doc_no": ctx.external_id or "",
            },
            "sync_key": f"push:sales_order:{ctx.entity_id}:r{ctx.sync_revision}",
        }

    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_sales_order",
            entity=dom.SalesOrder,
            on_transition=(("draft", "pending_approval"), ("approved",)),
            target="huaxia_erp_sync",
            operation="push_document",
            build_payload=_build_so_push,
            extract_external_id=_extract_doc_no,
            dead_letter_role="OperationsManager",
            description="销售订单审核/特批生效后自动幂等推送至华夏 ERP（XSDD）",
        )
    )
    rt.bind_sync_rule(
        SyncRule(
            rule_id="unaudit_sales_order",
            entity=dom.SalesOrder,
            on_transition=(("approved",), ("draft",)),
            when=lambda ctx: bool(ctx.external_id),
            target="huaxia_erp_sync",
            operation="unaudit_document",
            build_payload=lambda ctx: {
                "doc_category": "sales_order",
                "doc_id": ctx.entity_id,
                "external_doc_no": ctx.external_id or "",
                "reason": "业务反审核销售订单",
                "sync_key": f"unaudit:sales_order:{ctx.entity_id}:r{ctx.sync_revision}",
            },
            on_acknowledged="mark_unsynced",
            dead_letter_role="OperationsManager",
            description="销售订单反审核退回草稿时同步在华夏 ERP 反审原单",
        )
    )

    # 6.4 销售出入库单：正向推送（自动识别破价特批整单折让）+ 反审核回滚
    def _build_sstock_push(ctx: SyncContext) -> dict[str, Any]:
        doc = ctx.read_tx.require(dom.SalesStockDoc, ctx.entity_id)
        lines = ctx.read_tx.query(dom.SalesStockLine, sales_doc_id=ctx.entity_id)
        so = ctx.read_tx.get(dom.SalesOrder, doc.so_id) if doc.so_id else None
        special_approved = bool(so is not None and so.special_price_approved)
        approval_comment = str(so.approval_comment or "") if so is not None else ""
        return {
            "doc_category": "sales_stock",
            "doc_id": ctx.entity_id,
            "doc_type": str(doc.sales_doc_type),
            "summary": f"{'销售出库单' if doc.sales_doc_type == 'sales_out' else '销售退货单'} {ctx.entity_id}",
            "total_amount": _fmt_2dp(doc.total_amount),
            "detail": {
                "customer_id": doc.customer_id,
                "warehouse_id": doc.warehouse_id,
                "so_id": doc.so_id or "",
                "remark": doc.remark,
                "special_price_approved": special_approved,
                "approval_comment": approval_comment,
                "lines": _serialize_lines(ctx, lines),
                "external_doc_no": ctx.external_id or "",
            },
            "sync_key": f"push:sales_stock:{ctx.entity_id}:r{ctx.sync_revision}",
        }

    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_sales_stock",
            entity=dom.SalesStockDoc,
            on_transition=(("draft",), ("audited",)),
            target="huaxia_erp_sync",
            operation="push_document",
            build_payload=_build_sstock_push,
            extract_external_id=_extract_doc_no,
            dead_letter_role="OperationsManager",
            description="销售出库/退货单审核后自动幂等推送至华夏 ERP（XSCK/XSTH，支持破价特批折让）",
        )
    )
    rt.bind_sync_rule(
        SyncRule(
            rule_id="unaudit_sales_stock",
            entity=dom.SalesStockDoc,
            on_transition=(("audited",), ("draft",)),
            when=lambda ctx: bool(ctx.external_id),
            target="huaxia_erp_sync",
            operation="unaudit_document",
            build_payload=lambda ctx: {
                "doc_category": "sales_stock",
                "doc_id": ctx.entity_id,
                "external_doc_no": ctx.external_id or "",
                "reason": "业务反审核销售出入库单",
                "sync_key": f"unaudit:sales_stock:{ctx.entity_id}:r{ctx.sync_revision}",
            },
            on_acknowledged="mark_unsynced",
            dead_letter_role="OperationsManager",
            description="销售出入库单反审核时同步在华夏 ERP 反审原单",
        )
    )

    # 6.5 仓间调拨单：正向推送 + 反审核回滚
    def _build_transfer_push(ctx: SyncContext) -> dict[str, Any]:
        trf = ctx.read_tx.require(dom.StockTransferDoc, ctx.entity_id)
        prod = ctx.read_tx.require(dom.Product, trf.product_id)
        qty_dec = _to_decimal(trf.qty, _ZERO)
        amt = (qty_dec * _to_decimal(prod.ref_purchase_cost, _ZERO)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        return {
            "doc_category": "stock_transfer",
            "doc_id": ctx.entity_id,
            "doc_type": "stock_transfer",
            "summary": f"仓间调拨单 {ctx.entity_id}（数量 {qty_dec:.2f}）",
            "total_amount": f"{amt:.2f}",
            "detail": {
                "from_warehouse_id": trf.from_warehouse_id,
                "to_warehouse_id": trf.to_warehouse_id,
                "product_id": trf.product_id,
                "qty": f"{qty_dec:.2f}",
                "remark": trf.remark,
                "external_doc_no": ctx.external_id or "",
            },
            "sync_key": f"push:stock_transfer:{ctx.entity_id}:r{ctx.sync_revision}",
        }

    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_stock_transfer",
            entity=dom.StockTransferDoc,
            on_transition=(("draft",), ("audited",)),
            target="huaxia_erp_sync",
            operation="push_document",
            build_payload=_build_transfer_push,
            extract_external_id=_extract_doc_no,
            dead_letter_role="OperationsManager",
            description="仓间调拨单审核后自动幂等推送至华夏 ERP（DBCK）",
        )
    )
    rt.bind_sync_rule(
        SyncRule(
            rule_id="unaudit_stock_transfer",
            entity=dom.StockTransferDoc,
            on_transition=(("audited",), ("draft",)),
            when=lambda ctx: bool(ctx.external_id),
            target="huaxia_erp_sync",
            operation="unaudit_document",
            build_payload=lambda ctx: {
                "doc_category": "stock_transfer",
                "doc_id": ctx.entity_id,
                "external_doc_no": ctx.external_id or "",
                "reason": "业务反审核仓间调拨单",
                "sync_key": f"unaudit:stock_transfer:{ctx.entity_id}:r{ctx.sync_revision}",
            },
            on_acknowledged="mark_unsynced",
            dead_letter_role="OperationsManager",
            description="仓间调拨单反审核时同步在华夏 ERP 反审原单",
        )
    )

    # 6.6 财务收付款与账户内部转账单：正向推送 + 反审核回滚
    def _build_finance_push(ctx: SyncContext) -> dict[str, Any]:
        v = ctx.read_tx.require(dom.FinanceVoucher, ctx.entity_id)
        type_cn = {
            "customer_receipt": "客户收款单",
            "supplier_payment": "供应商付款单",
            "internal_transfer": "账户内部转账单",
        }.get(str(v.voucher_type), "财务单据")
        return {
            "doc_category": "finance_voucher",
            "doc_id": ctx.entity_id,
            "doc_type": str(v.voucher_type),
            "summary": f"{type_cn} {ctx.entity_id}（金额 {_fmt_2dp(v.amount)} 元）",
            "total_amount": _fmt_2dp(v.amount),
            "detail": {
                "partner_id": v.partner_id or "",
                "account_id": v.account_id,
                "target_account_id": v.target_account_id or "",
                "related_sales_doc_id": v.related_sales_doc_id or "",
                "related_purchase_doc_id": v.related_purchase_doc_id or "",
                "remark": v.remark,
                "external_doc_no": ctx.external_id or "",
            },
            "sync_key": f"push:finance_voucher:{ctx.entity_id}:r{ctx.sync_revision}",
        }

    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_finance_voucher",
            entity=dom.FinanceVoucher,
            on_transition=(("draft",), ("audited",)),
            target="huaxia_erp_sync",
            operation="push_document",
            build_payload=_build_finance_push,
            extract_external_id=_extract_doc_no,
            dead_letter_role="OperationsManager",
            description="财务收付款/转账单审核后自动幂等推送至华夏 ERP（SK/FK/ZZ）",
        )
    )
    rt.bind_sync_rule(
        SyncRule(
            rule_id="unaudit_finance_voucher",
            entity=dom.FinanceVoucher,
            on_transition=(("audited",), ("draft",)),
            when=lambda ctx: bool(ctx.external_id),
            target="huaxia_erp_sync",
            operation="unaudit_document",
            build_payload=lambda ctx: {
                "doc_category": "finance_voucher",
                "doc_id": ctx.entity_id,
                "external_doc_no": ctx.external_id or "",
                "reason": "业务反审核财务单据",
                "sync_key": f"unaudit:finance_voucher:{ctx.entity_id}:r{ctx.sync_revision}",
            },
            on_acknowledged="mark_unsynced",
            dead_letter_role="OperationsManager",
            description="财务单据反审核时同步在华夏 ERP 反审原单",
        )
    )

    # 6.7 往来单位联系人变更双向写回华夏 ERP（跳过适配器自身上行写入，杜绝回声）
    def _build_partner_contact_push(ctx: SyncContext) -> dict[str, Any] | None:
        if not _has_ext_partner_mapping(ctx.entity_id):
            return None
        return {
            "partner_id": ctx.entity_id,
            "contact_name": str(ctx.after.get("contact_name") or ""),
            "contact_phone": str(ctx.after.get("contact_phone") or ""),
        }

    rt.bind_sync_rule(
        SyncRule(
            rule_id="sync_partner_contact",
            entity=dom.Partner,
            on_update=True,
            when=lambda ctx: (
                ctx.actor.actor_id != "adapter:huaxia_erp"
                and (
                    ctx.before.get("contact_name") != ctx.after.get("contact_name")
                    or ctx.before.get("contact_phone") != ctx.after.get("contact_phone")
                )
            ),
            target="huaxia_erp_sync",
            operation="update_partner_contact",
            build_payload=_build_partner_contact_push,
            extract_external_id=lambda res: str((res or {}).get("external_id") or "") or None,
            dead_letter_role="OperationsManager",
            description="业务人员维护往来单位联系人/电话后自动双向写回华夏 ERP",
        )
    )

    register_default_actors(rt)
    setattr(rt, "_huaxia_erp_client", client)
    setattr(rt, "_huaxia_warehouse_sync", warehouse_sync)
    setattr(rt, "_huaxia_product_sync", product_sync)
    setattr(rt, "_huaxia_partner_sync", partner_sync)
    setattr(rt, "_huaxia_account_sync", account_sync)
    setattr(rt, "_huaxia_erp_sync_adapter", erp_sync_adapter)
    setattr(rt, "_huaxia_sync_warnings", sync_warnings)
    setattr(rt, "_huaxia_idempotency_store", idempotency_store)
    setattr(rt, "_is_live_huaxia_erp", isinstance(client, HuaxiaErpHttpClient))

    if auto_sync_master_data or sync:
        sync_all_master_data(rt)
    return rt


def build_offline_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    auto_sync_master_data: bool | None = None,
) -> OntologyRuntime:
    """零外网隔离运行态工厂（供离线单测、FDE 推送证伪与波普尔差分证伪使用）。

    默认在空白库（如 ``:memory:``）自动同步离线的模拟主数据，在已有数据的持久化库上保持只读不覆盖。
    """
    resolved_db = db_url or brain_db_url
    rt = build_runtime(
        brain_db_url=brain_db_url,
        db_url=db_url,
        adapter_state_dir=adapter_state_dir,
        use_live_http=False,
        client=FakeHuaxiaErpClient(),
        auto_sync_master_data=False,
    )
    should_sync = auto_sync_master_data
    if should_sync is None:
        if ":memory:" in resolved_db:
            should_sync = True
        else:
            existing_wh = rt.osdk(Actor(actor_id="__probe__", role="admin")).objects(dom.Warehouse).limit(1).all()
            should_sync = len(existing_wh) == 0
    if should_sync:
        sync_all_master_data(rt)
    return rt
