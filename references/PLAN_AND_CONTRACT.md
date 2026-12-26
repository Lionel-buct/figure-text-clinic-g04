# Plan、输出合同与核对 Schema

本文件是 `SKILL.md` 的细节参考。运行时输入永远优先于这里的默认值。

## 1. 输入盘点与别名

`inspect` 不翻译事实，只报告真实文件、图像尺寸/模式/哈希、`case.json`、`task.md` 与 `resources.yaml` 摘要。常见辅助文件包括 `font_rules.json`、`capability_scope.json`、可选 `terms.json` 或已确认词表。先打开原文件，以实际键为准。

| 事实 | 常见来源/别名 | 规则 |
|---|---|---|
| case id | `case.json.case_id`，回退 `id`；`inspect_report.json` 保留原样 | 最终 `result.json` 与逐标签报告必须一致。 |
| 目标语言 | `target_language/target_lang/output_language/language/language_mode/lang`，可能在 `request/task/input/settings/requirements` 内；`task.md` 只作补充。 | 仅 `en/zh/bilingual`；题面是中文不等于输出中文。 |
| 原图 | `original.png` 或实际文件清单中的源图，可能是其他名称/子目录 | 以 `inspect_report.json.files[].image` 找真实尺寸；不要硬编码只找 `original.png`。 |
| 目标标签 | `labels/edits/targets/corrections/annotations` 等实际结构；任务书表格 | AI 阅读后逐条写入 `plan.json`；单靠脚本猜字段不可靠。 |
| 旧文/正确文 | `old_text/original_text/source_text/current_text`；`new_text/corrected_text/target_text/text/replacement/target` | 准确文本逐字锁定；双语表通常含 `zh/en/bilingual` 列，按目标语言选全文。 |
| 位置 | `bbox/box/bounds/region/label_bbox/text_bbox`，或对象/面板说明 | 像素 xyxy 或全为 0–1 的归一化 xyxy；说明不明确时目视定位。 |
| 字体要求 | `font_rules.json`/`font_rules` 字段/任务书 | 映射为 `role/bold/italic/font_family` 或实际存在的 `font_file`；报告实际字体。 |

## 2. `output_contract` 适配

`contract.py` 支持以下形态并只把声明字段镜像到 `result.json` 根层：

1. 直接字段映射：`{"figure":{"type":"path","required":true,"value":"figure.png"},"labels_check":{...}}`。
2. 字段列表：`["case_id","status","output_image","labels_check"]`。
3. 包装：`{"fields":{...}}`、`{"properties":{...}}`、`{"outputs":{...}}`；包装层 `required` 数组合法限定必填名。
4. JSON Schema：`{"type":"object","properties":{...},"required":[...]}`；仅 `required` 数组是正式必填，其他已声明属性仍镜像，能绑定则填真实值，否则 `null`。
5. `{"required":["case_id","status","output_image","labels_check"]}` 或 `required_fields` 简写。
6. 本地 `$ref`、`allOf/oneOf/anyOf` 的浅层合并、`fields` 内对象类型嵌套与 `outputs` 嵌套。未知普通必填字段绑定为 `null`，列入 `contract_unresolved_fields`，总状态降为 `needs_review`。

常用字段映射：
- 图片：`figure/output_image/updated_image/edited_image/result_image/image/image_path/figure_path/updated_figure/edited_figure/output_figure/result_figure/updated_figure_path/edited_figure_path/output_figure_path/final_image/final_figure/image_file/figure_file`。有 `value` 时该路径即权威输出相对名；无值用 `figure.png`。
- 核对：`labels_check/label_check/label_checks/labels_verification/label_verification/labels_check_path/label_audit/label_audit_table/labels_audit/label_audit_path/verification_path/labels_report`。类型 `path/string` 写核对文件相对路径；类型 `object/array/json` 直接把核对对象/数组放进结果。
- 语义：`case_id` 复制；`status` 为 `ok` 或 `needs_review`；`all_verified/all_pass/passed/complete` 用真实总判定；`pixel_invariance/pixel_preserved` 用实测外区零变化；`edit_method` 区分 `deterministic_font_surgery` 与 `localized_image_edit_model`；`warnings/limitations/issues/summary` 用真实记录。
- 计数：`total_labels/label_count`、`verified_count/passed_count`、`failed_count`；合法的 `0`、`false`、空数组都视为已绑定，只有 `None` 是缺失。
- 其他带字面量 `value/default/const/enum` 的声明按合同，不编造测量。未知且没有真实值的必填项不通过。

输出根默认 `/app/output`；若 `case.json` 另有明确 `output_root` 且运行时允许写该处，可由执行者按实际环境解释，但统一约定最终元数据仍是 `/app/output/result.json`。图片路径应让 `resolve_output_path(output_dir, value)` 指向真实可解码文件。

## 3. `plan.json` 字段字典

| 字段 | 默认/取值 | 说明 |
|---|---|---|
| `case_id` | 应写真实值 | 缺失时审计回退 `case.json.case_id/id`；计划应主动记录。 |
| `target_language` | `en/zh/bilingual/auto` | `auto` 仅保持原语言，不触发翻译；审计回退 case。 |
| `untouched` | `[]` | 非目标保护说明，写入报告并在生成提示词列出。支持字符串或 `{text,reason}`。 |
| `untranslated` | `[]` | 因缺确认译文而未处理项，不得静默忽略。 |
| `defaults` | `{}` | 对本 plan 所有 edits 合并的默认属性，可减少重复。 |
| `edits[].id/label_id/name` | 自动 `E01` | 稳定、唯一、便于逐标签追溯。 |
| `action/operation/op` | `replace` | `replace/delete/remove/erase/keep`；非 keep 且 `new_text` 空视为 delete。 |
| `old_text/original_text/source_text/current_text` | `""` | 原图旧文完整值；用于核对与记录。 |
| `new_text/corrected_text/target_text/text/replacement` | `""` | 目标准确全文；replace 必须非空且逐字符保留。 |
| `bbox/box/bounds/region/label_bbox/text_bbox` | 必需 | `[x0,y0,x1,y1]` 原像素、左上原点、右/下开区间。 |
| `scan_id` | 无 | 可选：引用 `work/ocr_scan.json` 的 W/L id 自动取框，仍需目视检查。 |
| `draw_box/allowed_box/layout_box/available_box/target_box` | 由底色推断 | 授权局部排字区域；新墨迹必须完整落入。 |
| `background` | `auto` | `auto/solid/sample` 用采样主底色；hex/RGB 明确纯色；`horizontal/vertical` 线性插值重建。 |
| `background_tolerance` | `22` | 与底色 RGB 欧氏距离阈值；决定旧墨计数/推断空区，一般 16–35。 |
| `erase_pad` | `0` | 在 bbox 外扩 0–24 px；只对确有足够留白的旧墨边缘使用。 |
| `color/text_color/font_color` | `auto` | 从旧墨最深主色簇采样；可给 `#RRGGBB`、颜色名或 `[r,g,b]`。 |
| `role/style/font_role` | `sans` | `sans/serif/mono`；`font_family` 中 Times/宋体等也会提示 serif，Consolas 等提示 mono。 |
| `bold/is_bold`、`italic/is_italic` | 按 weight/font_style | 真正选择粗体/斜体字体面；缺失时选择最接近并记录实际文件。 |
| `font_file/latin_font_file/font_path` | 自动 | 可选本机字体绝对/可解析路径；CJK 单独 `cjk_font_file/cjk_font_path`。 |
| `font_size/font_size_px` | 约旧墨高×1.22 | 期望字号像素，最低 4。 |
| `min_font_size/min_font_size_px`、`min_scale` | max(8,期望×0.62) | 可读下限；不会低于 4。放不下应失败而不是无限缩小。 |
| `max_width`、`max_height` | draw_box 内尺寸 | 可再收紧可用宽/高像素。 |
| `padding_px` | max(2,旧高×0.06) | draw_box 四周内缩。 |
| `max_lines` | 1 或 3 | 1–8；变长或含换行默认允许 3。显式 newline 至少对应行数。 |
| `forced_lines/lines` | 无 | 指定断行数组或换行字符串；拼接去硬换行后必须逐字符等于 `new_text`，不做静默纠错。 |
| `align` | `center` | `left/center/right`；以原 bbox 中心为锚再夹到 draw_box。 |
| `gap_px`、`gap_ratio` | 无、`0.20` | `line_gap_px` 优先；否则约字号×比例。 |
| `notes/term_source/needs_confirmation` | 空/false | 证据、术语来源、是否待确认。 |

`keep` 不授权任何像素改动（允许遮罩为空）。同一非 keep 目标 bbox 相互重叠会报 issue，应合并成一个标签或修正位置。非法背景/颜色会退回采样并记录 warning/issue，不等于原始要求已完成。

## 4. 换行、字号与字体回退

- 单位是真实字体 advance 测宽；在每个字号从期望值向下搜索，每个候选布局真实绘制到透明 RGBA 后裁到非零 alpha 的墨迹框，记录实测宽高，不靠字符数估算。
- 拉丁文只在空白或可行标点断行，过长单词不强行劈开；中文按标点/虚词等自然边界优先，若连续汉字断行可读性更差会尝试最多约 16% 的轻微缩小来换取标点/虚词边界；仍放不下才接受最优可行断行。平衡代价偏好两侧不过短，不删字。固定 `forced_lines`/显式 `\n` 不重排。
- 字体发现跨 Windows/macOS/Linux：系统字体目录、`~/.fonts`、`~/.local/share/fonts`、`LOCALAPPDATA`；可用环境变量 `TEXTSURGEON_FONT_DIRS` 添加目录。每个 Unicode 码点检查实际 mask/advance 与缺失字形；拉丁按 sans/serif/mono+粗斜体优选，CJK 另选黑/宋类，希腊/上下标/数学符号逐字回退 Arial Unicode/Segoe UI Symbol/STIX/DejaVu/Noto 等可用面。报告每个实际字体文件与索引。
- Arial 等拉丁主字体不含的下标/上标可能由独立符号字体绘制，视觉字号与基线由 FreeType 度量；这是真实逐字回退，不声称单一字体覆盖全部。目标环境字体缺失时 `apply` 不会输出错字；转生成式或如实报告。

## 5. 背景重建边界

- `auto`：在 bbox 外 5 px 环带按粗 RGB 桶取最多像素簇中位数作底色；适合白底和纯色节点。`solid/#hex` 可强制准确底色。擦除矩形内所有像素被替换成该背景。
- `horizontal/vertical`：从擦除框两侧/上下邻近 3 条像素中位数作端点，逐行/列线性插值；适合可近似线性的规则渐变。不重建纹理、噪声、照片、多方向光影、跨文字的真实曲线。
- `draw_box` 推断只沿与采样底色接近的方向扩，不由语义知道哪里是保护图形。带轴、箭头、图标、相邻文字的拥挤处务必显式设安全局部框；若没有安全空区，确定性路径应停止，不要压住关键图形。

## 6. 报告与退出码

`apply`：
- 退出 `0`：每个非 keep edit 已真实合成且内部几何/内容检查通过；仍不是最终验收，必须再 `audit`。
- 退出 `2`：plan issue、约束放不下、缺字形、删除目标无旧墨；`work/render_record.json` 记录 `fit/lines/tried_px/fonts/issues`，失败替换保留原像素。

`audit` 写合同核对文件与 `/app/output/result.json`：
- `0`：`all_verified:true,status:"ok"`。要求候选哈希等于最新确定性渲染输出、画布未变、每条 verified、有可见修改、外区 changed=0、语言/合同通过。
- `2`：`all_verified:false,status:"needs_review"`，真实差异仍在 `pixel_audit/labels[]/issues`。不要手改结果。

关键确定性字段：
- `pixel_audit.changed_pixels_total / inside_allowed / outside_allowed / allowed_pixels_total / fully_preserved_outside_allowed`；`original_sha256/candidate_sha256/render_record_sha256/candidate_matches_render_record`。
- 每条 label：`id,action,original_text/old_text,corrected_text/new_text/expected_text,language,target_language,bbox,old_bbox,erase_box,allowed_draw_box,allowed_box,new_bbox/rendered_bbox/measured_ink_bbox,lines,line_count,line_gap_px,font,font_family,fonts,font_files,size_px/font_size_px,requested_font_size_px,accepted_font_size_px,tried_px,text_color,background_color,fit,overflowed,content_equivalent,within_draw_box,old_ink_pixels,changed_pixels_in_edit,erased,verified,verification_method,ocr_readback(null),issues,notes,term_source,needs_confirmation`。
- 顶层：`schema_version,case_id,target_language,language_mode,total_labels,total_corrections,verified_count,failed_count,all_verified,all_pass,edit_method,summary,pixel_audit,pixel_invariance,labels,checks,untouched,untouched_labels,untranslated,warnings,limitations,issues`。
- `result.json` 总有 `case_id,status,all_verified,target_language,edit_method,figure,labels_check,pixel_invariance,pixel_audit,outputs,summary,warnings,uncertainty,limitations,issues,contract_unresolved_fields`，随后叠加合同字段，最后强制 `case_id/status/all_verified` 与真实总判定一致。

`scan` 在无 Tesseract 时退出 `2` 并提示目视；有 Tesseract 时仅生成定位 TSV 的 `ocr_scan.json`，其识别文本不用于事实锁定，也不自动写入 `ocr_readback`。
