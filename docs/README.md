# OpenOntology v4 文档总目录（Enterprise Long-Term Memory Source）

本目录是 OpenOntology v4 的**权威文档真源**，同时通过 [memory_manifest.json](memory_manifest.json) 自动同步进 `multi_perspective_qa` 验收委员会本体的 `KnowledgeDoc` 企业长期记忆库（遵循 [RFC-0014](rfcs/rfc_0014_enterprise_dual_memory.md)），让零本地文件系统权限的外部 Agent 与双端工作台均可按岗位受控查阅。

---

## 一、核心入口（按读者角色直达）

| 文档 | 适用对象 | 治理层级 | 长期记忆 Slug |
| :--- | :--- | :--- | :--- |
| [architecture.md](architecture.md) | 全体架构师、M2 平台工程师、元审计员、评审团 | `L2_CONSTITUTIONAL`（上岗必读） | `arch-constitution` |
| [agent_engineering_manual.md](agent_engineering_manual.md) | `oo-builder` / `oo-fde` / `oo-m2` 工程师与白盒架构评委 | `L1_OPERATIONAL` | `agent-engineering-manual` |
| [user_manual.md](user_manual.md) | 业务客户、运营/财务/调度员、黑盒业务评委与公开访客 | `L1_OPERATIONAL`（公开可读） | `user-manual` |

---

## 二、分层目录结构

### 1. 第一性原理与方法论（`docs/principles/`）
- [enterprise_ontology_paper.md](principles/enterprise_ontology_paper.md)：企业的本体论本质、状态三分（`master / document / ledger`）与通用企业界面的存在性
- [integration_principles.md](principles/integration_principles.md)：跨系统与多世界集成原理、协议分层与语义坍缩门禁
- [ontology_distillation_principles.md](principles/ontology_distillation_principles.md)：从 LLM 权重自动化蒸馏纯 PIM 行业母体库原理
- [correctness_assurance_methodology.md](principles/correctness_assurance_methodology.md)：数学内洽 × 外部世界波普尔证伪的软件正确性保证方法论

### 2. 质量验收与协同规程（`docs/qa/`）
- [m2_oo_team_dual_session_playbook.md](qa/m2_oo_team_dual_session_playbook.md)：M2 底座 × `oo-team` 双会话全自动正确性闭环操作手册（上岗必读）
- [m2_orthogonal_acceptance_matrix.md](qa/m2_orthogonal_acceptance_matrix.md)：M2 通用底座多场景正交黑盒验收章程（零剧透 QA Charter）

### 3. 架构演进 RFC（`docs/rfcs/`，按编号严格排序）

| 编号 | 文档 | 状态 | 同步入活跃记忆 |
| :--- | :--- | :--- | :---: |
| RFC-0002 | [rfc_0002_v4_clean_metamodel.md](rfcs/rfc_0002_v4_clean_metamodel.md) | Accepted（现行基线） | ✅ |
| RFC-0003 | [rfc_0003_m0_card_protocol.md](rfcs/rfc_0003_m0_card_protocol.md) | Accepted（现行基线） | ✅ |
| RFC-0004 | [rfc_0004_pim_purity_and_scale.md](rfcs/rfc_0004_pim_purity_and_scale.md) | Accepted（现行基线） | ✅ |
| RFC-0005 | [rfc_0005_llm_ontology_distillation.md](rfcs/rfc_0005_llm_ontology_distillation.md) | Accepted（现行基线） | ✅ |
| RFC-0006 | [rfc_0006_federation_and_virtual_society.md](rfcs/rfc_0006_federation_and_virtual_society.md) | Implemented（现行基线） | ✅ |
| RFC-0007 | [rfc_0007_virtual_society_v2.md](rfcs/rfc_0007_virtual_society_v2.md) | Implemented（现行基线） | ✅ |
| RFC-0008 | [rfc_0008_virtual_society_v3_macro_lab.md](rfcs/rfc_0008_virtual_society_v3_macro_lab.md) | Implemented（现行基线） | ✅ |
| RFC-0010 | [rfc_0010_fractal_world_instance.md](rfcs/rfc_0010_fractal_world_instance.md) | Implemented（现行基线） | ✅ |
| RFC-0011 | [rfc_0011_unified_contract_fn.md](rfcs/rfc_0011_unified_contract_fn.md) | Draft（草案，未并入基线） | ❌（防误当现行规范） |
| RFC-0012 | [rfc_0012_public_role_counter_chat.md](rfcs/rfc_0012_public_role_counter_chat.md) | Implemented（现行基线） | ✅ |
| RFC-0013 | [rfc_0013_neuro_symbolic_org_completeness.md](rfcs/rfc_0013_neuro_symbolic_org_completeness.md) | Implemented（现行基线） | ✅ |
| RFC-0014 | [rfc_0014_enterprise_dual_memory.md](rfcs/rfc_0014_enterprise_dual_memory.md) | Implemented（现行基线） | ✅ |

### 4. 历史归档（`docs/archive/`，严禁注入企业活跃记忆）
- [rfc_0001_m2_v3_evolution.md](archive/rfc_0001_m2_v3_evolution.md)：早期 v2→v3 演进方案（已由 RFC-0002 取代）
- [retail_o2c_design.md](archive/retail_o2c_design.md)：早期 v2 零售 O2C 单案例设计说明
- [retail_bottlecrm_integration.md](archive/retail_bottlecrm_integration.md)：早期 BottleCRM 单案例接入记录

---

## 三、同步到多视角验证修复委员会长期记忆

每次更新本目录下的权威文档后，运行态启动 `multi_perspective_qa` 会自动幂等同步变更（按内容比对自动递增 `KnowledgeDoc` 版本并原子替代旧生效版）；也可手动对持久化库触发同步：

```bash
/Users/guci/miniforge3/bin/python3.13 -m examples.multi_perspective_qa.runtime.docs_memory_sync --db <path/to/brain.sqlite3>
```
