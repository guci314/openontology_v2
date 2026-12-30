# 分形世界跨世界上岗打卡示例（`person_clockin_demo`）

本示例面向 RFC-0010 分形同构三接口元模型，展示独立主权自然人世界（`std_natural_person`）与极简咖啡店世界（`mini_cafe`）如何通过**虚拟社会共享中继（`SQLiteFederationRelay`）**与**权威吊销表（CRL）**完成零状态穿透的跨世界协作。

## 核心设计：三接口正交划分

- **对内（进驻面）**：
  - `StoreManagerRole`（店长 · 内部管理）：开台、饮品菜单维护、自然人聘任/撤回/解聘、审核班次发起跨世界发薪清算、查询经营汇总与外部公开名录。
  - `BaristaRole`（咖啡师 · 对内入驻）：打卡上班（`clock_in`）、代客接单、出杯收银（未打卡严禁出杯）、撤单、退单退款、打卡下班（`clock_out`）；不可越权执行任何店长管理动作。
- **对下（依赖面）**：
  - `WorkerDirectoryInterface`：只读检索公开人员名录（零私产泄漏）、上岗绑定握手（`pending -> active`）与解绑通知。
  - `PayrollSettlementInterface`：纯 DTO 幂等跨世界薪酬入账凭证，严格执行三态清算（已入账清算 / 仅明确拒收才原路退回 / 结果未知保留在途）。
- **对上（供给面）**：
  - `CafePublicService` + `CustomerSelfServiceRole`（`public=True`）：面向顾客公开提供在售菜单查询、自助点单与订单状态查询，零内部账目泄漏。

## 6 个核心业务对象与 4 条红线

- `DrinkMenuItem`（饮品菜单）：`ON_SALE` ↔ `SOLD_OUT`
- `CafeRegister`（收银台账）：`现金余额 = 期初备用金 + 累计营收 - 累计退单退款 - 累计已清算工资 - 在途待清算工资`（非负）
- `CoffeeOrder`（咖啡订单）：`PENDING` → `SERVED` → `REFUNDED` / `PENDING` → `CANCELLED`
- `BaristaAssignment`（聘任上岗单）：`PENDING` → `ACTIVE` / `REJECTED` / `REVOKED`、`ACTIVE` → `REVOKED`
- `ClockInShift`（打卡考勤班次）：`CLOCKED_IN` → `CLOCKED_OUT` → `PAID_REQUESTED`（同一自然人最多 1 个当班班次；未打卡禁出杯）
- `WageRemittance`（跨世界发薪清算单）：`IN_TRANSIT` → `SETTLED` / `REJECTED_REFUNDED`

## 文件结构

- [mini_cafe_domain.py](domain/mini_cafe_domain.py)：纯业务蓝图（6 实体、2 服务、3 岗位、2 正交外部依赖接口、4 条红线）。
- [clockin_demo_runtime.py](runtime/clockin_demo_runtime.py)：运行态装配、共享中继对接与完整 8 步跨世界闭环 `run_clockin_demo()`。
- [run_demo.py](run_demo.py)：命令行一键演示入口（支持 `--db-dir`）。
- [test_person_clockin_demo.py](tests/test_person_clockin_demo.py)：严格门禁、接线检查、最小权限、打卡红线、三态清算与 CRL 撤权回归测试。

## 快速运行

```bash
# 1. 一键跑通完整 8 步跨世界打卡上岗闭环（零外网依赖）
/Users/guci/miniforge3/bin/python3.13 -m examples.person_clockin_demo.run_demo

# 2. 运行示例回归测试
/Users/guci/miniforge3/bin/python3.13 -m pytest -v examples/person_clockin_demo/tests
```
