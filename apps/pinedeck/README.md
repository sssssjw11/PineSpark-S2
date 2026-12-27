# PineDeck Pro（PineSpark-S2 · `pinespark_deck`）

> **零机械臂版开源 Lumi AI Dock + 口袋 AI KVM + 双通道中文/表格跨界输入桥**

基于松果 CAM（Sipeed / MaixPy 4.12.6 + 面壁 MAP 多模态模型）打造的物理世界→数字桌面零驱动 AI 输入中枢。无需安装电脑端驱动，无需机械臂或额外外设，开机即跑三大场景：**纸单/表格结构化入机**、**报错/断网屏口袋 AI KVM 排障**、**视觉触摸板代操作（Lumi 模式）**。

---

## 与同赛场项目的明确差异化

| 维度 | `01-phantom-hands`（纯遥控代操作） | `03-silent-voice`（单向文字输入） | **PineDeck Pro（本作品）** |
|---|---|---|---|
| **核心范式** | 单向鼠标/动作遥控 | 语音→文本单向敲入 | **视觉感知 → 审单护栏 → 双通道物理注入**闭环 |
| **中文与表格** | 不涉及结构化表格 | 易被 Windows 中文 IME 打乱 | **ASCII 直敲 + UTF-8 Base64 剪贴板**双通道，绕过 Win+R 259 字符截断；支持 TSV 整表秒贴 Excel/WPS |
| **安全控制** | 缺乏命令行风险审计 | 无物理急停撤销 | **强审单状态机**（Func 键/大绿按钮武装）+ **KVM 静态黑名单硬拦截** + **IMU 甩机物理急停 `Esc + Ctrl+Z`** |
| **全双工协作** | 独立操作 | 无口头改字段 | 内置 **O5 本地 HTTP Tool Server**（`127.0.0.1:18782`），支持边看 2.4 寸屏边口头改字段后物理写入 |
| **零道具体验** | 需连宿主才能演示 | 需麦克风/输入窗口 | **零道具开机即跑**完整 Demo 审单流、风险拦截与 dry-run 抓包验证 |

---

## 三大模式与核心模块

- **`vision_extract.py`**：
  - `table_ocr`（纸单入机）：优先调用 `minicpm-v-ocr-1.0` 提取原文字段，再交由 `MiniCPM-V-4.7-35B-A3B` 归一化为标准 JSON + TSV 字段表，并检测潜在 Excel 公式注入风险（`=`、`+`、`-`、`@`）。
  - `kvm_fix`（口袋 AI KVM）：拍报错/蓝屏/断网终端屏，识别错误码并生成修复命令序列；内置静态安全审计引擎将每条命令分级为 `safe` / `caution` / `blocked`（硬拦截 `rm -rf /`、格式化磁盘、关机重启、`curl|sh`、`iex`、`-EncodedCommand`、命令替换 `$(...)` 等，且按 `;`/`&&`/`||` 逐段审计防串联逃逸）。
  - `lumi_touch`（视觉触摸板代操作）：定位屏幕交互控件，输出严格归一化坐标 `(nx, ny) ∈ [0, 1]` 与推荐操作，驱动 6 字节 `hid.GS2` 绝对触摸板（右键严格采用描述符实锤的 `0x02`）。
- **`review_guard.py`**：
  - 严格状态机：`IDLE → SCANNING → REVIEW → ARMED → INJECTING → DONE / ABORTED`。
  - 未经用户按侧面 `Func` 键（原始 Linux 键码 `431`）或点大绿确认按钮武装，绝不向目标电脑发送任何按键。
  - 注入期间逐帧检查 `abort_event` 并监听 `ImuTracker` / `ShakeDetector` 摇晃加速度与角速度峰值；触发即中止后续帧并自动发送 `Esc` + `Ctrl+Z` 撤销。
  - **Windows 中文输入法（IME）防护**：界面直观标注当前通道（`ASCII 直敲` / `剪贴板中文注入`），提供可选一键 `Shift防IME` 开关在纯 ASCII 直敲前先轻按左 `Shift` 切换英文输入法。
  - 无 `/dev/hidg0` 或 `--dry-run` 时自动切至抓包安全演练层，绝不盲打物理主机。
- **`o5_tools.py`**：
  - 回环 HTTP Tool Server（默认 `127.0.0.1:18782`，避开既有 `18781`）：
    - `GET  /pinedeck/status`
    - `POST /pinedeck/scan`
    - `POST /pinedeck/edit_field`（任意修改自动把 `ARMED` 退回 `REVIEW` 强审，KVM 改命令重跑审计）
    - `POST /pinedeck/arm_and_inject`（未显式携带 `"confirmed": true` 时仅武装不盲打）
    - `POST /pinedeck/abort`
- **`main.py`**：
  - 640×480 深石墨硬件 HUD（`pinecore/ui.py` 设计系统）：冰青品牌竖标 + USB 状态光点胶囊 + `[Fn]流转` 提示；左 `316×240` 圆角取景窗（L 型角标 + `SCANNING` 青色扫线 + `LUMI_TOUCH` 双圈准星）；右 `298×240` 圆角审单卡（顶部 4 步圆点进度条 `扫描→审单→武装→注入` + 左灰键名/右白数值双列排版 + 风险左侧竖条）；底排突出唯一高饱和主 CTA（`确认武装`/`立即注入`/`扫描`），`退出` 与常态 `急停撤销` 采用克制红描边，全按钮接 `TouchFeedback`（`0.18s`）与 `ToastBanner`。
  - 零 Pillow 运行期文字渲染，无压图重叠，支持 `--smoke-sec`、`--dry-run`、`--port`（若板端既有 `pinea-toast-server` 占用 `18782` 可换用 `--port 18792`）、`--save-frame`。

---

## 零硬编码密钥与安全承诺

- 源码、文档、测试中绝无任何 API Key、Token 或 Wi-Fi 密码。
- 运行时动态按 `环境变量 (PINESPARK_MAP_API_KEY / MODELBEST_API_KEY) → /root/pinea-one/.pinea_app.json → /root/o5_config.json` 读取。
- 本项目使用松果板端 USB HID 功能时，须先在阶段 3 统一执行 `tools/board_setup.py --fix-hid` 修复原厂 `/opt/scripts/usb-gadget.sh` 中 `hid.GS0`（键盘）的 `report_length`（`6 → 8`）并开启 `hid_keyboard/touchpad`，且绝不关闭 RNDIS/NCM。

---

## 一镜到底 90 秒实拍分镜剧本

| 时间 | 画面动作 | 旁白/字幕卖点 |
|---|---|---|
| `0:00-0:12` | 松果 CAM 插线开机，2.4 寸屏直出高对比度 `PineDeck Pro` HUD（零道具模式即显示待审单据） | 「免驱动、零机械臂，口袋里的 AI 输入中枢」 |
| `0:12-0:30` | 对准一张手写/打印报销单按侧面 `Func` 键；屏幕右侧立即列出结构化字段并提示 `剪贴板中文注入` | 「MiniCPM-OCR + V-4.7 双级解析，中文整表免 IME 干扰直贴 Excel」 |
| `0:30-0:46` | 通过 O5 语音/接口喊「把金额改成 358.00」，屏幕数字实时刷新且状态自动退回 `待审单` | 「先审后打：改完字段必须重新确认武装」 |
| `0:46-0:58` | 按大绿「确认注入」→ 金额表格瞬间写入电脑 Excel；紧接着故意再注入一半猛甩松果 CAM，屏幕红闪 `已急停` 并自动 `Ctrl+Z` 撤销 | 「IMU 甩机物理急停 + 自动撤销，错打零灾难」 |
| `0:58-1:16` | 切至 `KVM排障` 对准断网报错屏，屏幕标出 `[安] ipconfig /all`、`[警] ipconfig /flushdns` 与 `[拦] rm -rf /` | 「静态审计引擎硬拦截高危指令，拒绝模型瞎敲删库命令」 |
| `1:16-1:30` | 切至 `视觉触控`，预览框绿十字准星锁定电脑「确定」按钮，点击后 HID 触摸板精准点击弹窗 | 「开源无机械臂 Lumi：一把松果搞定识图、审单、救砖、触控」 |

---

## 运行与测试

```bash
# 纯 PC 安全演练（零硬件依赖）
python apps/pinedeck/main.py --dry-run --mode table_ocr --smoke-sec 0.5

# 板端无人值守烟雾截图验收（阶段 3 部署后）
python3 /maixapp/apps/pinespark_deck/main.py --smoke-sec 3 --save-frame /tmp/pinedeck_smoke.jpg

# 运行单元测试
python -m pytest -v tests/test_pinedeck.py
```
