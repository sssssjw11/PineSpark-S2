---
version: "1.0"
name: "PineSpark-S2"
archetype: "流派 06 精密暗黑仪器（Precision Dark Lab） × 流派 01 瑞士工程极简（Swiss Engineering Minimal）"
register: "precision-hardware-console"
colors:
  canvas: "#0b0e14"
  surface: "#121721"
  elevated: "#181f2c"
  inset: "#0d1118"
  ink: "#e8edf5"
  inkSecondary: "#9aa7bc"
  inkMuted: "#76859c"
  hairline: "rgba(226, 236, 255, 0.08)"
  hairlineHi: "rgba(226, 236, 255, 0.16)"
  specularTop: "inset 0 1px 0 rgba(255, 255, 255, 0.06)"
  qrPaper: "#eef2f6"
typography:
  boardFont: "SourceHanSansCN-Regular.otf"
  webSans: "\"PingFang SC\", \"Hiragino Sans GB\", \"Microsoft YaHei\", \"Noto Sans CJK SC\", system-ui, -apple-system, sans-serif"
  webMono: "ui-monospace, \"SF Mono\", \"Cascadia Mono\", Consolas, monospace"
  webBodySize: "15px"
  webLineHeight: "1.6"
  webMinSize: "12px"
radii:
  boardPanel: "10px"
  boardButton: "8px"
  boardControl: "6px"
  webPanel: "14px"
  webInner: "10px"
  webControl: "8px"
  pill: "999px (仅限只读状态徽标与 Toast)"
  concentricRule: "R_outer = R_inner + padding"
spacing:
  baseUnit: "8px"
  webContainerMax: "1120px"
  webWideMax: "1240px"
motion:
  budget: "零装饰粒子；仅保留克制状态切换与单光源微高光；强制支持 prefers-reduced-motion: reduce"
  easing: "cubic-bezier(0.22, 1, 0.36, 1)"
---

# PineSpark-S2 视觉与交互设计契约（DESIGN.md）

> 本文档是松果 CAM **全部 10 款 640×480 原生触控应用**与 **全部 6 套局域网 Web 伴侣台**的唯一视觉事实来源（Single Source of Truth）。一切视觉修改与新增界面均须严格映射至本契约令牌。

## 1. 审美定位与工业母体
- **目标气质**：像 Leica 精密取景器、Teenage Engineering 工业硬件与 Linear 工程控制台的融合体。沉静、精准、克制、有实体机械手感。
- **85% 安静底板法则**：至少 85% 面积保持深曜石中性低眩光材质，靠**表面亮度阶梯 + 顶部 1px 微光棱 + 暗发丝细边**建立空间层次，彻底抛弃赛博霓虹全周彩框。

## 2. 双端共享色彩令牌与语义纪律

### 2.1 中性深曜石阶梯（零纯黑 `#000000` / 零刺眼纯白 `#FFFFFF` 对撞）
| 语义层 | 板端 RGB (`pinecore/ui.py`) | Web CSS Token (`pinecore/web_theme.py`) | 用途 |
| :--- | :--- | :--- | :--- |
| 画布底 | `(11, 12, 15)` | `--bg-canvas: #0b0e14` | 全局基底 |
| 一级面板 | `(19, 21, 26)` | `--bg-surface: #121721` | 卡片、顶栏、信息面板 |
| 抬升控件 | `(27, 30, 37)` | `--bg-elevated: #181f2c` | 次级按钮、表头、活跃卡片 |
| 凹陷舞台 | `(13, 16, 22)` | `--bg-inset: #0d1118` | 输入框、图表槽、监控底板 |
| 发丝暗边 | `(33, 37, 46)` / `(46, 51, 62)` | `--hairline` / `--hairline-hi` | 面板边界、分割线 |
| 主柔白字 | `(236, 240, 245)` | `--ink-primary: #e8edf5` | 标题、数值、核心正文 |
| 次级灰字 | `(154, 164, 180)` | `--ink-secondary: #9aa7bc` | 副标、说明、导航项 |
| 弱化标注 | `(118, 128, 144)` | `--ink-muted: #76859c` | 遥测读数、页尾、辅助项 |
| 二维码柔纸 | `(232, 236, 242)` | `--qr-paper: #eef2f6` | 二维码静区托盘（100% 可扫且零眩光） |

### 2.2 10 款应用专属身份色（收敛去荧光，单屏占比 `<= 8%`）
- `pinedeck`: `(64, 178, 232)` `#40b2e8` · 冰青蓝
- `pinesight`: `(38, 192, 216)` `#26c0d8` · 雷达青碧
- `pinelens`: `(235, 160, 28)` `#eba01c` · 徕卡琥珀金
- `pinesketch`: `(56, 196, 144)` `#38c490` · 沉稳薄荷绿
- `pinelink`: `(148, 128, 236)` `#9480ec` · 冷调电光紫
- `pinedive`: `(238, 142, 64)` `#ee8e40` · 仪器跳伞橙
- `pinehome`: `(20, 184, 158)` `#14b89e` · 精密米家青
- `pinemood`: `(226, 112, 162)` `#e270a2` · 柔雾玫瑰粉
- `pinelockon`: `(226, 174, 36)` `#e2ae24` · 激光哨兵黄
- `pinebubble`: `(198, 118, 232)` `#c676e8` · 阳极洋红紫

### 2.3 按钮六态与强锁红线
- **`primary`（实心主 CTA）**：**全屏最多只允许 1 颗**。严禁给「刷新」「重刷码」「设备列表全部开关」「5 颗工坊按钮」滥用实心主色。
- **`active`（当前选中/Tab/预设）**：仅使用 `12%~15%` 柔和主题色微底 + `38%~48%` 细描边，绝不与实心 `primary` 混为一谈。
- **`secondary` / `ghost`**：默认深曜石静谧控件，靠顶部 1px 微光棱区分层次。
- **`danger_outline`（急停 / 撤防 / 危险确认）**：**强锁低噪砖红**，彻底无视外部 `accent`，只授予真正的紧急中断或高危操作。
- **`exit`（板端专属「退出」键）**：全矩阵 10 款应用全部「退出」键强锁深石墨暗底 + 弱描边 + `muted` 字，**彻底杜绝退出键七十二变及与急停撞车**。

## 3. 原生光栅工艺与 Web 统一骨架
- **板端 640×480 原生工艺**：
  - 状态指示弃用 `r=3` 锯齿圆点，统一采用 **`2×10px` 精密垂直状态微条**；
  - 顶栏右侧 `[Fn] · 33°C · 12.0fps` 合并为无框静谧遥测读数，中间胶囊硬控 `<= 2` 个且默认无外框柔实底；
  - 按钮移除陈旧 Glossy 亮白条，采用 `+12` 柔微光顶棱与 `+1px` CJK 视觉居中补偿；
  - 圆角轮廓按半径自适应 `4~8` 段折线拟合，进度条极小值按真实像素宽（最小 3px）绘制。
- **Web 6 套伴侣台统一骨架（`pinecore/web_theme.py`）**：
  - 顶栏统一：`3px` 垂直强调色刻线 + 唯一 `<h1>` + 只读状态胶囊 + 右侧固定 **6 端口矩阵 `<nav>`**（`:8783/:8785/:8786/:8787/:8788/:8789`），业务按钮严禁挤进导航区；
  - 语义标题连贯 `<h1> → <h2>`，正文字号 `15px`、`line-height: 1.6`，全站最小中文字 `12px`，KPI 与遥测数字统一 `tabular-nums`；
  - 全员配备 `:focus-visible` 焦点环、`@media (prefers-reduced-motion: reduce)`、自定义无裂图暗黑占位与统一 `<footer class="ps-footer">` 仪器铭牌收尾。

## 4. 反模式红线（Anti-Patterns）
- 严禁紫蓝双色渐变（AI Slop 身份证）与单页双强调色夜店混打。
- 严禁卡片套卡片（嵌套深度 `> 1`）与全周高饱和亮色大边框。
- 严禁将只读状态伪装成带亮边框的按钮，严禁在 Web 轮询时整块销毁重绘按钮导致丢焦。
- 严禁在 `viewport` 中写 `maximum-scale=1`，严禁 `outline: none` 不配 `:focus-visible`。
- 严禁在文案中出现未清理的英文内部枚举、破折号滥用或无意义省略号截断。
