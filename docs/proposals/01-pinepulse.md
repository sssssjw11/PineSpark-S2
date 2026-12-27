# PinePulse：《银翼杀手》非接触光学脉搏 & 机械微振显微镜

> **定位**：基于松果 CAM（MaixCAM2）的**零接触生物体征与工业微振光学放大仪**——把人眼不可见的 0.8% 皮肤微血管色度脉搏与 0.35 像素机械振动实时放大并频谱量化，叠加 `B25` 补光灯 `0.1 Hz` 呼吸引导，形成“**看穿隐形变化 → 量化频谱诊断 → 物理光节律干预**”的完整闭环。  
> **技术溯源**：MIT CSAIL *Eulerian Video Magnification (EVM)* + 2026.12 *Voight-Kampff Lab* / *QuiverCam* 非接触光学传感范式。  
> **当前状态**：Spike 本地合成基准 + 松果真机硬件/算力探针均已实跑，结论：**条件性 GO（Conditional GO，需二阶段实拍验证真人手动 AE/AWB 锁定效果）**。

---

## 1. 为什么值得做：创意独特性与真实实用价值

绝大多数 AI 摄像头项目停留在“识别画面里有什么物体（语义层）”，而 **PinePulse** 直接切入**亚像素物理光学信号层（人眼完全看不见的维度）**：

1. **双模式一机两用（强展示 + 强实用）**：
   - **模式 A · 光学脉搏与抗压陪练（Voight-Kampff Mode）**：不戴手环、不贴电极，距脸部 30–60 cm 即可从额头/脸颊提取非接触心率（BPM）与心率变异性（HRV 趋势），并用 4 级拉普拉斯金字塔 EVM 把面部随心跳的微弱潮红实时放大 18× 以上呈现在 2.4 寸屏上；配合模拟面试/演讲抗压模式，当检测到心率陡升 > 15 BPM 时，自动启动板载 `B25` PWM 暖光灯以 **`0.1 Hz`（每 10 秒 1 次呼吸引导，黄金共振呼吸节律）** 进行物理降压干预。
   - **模式 B · 机械微振显微镜（QuiverCam Mode）**：对准 3D 打印机喷头、无人机电机、散热风扇、音响箱体或桌面管道，在 `2.0–10.0 Hz`（或高帧率模式下更宽频带）执行亚像素位移放大与 2048 点 FFT 测共振主频，秒变随身工业听诊器；异常共振帧可一键交给云端 `MiniCPM-V-4.7` 结合画面结构给出排查建议。
2. **与现有四大项目零撞车**：`PineDeck`（审单/KVM）、`PineSight`（深度避障）、`PineLens`（摄影构图）、`PineSketch`（纸面交互）均未触及高频时序光学信号处理与 EVM 金字塔，视觉奇观与硬核信号处理算法在评委演示中辨识度极高。

---

## 2. 系统架构与数据流

```mermaid
flowchart LR
  subgraph Sensor["松果 CAM 采集层（红线：锁定 Manual AE / AWB）"]
    CAM["640×480 @ 30 FPS<br/>exp_mode=MANUAL<br/>awb_mode=MANUAL"]
    ROI["人脸额头 / 机械边缘 ROI<br/>降采样 160×120"]
    CAM --> ROI
  end

  subgraph EdgeDSP["端侧实时信号处理 (纯 numpy + cv2，零 PIL)"]
    direction TB
    EVM["LaplacianEvmProcessor<br/>4级拉普拉斯金字塔<br/>零闪双一阶 IIR 带通<br/>pulse: 0.75-3.0Hz / motion: 2-10Hz"]
    RPPG["RppgEstimator<br/>POS / CHROM / Green 三路并发<br/>零相位带通 + Hann窗 + 2048pt FFT<br/>SNR Sigmoid 置信度择优"]
    VIB["VibrationFreqEstimator<br/>2D 亚像素梯度光流 (LK)<br/>主轴位移 FFT + 抛物线插值"]
  end

  subgraph Actuate["物理反馈与端云闭环"]
    HUD["640×480 深石墨示波器 HUD<br/>波形 + 频谱峰 + 置信度灯"]
    LED["B25 PWM 补光灯<br/>0.1 Hz 呼吸降压光律动"]
    VLM["云端 MiniCPM-V-4.7 / O5<br/>面试压力点评 / 机械共振故障建议"]
  end

  ROI --> EVM --> HUD
  ROI --> RPPG --> HUD
  ROI --> VIB --> HUD
  RPPG -->|"心率陡升 / 压力触发"| LED
  RPPG -.->|"按需摘要 JSON"| VLM
  VIB -.->|"共振主频 + 截图"| VLM
```

---

## 3. 核心工程红线与算法设计

### 3.1 第一硬红线：必须锁定 `Manual AE / AWB`
皮肤毛细血管随心跳引起的绿通道光吸收调制幅度仅有 **0.5% ~ 1.0%**（8-bit 图像下仅 `~1.2 DN` 灰度级）。如果摄像头开启自动曝光（AE）或自动白平衡（AWB），ISP 会在数帧内把这 0.8% 的周期变化当作环境亮度波动直接抵消，并引入阶跃跳变伪影导致 rPPG 彻底失效。
- **本次松果真机实测确认**：在 `192.168.31.108` 上通过只读探针实锤 `maix.camera.Camera` 原生暴露 `exp_mode`、`exposure`、`gain`、`awb_mode` 方法以及 `camera.AeMode` / `camera.AwbMode` 枚举，**硬件锁曝光链路不存在 API 缺失风险**。
- **正式工程策略**：进入测脉搏前 1.5 秒执行“自动测光预热 → 读取稳态曝光/增益 → 切换 `Manual AE + Manual AWB` 锁定”，若画面平均亮度漂移超 ±25% 则弹提示重锁。

### 3.2 4 级拉普拉斯金字塔 EVM（零冷启动白闪）
- 采用 `cv2.pyrDown / pyrUp` 构建 4 级拉普拉斯金字塔（严格适配任意含奇数宽高分辨率）。
- 采用连续时间映射双一阶 IIR 带通（$\alpha = 1 - e^{-2\pi f_c / f_s}$）：`bp = lp_high - lp_low`。
- **零闪初始化**：第 0 帧将 `lp_low` 与 `lp_high` 均初始化为当前拉普拉斯各层副本，首帧残差严格为 `0`，彻底消除传统零初态 IIR 带来的开机白屏/色爆闪烁。
- **分频带增益策略**：最精细层（level 0，多为高频传感器散粒噪声）按 `0.25×` 衰减；中间层全额放大 `alpha=32`；最粗残差层在 `pulse` 模式保留 `1.0×` 放大整片肤色潮红、在 `motion` 模式压至 `0.15×` 防止大面积色偏。

### 3.3 POS / CHROM / Green 三路并发与抗白噪声置信度
- 单一绿通道对光照共模漂移敏感；同时并发运行 **POS**（Wang et al. IEEE TBME 2017，1.6s 分段重叠相加）、**CHROM**（de Haan & Jeanne IEEE TBME 2013）与 **Normalized Green** 三路算法；
- 经纯 `numpy` 零相位余弦过渡带通（`0.75–3.0 Hz`，对应 `45–180 BPM`）+ Hann 窗 + 2048 点 FFT + 三点抛物线插值，频率分辨率精细至 `< 0.1 BPM`；
- **防假阳性置信度**：采用基于带内频谱 $\text{SNR}_{\text{dB}}$ 的 Sigmoid 映射（$\text{conf} = \sigma(0.45 \cdot (\text{SNR}_{\text{dB}} - 2.5))$），实测在纯白噪声无脉搏输入下置信度压低至 `< 0.35`，避免对着桌面/空墙乱报“假心率”。

### 3.4 亚像素机械微振测频（3×3 亮度解耦光流）
- 对机械边缘 ROI 提取参考帧梯度 $(I_x, I_y)$，构造 3×3 增广正规方程联立求解 $[\Delta x, \Delta y, \Delta L]^T$（对应 $I_{\text{cur}} - I_{\text{ref}} \approx -I_x \Delta x - I_y \Delta y + \Delta L$），显式剥离室内灯光闪烁带来的全局亮度漂移 $\Delta L(t)$，确保在非对称机械边缘叠加 10 DN 频闪时仍能精准提取 `0.1–0.5 px` 亚像素振动主频；选取主振轴做 2048 点 FFT + 抛物线插值测出主频。

---

## 4. Spike 实测数据与可视化结果

> 数据来源：[`artifacts/spikes/spike_report.json`](../../artifacts/spikes/spike_report.json)（2026-12-25 实跑，含 Windows PC 合成基准 + 松果 CAM 真机 `192.168.31.108` aarch64 探针）。

| 指标项 | 门禁要求 | 本次实测值 | 判定 |
|---|---|---|---|
| rPPG 标定心率估计（真值 `72.0 BPM`，0.8% 绿调制 + 4.5% 光照漂移 + 噪声） | 误差 `<= 2.0 BPM` | **`72.016 BPM`**（误差 **`0.016 BPM`**，CHROM 胜出） | ✅ PASS |
| rPPG 三路一致性（POS / CHROM / GREEN） | 同向收敛 | POS `72.016` (`14.33 dB`) / CHROM `72.016` (`14.42 dB`) / GREEN `72.024` (`14.35 dB`) | ✅ PASS |
| rPPG 频谱置信度 & 防白噪声假阳性 | 真实 `>= 0.4`；白噪 `< 0.35` | 真实 **`0.995`**（`SNR 14.42 dB`）；白噪单测 `< 0.35`、全黑 `0.0 BPM / Conf 0.0` 通过 | ✅ PASS |
| 泛化心率测试（`96.0 BPM`） | 误差 `<= 2.0 BPM` | 单测实跑通过（误差 `<= 2.0 BPM`） | ✅ PASS |
| 4 级拉普拉斯 EVM 首帧零闪 & 通带增益 | 零闪 `True`；增益 `>= 5×` | 零闪 **`True`**；通带增益 **`18.95×`**；超奈奎斯特频带硬拦截 | ✅ PASS |
| 亚像素机械微振测频（`4.20 Hz`, `0.35 px` 振幅） | 误差 `<= 0.15 Hz` | **`4.2000 Hz`**（误差 **`0.0000 Hz`**，SNR `24.0 dB`；非对称边缘 + 2.3Hz 强光闪回归通过） | ✅ PASS |
| **松果 CAM 真机** `camera` 手动锁 API | 存在 AE/AWB 手动接口 | **已实锤**：`exp_mode`, `exposure`, `gain`, `awb_mode`, `AeMode`, `AwbMode` 全在 | ✅ PASS |
| **松果 CAM 真机** ARM CPU `160×120` EVM 吞吐 | `>= 30 FPS` (`<= 33.3 ms`) | **`10.08 ms / 帧`（`99.2 FPS`）**（PC 端 `0.859 ms / 1164.6 FPS`） | ✅ PASS |

![PinePulse Spike 实测图表](../../artifacts/spikes/pulse_spectrum.png)

---

## 5. 诚实风险与二阶段必须攻克的坑

1. **真人实拍刚性头动伪影（最大现实风险）**：本次 Spike 仅验证了合成皮肤光调制与光照漂移，**尚未在真人面前实测**。真人呼吸/说话/转头会带来比 0.8% 脉搏大一个数量级的像素位移，正式立项必须前置接 `yolov8n_face` + `FaceLandmarks`（松果已验证可跑）动态锁额头多边形 ROI，并在 ROI 抖动超阈值时自动标黄暂停积分。
2. **室内 50 Hz 交流 LED 灯频闪混叠**：30 FPS 采样下 50 Hz / 100 Hz 照明可能混叠进低频带，锁定曝光时间时须优先选 `1/50 s`（20 ms）或 `1/100 s`（10 ms）整数倍抗工频闪烁。
3. **非医疗免责声明**：UI 须明确标注“实验性非接触光学估测，非医疗器械诊断”。

---

## 6. 正式立项 Go/No-Go 门禁与 3 天落地路线

| 阶段 | 核心任务 | 量化验收标准 |
|---|---|---|
| **Day 1（硬件闭环验证）** | 真机实测 `Camera.exp_mode(MANUAL)` + `1/50s` 曝光锁 + 真人额头采集 60s 与智能手表/指夹血氧仪对照 | 静坐状态下真人 3 组实测 MAE `<= 4.0 BPM`（若不达标则降级主推机械微振模式或调整 ROI） |
| **Day 2（双模整合）** | 接入 `FaceLandmarks` 额头锁定 + `B25` `0.1 Hz` 呼吸引导灯 + `QuiverCam` 机械微振模式切换 | 真机整机稳态 `>= 15 FPS`，`B25` 退出必归零熄灭 |
| **Day 3（演示打磨）** | 深石墨双模示波器 HUD（复刻 `pinecore/ui.py`）+ 云端 `MiniCPM-V-4.7` 异常总结 + 90s 一镜到底彩排 | 连续运行 10 分钟 0 OOM，单测全绿 |
