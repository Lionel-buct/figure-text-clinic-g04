---
name: figure-text-clinic
description: 科研绘图文字修正与中英双语排版 Skill。用于按运行时给定事实修复既有科研图稿中的拼写、希腊字母、上下标、单位和科学符号，把短标签换成给定长标签，制作指定中文、英文或中英双语版本，并实际交付更新后的 PNG、逐标签核对记录及满足 output_contract 的 result.json。触发词：科研绘图、文字修正、标签替换、科学符号、单位规范、长标签换行、中英双语排版、scientific figure label correction、bilingual scientific typesetting。
---

# Figure Text Clinic

## 0. 任务与硬边界

把一张**已有科研图稿**中的指定文字标签，按输入已确认的内容改准、排清，并保住所有非目标图形与关系。输出必须是实际文件，不能只有建议、提示词或计划。

**事实只来自运行时输入。** 优先级：`case.json` 的明确字段与 `output_contract` ＞ 运行时规则文件/`task.md` 的明确要求 ＞ 已确认词表 ＞ 本 Skill 默认值。术语、译文、缩写、数字、单位、语言版本均由输入给定；发现缺项或冲突时记录 `needs_confirmation`/`untranslated`，不要猜。

支持：
- 拼写、大小写、希腊字母、上下标、正负号、单位与科学符号修正，如 `MAPs→MMPs`、`a-SMA→α-SMA`、`R2 >= 0.95→R² ≥ 0.95`、`10-6 m2·s-1→10⁻⁶ m²·s⁻¹`。
- 按已确认词表制作纯中文、纯英文或双语标签；双语默认英文在上、中文在下（输入规定相反顺序时服从输入）。
- 短标签换长标签：保留全部字符，在授权局部区域内平衡换行、搜索可读字号、居中或按指定方式对齐。
- 明确授权的整标签删除及干净背景重建。
- 重复文字按对象/位置逐实例处理；保护看似相近的 `MAPKs`、已正确的 `MMPs`、其他标签、箭头、节点、曲线、色标与面板。

不处理：自行翻译或补造科学内容、擅自缩写/删限定语、未授权修改非目标标签或图形、重绘整张示意图、中英以外语言。不能因用户用中文提问就把要求保持英文的图稿改成中文。

## 1. 先锁定事实与交付合同

1. 运行体检与输入盘点（Skill 挂载在 `/skills/weekly-skill`）：

```bash
python /skills/weekly-skill/scripts/textclinic.py doctor
python /skills/weekly-skill/scripts/textclinic.py inspect --input-dir /input --work /app/work
```

`inspect` 写出 `/app/work/inspect_report.json`，列出实际文件路径、尺寸、哈希、`case.json`、`task.md`、`resources.yaml` 与 `output_contract`。如果 `doctor` 显示 Pillow/字体不可用，先查运行时 Python 或已有生图工具；不要凭空声称完成确定性渲染。

2. **亲自读原始文件**：`/input/case.json`、`/input/task.md`、`output_contract`、实际原图，以及存在的 `font_rules.json`、`capability_scope.json`、`terms.json`、`resources.yaml` 和语言版本要求。不要假设隐藏案例字段名固定；以实际 JSON 的键和值为准。
3. 建立文字事实锁：每个目标一行，记录 `id/object/panel`、原文、目标准确全文、来源字段、语言、字体要求、确认状态。双语标签同时锁定两行全文与顺序。`terms.json` 只在其条目明确适用该目标时使用；表格按对象而不是模糊子串匹配。
4. 读取合同输出名与字段。常见直接映射：

```json
{"figure":{"type":"path","required":true,"value":"figure.png"},
 "labels_check":{"type":"path","required":true,"value":"labels_check.json"}}
```

也必须容忍字段列表、`fields/properties` 包装、JSON Schema 的 `required` 数组、嵌套对象和别名。`figure` 类字段取图片相对路径，`labels_check` 类字段取核对 JSON 路径；若合同仅规定类型 `object/array` 则填核对对象/数组。未指定的自定义必填字段不得编造，记录为 `null` 并让总状态为 `needs_review`。缺合同才默认 `/app/output/figure.png`、`/app/output/labels_check.json`。最终根元数据固定是 `/app/output/result.json`。

## 2. 规划 `plan.json`

用真实观察把事实表写成 `/app/work/plan.json`。这是后续唯一编辑依据。坐标统一为原图像素 `[x0,y0,x1,y1]`、左上为原点、右/下边界开区间；若输入是 `[0,1]` 归一化 xyxy，代码会乘宽高转换。先打开原图（含放大裁剪）定位，也可用可选 OCR 仅作定位：

```bash
python /skills/weekly-skill/scripts/textclinic.py scan --image /input/original.png --work /app/work --lang auto
```

`scan` 写 `ocr_scan.json`，`scan_id` 可引用 `W###/L###`，但 OCR 文本**绝不是拼写或科学事实来源**；只用它找位置，仍要目视确认框确实包住完整旧墨迹。无 Tesseract 时直接目视量取像素框。

模板：

```json
{
  "case_id": "运行时原样复制",
  "target_language": "en",
  "untouched": [{"text": "MAPKs", "reason": "相似但正确的非目标标签"}],
  "untranslated": [],
  "edits": [{
    "id": "L01", "action": "replace", "old_text": "MAPs", "new_text": "MMPs",
    "bbox": [105, 82, 229, 118],
    "draw_box": [60, 46, 400, 146],
    "role": "sans", "bold": true, "italic": false,
    "font_size": 46, "min_font_size": 30, "max_lines": 1,
    "color": "auto", "background": "auto", "align": "center",
    "term_source": "task.md 第 2 节修正表", "needs_confirmation": false
  }]
}
```

关键规则：
- `target_language` 仅 `en/zh/bilingual`（`auto` 只在输入确为保持原样且你能确定无需语言门禁时）；它描述本案例唯一要求的输出，不凭题面语言推断。
- 每个目标一个不重叠的 `id`；同一标签的多行是一个 edit。`action`：`replace`（新文不能为空）、`delete`/`erase`（整标签删除；`new_text` 为空）、`keep`（仅声明保护、不授权改像素）。
- `bbox` 恰好覆盖旧文字全部可见墨迹，包含重音、上下标、标点。太紧会残留旧字；太大易把图形采样成背景。归一化坐标仅在整组都位于 0–1 时识别。
- `draw_box` 是允许重新排字的局部区域，通常覆盖原标签所在节点/空白区；**不得含需要保护的轴线、箭头、图标、曲线或其他文字**。省略时程序从 `bbox` 四周推断连续底色空区，推断不合适就显式写。新文字与老文字都只能占 `bbox` 擦除范围与 `draw_box`。
- `erase_box = bbox` 四周扩 `erase_pad` 像素（0–24，默认 0）。`background`：`auto` 重建采样到底色；明确纯色用 hex/RGB 或 `"solid"`；横向/纵向线性渐变用 `"horizontal"/"vertical"`。衬线/无衬线/等宽用 `role: serif|sans|mono`。`font_size` 是期望像素字号，省略约为旧墨高的 1.22 倍；`min_font_size` 默认其 62%，不得为硬塞文字低于可读下限。`min_scale` 可改比例。
- `max_lines` 省略时：变长超过 1.35 倍或含换行则最多 3 行，否则 1 行；可设 1–8。`forced_lines` 是字符串数组时拼接后必须与 `new_text` 逐字符相等，否则审计失败。软换行不能丢词；`line_gap_px`/`line_gap_ratio` 调行距，`align: left|center|right`，`padding_px` 留边。
- `color` 默认从原墨迹主色核采样；若原标签带多色或贴图形，显式给准确色。`role/bold/italic/font_family` 应服从 `font_rules.json`；`font_file/latin_font_file/cjk_font_file` 可显式指定本机实际存在的字体文件。实际使用的字体、备用字形、字号、行、实测框写入报告；不要伪称原字体。
- 双语在 `new_text` 内用 `\n` 明确给出两行，例如 `"CD8⁺ T cell\nCD8⁺ T 细胞"`，设 `max_lines:2`；程序对拉丁与汉字逐字选择字体回退。只生成案例要求的版本，不附带额外语言图。
- 待确认术语不要偷译为已确认文本；放入 `untranslated`，相应目标仅保留原文并将最终状态交给语言/核对门禁。`notes`、`term_source` 可追溯。

完整字段/别名/合同规则见 [references/PLAN_AND_CONTRACT.md](references/PLAN_AND_CONTRACT.md)。

## 3. 主路径：确定性局部排字

对白底、纯色节点、规则流程图或单色/线性渐变等可安全重建背景的位图，优先用真实字体逐字重排，保证科学符号精确且框外逐像素不变：

```bash
python /skills/weekly-skill/scripts/textclinic.py apply \
  --plan /app/work/plan.json --original /input/original.png \
  --work /app/work --out /app/output/figure.png

python /skills/weekly-skill/scripts/textclinic.py audit \
  --plan /app/work/plan.json --original /input/original.png \
  --candidate /app/output/figure.png --work /app/work \
  --output-dir /app/output --case /input/case.json
```

`--out`/`--candidate` 必须是合同指定的最终图片相对路径（未指定才 `figure.png`）。`apply` 只在完整排字成功后同时提交擦除与新字；放不下时不擦原标签，退出码 `2`。`audit` 必须紧接着针对最终候选再跑。

`audit` 只有以下全部成立才退出 `0`、`all_verified:true`、状态 `ok`：
- 候选哈希等于刚生成的 `render_record.json`，画布尺寸不变，确有可见修改；
- 每条替换的实测墨迹框非空、在 `draw_box` 内，实际行拼接与 `new_text` 逐字符等价，语言门禁通过，目标确有旧墨；
- 每条删除的旧框确有旧墨，擦除区域逐字节等于重建的干净背景，且无残留；
- 允许区之外改动像素恰为 `0`（RGBA/像素审计证据都在 `pixel_audit`）；
- 所有合同必填字段已绑定真实产物。

退出 `2` 仍会把诚实报告落盘为 `needs_review`。按 `issues` 修正 plan 后可重跑，但**不得手改 `verified`、像素数或伪造通过**。若是空间不够：优先找原节点/邻接空白区扩大 `draw_box`（不能压图形），或允许 2–3 行、适度缩小到可读下限；不能通过删科学词、缩写、改错符号或压住图形解决。若试排仍失败，保留的原图区域不是完成品，转生成式回退或如实报告。

`labels_check.json` 含 `case_id,target_language,all_verified,total_labels,verified_count,labels[],pixel_audit,warnings,limitations,issues` 等；每条有原文/期望文/实际行、字体文件与族、字号、`old_bbox/new_bbox/measured_ink_bbox`、`old_ink_pixels`、`changed_pixels_in_edit`、`erased`、`verified` 和验证方法。`result.json` 根层有 `case_id/status/all_verified/figure/labels_check/pixel_audit/...` 并按 `output_contract` 镜像所有声明字段。未做 OCR/VLM 语义回读时 `ocr_readback` 保持 `null`。

## 4. 生成式局部编辑回退（环境提供生图/修图模型时）

遇到照片、纹理/复杂渐变背景、原字形或图形遮挡、字体缺失、确定性约束无法安全排下，或平台要求实际调用图像编辑模型时，使用真正的图像编辑通道；不要用纯文本模型“描述一张图”冒充已生成图。

1. 先运行 `prompt` 生成严格局部编辑指令：

```bash
python /skills/weekly-skill/scripts/textclinic.py prompt \
  --plan /app/work/plan.json --image /input/original.png \
  --work /app/work --out /app/work/generation_prompt.txt
```

2. 把**原始实际图稿**与提示词交给上下文中可用的图像编辑模型/工具，只编辑授权标签。禁止要求模型重排全图、加说明文字、改箭头/数据或新增水印。保存每轮模型实际返回的原生 PNG 至 `/app/work/candidates/roundNN.png`，不覆盖原图。根据预算最多做少量局部修复轮次，优先一次正确；不能把原图复制当成模型返回。
3. 对**实际返回图**逐标签放大目视读回，可辅以 OCR，但 OCR 仅辅助。记录你实际看见的全文、读回方法、区域证据、是否清晰/无重叠/无裁切；读不清就写 `actual_observed:null`，不要抄期望文。`/app/work/observations.json` 模板：

```json
{
  "model": "运行时实际模型/工具名", "attempts": 1,
  "labels": [{
    "id": "L01", "actual_observed": "MMPs", "method": "visual_readback",
    "evidence": "放大 200% 查看中央红色标签：M-M-P-s，无残影",
    "layout_ok": true, "overlap_free": true, "clipped": false, "garbled": false,
    "observed_bbox": [87, 79, 245, 119], "font_estimate": "bold sans-serif",
    "notes": "背景为连续白色，无矩形接缝"
  }],
  "limitations": ["若有未测项，如实写明"]
}
```

删除项只有确认区域已无可见文字时写 `"actual_observed": ""`；看不清写 `null`。`method` 用实际做过的 `visual_readback/ocr/pixel_exact` 等；`evidence` 必须是实际观察。`layout_ok` 只有确实看清完整、可读、不重叠不压关键图形时才为 `true`。未实测的字体就留空或写估计，不伪造精确字号/墨迹框/OCR。

4. 落盘并独立测量：

```bash
python /skills/weekly-skill/scripts/textclinic.py report-generative \
  --plan /app/work/plan.json --original /input/original.png \
  --candidate /app/work/candidates/roundNN.png \
  --observations /app/work/observations.json --work /app/work \
  --output-dir /app/output --case /input/case.json
```

该命令把**实际候选原样导出**到合同图片路径（若路径不同，字节不变），用 Pillow RGBA 差异独立测量总变化与允许区外像素，并写 `labels_check.json`/`result.json`。生成式记录只用实际读回与实测像素：不填虚假的字体名、精确新墨迹框或背景重建通过；未实测值为 `null`。只有每个目标读回逐字/语言正确、布局被确认、外区改动为 0、画布不变且合同字段齐全才 `all_verified:true`；否则诚实 `needs_review`。生成式导出细节与逐项判定见 [references/GENERATIVE_FALLBACK.md](references/GENERATIVE_FALLBACK.md)。

模型不可用、返回非 PNG、候选错字/漏字或改动外区时：不要伪造成功。保留最好的一轮实际候选并用 `report-generative` 记录真实分数状态（读回不通过自然为 `needs_review`）；若根本没有可用实际候选，明确 `blocked` 原因，仍把 `result.json` 写成含真实 `case_id`、`status:"needs_review"` 与全部可绑定字段的诚实报告。不要清空已存在的真实产物路径。

## 5. 交付前闸门

- [ ] `/app/output/result.json` 是 UTF-8 合法 JSON，含真实 `case_id`、`status`、`all_verified` 及 `output_contract` 每个声明字段；必填未知字段为 `null` 且总体不得为 `ok`。
- [ ] 合同图片真实存在、PNG 可解码、尺寸与输入一致、内容确为目标语言/文字；不是只写了提示词或计划。
- [ ] 核对文件真实存在、`case_id` 一致，覆盖每个目标（含删除）；未做的 OCR/VLM/字体/精确框不冒充实测。
- [ ] `all_verified:true` 时外区改动实测为 `0`、每条目标通过；若失败，读 `issues/warnings/limitations` 再修，或在预算内诚实降级。
- [ ] 交付说明用证据说话：报告实际产物、验证方法、残余限制，不报告未测得的准确率、分数或模型效果。

## 6. 包内分工

| 文件 | 职责 |
|---|---|
| `SKILL.md` | 入口、事实锁、工作流、失败降级和交付闸门。 |
| `scripts/textclinic.py` | 统一 CLI：`doctor/inspect/scan/prompt/apply/audit/report-generative`。 |
| `scripts/textclinic_lib/common.py` | UTF-8 JSON、哈希、颜色/语言/框/逐字等价等公共规则。 |
| `scripts/textclinic_lib/fonts.py` | 发现系统字体，按角色/粗斜体排序，逐字检查 cmap/字形回退。 |
| `scripts/textclinic_lib/layout.py` | Pillow 实测字宽、平衡换行、字号搜索、双语两行、真实抗锯齿 alpha 绘制。 |
| `scripts/textclinic_lib/contract.py` | 适配异构 `output_contract`，镜像真实字段，保留 `0/False`。 |
| `scripts/textclinic_lib/raster.py` | 背景采样/重建、plan 规范化、确定性合成、逐像素审计与报告。 |
| `scripts/textclinic_lib/reporting.py` | 生成式候选的实际读回记账、原样导出、RGBA 差异与诚实门禁。 |
| `references/PLAN_AND_CONTRACT.md` | 完整 plan 字段、合同形态、报告 schema 与退出码。 |
| `references/GENERATIVE_FALLBACK.md` | 提示词、轮次、观察协议与生成式边界。 |
| `tests/selftest.py` | 自备合成样例的端到端回归，产物写到包外。 |
