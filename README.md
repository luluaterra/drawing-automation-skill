# 自动化处理图纸 skill

面向建筑智能化 / 机电项目数据初始化的 DXF 图纸处理 skill：五个互相独立的流程，入口是 [`SKILL.md`](SKILL.md)。

| 流程 | 入口 | 用途 |
|---|---|---|
| 三合一 | `scripts/inject3in1.py` | 把轮廓框、位置编号、房间名注入设备版 DXF |
| 只保留建筑 | `scripts/clean_plan.py --profile pure` | 从施工图提取纯建筑 DXF |
| 打印框 | `scripts/snap_frames.py` | 按楼层框批量输出 1:N PNG |
| 加外框 | `scripts/add_print_frame.py` | 给图纸加红色打印外框 |
| 整图打印 | `scripts/print_full.py` | 无框整图输出黑底彩色高清 PNG |

用户说「保留建筑」就直接走纯建筑流程，不要再问是否三合一；说「打印框」就只跑按框截图；说「整图打印 / 没有框 / 内容铺满」就只跑整图打印流程。

## 安装

把本目录整体放到所用 Agent 的 skill 目录（或 git clone），入口是 `SKILL.md`，不要同时维护两份手工副本。

## 运行环境

- Python 3.9+，依赖见 [`requirements.txt`](requirements.txt)：`ezdxf`、`matplotlib`、`openpyxl`、`Pillow`。
- Windows 先探测解释器并自检：

```powershell
$PY = & .\scripts\find_python.ps1
& $PY .\scripts\check_env.py
```

缺少依赖时：

```powershell
& $PY -m pip install -r .\requirements.txt
```

## 外部工具

- ODA File Converter：DWG 与 DXF 转换（仅流程 ② 需要）。`scripts/setup_oda.py` 可从 ODA 官方下载安装包并解包；目录输入输出路径必须为 ASCII。
- 本 skill 只接受明文 DXF / DWG；若源文件被企业透明加密，请先用有权限的外部工具解密为明文副本。

## 目录结构

| 路径 | 说明 |
|---|---|
| `SKILL.md` | 规则入口、五条流程与脚本清单 |
| `scripts/` | 主流程脚本 |
| `scripts/skillcore/` | 共享核心：输入识别、同路径保护、handle、文字清洗、渲染质量、配准等 |
| `references/workflows/` | 各流程详细操作说明与实战口径 |
| `tests/` | 单元测试与 fixtures |

## 运行测试

```powershell
$PY -m unittest discover -s tests -q
```

## 说明

本仓库为脱敏版本：不包含客户图纸 / 表格、内部台账、问题反馈数据、历史版本记录与第三方 ODA 安装包；文档中的项目名与实测信息已匿名化。
