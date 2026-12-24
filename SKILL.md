---
name: 自动化处理图纸skill
description: 自动化处理图纸skill：五个独立流程，按用户点的那一个执行，不要混。① 三合一：把「楼层轮廓框 + 房间编号 + 房间名字」注入设备版 DXF/DWG（楼控/智能照明/能耗等机电图纸的数据初始化）；② 只保留建筑：把施工图整理成纯建筑 DXF（去设备/家具/标注/楼梯/电梯，只留墙柱门窗 + 房间名/楼层名，文字按内容过滤掉型号/尺寸/标高/做法说明）；③ 打印框：按楼层框批量出 1:N 截图 PNG；④ 加外框：按建筑上/下/左/右四个方向的最外点，加一个红色闭合框（打印流程用的外框）；⑤ 整图打印：没有楼层框、按模型空间全部内容范围出黑底彩色高清图（默认 8640px 宽、600 DPI）。触发词：自动化处理图纸、三合一、三合一图纸、轮廓框、楼层框、位置编号、房间编号、房间名注入、设备图纸叠加、只保留建筑、调用保留建筑流程、纯建筑、整理图纸、去掉多余文字、打印框、批量截图、出图、整图打印、总图打印、没有框、内容铺满、黑底彩图、加外框、加打印框、套红框、建筑外框、加红色边框、只保留设备。
agent_created: true
---

# 自动化处理图纸 skill

把一份"空间初始化版"图纸里的**楼层轮廓框**、**房间编号**、**房间名字**，
叠加到一份"设备版"图纸上，让设备点位能直接看到自己在哪一层、哪个房间。

典型场景：医疗/机电项目的数据初始化。设备版图纸只有设备点位，没有楼层框和房间编号；
空间初始化版有框和编号但没有设备。三合一 = 两者合并。

## ★★★ 第 -2 步：先认流程（五个独立流程，只跑用户点的那个）

本 skill 有**五个互相独立的流程**。用户点哪个就只跑哪个，**不要互相顶替、不要顺手多跑**。

| 流程 | 入口 | 干什么 | 用户怎么说 |
|---|---|---|---|
| **① 三合一** | `inject3in1.py` + 步骤 ①~⑥（找框 → 找编号 → 定 Δ → 取房间名 → 注入 → 校验） | 把「楼层轮廓框 + 位置编号 + 房间名」注入设备版 DXF | 「做三合一」「把编号和房名加到设备图上」「注入」 |
| **② 只保留建筑** | `clean_plan.py --profile pure`（步骤 ⑧） | 施工图 → 纯建筑 DXF：去设备/家具/标注/楼梯/电梯，只留墙柱门窗 + 房间名/楼层名 | 「只保留建筑」「调用保留建筑流程」「整理成纯建筑」「把多余的东西去掉」 |
| **③ 打印框** | `snap_frames.py`（步骤 ⑦） | 按楼层框批量出 1:N 截图 PNG | 「打印框」「出图」「截图」「批量截图」 |
| **④ 加外框** | `add_print_frame.py`（步骤 ⑩） | 按建筑四向最外点加一个红色闭合框（打印用外框） | 「加外框」「加打印框」「套红框」「建筑外框」「加红色边框」 |
| **⑤ 整图打印** | `print_full.py`（`references/workflows/full-print.md`） | 按模型空间全部内容范围输出一张完整 PNG（无框、黑底彩色、默认 8640px 宽） | 「整图打印」「总图打印」「没有框」「内容铺满」「黑底彩图」「不要按楼层拆」 |

硬规则（违反即返工）：

1. **用户说「调用保留建筑流程 / 只保留建筑 / 整理成纯建筑」→ 直接进流程 ②。**
   - **不得再问「是不是三合一」**；
   - **不得执行**三合一的找框、取编号、定 Δ、注入步骤；
   - 不得顺手产出 `000_WK` / `000_位置编号` / `000_房间名` 这三个注入图层。
2. **已经在一个流程里就沿用，不重复询问。** 同一任务的后续补充（如「文字再清一点」）继续走同一流程。
3. **用户说「打印框 / 出图 / 截图」→ 只跑流程 ③**，不要顺手整理图纸，也不要三合一。
4. **用户说「整图打印 / 总图打印 / 没有框 / 内容铺满」→ 只跑流程 ⑤**；不要把无框图硬塞给 ③，也不要在 ⑤ 里加红框。
5. **用户没说清是哪个流程，才问一句**：「三合一 / 只保留建筑 / 打印框 / 整图打印，你要哪一个？」问一次就够。
6. **「只保留设备」（`--profile device`）不是主流程** —— 它是流程 ② 的**扩展分支**
   （同一个 `clean_plan.py`、同一套整理口径，只是反向留设备）。**只有用户明确点名
   「只保留设备 / 只要设备 / 提取监控点位」时才用**，别把「整理图纸」默认理解成它。
7. 五个流程**不共享中间产物假设**：流程 ② 的产物是「纯建筑 DXF」，**不是**三合一的源图；
   除非用户明确说「拿这张纯建筑图去做三合一」。
8. **用户说「加外框 / 加打印框 / 套红框」→ 只跑流程 ④**，不重跑清理、不做三合一。
   加框必须排在 `clean_plan.py --mono` **之后**（mono 会把红框刷成 7 号色）；
   图层默认 `000_Kuang`，与楼层框同层，`snap_frames.py --frame-layer 000_Kuang` 直接可用。

> 下一节「第 -1 步：先定口径」**只属于流程 ①（三合一）**。走流程 ② / ③ / ④ / ⑤ 时不用管它。

## 流程详情

- 三合一 / 口径 B：[`references/workflows/three-in-one.md`](references/workflows/three-in-one.md)
- 逐楼层设备叠加、共享底图、箱号冲突与贴墙归属：[`references/workflows/device-overlay.md`](references/workflows/device-overlay.md)
- 只保留建筑 / 只保留设备：[`references/workflows/pure-building.md`](references/workflows/pure-building.md)
- 打印框 / 批量截图：[`references/workflows/print-frames.md`](references/workflows/print-frames.md)（含步骤 ⑩ 加外框）
- 整图打印：[`references/workflows/full-print.md`](references/workflows/full-print.md)

**流程 ⑤ 最短命令：**

```bash
python scripts/print_full.py "图.dxf" "输出.png" --quality print --bg black
```

默认 `8640px` 宽、高度按内容比例自动算、600 DPI、黑底彩色、无外框；默认不覆盖。

## 统一安全门禁

- 二进制 DXF、DWG 统一通过 `scripts/skillcore/input.py` 识别；不允许扫描工具把加密 / 损坏文件当成空图。
- 输入和输出不得指向同一文件。
- DXF 先写临时文件，通过 reopen、audit、handle 与 ODA 回读后才原子替换。
- 纯建筑文字口径：空间名必须命中明确空间规则；`ICU/NICU/CCU/RICU/PICU/MRI/CT/DR/OR` 保留。
- `LT-*` 与 `DT*` 默认保留；`医梯 / 污梯 / 手术梯` 默认删除。
- 编号规则只使用 `scripts/floor_naming.py` 的 `NUM_PATTERN`，文档和命令不得复制旧正则。
- **纯建筑交付前必须视觉复核**：运行 `render_compare.py` 把源图（红）与产物（黑）在同一坐标窗并排渲染，并实际打开 PNG 看。**audit / 实体计数全绿不代表建筑完整**——建筑块若混在 `0` / `_0` / 图名层等待删层，会被整层删掉而 audit 仍然 0 错；重点检查各层外轮廓、柱网、北侧/外墙、百叶、整块平面是否在产物中。

## 脚本清单

| 脚本 | 用途 |
|---|---|
| **`check_env.py`** | 检查当前 Python 版本与 `ezdxf` / `matplotlib` / `openpyxl` / Pillow；支持 `--json`，失败退出码 2 |
| **`find_python.ps1`** | Windows 解释器探测：按 `DXF_SKILL_PYTHON`、`py`、PATH、用户级/系统级安装目录顺序寻找通过 `check_env.py` 的 Python |
| **`skillcore/input.py`** | 统一识别 文本 DXF / 二进制 DXF / DWG；DWG 仅允许流程 ② 调 ODA |
| **`skillcore/paths.py`** | 输入输出同路径拦截、同目录临时文件、校验通过后原子替换 |
| **`skillcore/handles.py`** | 扫描实际最大 handle；新增实体从实际最大值之后分配 |
| **`skillcore/validation.py`** | DXF 重开、audit、新增 fix、重复 handle、HANDSEED 与 ODA 回读校验 |
| **`skillcore/text.py`** | TEXT / MTEXT 清洗的单一实现，保留 `\\P` 段落语义 |
| **`skillcore/render_quality.py`** | 白底/黑底墨量、空白、颜色、像素尺寸检查的单一实现 |
| **`skillcore/print_render.py`** | 完整渲染共享层：模型空间包围盒、输出宽高、实体普查、fast/full 选择、ezdxf drawing 前端渲染；full 渲染前调用 `hatch_sanity.sanitize_doc_hatches()` 剔除 SOLID HATCH 自交边界路径并打印登记 |
| **`skillcore/print_manifest.py`** | PNG/清单 SHA256、原子 JSON 写入 |
| **`skillcore/units.py`** | `$INSUNITS` 解析；单位未知时只报“图形单位”，不臆造米 |
| `probe.py` | 列 DXF ENTITIES 段图层名 + 每层实体类型统计；附块定义数 / INSERT 数 / 布局 / 文字总数 / **天正对象数量与预警**；**二进制 DXF 明确拒绝** |
| `dxf_scan.py` | **共用只读扫描器**（`dump_labels` / `detect_frame_layer` / `verify_frame_cover` 共用）：流式读 ENTITIES + 实体包围盒；已跳过 MTEXT `101` 嵌入对象、HATCH 种子点 |
| `dump_labels.py` | 按字高列文字 → **找楼层标签**（同层小字噪声按字高排除）+ 楼层候选 |
| `detect_frame_layer.py` | **框图层自动探测**：闭合大矩形 + 框内大号文字打分 → 直接给出 `--frame-layer` |
| `verify_frame_cover.py` | **出图前核对**：四边溢出 / 跨框 / 框外图层构成 / 密度分箱（只报数，**不设阈值**） |
| `text_by_layer_band.py` | 按图层/按 x 带统计文字、中文、六位编号 → **判断编号在哪层** |
| `find_big_poly.py` | 找大尺寸 LWPOLYLINE（候选楼层框） |
| `dump_rects.py` | 列某层 LWPOLYLINE 包围盒（可按色/尺寸过滤） |
| `check_frames.py` | 统计每框内编号数 / 大号标签数 → **验「一框对一层」**；无编号图用 `- --label-layer X` |
| `num_prefix_stat.py` | 编号前缀分布 + 重复项 + 按框分桶 |
| `align_by_geom.py` | 几何顶点最近邻配准 Δ（**只能当辅助**；框图层会污染众数，连廊上给错过） |
| `cmp_text_delta.py` | 同名文字定 Δ（**只作参考**；房间名重复时会跨层乱配） |
| **`vote_delta_by_content.py`** | ★★ **内容几何投票求 Δ（首选）**：线段按 `(dx,dy)` 配对投票取众数；支持 `--panels` 逐面板投票、`--exclude-layer` 排除框图层 |
| `render_zoom.py` | 按坐标窗口渲染（灰底 + 高亮图层 + 文字标注） |
| `render_check2.py` | 画 框+编号+房名，验框是不是楼层框 |
| **`render_compare.py`** | ★ **纯建筑视觉复核**：源图（红，全部图层）vs 产物（黑）同窗格并排渲染；支持 DWG/DXF，递归展开 INSERT（`virtual_entities`），支持 LINE/LWPOLYLINE/POLYLINE/ARC/CIRCLE/ELLIPSE/SPLINE/HATCH；`--window x0,y0,x1,y1` 指定窗格，不给时按产物实际范围；**必须人/模型打开 PNG 逐项看红色缺失** |
| `extract_roomname.py` | 编号 → 最近房间名，出 CSV（★ `--wall-layers` 开穿墙校验；并登记「同一房名被多个编号占用」） |
| `dump_name_style.py` | 按样式 dump 图层 TEXT → 排查混入的非房间名 |
| `inject3in1.py` | **文本级注入**（框 + 编号 + 房名） |
| `drop_layer.py` | 删指定图层在 ENTITIES 段的实体（其余原样写回） |
| `verify_out.py` | 产物结构/内容/字高/handle 复核 |
| `verify_by_prefix.py` | 编号 ↔ 平台空间列表 逐层对账（按前缀，非 x 分区） |
| `space_summary.py` | 汇总平台空间列表：按楼栋/楼层统计 + 编号样式 |
| `rd_b64_xlsx.py` | 读 base64 编码的 xlsx 文本（base64 → BytesIO → openpyxl） |
| **`setup_oda.py`** | 检查/自动准备 Windows 版 ODA File Converter：从 ODA 官方 HTTPS 下载安装包（可选 SHA256 校验） → `msiexec /a` 当前用户解包；支持 `--check` / `--force` / `--install-dir` |
| `snap_frames.py` | **按外围框批量截图**：自动拾取楼层框 → 逐框出 1:N 底图 PNG（1:20 = `--scale 20`，口径同 AI图片点位编辑器）；核对用 `--with-frame --margin 12000`；**默认拒绝覆盖同名 PNG，显式 `--overwrite` 才覆盖**；`--exclude-blocks` 甩掉块内超密图例、`--dense-threshold` 出图后查墨量堆积、`--text-height-ratio` 检查同层字高异常；`--layers/--exclude-layers` 对块内实体同样生效；**`--renderer auto/fast/full`** 自动补画 `DIMENSION/POINT/LEADER` 等 fast 不支持的实体；fast 渲染过滤 SOLID HATCH 自交边界路径并登记（`skillcore/hatch_sanity.py`）；`--width-px` / `--quality` 宽度驱动（与 `--scale` 互斥）；`--qa` 与 `manifest.json` 输出质量清单 |
| **`print_full.py`** | ★ **流程 ⑤ 整图打印**：自动读取模型空间全部内容范围，无框、黑底、彩色、默认 `--quality print`（8640px 宽）、600 DPI；补齐 `DIMENSION / LEADER / POINT / ATTDEF`；支持 `--width-px`、`--extent`、`--margin`、`--bg`、`--mono`、`--render-dpi`、`--qa`；输出 PNG + 同名 JSON 清单，默认不覆盖 |
| **`add_print_frame.py`** | ★ **加打印外框**：按「上/下/左/右四向最外点」求包围矩形，画一条**闭合 LWPOLYLINE**（默认 `000_Kuang` 层 / ACI 1 红 / 0.50 mm）。文字默认**不参与**极值（`--include-text` 打开）；`--margin` 外扩/内缩（默认 0 = 严格贴合）；拉飞实体按「中心距中位数 × `--fly-ratio`」剔除并登记；**同层其它框默认保留**（`000_Kuang` 常同时放楼层框），只替换与本框重合的那条，`--replace-layer` 才清空；`--preview` 出核对图、`--report-csv` 登记四向极值来源与框外实体；保存走临时文件 + audit + ODA 回读。**必须在 `--mono` 之后跑，否则红框被刷成 7 号色** |
| **`merge_device_into_target.py`** | ★ **口径 B 专用**：设备实体及依赖合并，支持 `--offset` 或 `--floor-plan` 逐层偏移、独立图层与显示状态，设备名/块名筛选、箱号冲突和越框报告；保存时恢复原目标实体记录并逐字节验证，再执行结构/计数/ODA 门禁 |
| **`skillcore/registration.py`** | 按源/目标窗口与建筑图层计算浮点平移、独立匹配数与残差；歧义和弱证据保留待核，`vote_delta_by_content.py --floor-plan` 可生成合并配置 |
| **`skillcore/raw_dxf.py`** | 恢复目标原始实体、表项和块记录，追加新依赖，核对原实体字节摘要并报告对象字典变化 |
| **`assign_device_spaces.py`** | 根据已确认的楼层与房间多边形核查设备空间归属，贴墙返回两侧候选，证据不足留空位置 ID |
| **`verify_panel_floor.py`** | ★★ **交付前楼层闸门**：核对「设备落进的面板楼层 == 设备自己声明的楼层」；不一致 / 落面板外 / 面板楼层判不出 → 退出码 1。**计数核对抓不到楼层错位，必须跑它**（连廊 Δ=0 那版就是被它拦下的） |
| **`floor_naming.py`** | 楼层命名 + **编号正则**的单一来源（7 个脚本共用）：`01`→`1F`、`五~十一层`→`5-11F`、`4层和10层`→`4F10F`、`B1`→`B1`、机房层占位 `@MACHINE@`；`NUM_PATTERN` 覆盖 `B1/B2/B3` 与夹层 `M0`。其他脚本只允许调用该常量，不得复制旧正则。 |
| `pick_outline_in_frame.py` | 在「图纸图框」内挑出**完全落在框内、面积最大**的 LWPOLYLINE = 该层楼层轮廓（`面积线` 层常把图框与轮廓混装，只按尺寸阈值会只留下图框） |
| **`clean_plan.py`** | ★ **整理图纸**：可直接读 **DWG（ODA 自动转）** 与 DXF；四套 profile —— `arch`（默认，通用建筑白名单，未命中保留）/ `space`（空间初始化）/ **`pure`（纯建筑：剥 XREF 前缀 + 白名单，未命中删除，自动去楼梯电梯，**文字按内容过滤只留房间名/楼层名/空间名**，可用 `--no-text-filter` 关闭；**块感知守卫**默认把待删层上「块内建筑图元占主导」的 INSERT 移到 `000_建筑块`，可用 `--no-block-rescue` 关闭；待删层的楼层名/带比例楼层图名自动归入 `000_楼层标签`，`--no-text-rescue` 可关）** / **`device`（只保留设备：`--device-layers` + **`--device-text-pattern`（层内按连通簇+最近设备名筛设备类型）** + `--block-pattern` + `--text-pattern`）**；`--explode/--burst` 分解对象、`--mono/--lineweight`、`--extent` 窗口裁剪；**天正对象无代理图形时退出码 2 拒绝出图**；每次删除按图层登记，`0` / `_0` 默认强制保留（**显式 `--drop "0"` 可关掉**；`device` 模式不强制）；炸块后递归清掉只剩待删图层的嵌套块 |
| **`text_rules.py`** | ★ **纯建筑文字内容分类器**（`clean_plan.py --profile pure` 调用）：`classify_text()` 正向保留房间名、楼层名、明确空间词尾和医疗短码；删除型号/尺寸/标高/做法/图集/构件标签/说明。项目专属词走 `--text-keep-extra` / `--text-drop-extra` |
| **`explode_layer_text.py`** | ★ **只留块内文字、丢掉块图形**：对指定图层上的 INSERT 用 `virtual_entities()` 取**已变换**的 TEXT/MTEXT/ATTRIB，搬到 `--out-layer`（默认 `000_块内文字`）后把原层实体全删。典型 `EVTR`（电梯）中，`LT-*`、`DT*` 编号默认保留，`医梯/污梯/手术梯` 由文字规则删除。一个文字都没提到时**退出码 3 拒绝写文件**。 |

**运行环境**：Python 3.9+，依赖见 `requirements.txt`。

- `ezdxf`：DXF 读写、audit、handle 校验与多数主流程；
- `matplotlib`：渲染与批量截图；
- `openpyxl`：空间表 / 平台列表；
- Pillow：截图质量检查与部分图像读取。

不要根据某个固定 venv 路径是否存在来判断本机有没有 Python。Windows 先运行：

```powershell
$PY = & .\scripts\find_python.ps1
& $PY .\scripts\check_env.py
```

已有明确解释器时，直接用它执行 `scripts/check_env.py`。`DXF_SKILL_PYTHON`
可显式指定解释器，优先级最高；`find_python.ps1` 只返回通过版本与依赖校验的 Python。
缺少依赖时执行：

```powershell
& $PY -m pip install -r .\requirements.txt
```

脚本本身由“启动它的当前解释器”执行，不得写死其他机器的 Python 路径。

---

## 铁律（本项目群通用，违反即返工）

1. **不编造**：拿不到就留空 + 给候选清单，不要用"看起来像"的值填。
2. **不二次加工**：编号保持图上原写法；残片/异常只登记、不自己拼改。
3. **不静默丢失**：框外编号、空框、拉飞实体、重复编号，全部登记报用户。
4. **模板/目标图只读**：除新增图层与实体外，其余字节原样写回，并逐字节复核。
   ★ 出图同理：**同名文件不得互相覆盖**（重名要报错或改名），文件数必须等于预期层数。
5. **「看一下 / 审核 / 核查」= 只出结论，不动源文件。**
6. **★ 判坐标系关系只看「内容几何」，绝不用「框/图框」**（连廊踩过：框逐位相同、内容错开 2 格，
   误判 Δ=0 → 整套设备错位 414 米）。
7. **★ 任何平移/口径改动，交付前必须单独核一遍「每台设备落进的面板楼层 == 它自己的楼层」**，
   不一致条数必须为 0，且「落面板外的实体数」必须为 0。

## 交付约定

- 默认只出 **DXF**；要不要 DWG 单独问。
- 产物放 `产物/`，另存一份到 `最终/`。
- 命名：`<楼栋>…_三合一_<YYYYMMDD>.dxf`。
- **用户裁决过：产物不归档、不从设备版重建，只在现有产物上增量补。**
  （口径 B 例外：目标图换了，就得重出；**旧产物先备份到 `_work/backup_<日期>_<楼栋>/` 再覆盖**，两份产物 SHA256 必须相同。）
- **改名/换口径属于「静默改变交付物」**：必须在交接文档里单开一节写清「旧口径是什么、为什么废、新产物 SHA256」，
  并在 §待确认里列明「本次没做什么、为什么」。
- ⚠️ 用户会自己用 CAD 打开产物另存 → **交付物的体积/mtime 会变，别当异常**。
- **★ 本 skill 不生成 PDF（用户 2026-10-23 明确）**：产物只有 **DXF** 与 **PNG 底图**。
  - **功能名就叫「打印图纸 / 出图 / 出楼层底图」**；同义说法：打印、出图、出底图、打印 B1–B4。
    它们全部指 `snap_frames.py` 出逐层 PNG，**不是要 PDF**。
  - 不要在没被要求时写 `make_pdf.py` 这类临时脚本、也不要引入 A3 排版/标准比例档
    （1:500、1:300 那套是另一个产品线，本 skill 的比例只有底图口径 `--ratio 1:20`）。
  - 真有人要打印文件，**先问**要什么格式、什么纸张，别自己设计。
- 交付时给一份**交接文档**（含：源文件表、图层表、四栋实测数据、遗留待确认项），新会话先读它。

## 参考

