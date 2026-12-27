# PineSpark-S2 · 大胆新物种探索与 Spike 决策白皮书

> **🆕 2026 最新续篇**：**[05 · 新物种创意白皮书 2.0](05-next-gen-2026.md)**（榨干板载 `face_emotion 0.09ms` / `MixFormerV2 53ms` / `PP_OCR 48ms` / `YOLO11n-Seg 1.4ms` 离线算力；其中 **`PineMood` (#9)** 与 **`PineLockOn` (#10)** 已真机落地！）。

> **策略声明**：严格遵循“**先规划 + 硬核 Spike 可证伪验证，再决定是否立项做正式参赛应用**”原则。  
> 本文档所有数据均来自 [`artifacts/spikes/spike_report.json`](../../artifacts/spikes/spike_report.json) 的**真实本地合成压测 + 松果 CAM 真机 (`192.168.31.108`, MaixCAM2 aarch64, MaixPy 4.12.6) 只读探针实测**，零编造、零放宽门禁，且完全隔离未触碰任何旧工程与现有 4 个已验收主力应用。

---

## 一、四大新物种横向决策对比矩阵（含真实 Spike 实测数据）

| 维度 | **[01 · PinePulse](01-pinepulse.md)**<br/>非接触光学脉搏 & 微振显微镜 | **[02 · PineTangi](02-pinetangi.md)**<br/>万物皆旋钮 + 掌心触控板 | **[03 · PineStage](03-pinestage.md)**<br/>免驱硬件级 AR 直播摄像头 | **[04 · PineDrop](04-pinedrop.md)**<br/>零网络·光学气隙摆渡器 |
|---|---|---|---|---|
| **核心创意溯源** | MIT CSAIL EVM + 2026.12 *Voight-Kampff Lab* / *QuiverCam* | UIST '26 *TangiMap* + 清华 CHI '25 *Palmpad* | UIST '25 *InSituTale* + 板载原生 `maix.uvc` | `TXQR` / `libcimbar` 彩色喷泉码 + 端侧脱敏安全门控 |
| **一句话差异化** | 看穿人眼不可见的 0.8% 血色脉搏与 0.35px 微振 + `B25` `0.1 Hz` 呼吸降压 | 桌上耳机盒/水杯秒变实体旋钮 + 左手掌心秒变免驱触控板 | 插电脑即免驱 UVC 摄像头，板端前置叠完 AR 卡与双物距离对比图 | 无网无 U 盘，靠光束传代码 + 凭据脱敏审计 + 8B HID 注入断网机 |
| **本地 Spike 关键精度/压测实测** | rPPG **`72.016 BPM`**（误差 **`0.016 BPM`**, `Conf 0.995`, `SNR 14.42 dB`）；EVM 零闪 **`18.95×`**；微振 **`4.200 Hz`**（误差 **`0.000 Hz`**，3×3 光流抗闪烁） | 跨 180° 旋钮 MAE **`0.188°`**（最大 `0.53°`）、**`0`** 次 180° 跳变、Ticks `+15/-6`（高速 0 幽灵续转）；掌心 **`2 Tap / 27 Drag 帧 / 0 误触`** | 640×480 AR+MJPEG **`2.637 ms`** (`379.3 FPS`, `42.88 KB`)；双物距离联动 `1.00 / 0.00`；DWC3 **`8>7` 溢出硬拦截** | `1582 B` 真实文本在 **接收窗口 `38.1%` 丢帧**（全流 `36.4%`）+ 噪声/模糊/色偏下仅 **`26` 帧**即 **`100%` CRC32 无损恢复**（`0.441 KB/s @12fps`，多种子 35%/40% 100% 收敛）；**凭据门控全拦截** |
| **松果 CAM 真机探针实测 (`192.168.31.108`)** | `Camera` 完整具备 `exp_mode/exposure/gain/awb_mode`；板端 `160×120` EVM **`10.08 ms` (`99.2 FPS`)** | `/root/models/` 原厂预装 **`yolo11n_obb.mud`** + `hand_landmarks.mud`；板端旋钮追踪 **`4.05 ms` (`246.7 FPS`)** | `maix.uvc` 原生就绪；板端 640×480 AR+MJPEG **`22.24 ms` (`45.0 FPS`)**；⚠️ **`usb-gadget.sh` 缺 UVC 配置段** | 板端向量化解调 **`7.66 ms` (`130.5 FPS`)**（`15/15` CRC 通过）；`/dev/hidg0` 8B 就绪 |
| **USB 配置兼容性** | 无 USB 改动需求（零冲突） | **100% 复用现有 `pinedeck_hid`**（零改动） | ⚠️ **与双 HID 互斥**（需切换隔离 `pinestage_uvc` 预设） | **100% 复用现有 `pinedeck_hid`**（零改动） |
| **最大现实工程风险** | 真人实拍刚性头动 + 50Hz 工频灯频闪（需实拍验证） | 双手同框遮挡；`nn.YOLO11` 对 OBB 角度字段待核实（可用 PCA 兜底） | `usb-gadget.sh` 需实测/补全 UVC configfs 而不伤双救砖网卡 | 手持歪斜拍摄须补 4 角靶标透视拉正（可复用 `PineSketch` 代码） |
| **Spike Go/No-Go 结论** | **🟡 Conditional GO**<br/>（须先跑 1 小时真人锁 AE 实拍验证） | **🟢 STRONG GO**<br/>（零 USB 风险 + 极高交互爽感） | **🟡 Conditional GO**<br/>（须先验真机 UVC 枚举握手） | **🟢 STRONG GO**<br/>（安全气隙刚需 + 极客辨识度拉满） |
| **推荐正式立项优先级** | **第 3 优先**（科研炫技杀手锏） | **第 1 优先**（最稳、最快出爆款演示） | **第 4 优先**（待 UVC 真机握手后冲刺） | **第 2 优先**（零风险复现、极强硬核标签） |

---

## 二、Spike 实测工程图表总览（纯 `cv2 + numpy` 绘制，零 PIL）

<table>
  <tr>
    <td width="50%" align="center">
      <a href="01-pinepulse.md"><img src="../../artifacts/spikes/pulse_spectrum.png" width="100%" alt="PinePulse Spike Spectrum" /></a><br/>
      <b>01 · PinePulse</b>（rPPG `72.02 BPM` · EVM `18.9×` · 微振 `4.200 Hz`）
    </td>
    <td width="50%" align="center">
      <a href="02-pinetangi.md"><img src="../../artifacts/spikes/tangi_tracking.png" width="100%" alt="PineTangi Spike Tracking" /></a><br/>
      <b>02 · PineTangi</b>（跨 180° MAE `0.19°` · 0 跳变 · 掌心 0 误触）
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="03-pinestage.md"><img src="../../artifacts/spikes/stage_ar_preview.png" width="100%" alt="PineStage Spike AR Preview" /></a><br/>
      <b>03 · PineStage</b>（640×480 板端 `45.0 FPS` · DWC3 `7 IN/7 OUT` 账本）
    </td>
    <td width="50%" align="center">
      <a href="04-pinedrop.md"><img src="../../artifacts/spikes/drop_frame_sample.png" width="100%" alt="PineDrop Spike Optical Air-Gap" /></a><br/>
      <b>04 · PineDrop</b>（`38.1%` 丢帧 26 帧无损 · 板端 `130.5 FPS` · 凭据门控）
    </td>
  </tr>
</table>

---

## 三、火种计划 S2 参赛矩阵编排建议（与现有 4 大主力项目协同）

当前 `PineSpark-S2` 已完成并真机 93/93 验收通过 4 个主力应用。为了在火种计划 S2 评审中形成**“实用生产力 + 空间视觉 + 前沿交互 + 硬核安全/物理光学”**的立体矩阵、同时绝不互相撞车或打架，推荐如下编排策略：

```mermaid
flowchart TB
  subgraph Ready["已真机验收主力 4 件套 (93/93 tests, 现网 HID 预设)"]
    PD["PineDeck Pro<br/>AI Dock / 审单 / KVM"]
    PS["PineSight Pro<br/>TTC 盲道避障 / 手物 / 雷达"]
    PL["PineLens Pro<br/>热靴构图仪 / 电影场记台"]
    PK["PineSketch<br/>白纸遥控 / 物理关卡 / ASD"]
  end

  subgraph Wave2["第二梯队首选立项 (零 USB 冲突，即插即用)"]
    PT["⭐ PineTangi (GO #1)<br/>万物旋钮 + 掌心触控<br/>→ 与 PineDeck 互补：从打字到连续物理操控"]
    PDR["⭐ PineDrop (GO #2)<br/>光学气隙摆渡 + 脱敏门控<br/>→ 切入安全/政企/工控赛道，无同类竞品"]
  end

  subgraph Wave3["高上限冲刺候选 (需 1 天真机专项排雷门禁)"]
    PP["🔬 PinePulse (Cond. GO #3)<br/>非接触脉搏 + 微振显微镜<br/>→ 先验 1h 真人手动 AE/AWB 实拍"]
    PST["🎥 PineStage (Cond. GO #4)<br/>免驱 UVC AR 导播摄像头<br/>→ 需独立 USB 预设隔离，不可与 HID 混用"]
  end

  Ready --> Wave2
  Wave2 -.-> Wave3
```

### 编排核心要点
1. **最佳“一机多能”组合（推荐 4+2 阵型）**：保留现有 4 大主力不变，优先将 **`PineTangi`** 与 **`PineDrop`** 正式立项为第 5、第 6 个独立 `MaixApp`。原因很现实：二者均 100% 复用已修复的 `pinedeck_hid`（`6 IN / 4 OUT`）配置，**不需要重启切换 USB 驱动**，在同一个 90 秒评审展台即可无缝从 `PineDeck` 切到 `PineTangi` 转水杯剪视频、再切到 `PineDrop` 给断网笔记本光速传脚本！
2. **避免现场演示事故的 USB 隔离铁律**：如果决定将 `PineStage` 纳入参赛，务必准备**独立一键切换脚本（`pinestage_uvc` ↔ `pinedeck_hid`）**或单独用第二台松果专跑 UVC，绝不在答辩现场临时混开 5 个 USB Function 导致 DWC3 `8 > 7` 端点溢出掉线。
3. **差异化叙事分工**：
   - 评委偏爱**人机交互创意（CHI/UIST 味）** → 主秀 `PineSketch` + `PineTangi`；
   - 评委偏爱**工程深度与硬核极客** → 主秀 `PineDeck` + `PineDrop` + `PinePulse`；
   - 评委偏爱**社会价值与开箱实用** → 主秀 `PineSight` + `PineLens` + `PineStage`。

---

## 四、附录：「更疯狂跨界实验室」4 个扩展候选概念

> 以下 4 个方向源自 2026 Hackaday / 顶会前沿灵感，跳出常规“视觉识别”框架，将松果 CAM 推向**射频空间感知、多机声学阵列、空气乐器物理合成、物理习惯结界**四大跨界蓝海，供后续继续挖掘。

### 1. `PineField` — AR 电磁波空间透视仪（RF Spatial X-Ray）
- **核心脑洞**：把肉眼看不见的 Wi-Fi 6 / BLE 5.4 电磁场变成“赛博热成像”——举着松果绕客厅慢扫一圈，实时在 2.4 寸实景画面上叠加半透明 **Wi-Fi 信号强度 & 信道拥堵 AR 空间热力图**，一眼看穿承重墙后的死角盲区！
- **松果硬件榨干方案**：
  - 板载无线网卡通过 `iw dev wlan0 scan` / `/proc/net/wireless` + BLE `hcitool` / `bluetoothctl` 连续采集多 SSID 的 RSSI、频段（2.4G/5G）与同频干扰；
  - `LSM6DSOW` 6 轴 IMU 提供高精度朝向角（Yaw/Pitch）+ `YOLO26Depth` 提供房间墙体真实米数几何网格；
  - 将 `(RSSI, 朝向, 墙距)` 投影到 3D 球面体素网格渲染实景 AR 热力层；扫描完成后把“俯视信号热力图 + 房间实拍帧”交给云端 `MiniCPM-V-4.7`，直接给出“路由器挪到电视柜左侧 1.2 米并改 5G 信道 149 可提升卧室 +9 dBm”的实操摆位方案。
- **核心瓶颈与 1 天 Spike 门禁**：
  - 瓶颈：板载 `iw scan` 存在 1~3 秒扫频延迟且易阻塞 `wlan0` 数据连接，需验证被动监听或仅读已连 AP 的高频 `link` RSSI（10 Hz 无断网）配合人工走点插值；
  - 1 天 Spike：测 `wlan0` 连续 10 Hz 读 RSSI 是否掉 SSH 连接 + 合成球面 RSSI 投影渲染 FPS。

### 2. `PineEcho` — 多设备声学异响三角寻源仪（灵感源自 Simon Willison `beep-locator`）
- **核心脑洞**：半夜家里墙里滴水声、橱柜深处烟感器低电“嘀”声、主机机箱里不知哪个风扇在啸叫——把松果、手机、甚至小爱音箱 LX04 随手往房间三处一放，手机扫码加入松果局域网 WebRTC/WS 协同页，利用多节点**声音到达时间差（TDOA）+ 声强梯度衰减**，在手机平面图上实时画红圈标出异响的物理坐标，并由音频/多模态模型断症（漏水 vs 电容啸叫 vs 烟感低电）！
- **松果硬件榨干方案**：
  - 松果做主控热点/协调节点 + 节点 #1 麦克风（注意遵守 `AudioBus` 单声卡独占协议）；
  - 手机浏览器调用 Web Audio API 做节点 #2/#3；
  - 解决跨设备时钟漂移的硬核妙招：先由松果发出一声已知频率的 **Chirp 同步脉冲**，各节点录到同一声脉冲即可将跨设备时钟对齐至 **亚毫秒级（< 0.5 ms ≈ 17 cm 声程精度）**，再对异响做广义互相关（GCC-PHAT）求解双曲线交点！
- **核心瓶颈与 1 天 Spike 门禁**：
  - 瓶颈：室内墙面强混响会干扰 GCC-PHAT 主峰，需采用直达声首波上升沿加权或仅在高频瞬态脉冲（>2 kHz）上做 TDOA；
  - 1 天 Spike：PC 双通道/双录音文件模拟 Chirp 对齐 + GCC-PHAT 2D 寻源，验证 3 m × 3 m 室内定位误差 `<= 0.4 m`。

### 3. `PineAirBand` — 空气拨弦物理建模吉他（灵感源自 2026 Hackaday Laser Harp）
- **核心脑洞**：双手在松果镜头前凌空架起一把“空气电吉他”——左手在虚空按品格和弦，右手食指穿过 6 根虚拟激光琴弦瞬间触发 **Karplus-Strong 真实物理建模拨弦合成音**，拨弦速度决定力度、前后深度决定扫弦/闷音、甚至可以靠**晃动松果机身 IMU 做推弦揉音（Whammy Bar Vibrato）**！
- **松果硬件榨干方案**：
  - `HandLandmarks`（松果已实测 `5.7 ms/帧`）追踪左右手关键点：左手食/中/无名指间距映射和弦（C/G/Am/F/Em/Dm），右手食指穿越虚拟 6 弦 Y 坐标判定拨弦事件及穿越速度；
  - `YOLO26Depth` 提供手部离机真实距离，用于控制失真度/滤波截止频率（靠近清晰原声、拉远迷幻混响）；
  - 纯 `numpy` 端侧 **Karplus-Strong 延迟线物理建模算法**（比预录采样轻 100 倍、且支持连续推弦变音高！）经板载扬声器或蓝牙/USB 音频实时发声；`LSM6DSOW` 倾斜角实时调制延迟线长度实现电吉他摇把揉音。
- **核心瓶颈与 1 天 Spike 门禁**：
  - 瓶颈：松果单声卡缓冲延迟与视觉 15–20 FPS 采样下快速扫弦可能漏穿弦，需采用帧间线段相交检测（而非单点命中）防漏弦，并测试板端 ALSA 最低无卡顿音频延迟（目标 `< 60 ms`）；
  - 1 天 Spike：纯 `numpy` Karplus-Strong 6 弦复音合成 CPU 占用基准 + 帧间线段穿弦状态机测试。

### 4. `PineVault` — 物理“反摸鱼锁机结界”（灵感源自 Kickstarter `Autonomous Key`）
- **核心脑洞**：软件番茄钟 1 秒就能点“跳过”，而 **PineVault** 是带物理威慑力的硬件监工结界——把它架在显示器旁开启“深度工作结界”，只要端侧视觉抓到你低头掏手机刷短视频超过 15 秒，立刻触发**三级物理惩罚链**：① 15s 黄警 + 小爱音箱 LX04 语音点名提醒；② 25s 红警 + `B25` 补光灯高频爆闪照亮摸鱼现场 + O5 毒舌点评；③ 35s 终极惩罚（用户预授权模式）：经 `USB HID` 自动把电脑切回 IDE / 最小化摸鱼网页！只有当用户举起一张实体**“老板/外卖豁免物理卡”**对准镜头审批通过，才可临时解除 3 分钟结界。
- **松果硬件榨干方案**：
  - 复用已验证的 `YOLOWorld`（自定义词 `"cell phone"` + `"person"`，`6.0 ms/帧`）+ `FaceLandmarks` 视线低头判定（防止桌上放着手机不看也误杀）；
  - 复用 `pinecore/lx04_bridge.py` 联动小爱 LX04 语音播报、`pinecore/hardware.py` 驱动 `B25` PWM 频闪、`pinecore/hid_bridge.py` 执行安全白名单快捷键（仅允许切回 IDE / 锁屏，绝不执行删除/关闭未保存窗口！）；
  - 实体豁免卡采用高安全防伪二维码/徽章 + 每日限量 3 次配额，记录摸鱼审计日报。
- **核心瓶颈与 1 天 Spike 门禁**：
  - 瓶颈：接工作重要电话 vs 刷短视频的误判边界，需要引入“手贴耳接听姿态自动豁免 2 分钟”规则，绝不能破坏真实工作流；
  - 1 天 Spike：`YOLOWorld("cell phone")` + 连续 15s 状态机防抖 + 贴耳姿态豁免逻辑单测与真机实测。

---

## 五、一键复现与真机复跑指令

### 1. 仅本地复跑 4 套 Spike 与全量单元测试（无需插松果）
```powershell
# 编译检查 + 全部单元测试（在仓库根目录执行）
python -m compileall -q .
python -m pytest -v tests

# 本地重跑 4 套 Spike 并重新生成 artifacts/spikes/*.png 与 spike_report.json
python tools/run_spikes.py --local
```

### 2. 本地 + 松果 CAM 真机一键联合探测（在线自动上传 `/tmp` 实测并清理，离线优雅降级）
```powershell
$key = "$env:USERPROFILE\.ssh\id_ed25519_pineacam"
python tools/run_spikes.py --local --remote root@192.168.31.108 --bind 192.168.31.135 --key $key
```
