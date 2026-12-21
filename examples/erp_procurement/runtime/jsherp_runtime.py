"""华夏 ERP（jshERP）实时 HTTP 运行态装配（FDE 外周层）。

将纯 PIM 领域大脑（``examples.erp_procurement.domain.procurement_domain``）真实对接至
本机 Docker 运行中的华夏 ERP（默认 ``http://127.0.0.1:19999/jshERP-boot``，Web UI ``http://127.0.0.1:18080``）：

1. **主数据双向防回声同步（``BidirectionalSyncAdapter``）**：
   - 上行：一键拉取华夏 ERP 真实供应商、仓库、商品主数据进入大脑；
   - 下行：大脑内经 ``Supplier.update_contact`` 治理修改后，经 ``ServiceOutbox`` 自动 ``PUT /supplier/update``
     写回华夏 ERP，并同步刷新影子指纹确保二次拉取 0 回声。
2. **采购单异步落单（``ServiceOutbox`` + ``ServiceAdapter``）**：
   - 大脑内批准采购单并确认 ``PurchaseOrder.push_to_erp`` 后，Post-Commit 自动调华夏 ERP
     ``/sequence/buildNumber`` + ``/depotHead/addDepotHeadAndDetail`` 生成真实采购订单（``CGDD...``），
     再经受控 OSDK 动作 ``PurchaseOrder.record_erp_sync`` 回写正式 ERP 单号。
3. **只读实时穿透（``readonly=True``）**：
   - 零副作用直查华夏 ERP 实时商品库存与资金结算账户余额。
4. **沙盘外写熔断（``mode="sandbox"``）**：
   - 沙盘演练审批与推单 100% 拦截外部写请求，绝不向真实华夏 ERP 写入测试单据。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Protocol

from openontology import Actor
from openontology.runtime import (
    BidirectionalSyncAdapter,
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    RoleRunner,
    SQLiteAdapterStateStore,
    ServiceAdapter,
)

from examples.erp_procurement.domain import procurement_domain as dom


# =====================================================================
# 1. 华夏 ERP HTTP 客户端（零外部依赖，自动绕过本机代理直连 localhost）
# =====================================================================
class ErpClientProtocol(Protocol):
    def list_suppliers(self) -> list[dict[str, Any]]: ...
    def get_supplier(self, ext_id: int) -> dict[str, Any] | None: ...
    def update_supplier_contact(self, ext_id: int, *, contact_name: str, description: str) -> dict[str, Any]: ...
    def list_depots(self) -> list[dict[str, Any]]: ...
    def list_materials(self) -> list[dict[str, Any]]: ...
    def get_material_by_barcode(self, barcode: str) -> dict[str, Any] | None: ...
    def list_accounts(self) -> list[dict[str, Any]]: ...
    def create_purchase_order(
        self,
        *,
        organ_id: int,
        depot_id: int,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str,
        po_id: str,
    ) -> dict[str, Any]: ...
    def list_purchase_orders(self, number: str = "") -> list[dict[str, Any]]: ...


def _po_content_fingerprint(
    organ_id: int,
    depot_id: int,
    total_amount: str,
    lines: list[dict[str, Any]],
) -> str:
    """Compute a deterministic 8-char content fingerprint to prevent cross-DB PO ID collision misbinding."""
    canon_lines = sorted(
        (
            str(ln.get("barcode") or ln.get("sku_id") or ""),
            f"{Decimal(str(ln.get('qty', '0'))):.2f}",
            f"{Decimal(str(ln.get('unit_price', '0'))):.2f}",
            f"{Decimal(str(ln.get('line_amount', '0'))):.2f}",
        )
        for ln in lines
    )
    raw = json.dumps(
        {
            "organ_id": int(organ_id),
            "depot_id": int(depot_id),
            "total": f"{Decimal(str(total_amount)):.2f}",
            "lines": canon_lines,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _fmt_2dp(val: Any) -> str:
    try:
        return f"{Decimal(str(val if val is not None else '0')):.2f}"
    except Exception:
        return "0.00"


class JshErpHttpClient:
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

    def _raw_request(self, method: str, url: str, body: Any = None) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._token:
            headers["X-Access-Token"] = self._token
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with self._opener.open(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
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
            raise RuntimeError(f"jshERP login failed: {out}")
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

    def list_suppliers(self) -> list[dict[str, Any]]:
        out = self.call(
            "GET",
            "/supplier/list",
            params={
                "currentPage": 1,
                "pageSize": 200,
                "search": json.dumps({"type": "供应商"}, ensure_ascii=False),
            },
        )
        rows = (out.get("data") or {}).get("rows") or []
        return [r for r in rows if isinstance(r, dict) and str(r.get("deleteFlag", "0")) == "0"]

    def get_supplier(self, ext_id: int) -> dict[str, Any] | None:
        for row in self.list_suppliers():
            if int(row.get("id", -1)) == int(ext_id):
                return row
        return None

    def update_supplier_contact(self, ext_id: int, *, contact_name: str, description: str) -> dict[str, Any]:
        cur = self.get_supplier(ext_id)
        if cur is None:
            raise RuntimeError(f"jshERP supplier id={ext_id} not found")
        payload = dict(cur)
        payload["contacts"] = contact_name
        payload["description"] = description
        out = self.call("PUT", "/supplier/update", body=payload)
        if int(out.get("code", 0)) != 200:
            raise RuntimeError(f"jshERP supplier update failed: {out}")
        return out

    def list_depots(self) -> list[dict[str, Any]]:
        out = self.call("GET", "/depot/getAllList")
        rows = out.get("data") or []
        return [r for r in rows if isinstance(r, dict)]

    def list_materials(self) -> list[dict[str, Any]]:
        out = self.call(
            "GET",
            "/material/list",
            params={"currentPage": 1, "pageSize": 200, "search": "{}"},
        )
        rows = (out.get("data") or {}).get("rows") or []
        return [r for r in rows if isinstance(r, dict)]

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

    def list_accounts(self) -> list[dict[str, Any]]:
        out = self.call("GET", "/account/getAccount")
        data = out.get("data") or {}
        rows = data.get("accountList") if isinstance(data, dict) else []
        return [r for r in (rows or []) if isinstance(r, dict)]

    def create_purchase_order(
        self,
        *,
        organ_id: int,
        depot_id: int,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str,
        po_id: str,
    ) -> dict[str, Any]:
        # 带内容指纹的严格幂等去重：绝不静默错绑旧库遗留的同名不同内容单据
        fp = _po_content_fingerprint(organ_id, depot_id, total_amount, lines)
        marker = f"[OO:{po_id}:{fp}]"
        expected_tot = float(Decimal(str(total_amount)))
        for existing in self.list_purchase_orders():
            if marker in str(existing.get("remark") or ""):
                ext_org = existing.get("organId")
                ext_tot = float(existing.get("totalPrice") or 0.0)
                if (ext_org is not None and int(ext_org) != int(organ_id)) or abs(ext_tot - expected_tot) > 0.01:
                    raise RuntimeError(
                        f"ERP 幂等单据核对冲突：{existing.get('number')} 的供应商或总额({ext_tot})与待推单({expected_tot})不一致"
                    )
                return {
                    "erp_order_no": str(existing.get("number") or ""),
                    "erp_head_id": existing.get("id"),
                    "deduped": True,
                }

        seq_out = self.call("GET", "/sequence/buildNumber")
        serial = str(((seq_out.get("data") or {}).get("defaultNumber")) or int(time.time()))
        bill_no = f"CGDD{serial}"
        oper_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tot_float = float(Decimal(str(total_amount)))

        jsh_rows: list[dict[str, Any]] = []
        for idx, ln in enumerate(lines, start=1):
            barcode = str(ln.get("barcode") or "")
            mat = self.get_material_by_barcode(barcode)
            if mat is None:
                raise RuntimeError(f"jshERP material barcode={barcode!r} not found")
            qty_f = float(Decimal(str(ln["qty"])))
            price_f = float(Decimal(str(ln["unit_price"])))
            amt_f = float(Decimal(str(ln["line_amount"])))
            jsh_rows.append(
                {
                    "id": f"oo_row_{idx}",
                    "materialId": int(mat["id"]),
                    "materialExtendId": int(mat["meId"]),
                    "barCode": str(mat.get("mBarCode") or barcode),
                    "name": str(mat.get("name") or ln.get("product_name") or ""),
                    "unit": str(mat.get("unit") or ln.get("unit") or "件"),
                    "depotId": int(depot_id),
                    "operNumber": qty_f,
                    "unitPrice": price_f,
                    "allPrice": amt_f,
                    "taxRate": 0,
                    "taxMoney": 0,
                    "taxLastMoney": amt_f,
                    "remark": str(ln.get("remark") or ""),
                }
            )

        info_obj = {
            "type": "其它",
            "subType": "采购订单",
            "defaultNumber": bill_no,
            "number": bill_no,
            "operTime": oper_time,
            "organId": int(organ_id),
            "totalPrice": tot_float,
            "discount": 0,
            "discountMoney": 0,
            "discountLastMoney": tot_float,
            "changeAmount": 0,
            "status": "1",
            "remark": f"{remark} {marker}".strip(),
        }
        res = self.call(
            "POST",
            "/depotHead/addDepotHeadAndDetail",
            body={
                "info": json.dumps(info_obj, ensure_ascii=False),
                "rows": json.dumps(jsh_rows, ensure_ascii=False),
            },
        )
        if int(res.get("code", 0)) != 200:
            raise RuntimeError(f"jshERP addDepotHeadAndDetail failed: {res}")

        detail = self.call("GET", "/depotHead/getDetailByNumber", params={"number": bill_no})
        head_id = (detail.get("data") or {}).get("id")
        return {
            "erp_order_no": bill_no,
            "erp_head_id": head_id,
            "deduped": False,
        }

    def list_purchase_orders(self, number: str = "") -> list[dict[str, Any]]:
        search = {"type": "其它", "subType": "采购订单"}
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


# =====================================================================
# 2. 离线内存桩（用于无 Docker 环境下的 FDE 静态/单元验真）
# =====================================================================
class FakeJshErpClient:
    """与华夏 ERP 响应结构 100% 一致的离线内存模拟客户端。"""

    def __init__(self) -> None:
        self.suppliers: list[dict[str, Any]] = [
            {
                "id": 74,
                "supplier": "供应商5",
                "contacts": "小季",
                "phoneNum": "77779999",
                "telephone": "15806283912",
                "taxNum": "91310000100000005X",
                "accountNumber": "6222021001000005555",
                "allNeedPay": 5.0,
                "description": "华东常备耗材供应商",
                "enabled": True,
                "deleteFlag": "0",
            },
            {
                "id": 68,
                "supplier": "供应商3",
                "contacts": "晓丽",
                "phoneNum": "12345678",
                "telephone": "13900139003",
                "taxNum": "91310000100000003X",
                "accountNumber": "6222021001000003333",
                "allNeedPay": 0.0,
                "description": "标准办公物料供应商",
                "enabled": True,
                "deleteFlag": "0",
            },
        ]
        self.depots: list[dict[str, Any]] = [
            {"id": 14, "name": "仓库1", "address": "上海浦东主仓", "isDefault": True, "remark": "默认主仓"},
            {"id": 15, "name": "仓库2", "address": "华东备品仓", "isDefault": False, "remark": "备品仓"},
        ]
        self.materials: list[dict[str, Any]] = [
            {"id": 619, "meId": 36, "mBarCode": "1014", "name": "衣服", "unit": "件", "sku": "橙色,M", "purchaseDecimal": 12.0, "stock": 5.0},
            {"id": 588, "meId": 29, "mBarCode": "1001", "name": "商品200", "unit": "盒", "sku": "300ml", "purchaseDecimal": 25.5, "stock": 18.0},
        ]
        self.accounts: list[dict[str, Any]] = [
            {"id": 18, "name": "账户2", "serialNo": "1234131324", "currentAmount": 128000.0, "enabled": True},
        ]
        self.purchase_orders: list[dict[str, Any]] = []
        self._seq = 700

    def list_suppliers(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.suppliers]

    def get_supplier(self, ext_id: int) -> dict[str, Any] | None:
        for r in self.suppliers:
            if int(r["id"]) == int(ext_id):
                return dict(r)
        return None

    def update_supplier_contact(self, ext_id: int, *, contact_name: str, description: str) -> dict[str, Any]:
        for r in self.suppliers:
            if int(r["id"]) == int(ext_id):
                r["contacts"] = contact_name
                r["description"] = description
                return {"code": 200, "data": {"message": "成功"}}
        raise RuntimeError(f"Fake supplier {ext_id} not found")

    def list_depots(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.depots]

    def list_materials(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.materials]

    def get_material_by_barcode(self, barcode: str) -> dict[str, Any] | None:
        for r in self.materials:
            if str(r.get("mBarCode")) == str(barcode):
                return dict(r)
        return None

    def list_accounts(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.accounts]

    def create_purchase_order(
        self,
        *,
        organ_id: int,
        depot_id: int,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str,
        po_id: str,
    ) -> dict[str, Any]:
        fp = _po_content_fingerprint(organ_id, depot_id, total_amount, lines)
        marker = f"[OO:{po_id}:{fp}]"
        expected_tot = float(Decimal(str(total_amount)))
        for po in self.purchase_orders:
            if marker in str(po.get("remark") or ""):
                if int(po.get("organId", -1)) != int(organ_id) or abs(float(po.get("totalPrice", 0.0)) - expected_tot) > 0.01:
                    raise RuntimeError(f"Fake ERP 幂等单据核对冲突：{po.get('number')}")
                return {"erp_order_no": po["number"], "erp_head_id": po["id"], "deduped": True}
        self._seq += 1
        bill_no = f"CGDD00000000{self._seq}"
        rec = {
            "id": self._seq,
            "number": bill_no,
            "organId": organ_id,
            "depotId": depot_id,
            "totalPrice": float(Decimal(str(total_amount))),
            "lines": list(lines),
            "status": "1",
            "remark": f"{remark} {marker}".strip(),
        }
        self.purchase_orders.append(rec)
        return {"erp_order_no": bill_no, "erp_head_id": self._seq, "deduped": False}

    def list_purchase_orders(self, number: str = "") -> list[dict[str, Any]]:
        if not number:
            return [dict(r) for r in self.purchase_orders]
        return [dict(r) for r in self.purchase_orders if str(r.get("number")) == number]


# =====================================================================
# 3. 内部岗位占位 Runner 与回执中继
# =====================================================================
class _DeterministicNoopLLM:
    def generate(self, system: str, messages: Any, tools: Any) -> LLMResponse:
        return LLMResponse(content="人工岗位处理中，等待经办人在卡片确认。")


def _parse_ext_id(onto_id: str, prefix: str) -> int:
    raw = onto_id[len(prefix):] if onto_id.startswith(prefix) else onto_id
    return int(raw)


def _ext_supplier_to_onto(ext_row: Mapping[str, Any]) -> dict[str, Any]:
    ext_id = ext_row.get("id")
    if ext_id is None:
        raise ValueError("Missing jshERP supplier id")
    mobile = str(ext_row.get("telephone") or ext_row.get("phoneNum") or "").strip()
    return {
        "supplier_id": f"SUP-JSHERP-{ext_id}",
        "supplier_name": str(ext_row.get("supplier") or "").strip(),
        "contact_name": str(ext_row.get("contacts") or "").strip(),
        "mobile": mobile,
        "bank_account": str(ext_row.get("accountNumber") or "").strip(),
        "tax_id": str(ext_row.get("taxNum") or "").strip(),
        "payable_balance": str(ext_row.get("allNeedPay") or "0.00"),
        "description": str(ext_row.get("description") or "").strip(),
        "status": "active" if bool(ext_row.get("enabled", True)) else "suspended",
    }


def _onto_supplier_to_ext(onto_row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "supplier": onto_row.get("supplier_name", ""),
        "contacts": onto_row.get("contact_name", ""),
        "description": onto_row.get("description", ""),
        "telephone": onto_row.get("mobile", ""),
        "accountNumber": onto_row.get("bank_account", ""),
    }


# =====================================================================
# 4. 统一运行态工厂与同步入口
# =====================================================================
def sync_all_master_data(runtime: OntologyRuntime) -> dict[str, Any]:
    """一键从华夏 ERP 拉取真实供应商、仓库、商品主数据并同步至本地大脑。"""
    client: ErpClientProtocol = getattr(runtime, "_jsherp_client")
    sup_sync: BidirectionalSyncAdapter = getattr(runtime, "_jsherp_supplier_sync")
    erp_actor = Actor(actor_id="adapter:jsherp", role="LegacyErpApi")

    # 1) 供应商经 BidirectionalSyncAdapter 上行同步（带 Crosswalk + 防回声 + 脱敏）
    sup_report = sup_sync.sync_from_external(runtime, client.list_suppliers(), external_id_field="id")

    # 2) 仓库与商品经受控 @action 幂等落库
    sdk = runtime.osdk(erp_actor)
    wh_count = 0
    for dep in client.list_depots():
        if dep.get("id") is None:
            continue
        sdk.actions.invoke(
            "upsert_warehouse_from_erp",
            warehouse_id=f"WH-JSHERP-{dep['id']}",
            warehouse_name=str(dep.get("name") or f"仓库{dep['id']}"),
            address=str(dep.get("address") or ""),
            is_default=bool(dep.get("isDefault", False)),
            remark=str(dep.get("remark") or ""),
        )
        wh_count += 1

    sku_count = 0
    for mat in client.list_materials():
        if mat.get("id") is None:
            continue
        barcode = str(mat.get("mBarCode") or mat.get("barCode") or mat["id"])
        sdk.actions.invoke(
            "upsert_sku_from_erp",
            sku_id=f"SKU-JSHERP-{mat['id']}",
            barcode=barcode,
            product_name=str(mat.get("name") or f"商品{mat['id']}"),
            unit=str(mat.get("unit") or mat.get("unitName") or "件"),
            spec_text=str(mat.get("sku") or mat.get("standard") or ""),
            standard_purchase_price=str(mat.get("purchaseDecimal") or "0.00"),
            erp_stock_snapshot=str(mat.get("stock") or "0.00"),
        )
        sku_count += 1

    return {
        "suppliers_synced": sup_report.pushed_to_brain,
        "suppliers_skipped_echo": sup_report.skipped_echo_or_unchanged,
        "suppliers_failed": len(sup_report.failed_rows),
        "warehouses_synced": wh_count,
        "skus_synced": sku_count,
    }


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置默认运行态人员名录（不污染纯 PIM）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("林采购", "human:buyer_lin", "BuyerRole", "role"),
        ("陈主管", "human:admin_chen", "ProcurementAdminRole", "role"),
        ("王总监", "organ:director_wang", "ApprovalMailboxOrgan", "organ"),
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


def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    jsherp_base_url: str | None = None,
    jsherp_username: str | None = None,
    jsherp_password: str | None = None,
    use_live_http: bool | None = None,
    client: ErpClientProtocol | None = None,
    auto_sync_master_data: bool = False,
) -> OntologyRuntime:
    """构造 OpenOntology v4 × 华夏 ERP（jshERP）企业运行态。"""
    resolved_db = db_url or brain_db_url
    if client is None:
        if use_live_http is None:
            env_mode = os.environ.get("OO_JSHERP_MODE", "auto").strip().lower()
            if env_mode == "fake":
                use_live_http = False
            elif env_mode == "live":
                use_live_http = True
            else:
                probe = JshErpHttpClient(
                    base_url=jsherp_base_url or os.environ.get("JSHERP_BASE_URL", "http://127.0.0.1:19999/jshERP-boot"),
                    username=jsherp_username or os.environ.get("JSHERP_USER", "jsh"),
                    password=jsherp_password or os.environ.get("JSHERP_PASSWORD", "123456"),
                )
                use_live_http = probe.ping()
                if use_live_http:
                    client = probe
        if client is None:
            if use_live_http:
                client = JshErpHttpClient(
                    base_url=jsherp_base_url or os.environ.get("JSHERP_BASE_URL", "http://127.0.0.1:19999/jshERP-boot"),
                    username=jsherp_username or os.environ.get("JSHERP_USER", "jsh"),
                    password=jsherp_password or os.environ.get("JSHERP_PASSWORD", "123456"),
                )
            else:
                client = FakeJshErpClient()

    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_jsherp_state_")) / "adapters.sqlite3"
    state_store = SQLiteAdapterStateStore(state_path)

    rt = OntologyRuntime(dom.procurement, db_url=resolved_db, auto_dispatch=True)

    # 1) 内部人类岗位（带回执自动消费）
    rt.bind_role(dom.BuyerRole, RoleRunner(_DeterministicNoopLLM()))
    rt.bind_role(dom.ProcurementAdminRole, RoleRunner(_DeterministicNoopLLM()))

    # 2) 外周采购总监审批终端（Mailbox 卡片）
    rt.bind(
        dom.ApprovalMailboxOrgan,
        OrganAdapter(executor=None, channel="a2a/approval-mailbox"),
    )

    # 审批待办完成或拒单退回后自动联动消费回执（Post-Commit 幂等）
    def _relay_approval_receipt(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        admin_sdk = rt.osdk(Actor(actor_id="system:approval-relay", role="system"))
        for diff in getattr(event, "diff", ()):
            if diff.entity_type == "PurchaseApprovalTask" and diff.after.get("status") in ("COMPLETED", "REJECTED"):
                admin_sdk.services.invoke(
                    dom.ProcurementService,
                    "apply_approval_receipt",
                    task_id=diff.entity_id,
                )

    rt.on_commit(_relay_approval_receipt)

    # 3) 供应商双向防回声同步适配器（Crosswalk + Shadow 物理隔离在 adapters.sqlite3）
    supplier_sync = BidirectionalSyncAdapter(
        service_name="jsherp_suppliers",
        id_prefix="SUP-JSHERP-",
        ext_to_onto_transform=_ext_supplier_to_onto,
        onto_to_ext_transform=_onto_supplier_to_ext,
        read_external=lambda ext_id: client.get_supplier(int(ext_id)),
        write_external=lambda ext_id, ext_patch: client.update_supplier_contact(
            int(ext_id),
            contact_name=str(ext_patch.get("contacts") or ""),
            description=str(ext_patch.get("description") or ""),
        ),
        uplink_action="upsert_supplier_from_erp",
        pk_param_name="supplier_id",
        actor=Actor(actor_id="adapter:jsherp", role="LegacyErpApi"),
        state_store=state_store,
        sensitive_external_fields=("telephone", "phoneNum", "accountNumber"),
    )

    # 4) 绑定外部 ERP ServiceAdapter（只读实时查库存/账户 + 异步推采购单 + 供应商写回）
    def _query_live_stock(barcode: str = "") -> dict[str, Any]:
        # 统一采用 /material/list 全仓汇总库存口径，与华夏 ERP「商品信息」及本地商品主数据严格一致
        mats = client.list_materials()
        q_code = barcode.strip()
        if q_code:
            matched = [
                m
                for m in mats
                if str(m.get("mBarCode") or m.get("barCode") or "").strip() == q_code
            ]
            if not matched:
                single = client.get_material_by_barcode(q_code)
                if single is not None:
                    matched = [single]
            mats = matched
        items = [
            {
                "barcode": str(m.get("mBarCode") or m.get("barCode") or m.get("id")),
                "product_name": str(m.get("name") or ""),
                "unit": str(m.get("unit") or m.get("unitName") or "—"),
                "stock": _fmt_2dp(m.get("stock")),
                "purchase_price": _fmt_2dp(m.get("purchaseDecimal")),
            }
            for m in mats[:20]
        ]
        return {
            "query_scope": "全仓汇总库存",
            "total_skus": len(items),
            "items": items,
        }

    def _query_accounts() -> dict[str, Any]:
        accts = client.list_accounts()
        return {
            "account_count": len(accts),
            "accounts": [
                {
                    "account_id": str(a.get("id")),
                    "name": str(a.get("name") or ""),
                    "current_amount": _fmt_2dp(a.get("currentAmount")),
                    "enabled": bool(a.get("enabled", True)),
                }
                for a in accts
            ],
        }

    def _create_purchase_order(
        po_id: str,
        supplier_id: str,
        warehouse_id: str,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str = "",
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        organ_id = _parse_ext_id(supplier_id, "SUP-JSHERP-")
        depot_id = _parse_ext_id(warehouse_id, "WH-JSHERP-")
        res = client.create_purchase_order(
            organ_id=organ_id,
            depot_id=depot_id,
            total_amount=total_amount,
            lines=lines,
            remark=remark,
            po_id=po_id,
        )
        erp_order_no = str(res.get("erp_order_no") or "")
        if erp_order_no:
            erp_sdk = rt.osdk(Actor(actor_id="adapter:jsherp", role="LegacyErpApi"))
            erp_sdk.objects(dom.PurchaseOrder).call(po_id, "record_erp_sync", erp_order_no=erp_order_no)
        return res

    def _sync_supplier_patch(
        supplier_id: str,
        contact_name: str,
        description: str = "",
    ) -> dict[str, Any]:
        ext_id = _parse_ext_id(supplier_id, "SUP-JSHERP-")
        res = client.update_supplier_contact(ext_id, contact_name=contact_name, description=description)
        # 刷新影子指纹，确保后续上行 sync_from_external 0 回声
        fresh_ext = client.get_supplier(ext_id)
        if fresh_ext is not None:
            mapped = _ext_supplier_to_onto(fresh_ext)
            supplier_sync._update_shadow(supplier_id, mapped)
        return {"ok": True, "ext_supplier_id": ext_id, "erp_response": res}

    rt.bind(
        dom.LegacyErpApi,
        ServiceAdapter(
            {
                "query_live_stock": _query_live_stock,
                "query_accounts": _query_accounts,
                "create_purchase_order": _create_purchase_order,
                "sync_supplier_patch": _sync_supplier_patch,
                "sync_master_data": lambda: sync_all_master_data(rt),
            }
        ),
    )

    register_default_actors(rt)
    setattr(rt, "_jsherp_client", client)
    setattr(rt, "_jsherp_supplier_sync", supplier_sync)
    setattr(rt, "_is_live_jsherp", isinstance(client, JshErpHttpClient))

    if auto_sync_master_data:
        sync_all_master_data(rt)
    return rt
