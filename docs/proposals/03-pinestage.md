# PineStage：免驱硬件级 AR 直播/汇报摄像头

> **定位**：插上任意 Windows / macOS / Linux 电脑即被识别为**零插件、免驱动的标准 USB 摄像头（UVC）**，所有商品/硬件参数悬浮卡、L 型追踪角标与“双物体拉开距离自动展开对比柱状图”全部在松果 CAM 板端硬件前置合成直出——Zoom、腾讯会议、OBS、抖音直播无需装任何 PC 端插件，零宿主机 CPU/GPU 负担。  
> **技术溯源**：UIST '25 *InSituTale*（实景实物叙事动态图）+ 松果 CAM 原生 `maix.uvc` 硬件流媒体能力。  
> **当前状态**：Spike 本地基准 + 松果真机 640×480 算力实测全部达标，但真机探针发现了关键的 USB Gadget UVC 脚本空缺，结论：**条件性 GO（Conditional GO，需先完成独立隔离的 `pinestage_uvc` USB 预设验证）**。

---

## 1. 为什么值得做：直击直播与硬件演示痛点

1. **宿主机零插件、跨平台即插即用**：
   - 传统 AR 直播叠加（OBS 浏览器源 + Python 虚拟摄像头 + 绿幕抠图）配置繁琐、在公司内网汇报电脑上根本没权限安装软件；
   - **PineStage** 把整套 AI 识别 + 视觉追踪 + 深石墨 HUD 渲染全部留在松果板端，USB-C 插上会议室投影电脑直接选中 `UVC Camera`，立刻拥有科技感拉满的硬件级 AR 导播台。
2. **实物空间交互叙事（InSituTale 范式）**：
   - 拿起任意硬件产品（如评测两款相机/音箱/耳机），画面自动浮现 L 型聚焦角标与防碰撞悬浮参数卡；
   - **双物距离联动对比图**：两件物品靠在一起时底部仅显示克制的紧凑胶囊提示；主播双手把两件物品左右拉开，中间实时平滑生长出双向对比柱状图（算力 / 重量 / 延迟 / 续航），推近又优雅折叠——把枯燥的参数 PPT 变成手势驱动的魔术演出。
3. **状态变化驱动异步 VLM（不卡顿 30 FPS 视频流）**：
   - 端侧高帧率跟踪物体位置与间距，仅在“新物体入画 / 稳定停留 > 0.8s / 主播按键刷新”时异步请求一次云端 `MiniCPM-V-4.7` 填充结构化参数卡，彻底杜绝 VLM 1 秒延迟拖垮直播帧率。

---

## 2. 系统架构与数据流

```mermaid
flowchart LR
  subgraph Capture["松果板端采集与轻量追踪 (30 FPS 主循环)"]
    CAM["Camera 640×480"]
    TRK["端侧轻量检测/追踪<br/>(YOLOWorld / 轮廓 / KCF)"]
    GATE["状态变化门控<br/>新目标 / 位移突变"]
    CAM --> TRK --> GATE
  end

  subgraph AsyncCloud["异步云端知识卡引擎 (非阻塞线程)"]
    VLM["MiniCPM-V-4.7-35B-A3B<br/>识别实物型号 + 生成 3 条规格<br/>+ 对比数值 JSON"]
    CACHE["本地 Spec 缓存池"]
    GATE -.->|"仅变更时触发"| VLM --> CACHE
  end

  subgraph Render["StageArCompositor (纯 cv2 + numpy, 零 PIL)"]
    BRK["L 型聚焦角标"]
    CARD["防重叠深石墨悬浮参数卡<br/>左卡贴左 / 右卡贴右 + 引导折线"]
    BAR["双物距离联动柱状图<br/>Near折叠 ↔ Spread 100%展开"]
    MJPG["MJPEG Q82 实时编码<br/>~43 KB/帧 @ 10.1 Mbps"]
    TRK --> BRK --> CARD --> BAR --> MJPG
    CACHE --> CARD
  end

  subgraph USB["USB Gadget DWC3 (严格 7 IN / 7 OUT 隔离预设)"]
    AUD["Dwc3EndpointAuditor<br/>pinestage_uvc: RNDIS+NCM+UVC<br/>(6 IN / 2 OUT <= 7/7)"]
    UVC["maix.uvc.UvcStreamer<br/>免驱推流至 PC"]
    HOST["Zoom / 腾讯会议 / OBS / 相机"]
    AUD -.->|"上线前强校验"| UVC
    MJPG --> UVC --> HOST
  end
```

---

## 3. 核心硬件红线：DWC3 `7 IN / 7 OUT` USB 端点精确账本

此前在松果 CAM 真机实测（`artifacts/board_verify/report.json`）已确认 SoC 的 DWC3 控制器物理总端点数为 `dwc3_ep_num = 16`；扣除控制端点 `EP0 IN` 与 `EP0 OUT` 后，**全机可用硬件数据端点硬上限严格为 `7 IN / 7 OUT`**。一旦 USB Gadget 组合超过任一上限，内核会报 `dwc3` 端点分配失败，轻则功能枚举失灵，重则连 RNDIS/NCM 网卡一起挂掉！

### 3.1 各 USB Gadget Function 端点消耗账本

| Gadget Function | `/boot/configs` 键名 | 消耗 `IN` | 消耗 `OUT` | Linux 驱动描述符说明 |
|---|---|---:|---:|---|
| `rndis` | `maix_usb_rndis` | 2 | 1 | INT IN + BULK IN + BULK OUT（Windows 救砖网卡） |
| `ncm` | `maix_usb_ncm` | 2 | 1 | INT IN + BULK IN + BULK OUT（macOS/Linux 救砖网卡） |
| `uvc` | `maix_usb_uvc` | 2 | 0 | INT IN 状态控制 + ISOC/BULK IN 视频流 |
| `uac_mic` | `maix_usb_uac_mic` | 1 | 0 | ISOC IN 麦克风上行（可选） |
| `hid_keyboard` | `maix_usb_hid_keyboard` | 1 | 1 | `hid.GS0` 8B 键盘（INT IN + INT OUT） |
| `hid_touchpad` | `maix_usb_hid_touchpad` | 1 | 1 | `hid.GS2` 6B 触摸板（INT IN + INT OUT） |
| `mass_storage` / `adb` | `maix_usb_mass_storage` / `maix_usb_hid_adb` | 1 | 1 | BULK IN + BULK OUT |

### 3.2 预设隔离校验矩阵（实测 `Dwc3EndpointAuditor` 输出）

| 预设名称 | 启用组合 | 合计 `IN` (≤7) | 合计 `OUT` (≤7) | 审计结论 | 说明 |
|---|---|---:|---:|---|---|
| **`pinedeck_hid`**（现网运行态） | `rndis + ncm + hid_keyboard + hid_touchpad` | **6 / 7** | **4 / 7** | ✅ PASS | 当前松果已验通过态，`dmesg` 0 错误 |
| **`pinestage_uvc`**（推荐主预设） | `rndis + ncm + uvc` | **6 / 7** | **2 / 7** | ✅ PASS | **保留双救砖网卡**，关闭双 HID，留 1 IN 余量 |
| **`pinestage_uvc_kb`**（精简键播） | `ncm + uvc + hid_keyboard` | **5 / 7** | **2 / 7** | ✅ PASS | 仅保 NCM（慎用于缺 NCM 驱动的旧 Windows） |
| **`pinestage_uvc_mic`**（音画满载） | `rndis + ncm + uvc + uac_mic` | **7 / 7** | **2 / 7** | ✅ PASS | 贴满 7 IN 红线，音画同步极限配置 |
| **`overflow_all_in_one`**（禁止大杂烩） | `rndis + ncm + uvc + hid_keyboard + hid_touchpad` | **8 / 7** | **4 / 7** | ❌ **BLOCK** | **IN 端点溢出 (8 > 7)，已被审计器硬拦截！** |

> **关键设计结论**：绝不可试图把 `PineDeck/PineTangi/PineDrop` 的双 HID 与 `PineStage` 的 UVC 塞进同一个 USB 组合，必须通过类似 `board_setup.py` 的**预设隔离切换器（`--usb-profile hid|uvc`）** 互斥切换，并强校验至少保留 `rndis=1` 与 `ncm=1` 救砖通道。

---

## 4. Spike 实测数据与重磅真机排雷发现

> 数据来源：[`artifacts/spikes/spike_report.json`](../../artifacts/spikes/spike_report.json)（2026-12-25 实跑）。

| 指标项 | 门禁要求 | PC 本地实测 | 松果 CAM 真机实测 (`aarch64`) | 判定 |
|---|---|---|---|---|
| 640×480 AR 合成耗时（双标 + 双卡 + 对比柱状图） | — | `1.463 ms` | **`13.426 ms`** | ✅ PASS |
| 640×480 MJPEG (Quality 82) 编码耗时 | — | `1.174 ms` | **`8.810 ms`** | ✅ PASS |
| 640×480 合成 + MJPEG 端到端总耗时 / 理论 FPS | `<= 33.3 ms` (`>= 30 FPS`) | `2.637 ms` (`379.3 FPS`) | **`22.236 ms`（`45.0 FPS`）** | ✅ PASS |
| 单帧 MJPEG 体积 & 30 FPS USB 带宽 | `< 280 Mbps` (USB 2.0 实效) | `42.88 KB` (`10.05 Mbps`) | **`42.88 KB`（`10.05 Mbps`）** | ✅ PASS |
| 双物距离联动响应（拉开 vs 靠近） | 拉开 `>=0.85`；靠近 `<=0.15` | 拉开 `1.00` (385px) / 靠近 `0.00` (142px) | 一致 | ✅ PASS |
| DWC3 端点溢出硬拦截 (`overflow_all_in_one`) | 必抛 `EndpointOverflowError` | 拦截成功 (`8 > 7`) | 现网 `/boot/configs` 审计 `6 IN / 4 OUT` OK | ✅ PASS |
| **松果真机 `maix.uvc` API 探针** | 存在原生推流类 | N/A | **已确认**：`UvcServer` (`run/set_cb/stop`), `UvcStreamer` (`show/use_mjpg`), `helper_fill_mjpg_image` | ✅ PASS |
| **松果真机 `usb-gadget.sh` UVC 配置核查** | 需查明内核 UVC 挂载方式 | N/A | ⚠️ **重大发现**：`/boot/configs:20` 有 `maix_usb_uvc=0`，但 **`/opt/scripts/usb-gadget.sh` 内无 UVC 配置段且 `/dev/video*` 当前为空**！ | ⚠️ 需二阶段实测 |

![PineStage Spike AR 预览与 DWC3 账本](../../artifacts/spikes/stage_ar_preview.png)

---

## 5. 针对真机探针发现的二阶段专项排雷计划

本次真机探针提前暴露了最容易“踩坑卡死”的固件细节：**`/opt/scripts/usb-gadget.sh` 并未写入 `functions/uvc` 创建脚本**。正式开发前须按以下极小成本步骤完成 100% 实机确认（严禁不经备份直接改脚本）：
1. **探明 `UvcStreamer` 工作机制**：在隔离测试中将 `/boot/configs` 备份后临时切至 `pinestage_uvc`（关双 HID、保留 `rndis=1` 与 `ncm=1`），测试 `maix.uvc.UvcStreamer().show(img)` 是否会在 C++ 层自行在 `/etc/configfs/usb_gadget/g1` 中创建 `uvc.usb0` 节点；
2. **若需手动补全 configfs UVC 描述符**：参考 Linux 标准 `f_uvc` configfs 模板（640×480 MJPEG 30fps），做成幂等、可一键 `--rollback` 的独立脚本段落，并通过 `dmesg` 确认 `0` 个 `dwc3` 端点错误、Windows「相机」与 OBS 识别出免驱摄像头后再立项全量开发；
3. **备选兜底通道**：若极端固件版本内核未编入 `usb_f_uvc.ko`，可立即无损降级为 **RNDIS/NCM USB 局域网零延迟 MJPEG HTTP 流**（`http://10.x.x.x:8080/mjpg`，OBS 浏览器/媒体源 1 行 URL 直拉，同样 0 Wi-Fi 依赖）。

---

## 6. 正式立项 Go/No-Go 门禁与 3 天落地路线

| 阶段 | 核心任务 | 量化验收标准 |
|---|---|---|
| **Day 1（UVC 真机握手门禁）** | 实测 `pinestage_uvc` 预设 + `maix.uvc.UvcStreamer` 真连 Windows「相机」/ OBS 推流 | Windows 免驱识别 UVC 640×480 @ `>= 20 FPS`，`dmesg` 0 错误，且回滚至 `pinedeck_hid` 100% 恢复 HID |
| **Day 2（追踪 + 异步 VLM 卡）** | 接入端侧 `YOLOWorld` / 颜色轮廓双物追踪 + 状态变化驱动 `MiniCPM-V-4.7` 异步生成参数卡 | 连续推流 10 分钟不断流，VLM 请求期间画面 FPS 跌落 `< 10%` |
| **Day 3（导播台 UI）** | 2.4 寸屏端侧导播触控（锁卡/切风格/清空/重查）+ 真实双硬件产品对比 90s 一镜到底 | 零宿主机插件完成 OBS 录屏演示，单测全绿 |
