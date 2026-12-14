# 本地输入、输出和边界

## 环境

云端实测为 Python 3.12.16、Pillow 13.0.0、fontTools 4.61.1、lxml 6.1.1、Inkscape 1.4、Fontconfig 和 Noto Sans CJK SC Regular。字体由系统提供，包内不含字体。使用运行环境已经提供的工具，若自建 Debian 类环境，可在获准安装后使用下列命令。脚本执行无需联网。

```bash
apt-get install fontconfig fonts-noto-cjk inkscape
python3 -m pip install Pillow==13.0.0 fonttools==4.61.1 lxml==6.1.1
fc-match -f '%{family}\n' 'Noto Sans CJK SC'
```

用 `fc-match` 核实确切字体族，脚本拒绝静默替代和缺字。字体集合按 Fontconfig 返回的文件与面索引读取。SVG 也提供 rsvg-convert 备用分支，本次未验证该分支。PNG 入口本身无需 Inkscape，完整测试需渲染合成 SVG。

## 计划文件

[合成输入](../examples/case.json)、[原图](../examples/bench.svg)和[任务说明](../examples/task.md)演示本工具自己的字段。平台真实结构以给定案例为准。若使用 `--plan`，下列字段来自计划文件，但案例标识必须与原案例完全相同，原输出契约仍从真实案例读取。脚本读取并哈希任务说明，语义对照由 Agent 负责。

| 字段 | 约定 |
|---|---|
| case_id | 保留非空字符串或整数 |
| source | 本地 SVG / PNG，绝对路径或相对计划文件的路径。可选 source_sha256 锁定确认过的原图 |
| language | zh、en、bilingual 或 zh-en、en-zh。bilingual 默认为先中后英 |
| font | family 为已安装常规字族。min_size 与 max_size 是 6 到 500 间的整数像素。固定字号令两者相同 |
| protected | 可选禁止编辑矩形数组。每个矩形与标签框均使用左上为原点的 [x,y,宽,高] 整数像素，右、下边界不含 |
| labels | 1 到 100 个目标。只需给要求语种的文本 |
| output_contract | 简单必填键列表或含 required 数组的对象。仅检查顶层名称，复杂契约需 Agent 逐项完成 |

每个目标含唯一 id、原文 before、目标 box、文字前景 fill（#RRGGBB）、所需 zh 和/或 en。每个字符串限 512 个可打印字符，禁止内嵌换行。可选 evidence 记录来源，align 可选 left / center / right，padding 为 2 到 100 的整数像素，默认 6。可逐项提供已批准的 min_size、max_size。PNG 还须指明 background（#RRGGBB）及 confirmed_text_only 为 true。该确认必须来自实际核查。

SVG 用原图 text 元素 id，before 是该元素及其 tspan 的完整文字。原图缺少 ID 时，在工作副本中仅给已确认目标添加唯一 ID，将原始文件哈希及对象位置写入 evidence。用原图与副本的渲染比对确认未引入其他变化。画布宽高为整数像素，viewBox 缺省或与像素一致。支持静态基本图元与分组，目标避免变换、遮罩和外部样式。拒绝外部资源、嵌图、动态内容和非白名单元素。SVG 最大 8 MB。PNG 仅单帧 RGB / RGBA，编辑区需不透明。两类图均至多 1600 万像素。

## 结果与核对

示例运行成功后，输出目录包含以下文件。文件名仅属本地约定。

| 文件 | 内容 |
|---|---|
| figure.svg | 仅 SVG 来源，保留非目标结构与可编辑 text/tspan |
| figure.png | 真实渲染或 PNG 原尺寸叠字 |
| labels.json | 每项原文、目标文字、行次、语言、坐标、字号、字形像素范围和证据 |
| result.json | case_id、status、sources、artifacts、label_checks、checks、uncertainty 及契约检查等 |

示例中第一个目标的文字将为“横向偏移 8 μm”和“Lateral offset 8 μm”。这是合成示例。

排版按字体度量尝试字号，优先少换行，同样行数下减少行宽差异。数字和常见单位表达式尽量整体保留。分行的边界空格留在上一行，拼回时不插入分隔符。每项最多 12 行。实际渲染复核文字区有墨迹、各行之间有空隙、边缘无裁切；峰值对比度低于 3 或背景无法测量时标为部分完成。阈值属于工具提示，不能替代人工阅读。透明背景需在目标底色上复看。

常见问题包括 source_mismatch（旧文字不符）、source_position（位置不符）、overlap（框重叠）、busy_background（混入图形）、no_fit（最小字号仍排不下）、missing_glyph（缺字）、outside_changes（外部像素变化）和 unconfirmed_edit（PNG 未确认）。校对原始证据后再改计划。已有同名目标时保留旧文件并返回 2。无法启动 Python 或依赖或无法写目录时需由调用方另行记录错误。
