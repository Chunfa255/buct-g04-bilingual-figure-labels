# 本地输入、输出和边界

## 环境

历史版本云端实测为 Python 3.12.16、Pillow 13.0.0、fontTools 4.61.1、lxml 6.1.1、Inkscape 1.4、Fontconfig 和 Noto Sans CJK SC Regular。字体由系统提供，包内不含字体。使用运行环境已经提供的工具，若自建 Debian 类环境，可在获准安装后使用下列命令。脚本执行无需联网。

```bash
apt-get install fontconfig fonts-noto-cjk inkscape
python3 -m pip install Pillow==13.0.0 fonttools==4.61.1 lxml==6.1.1
fc-match -f '%{family}\n' 'Noto Sans CJK SC'
```

用 `fc-match` 核实确切字体族，脚本拒绝静默替代和缺字。字体集合按 Fontconfig 返回的文件与面索引读取。SVG 也提供 rsvg-convert 备用分支，本次未验证该分支。PNG 入口本身无需 Inkscape，完整测试需渲染合成 SVG。

## 计划文件

[合成输入](../examples/case.json)、[原图](../examples/bench.svg)和[任务说明](../examples/task.md)演示本工具自己的字段。平台真实结构以给定案例为准。若使用 `--plan`，案例标识和类型必须与原案相同，输出契约、原图和修改权限以原案为准。脚本读取并哈希任务说明，语义对照由 Agent 负责。

| 字段 | 约定 |
|---|---|
| case_id | 保留非空字符串或整数 |
| source | 本地 SVG / PNG，绝对路径或相对计划文件的路径。可选 source_sha256 锁定确认过的原图 |
| language | zh、en、bilingual 或 zh-en、en-zh。bilingual 默认为先中后英 |
| font | family 为已安装常规字族。min_size 与 max_size 是 6 到 500 间的整数像素。固定字号令两者相同 |
| protected | 可选禁止编辑矩形数组。每个矩形与标签框均使用左上为原点的 [x,y,宽,高] 整数像素，右、下边界不含 |
| labels | 1 到 100 个目标。只需给要求语种的文本 |
| output_contract | 简单必填键列表或含 required / properties 的对象。下方说明支持的嵌套校验 |

每个目标含原文 before、目标 box、文字前景 fill（#RRGGBB）、所需 zh 和/或 en。每个字符串限 512 个可打印字符，禁止内嵌换行。可选 evidence 记录来源，align 可选 left / center / right，padding 为 2 到 100 的整数像素，默认 6。可逐项提供已批准的 min_size、max_size。PNG 还须指明唯一 id、background（#RRGGBB）及 confirmed_text_only 为 true。该确认必须来自实际核查。

### SVG 定位

before 必须是单个 text 元素及其 tspan 的完整文字，包括空格。不会按前缀、子串、大小写变化或相似字符匹配。

1. 提供 id 时严格按原图现有 ID 查找，再核对原文及位置。写错不回退。可将有 ID 与无 ID 的不同目标放在同一计划中，授权框不得重叠。
2. 对无 ID 的 text 省略 id，给出精确 before 和明确授权的 box。[双面板示例](../examples/anonymous/case.json)只修改第二个同名标签。程序在临时副本中按文档顺序生成不碰撞的确定性标记，用 Inkscape 查询文字边界，并验证加标记前后整图像素相同。授权框内必须恰有一个完整候选，不得有跨边界的同文候选。不在授权范围内的同名文字保持原样。
3. 若原图所有 text 都没有 ID，而旧计划仍带有用于记录请求的 id，核对后可显式使用 `python3 scripts/labelproof.py CASE.json OUT --anonymous-svg`。此时原计划编号记为 request_id。任一 text 已有 ID 时禁止该模式。

无 ID 定位要求可度量的水平 text，具有单值数值 x、y（可带 px）。默认拒绝变换、遮罩、独立定位的子段、不可测量的同文节点。该分支要求 Inkscape，无法核验时不使用锚点估计。原图保持原样，临时标记不会写入最终 SVG。labels.json 中 id 是测量时的临时标记，match 为 exact_box，svg_text_index 是 text 元素从零开始的文档序号，exact_candidates 是全图同文数，matches_in_box 为完整命中数，original_extent_xywh 为原字形的实测像素边界。回读成品应使用序号和原始证据，不应按临时标记查找。

- ambiguous_target 表示框内有多个完整候选。partial_target 表示文字跨框，outside_target 表示同文均在框外。
- no_exact_text 表示没有完全匹配的原文。unverified_position 表示坐标或字形边界不可验证，missing_scope 表示缺少原文或授权框。
- id_required 要求回到原图真实 ID。probe_changed 表示临时标记影响了外观。以上情况都返回 2，拒绝发布图稿。

### 画布与资源

画布宽高为整数像素，viewBox 缺省或与像素一致。支持静态基本图元与分组，目标避免变换、遮罩和外部样式。拒绝外部资源、嵌图、动态内容和非白名单元素。SVG 最大 8 MB。PNG 仅单帧 RGB / RGBA，编辑区需不透明。两类图均至多 1600 万像素。

## 结果与核对

示例运行成功后，输出目录包含以下文件。文件名仅属本地约定。

| 文件 | 内容 |
|---|---|
| figure.svg | 仅 SVG 来源，保留非目标结构与可编辑 text/tspan |
| figure.png | 真实渲染或 PNG 原尺寸叠字 |
| labels.json | 每项原文、目标文字、行次、语言、坐标、字号、字形像素范围和证据 |
| result.json | case_id、status、sources、artifacts、label_checks、checks、uncertainty 及契约检查等 |

示例中第一个目标的文字将为“横向偏移 8 μm”和“Lateral offset 8 μm”。这是合成示例。

排版按字体度量尝试字号，优先少换行，同样行数下平衡行宽，优先在相邻的空格处断行，减少从汉字中间切开。数字和常见单位表达式尽量整体保留。行尾 ASCII 空格保留在原文和输出记录中，不占可见行宽，拼回时不插入分隔符。每项最多 12 行。实际渲染复核文字区有墨迹、各行之间有空隙、边缘无裁切；峰值对比度低于 3 或背景无法测量时标为部分完成。阈值属于工具提示，不能替代人工阅读。透明背景需在目标底色上复看。

常见问题包括 source_mismatch（旧文字不符）、source_position（位置不符）、overlap（框重叠）、busy_background（混入图形）、no_fit（最小字号仍排不下）、missing_glyph（缺字）、outside_changes（外部像素变化）和 unconfirmed_edit（PNG 未确认）。校对原始证据后再改计划。已有同名目标时保留旧文件并返回 2。无法启动 Python 或依赖或无法写目录时需由调用方另行记录错误。

可选 --translated-svg 仅允许 text 或祖先 g 的 translate(x[,y])，每层最多一次；不可用其他变换。要求 Inkscape。translation_xy 为非零累计平移，lines 仍然记画布坐标；SVG 的 tspan 在局部坐标系中定位。

SVG 和 PNG 均可使用备用字体。font.fallback 可显式指定获授权的第二字体族，仅补足主字体没有的字形。两个字族须已安装、合并覆盖目标文字。SVG 使用渲染器的字体列表，实际字体选择和字距可能因平台而异，需查看最终图。禁止用近似字符代替缺字。


## 1.6-rc2 的校验边界

PNG 启用备用字体时，每行的 `font_runs` 记录 `font`（primary 或 fallback）、`text` 和相对行起点的水平像素偏移 `dx`。用累计字宽计算各段起点，共用基线。跨字体切开组合附标时拒绝绘制。不支持任意复杂文字塑形。两种字体都缺字会报 missing_glyph。

### PNG 可选的独立底图核验

- 旧格式保留，要求真实核实框内只有旧文字和指定纯色背景。四边纯色检查无法排除框内短线。
- 有独立证据时，计划顶层给出 `raster_evidence`，其中 `clean_plate` 和 `old_glyph_mask` 两项分别是含 `path`、`sha256` 的对象。路径以计划文件所在目录为基准，哈希使用真实文件的 64 位小写十六进制 SHA-256。无字底图为同尺寸 RGB/RGBA PNG，遮罩为同尺寸 1 位或 L 模式 PNG，0 禁止擦除，255 为获准移除的原字形像素。每个标签同时给出 `erase_box`，以原图像素 [x,y,宽,高] 表示，须完全落在对应 `box` 内。仍要求 background 和 confirmed_text_only。
- 先由独立图层或明确授权材料确定旧字遮罩。严禁由候选底图与原图的差分反推授权。哈希只能验证文件一致，证据来源须另外核实。原图与底图的差异必须逐像素等于该遮罩，白色像素只能出现在各擦除框内。仅按遮罩移除旧字。底图中的整个绘制框必须为指定不透明纯色，非纯色背景或其他图形仍拒绝。检查每个标签的 erased_pixel_count，核对保护区像素。证据不全、哈希错误、遮罩不符或超出范围时，不得退回整框填色。

### 计划与契约

`--plan` 合并原案和计划内的像素保护矩形，原案有 source_sha256 时始终校验。对声明 before 和 [x,y,宽,高] 的本地标签，原图须相同或逐字节一致。每个计划框必须完整落在唯一对应的原授权框内，原文和已有 ID 须匹配，不能重复领取同一标签。不得删改原案已有的擦除框和底图证据哈希。单版本本地格式还核对标签总数、语言顺序和逐字目标。bilingual 与 zh-en 同序。异构输入、多版本和匿名映射仍需核实字段语义及真实授权。脚本不能由自然语言自动推断保护区。

`output_contract` 支持顶层必填键列表，或含 required 或 properties 的对象。嵌套支持 type 的单一类型、required 字符串数组、properties 字段子约束和 items 单一数组元素约束。类型按本地 JSON 解析结果保守核验，不将布尔值视作整数。已知必填项缺失记录在 contract_check.missing，类型冲突或不支持的约束记入 issues，状态为 partial。不会解析外部引用或打开契约指定的路径。文件名、路径、额外约束和交付语义由 Agent 按原案复核。

断行按常见单位符号和组合式保护数字与单位，例如 12 μm、(2.0 ± 0.1) ms 和 1.5 × 10⁻³ mol·L⁻¹。数值后普通单词允许换行。单位列表不穷尽所有专业写法，遇到罕见单位须复核成图。
