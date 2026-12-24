# 整图打印流程（⑤）

**触发话术**：「整图打印」「总图打印」「图纸没有框」「直接按全图范围出图」
「不要框，内容铺满整个画面」「黑底彩图，高清出图」「不要按楼层拆，就要一整张」
「尺寸标注和点位都要完整显示」。

这条流程**不是**按楼层框批量截图（那是 ③ `snap_frames.py`）。它只出一张完整 PNG。

## 命令

```bash
# 默认：自动范围 + 黑底 + 彩色 + 8640px 宽 + 600 DPI
python scripts/print_full.py "打印.dxf" "打印_黑底彩色\打印.png" \
    --quality print --bg black

# 指定宽度，高度按图纸比例自动算
python scripts/print_full.py "打印.dxf" "输出.png" --width-px 6000

# 先只看范围和尺寸，不写文件
python scripts/print_full.py "打印.dxf" "输出.png" --quality print --dry-run

# 手工指定范围 / 外扩
python scripts/print_full.py "打印.dxf" "输出.png" \
    --extent 0,0,100000,80000 --margin 500

# 单色（默认保留原色）
python scripts/print_full.py "打印.dxf" "输出.png" --mono
```

## 尺寸规则

宽度由参数或档位决定，高度自动按内容比例计算：

```text
W = --width-px，或 --quality 对应宽度
H = round(W × 内容高度 / 内容宽度)
```

| 档位 | 宽度 | 用途 |
|---|---:|---|
| `preview` | 2400 px | 快速检查 |
| `review` | 4800 px | 屏幕复核 |
| `print` | 8640 px | 正式打印，默认 |
| `archive` | 12000 px | 归档/大画幅 |

`--margin` 会在计算比例前扩大内容范围。默认 `margin=0`，内容铺满画幅。

默认 `--render-dpi 600`。这是完整渲染的字号/线宽口径，不是输出像素数；像素数由宽度和内容比例决定。

## 渲染口径

使用 `ezdxf.addons.drawing` 完整前端，而不是 `snap_frames.py` 的快速解析器，因此会绘制：

- `DIMENSION` 尺寸标注
- `LEADER` 引线
- `POINT` 点
- `ATTDEF` / `ATTRIB`
- true color、线宽、透明度
- 复杂块内实体

黑底时 ACI 7 转白；ACI 1–255 使用完整调色板。

## QA 与清单

默认 `--qa warn`：

- 检查 PNG 是否完全空白
- 检查实际像素尺寸
- 检查黑底/白底可见内容比例
- 检查彩色像素
- 清单记录源文件、源 SHA256、范围、单位、输出 SHA256、实体统计、文字高度估算和 QA 结果

`--qa strict` 时，尺寸不符、空白或文字过小等警告会使退出码为 1；`--qa off` 跳过检查。

清单默认与 PNG 同名：`打印.png` → `打印.json`。也可以 `--manifest 指定.json`。

## 单位

读取 `$INSUNITS`：

- 能识别时记录实际米制尺寸和有效 DPI；
- `$INSUNITS=0` 或无法识别时只写“图形单位”，**不臆造米**。

## 输入与覆盖

- 仅支持明文 DXF；DWG 或加密文件需先转换为明文 DXF。
- 源 DXF 只读，不修改。
- 默认不覆盖已有 PNG 或 JSON；确需覆盖加 `--overwrite`。
- `--dry-run` 不写任何文件。

## 与 ③ 的边界

- 用户要“一层一张 / 按楼层框 / 批量截图” → ③。
- 用户要“整张 / 没有框 / 内容铺满 / 一张总图” → ⑤。
- ③ 找不到框时，会提示改用 `print_full.py`，不会偷偷按全图出图。

## 实测

`D:\data\示例图纸.dxf`（明文，3018 个顶层实体）：

- 内容范围 `576.9887 × 429.7791` 图形单位
- `--quality print` → `8640 × 6436 px`
- 600 DPI、黑底、彩色、无外框
- 与既有成品逐像素均值差约 `0.27`，内容基本一致
