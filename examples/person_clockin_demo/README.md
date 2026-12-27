# 极简本体论 × 自然人跨世界上岗 Demo（`person_clockin_demo`）

本示例用最少的代码展示 OpenOntology v4 的核心双世界架构：**一个拥有独立主权与私产的自然人本体（`std_natural_person`），如何跨世界上岗到一个极简业务本体（`mini_cafe`）履职、领薪、消费并在离岗后被原子回收权限。**

## 双世界协同结构

```mermaid
flowchart LR
    subgraph NP["自然人世界（std_natural_person · PersonWorldPool）"]
        P["NaturalPerson（张三 P-ZHANG）<br/>严格按 person_id 行级隐私隔离"]
        BS["PersonBalanceSheet<br/>复式资产负债表 0.00 守恒"]
        EL["PersonEmploymentLink<br/>在岗 -> 主动辞职 / 停岗"]
        P --- BS
        P --- EL
    end

    subgraph CAFE["极简咖啡店世界（mini_cafe · OntologyRuntime）"]
        ROLE["BaristaRole（咖啡师）<br/>@sop 操作指引 + @objective 绩效目标"]
        ORD["CoffeeOrder<br/>PENDING -> SERVED / CANCELLED"]
        REG["CafeRegister<br/>现金余额 = 期初 + 营收 - 工资"]
        ROLE --> ORD
        ORD --> REG
    end

    P -- "hire_person_into_enterprise()<br/>下发 employer_osdk + @sop" --> ROLE
    REG -- "IncentiveContract 绩效发薪" --> BS
    EL -. "terminate_employment()<br/>原子禁用 -> ACTOR_DISABLED" .-> ROLE
```

## 文件结构

- `domain/mini_cafe_domain.py`：极简纯 PIM 业务本体（3 个实体 `DrinkMenuItem`/`CafeRegister`/`CoffeeOrder`、1 个服务 `CafeCounterService`、1 个岗位 `BaristaRole`、2 条业务红线，支持常备饮品菜单点单与已出杯退单退款）。
- `runtime/clockin_demo_runtime.py`：咖啡店运行态装配与 `run_clockin_demo()` 跨世界上岗全链路编排（直接复用 `openontology_stdlib.l1.natural_person` 与 `PersonWorldPool`）。
- `run_demo.py`：一键命令行演示入口（支持 `--live-llm` 启用 DeepSeek 驱动自然人自主决策，以及 `--db-dir` 持久化双库）。
- `tests/test_person_clockin_demo.py`：完整自动化回归测试（PIM 门禁、隐私隔离、上岗实盘履职、发薪双世界守恒、辞职/裁员即时 `ACTOR_DISABLED`）。

## 快速运行

```bash
# 1. 零外网依赖一键跑通完整 6 步上岗闭环（< 0.2s）
/Users/guci/miniforge3/bin/python3.13 -m examples.person_clockin_demo.run_demo

# 2. 启用 DeepSeek 驱动自然人按 @sop + @objective 自主消费决策（需配置 DEEPSEEK_API_KEY）
/Users/guci/miniforge3/bin/python3.13 -m examples.person_clockin_demo.run_demo --live-llm

# 3. 运行单测
/Users/guci/miniforge3/bin/python3.13 -m pytest -v examples/person_clockin_demo/tests
```
