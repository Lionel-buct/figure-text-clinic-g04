# 生成式局部编辑回退协议

本协议用于环境提供的真实图像编辑模型，或确定性背景重建不适合的位图。评分看最终图稿与核对记录；口头声称“已调用模型”不等于存在实际候选。

## 1. 何时切换

优先确定性 `apply` 的场景：平坦/纯色/节点内底色、规则渐变、字体齐全，能真实排出全部字符且不覆盖保护图形。

改用生成式局部编辑：
- 背景是照片、纹理、复杂渐变或字形压在真实曲线上，矩形重建会破坏画面；
- 环境没有覆盖目标文字的字体（尤其复杂公式/罕见符号）而图像编辑模型保留了原字形；
- 目标可用空间非常紧，需要模型进行局部背景修复/重排，而确定性安全框放不下；
- 平台明确提供并要求使用图像编辑工具。即使使用生成式，仍先写同一份事实锁 `plan.json`，不改变精确文本/语言/授权目标。

## 2. 提示词与调用

`textclinic.py prompt` 根据规范化 plan 和实际原图尺寸输出提示词，包含：
- 画布精确宽高、保持尺寸/方向/背景/裁切/图形关系；
- 目标语言规则（英文保持英文、只用确认词表中文、双语每标签两行、不因题面中文而翻译）；
- 每个授权标签的旧文、准确新文、旧框、允许局部框、字体角色/粗体；删除项要求清掉全部字形与标点；
- 逐字符保留拼写、大小写、空格、标点、数字、正负号、单位、希腊字母与上下标，不缩短、不改写；
- 保护相似标签/箭头端点/节点/曲线/色标；只返回一张编辑图，不加说明/水印/外框。

调用约束：
1. 传给模型的图片必须是真实原图或上一轮真实候选（用于修复局部缺陷），不是文字描述生成的假图。
2. 一次只做授权局部文字手术；不要用文生图从零画整张科研图。
3. 保存工具真正返回的 PNG 字节到 `/app/work/candidates/round01.png`、`round02.png` 等；记录实际模型/工具名、轮次、原图/候选哈希。若工具仅返回其他格式，不要谎称 PNG，转换须记录且仅转换真实输出。
4. 轮次受运行时预算约束。通常一次；只有实际读回发现局部错字/溢出时，将具体局部缺陷反馈做有限修复（例如最多 3–4 轮），不要无界重试。仍失败就保留实际最佳候选并诚实降级。

## 3. 实际读回与填观察

对每个实际候选逐标签查看：肉眼放大/视觉工具为主要观察方式；OCR 可用于交叉检查但不得覆盖你实际看到的拼写，也不得由期望文本反填。多面板同文分别在对应 bbox 看。

`/app/work/observations.json`：

```json
{
  "model": "实际图像编辑模型/工具标识",
  "attempts": 1,
  "candidate_history": ["/app/work/candidates/round01.png"],
  "labels": [
    {
      "id": "L01",
      "actual_observed": "MMPs",
      "method": "visual_readback",
      "evidence": "放大 200% 逐字读取中央红色标签 M-M-P-s；笔画清晰，无旧 s/a 残影",
      "layout_ok": true,
      "overlap_free": true,
      "clipped": false,
      "garbled": false,
      "observed_bbox": [87, 78, 246, 120],
      "font_estimate": "红色粗体无衬线，接近原 Arial Bold",
      "notes": "允许区内有轻微抗锯齿差别；未测具体字体文件"
    }
  ],
  "warnings": [],
  "limitations": ["生成式重绘；未声称精确字体或背景像素重建"]
}
```

字段含义：
- `id` 对齐 plan。每个 plan edit（包括 delete/keep）都给观察；漏项记 fail/unknown，不能自动通过。
- `actual_observed`：你实际从**最终候选**读出的完整文字，可含观察到的换行。删除且确实看不到字为 `""`；模糊/遮挡/无法判断为 `null`，状态为 `unknown`。不要复制 `new_text` 除非视觉上确实相同。
- `method`：`visual_readback/visual_inspection/vision_readback/vlm/manual_visual/ocr/tesseract/pixel_exact` 之一，必须是实际做过的方法。`ocr_readback` 只有方法含 OCR 才在报告写入实际读回。
- `evidence`：非空字符串或结构化观察区域/放大说明；没有证据不能声称已核对。
- `layout_ok`：确实看见完整可读、未裁切、未重叠/压关键图形时才 `true`；省略/`false` 不通过。
- `overlap_free/clipped/garbled`：真实观察，明确 `false/true` 缺陷会使该标签失败。
- `observed_bbox`、`font_estimate` 是可选的**实际估计**；报告分别放 `rendered_bbox/font`，不会伪装成精确测量。`measured_ink_bbox`、`font_files`、字号、背景重建通过等仍保持 `null`/未声称。`verified` 是调用者观察，与程序能否匹配期望分开；`false/failed/unknown/needs_review/partial` 不会被程序抬成通过。

## 4. `report-generative` 实际做什么

```bash
python /skills/weekly-skill/scripts/textclinic.py report-generative \
  --plan /app/work/plan.json --original /input/original.png \
  --candidate /app/work/candidates/round01.png \
  --observations /app/work/observations.json --work /app/work \
  --output-dir /app/output --case /input/case.json
```

1. 验证 candidate 是可解码 PNG；用真实原图规范化 plan。若候选路径不等于合同图片最终路径，原样复制实际候选到合同路径（字节/哈希相同），并记录 warning。绝不生成/回退成原图冒充候选。
2. 用 Pillow 把原图/最终候选转 RGBA，逐通道最大绝对差，统计变化像素。授权遮罩仅为每个非 keep edit 的 `erase_box ∪ draw_box`；`keep` 不授权变化。实测 `changed_pixels_total/inside_allowed/outside_allowed/allowed_pixels_total`，不使用 NumPy 也能工作。尺寸变则 `changed_pixels_outside_allowed:null`、画布未保持、失败。
3. 对每条 plan edit：检查是否有实际观察、方法合法、证据非空；逐字符比较 `actual_observed` 与锁定文字（允许软换行造成的空白等价，不容忍错/漏/多字符）；删除必须实际观察为空；`en` 禁止汉字，`bilingual` 实际读回须同时含拉丁与汉字，`zh` 的纯拉丁内容仅给警告供确认批准缩写/公式；布局必须明确确认。null 不参与“猜对”。
4. 写 `labels_check.json`：每条有 `actual_observed/actual_text,status(pass|fail|unknown),verified,verification_method,evidence,observed_language,expected_text,old_bbox,allowed_box,lines,ocr_readback,font/rendered_bbox(null或估计),issues`，方法为 `localized_image_edit_model`。顶层像素审计/计数/告警/限制/生成元数据与确定性路径一致，并明确说明生成式不声称精确字体、新墨迹框或背景重建。
5. 仅当至少一个标签、每个标签 `verified:true`、画布不变、`changed_pixels_outside_allowed == 0`、无 plan/观察/合同 issues、合同必填字段均绑定真实值，才退出 `0`、`all_verified:true,status:"ok"`；否则退出 `2`、`all_verified:false,status:"needs_review"`。仍写合同镜像和真实路径（若已有实际候选），不删除产物、不虚报。

## 5. 常见生成式失败与处置

| 现象 | 处置 |
|---|---|
| 模型改了未目标文字/箭头/整图重采样，外区像素变化 >0 | 不通过；缩小编辑指令到单标签并给保护框重试，或改用确定性；仍超界就记录 needs_review。 |
| 英文目标出现汉字/多语言 | 逐字报告不匹配，语言门禁拒绝；用明确提示重试，不因题面中文而接受。 |
| 新长标签被截断、少 `≥/²/⁻⁶`、空格标点变 ASCII 近似 | `actual_observed` 如实记录错误全文，该条 fail；针对局部缺陷修复。不能把错误实际值写成期望值。 |
| 删除后仍有残影/矩形补丁 | 实际读回不能写空；记录问题。可做局部背景修复，或安全纯色时改走确定性。 |
| 候选非 PNG/模型无返回/工具不可用 | 不生成假候选，不复制原图冒充；保留此前最好真实候选并按实际失败报告；无任何候选则诚实 blocked/needs_review。 |
| OCR 与目视冲突 | 拼写以清晰的目视实际观察为准，记录冲突；看不清就 unknown，不猜。 |

这些限制是有意的：文字事实精确、语言正确、实际交付与诚实记录优先于虚高的 `all_verified`。
