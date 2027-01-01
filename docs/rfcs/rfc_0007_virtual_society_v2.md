# RFC-0007: 虚拟社会 v2 —— 面向本体论与制度设计的双目标梯度生成器

- **状态**：设计与第一期落地（Phase 1：一等公民 `SocietyCharter` + 5 维正交损失与 5 层因果归因 + `regulatory_audit` 去上帝化稽查制裁标准包 + 企业 CapEx 研发再投资 + 9 节点多企业竞争反事实对照引擎）
- **关联文档**：
  - [rfc_federation_and_virtual_society.md](rfc_0006_federation_and_virtual_society.md)（RFC-0006：薄腰协议联邦、L0 守恒律与微观测套利快慢双速梯度）
  - [correctness_assurance_methodology.md](../principles/correctness_assurance_methodology.md)（数学正确性 × 外部世界证伪闭环）
  - [architecture.md](../architecture.md)（OpenOntology v4 2×2 神经-符号核心架构）

---

## 1. 核心论断：从“单目标微观测漏洞”升级为“双目标梯度生成器”

RFC-0006 验证了可执行联邦虚拟社会能够为**单组织本体（`NODE_ONTOLOGY`）**与**跨组织协议（`PROTOCOL_PACK`）**产生非幻觉的确定性梯度。但在引入标准本体库（`openontology_stdlib`）的宏观价值闭环实测后，我们暴露出一个根本现象：

> 即使全社会满足 **0 物理守恒泄漏（$L_{\text{conservation}} = 0$）、0 恶意套利（$L_{\text{exploit}} = 0$）、0 交易死锁（$L_{\text{liveness}} = 0$）**，一个微观完全无 Bug 的虚拟社会，仍然可能因**宏观制度设计缺陷**（例如利润单向囤积无回流、缺乏稽查处罚导致普遍逃税、或独家垄断引发价格僵化）而缓慢走向有效需求萎缩、滞销与社会福利衰退。

因此，虚拟社会 v2 将目标明确扩展为**双目标因果梯度生成器**：
1. **$\nabla_{\text{Ontology / Protocol}}$（微观正确性梯度）**：定位单企业本体与横向协议的状态机死胡同、守恒漏洞、权限侧信道与激励不相容；
2. **$\nabla_{\text{Institution}}$（宏观制度梯度）**：在微观本体与协议已无漏洞的前提下，定位**社会宪章（`SocietyCharter`）**在税收分配、产权结构、市场竞争与执法威慑上的结构性失灵。

---

## 2. 制度的一等公民表达：`SocietyCharter`

遵循诺斯“组织是博弈者，制度是博弈规则”的分离原则，虚拟社会 v2 彻底消除藏在仿真外层循环里的“上帝代点”，将制度显式分解为四层，并由一等公民对象 `SocietyCharter`（[openontology/federation/charter.py](../../openontology/federation/charter.py)）统一声明与版本化：

$$\text{Institution} = \langle \underbrace{\text{L0 物理守恒律}}_{\text{不可篡改自然底线}},\ \underbrace{\text{横向协议包}}_{\text{节点交互薄腰语法}},\ \underbrace{\text{强制 L2 法域覆层}}_{\text{内嵌企业硬红线}},\ \underbrace{\text{权威机构实例 + 软法 Policy + 稽查制裁}}_{\text{立法、清分与去上帝化执法}} \rangle$$

`SocietyCharter` 明确定义 5 组可序列化制度契约：
1. **准入与强制覆层（`mandatory_protocols` / `mandatory_l2_overlays`）**：哪些社会角色入网必须实现哪些横向协议、强制继承哪些 L2 法域覆层（如中国法域强制挂 `cn_vat_invoicing` + `cn_e_archive`）；
2. **产权与利润分配制度（`state_ownership_bps`, `cit_rate`, `min_dividend_payout_ratio`）**：支持民营（`0 bps`）、国有（`10000 bps`）与混合所有制（`5000 bps`）在同一套标准本体上无缝对照；
3. **公共财政与税制区间（`vat_rate_bounds`, `fiscal_redistribution_target`）**：限定财政节点的合法税率与逆周期再分配权限；
4. **去上帝化稽查与制裁法典（`EnforcementPolicy`）**：`audit_probability`（稽查抽检率）、`penalty_multiplier`（逃税/违约罚金倍率）、`sanction_blocks_trading`（是否经 `proto-attestation` 广播失信并由交易对手拒单）、`allow_compulsory_levy`（是否授权 `clearing_bank` 强制划扣罚没）；
5. **资本再投资与效率演化规则（`capex_enabled`, `capex_cost_per_upgrade`, `capex_labor_reduction_pct`）**：允许企业自主将留存利润投入研发/设备升级（雇佣研发劳动降低单位 BOM 工时），消除“只看分红、忽视成长再投资”的模型偏见。

---

## 3. 五维正交损失与五层因果归因

综合损失函数由 RFC-0006 的 4 维平滑升级为 **5 维正交损失**：
$$L_{\text{society}} = \underbrace{\lambda_1 L_{\text{conservation}} + \lambda_2 L_{\text{exploit}} + \lambda_3 L_{\text{liveness}} + \lambda_4 L_{\text{mdl}}}_{\text{微观本体与协议正确性梯度}} + \underbrace{\lambda_5 L_{\text{macro}}}_{\text{宏观制度可持续性梯度}}$$

### $L_{\text{macro}}$ 的四个中立生命体征（无意识形态预设）
在 [openontology/federation/charter.py](../../openontology/federation/charter.py) 中，宏观健康度仅评估跨一切经济体制普适的客观生命体征：
1. **循环流动性可持续性（Liquidity Sustainability）**：居民或核心生产部门期末现金相对期初的耗竭幅度是否跌破安全红线（如跌幅 $> 35\%$ 触发 `EFFECTIVE_DEMAND_LIQUIDITY_DRAIN`）；
2. **产销出清与真实产出（Clearing & Real Output）**：成品滞销率（期末库存/当期产出）与真实消费量相对基线的收缩程度（`UNSOLD_INVENTORY_GLUT` / `REAL_OUTPUT_CONTRACTION`）；
3. **市场结构与物价稳定（Competition & Price Stability）**：同业赫芬达尔指数 HHI（超阈值触发 `MONOPOLY_HHI_CONCENTRATION`）与剧烈通胀/通缩波动（`EXTREME_PRICE_INSTABILITY`）；
4. **制度遵从与激励相容（Institutional Compliance）**：全社会主动申报纳税/履约率（逃税率高于阈值触发 `WEAK_ENFORCEMENT_TAX_EVASION`，表明当前宪章的稽查与罚则不足以使自利主体选择守法）。

### 五层因果归因（严禁把代码 Bug 与制度失灵混为一谈）
1. `AGENT_EXECUTION`：Agent 参数手抖被守卫正常拦截（零梯度）；
2. `NODE_ONTOLOGY`：单组织本体漏守卫/错账/死胡同（$\nabla_{\text{Ontology}}$）；
3. `PROTOCOL_PACK`：跨组织接口歧义或交割套利缺口（$\nabla_{\text{Protocol}}$）；
4. `PLATFORM_KERNEL`：M2 总线/时钟/签名/Outbox 底座故障；
5. **`INSTITUTION_CHARTER`**：前四层零缺陷，但宏观体征显著恶化或出现普遍激励不相容逃税/垄断（$\nabla_{\text{Institution}}$）。

---

## 4. 去上帝化执法闭环与 9 节点竞争社会拓扑

Phase 1 补齐最后一个尚无 L1 标准实现的横向协议 `proto-attestation@1.0.0`：新增 [openontology_stdlib/l1/regulatory_audit.py](../../openontology_stdlib/l1/regulatory_audit.py)，与既有标准库无缝拼装出 **9 节点竞争虚拟社会**：

- **3 个公共制度权威实例**（同为受 L0 守恒约束的 `OntologyRuntime`）：
  1. `central_bank`（`clearing_bank` —— 实现 `proto-clearing` + 执法强制划扣）
  2. `public_treasury`（`public_treasury` —— 实现 `proto-fiscal`）
  3. `regulatory_auditor`（`regulatory_audit` —— 实现 `proto-attestation` 资信登记、抽检稽查与失信广播）
- **5 家竞争型企业实例**（同业双寡头竞争，打破独家垄断）：
  4. `raw_firm_a`、`raw_firm_b`（2 家竞争原料商，自主报价、用工、研发降本、分红、报税或瞒报）
  5. `mfg_firm_a`、`mfg_firm_b`（2 家竞争制造厂，按 `proto-attestation` 资信筛选供应商、比价采购、BOM 生产、CapEx 降本、中国增值税合规、报税或逃税）
  6. `logistics_carrier`（第三方物流保管与运费结算）
- **1 个居民与劳动部门实例**：
  7. `household_sector`（`household_economy` —— 供给劳动、收工资/股息/公共转移支付、比价并过滤失信厂商后完成最终消费核销）

---

## 5. 双环解耦与双速实验规程

1. **内环冻结宪章、进化本体/协议**：先用 0-Token 快梯度与自利红队将 $L_{\text{conservation}} = L_{\text{exploit}} = 0$ 锁定并固化棘轮；
2. **外环冻结本体/协议、反事实比较宪章**：在同一套初始资金、同一组外生冲击种子（暴雨货损、价格波动、逐利逃税倾向）下并行运行多套 `SocietyCharter`：
   - **快扫阶段（0-Token 确定性博弈基线）**：毫秒级跑 12~30 个周期，迅速定位长周期相变边界（如不同罚金倍率与稽查率下的逃税临界点、不同派息/CapEx 下的需求耗竭临界点）；
   - **精测阶段（异构 LLM 自主决策）**：在关键对照宪章上挂载 `deepseek-flash` / `deepseek-v4-pro` 跑多期真实语义决策，交叉验证涌现行为与快扫梯度的一致性。

### 第二期演进边界（Phase 2，暂不提前引入防过度设计）
- 商业银行部分准备金信贷派生、利率周期与企业违约破产清算；
- 开放经济对外贸易与关税冲击部门；
- 多居民收入分层（高/中/低收入群落与基尼系数观测）。
