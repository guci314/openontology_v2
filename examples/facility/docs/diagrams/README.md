# facility_repair · 本体论图表

本目录的图表**全部由 `mcp__oo-builder__inspect_ontology` 确定性导出**的 Mermaid 源码渲染，未手工绘制。

源文件：[`examples/facility/domain/facility_domain.py`](../../domain/facility_domain.py)

## 文件清单

| 文件 | 内容 | Mermaid 类型 |
|---|---|---|
| [`1-overview-2x2.mmd`](1-overview-2x2.mmd) / [`.png`](1-overview-2x2.png) | 正交总览（Entity / Role / AgentInterface；本体现无 ServiceInterface） | `flowchart LR` |
| [`2-domain-model-class.mmd`](2-domain-model-class.mmd) / [`.png`](2-domain-model-class.png) | 领域模型类图（实体字段、引用、受控动作） | `classDiagram` |
| [`3-repair-ticket-fsm.mmd`](3-repair-ticket-fsm.mmd) / [`.png`](3-repair-ticket-fsm.png) | `RepairTicket` 状态机 | `stateDiagram-v2` |
| [`4-dispatch-workitem-fsm.mmd`](4-dispatch-workitem-fsm.mmd) / [`.png`](4-dispatch-workitem-fsm.png) | `DispatchWorkOrder`（`WorkItem` 子类）状态机 | `stateDiagram-v2` |
| [`5-business-process-activity.mmd`](5-business-process-activity.mmd) / [`.png`](5-business-process-activity.png) | 业务流程 UML 活动图（泳道 `DispatcherRole` / `FieldTechnicianOrgan`、判断菱形、起止节点与约束注释；依据 SOP + FSM + `@invariant` 整理） | `flowchart TB` |

浏览器总览页面：[`index.html`](index.html)

## 重新生成

Mermaid 源码更新后（例如 PIM 模型变更），用 [mermaid-cli](https://github.com/mermaid-js/mermaid-cli) 重渲染：

```bash
cd examples/facility/docs/diagrams
for f in *.mmd; do
  mmdc -i "$f" -o "${f%.mmd}.png" -b white -w 1600 -s 2 -c mmdc-config.json
done
```

`mmdc-config.json` 关闭 `htmlLabels`，避免 `flowchart LR` 中文 subgraph 标题与节点重叠被裁切。

## 数据来源（可复核）

```python
# MCP：mcp__oo-builder__inspect_ontology
# module_path = /Users/guci/work/openontology_v2/examples/facility/domain/facility_domain.py
# 取返回值的 data.mermaid.overview / class_diagram / state_diagrams.* 原样写入 .mmd
```

`inspect_ontology` 的输出是确定性的：同一份 PIM 代码重复调用得到逐字节相同的 Mermaid 文本。

> 第 5 张活动图不是 `inspect_ontology` 的导出视图：Mermaid 没有原生 `activityDiagram` 语法，因此用 `flowchart` 表达 UML 活动图语义（`subgraph` 作泳道、`{}` 作判断节点、双层圆圈作起止节点、虚线边作约束注释），内容依据 `DispatcherRole` 的 SOP、`RepairTicket` FSM 与 3 条 `@invariant` 人工整理。该图建议使用默认 `htmlLabels` 渲染（不要加 `-c mmdc-config.json`），以正确换行泳道标题：
>
> ```bash
> mmdc -i 5-business-process-activity.mmd -o 5-business-process-activity.png -b white -w 1600 -s 2
> ```
