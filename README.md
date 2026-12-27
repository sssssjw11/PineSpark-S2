> **[松手 · PineDive Live 0.3.0](mobile/README.md)**　板端打开 **Dive Live**，安装[安卓应用](apps/divelive/PineDive-Live.apk)。说出目标，让松果在手机上圈出位置。也能当面教人、拍小票分账、读包装计时、把海报转成日程草稿。[现场出题](mobile/demo.html) · [操作顺序](mobile/DEMO.md) · [Release v0.3.0（APK / ZIP）](https://github.com/sssssjw11/PineSpark-S2/releases/tag/v0.3.0) · [SHA-256 校验](artifacts/PineDive-Live-0.3.0.sha256) · [实测边界](mobile/VERIFY.md)。下方九款为 MaixPy 原生矩阵应用（旧版 PineDive 的仿真测试单独计数）。

<div align="center">

# PineSpark-S2 · 松果 CAM 参赛项目矩阵

**面向「火种计划 S2」的「十全十美」10 大端云协同 AI 硬件应用（9 款 MaixPy 原生应用 + 真安卓双端联动 `PineDive Live 0.3.0`） + 1 套零硬编码底座 `PineCore`**

*深石墨原生触控 HUD · 零板端 Pillow · 端侧温度遥测 & 滑动手势 · 零依赖接入米家 MIoT · 纯离线 NPU 新物种 · 真机 153/153 单测 + 88 项跨端 TLS 联调全验*

[![Platform](https://img.shields.io/badge/Hardware-MaixCAM2%20%2F%20%E6%9D%BE%E6%9E%9C%20CAM-0ea5e9)](#)
[![MaixPy](https://img.shields.io/badge/MaixPy-4.12.6%20%2F%20Python%203.13-22c55e)](#)
[![Release](https://img.shields.io/badge/Release-v0.3.0-183832)](https://github.com/sssssjw11/PineSpark-S2/releases/tag/v0.3.0)
[![Tests](https://img.shields.io/badge/pytest-153%20passed-34d399)](#)
[![CrossPlatform](https://img.shields.io/badge/Robolectric%2B%E5%AE%9E%E6%9D%BF%20TLS-88%20passed-14b8a6)](#)
[![Mijia](https://img.shields.io/badge/Mijia%20MIoT-%E9%9B%B6%E4%BE%9D%E8%B5%96%E6%89%AB%E7%A0%81%E7%9B%B4%E8%BF%9E-00c4a7)](apps/pinehome/README.md)
[![Proposals](https://img.shields.io/badge/%E5%88%9B%E6%84%8F%E7%99%BD%E7%9A%AE%E4%B9%A6-2.0%20(%E5%90%AB%E6%9C%AA%E6%9D%A53%E6%AC%BE)-f472b6)](docs/proposals/05-next-gen-2026.md)
[![License](https://img.shields.io/badge/License-MIT-64748b)](LICENSE)

</div>

---

## 旗舰双端联动 · 松手 PineDive Live 0.3.0

> 真安卓 App 与松果 CAM 双向扫码配对，实时完成 `4/4` ArUco 角标绿灯预检、定格放大微调、森系步骤胶囊悬浮提示圈（自动避边，`FLAG_NOT_TOUCHABLE` 零拦截）及 `LSM6DSOW` 甩机急停反馈。

<table>
  <tr>
    <td width="33%" align="center">
      <img src="mobile/checks/coach-zoom.png" alt="PineDive Live 松果端定格放大微调" width="100%" /><br/>
      <b>松果端 · 定格放大微调</b><br/>
      <sub>640px 实时 4/4 角标绿灯预检 · 放大框精准微调 · 确认后发坐标</sub>
    </td>
    <td width="33%" align="center">
      <img src="mobile/checks/android-live-coach.png" alt="PineDive Live 安卓端本地手动圈点" width="100%" /><br/>
      <b>安卓端 · 带标签悬浮提示圈</b><br/>
      <sub>森系步骤编号与安全标签胶囊 · 本地双向 TLS 同步 · 零拦截</sub>
    </td>
    <td width="33%" align="center">
      <img src="mobile/checks/android-ring.png" alt="PineDive Live 四边智能避让双层提示圈" width="100%" /><br/>
      <b>安卓端 · 四边智能避让</b><br/>
      <sub>双层定位环 + 边缘防裁切胶囊 · <code>FLAG_SECURE</code> · 甩机/Fn 急停</sub>
    </td>
  </tr>
</table>

---

## 真机 UI/UX 画廊（640×480 原生中文字体直出）

> 全部界面基于 `pinecore/ui.py` 深石墨硬件设计系统，严格使用 MaixPy 原生 `draw_rect` / `draw_circle` / `draw_line` / `draw_string` + `SourceHanSansCN-Regular.otf` 渲染，零板端 Pillow，克制红色退出键不抢主 CTA 视觉焦点，全交互接入 `TouchFeedback`（`0.18s` 按压余辉）与 `ToastBanner`。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinedeck.png" alt="PineDeck Pro 真机截图" width="100%" /><br/>
      <b>PineDeck Pro · 8.5 FPS</b><br/>
      <sub>冰青竖标 · 常驻 [Fn] · USB 光点胶囊 · 4 步审单进度条 · 端口忙自动回退 18792</sub>
    </td>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinelens.png" alt="PineLens Pro 真机截图" width="100%" /><br/>
      <b>PineLens Pro · 9.5 FPS</b><br/>
      <sub>徕卡琥珀金 · 精密电子水平仪与 ±2° 卡槽 · 垂直 Pitch 甜区条 · 4 颗构图守门灯</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinesight.png" alt="PineSight Pro 实景雷达 HUD" width="100%" /><br/>
      <b>PineSight Pro（默认实景雷达 HUD）· 12.0 FPS</b><br/>
      <sub>通透实景画面 · 居中 5 区 L 型安全角标 · 深炭黑圆角距离徽章 · 底部 3 段 TTC 威胁槽</sub>
    </td>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinesight_depth.png" alt="PineSight Pro 纯深度热力图" width="100%" /><br/>
      <b>PineSight Pro（一键切换纯深度热力图）· 9.8 FPS</b><br/>
      <sub>YOLO26Depth 16×8 伪彩热力 · 右上近红→远蓝图例 · 实景/热力一键双向切换</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinesketch_ui.png" alt="PineSketch 手绘遥控" width="100%" /><br/>
      <b>PineSketch（手绘遥控）· 13.9 FPS</b><br/>
      <sub>薄荷绿主题 · 4 框离线轮廓识别 · 无遮挡标签胶囊 · 底部安全 Toast · 悬停充能</sub>
    </td>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinesketch_sandbox.png" alt="PineSketch 物理活关卡" width="100%" /><br/>
      <b>PineSketch（物理活关卡）· 13.3 FPS 🚀</b><br/>
      <sub>静态纸缓存+向量化栅格+线段预计算（1.0→13.3 FPS）· 像素机甲小人 · 重力罗盘</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinesketch_gaze.png" alt="PineSketch 视线唇动 ASD" width="100%" /><br/>
      <b>PineSketch（视线 + 唇动 ASD）· 9.6 FPS</b><br/>
      <sub>双层刻度雷达圆环 · 16 格深灰槽唇动能量柱（含阈值红线）· 低头画画零误触</sub>
    </td>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinelink.png" alt="PineLink 松果安卓跨端 AI 语音副驾" width="100%" /><br/>
      <b>PineLink（安卓跨端副驾）· 9.6 FPS</b><br/>
      <sub>电光紫罗兰主题 · 3 步流转条 · 无线 ADB + 免驱 HID 双引擎 · 高危强确认与急停回桌面</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinelink_skydrive.png" alt="PineLink 2.0 50GB SkyDrive 二维码直连" width="100%" /><br/>
      <b>PineLink 2.0（50GB 随身 AI SkyDrive）· 8.8 FPS</b><br/>
      <sub>纯 Python 原生矩阵二维码（OpenCV 全图秒解 :8785）· 64KB 流式上传 · SHA-256 秒传去重</sub>
    </td>
    <td width="50%" align="center">
      <img src="artifacts/board_verify/pinedive_guide.png" alt="PineDive Freefall 引导墨迹模式" width="100%" /><br/>
      <b>PineDive（手机版 Skydive · GUIDE 引导）· 10.1 FPS</b><br/>
      <sub>致敬 Freefall · 黄色引导箭头与圆圈墨迹（只画不点）· 快慢双脑流式 DSL · :8786 伴侣</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="artifacts/board_verify/pinedive_privacy.png" alt="PineDive 隐私黑屏遮罩" width="100%" /><br/>
      <b>PineDive（隐私涂黑盾 · 网银场景）· 10.7 FPS</b><br/>
      <sub><code>盾:2</code> 自动涂黑银行卡与支付密码框 <code>[MASKED]</code> · 亮黄高危确认门控 · <code>Fn×2</code>/甩机急停</sub>
    </td>
    <td align="center">
      <img src="artifacts/board_verify/pinehome_point.png" alt="PineHome 实景指物控米家" width="100%" /><br/>
      <b>PineHome（米家实景指物控）· 9.5 FPS</b><br/>
      <sub>米家青绿主题 · 对准家电按 <code>[Fn]</code> 识物 · 亮度/温度直控 · 右上甩机场景提醒</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="artifacts/board_verify/pinehome_rooms.png" alt="PineHome 2.0 房间设备控台" width="100%" /><br/>
      <b>PineHome 2.0（卡片直调 + 安防 + 遥测）· 10.0 FPS</b><br/>
      <sub>顶栏 <code>35°C</code> 温度微标 · <code>安防</code> 专页 · 卡片内嵌 <code>-</code>/<code>+</code> 微调 · 10s 倒计时确认条</sub>
    </td>
    <td align="center">
      <img src="artifacts/board_verify/pinehome_pair.png" alt="PineHome 米家扫码直连" width="100%" /><br/>
      <b>PineHome（零密码米家扫码绑定）· 10.0 FPS</b><br/>
      <sub>V1..12 原生矩阵二维码（实证 136B 小米活码整图秒解）· <code>:8787</code> 自然语言控全屋</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="artifacts/board_verify/pinesketch_mijia.png" alt="PineSketch 2.0 米家示范纸" width="100%" /><br/>
      <b>PineSketch 2.0（白纸一键控米家）· 11.1 FPS</b><br/>
      <sub>新增 <code>--demo-mijia</code> 与示范纸循环切换 · <code>开灯/风扇/窗帘/观影</code> 4 键零道具体验</sub>
    </td>
    <td align="center">
      <img src="artifacts/board_verify/pinemood_auto.png" alt="PineMood 端侧离线情绪氛围导演" width="100%" /><br/>
      <b>PineMood（#9 离线情绪氛围导演）· 10.8 FPS</b><br/>
      <sub><code>face_emotion 0.09ms</code> 零上传人脸（HUD 实显 9.0fps）· 7 类微表情条 · 防抖/冷却安全联动米家氛围</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="artifacts/board_verify/pinelockon_track.png" alt="PineLockOn 任意物体一指锁定追踪" width="100%" /><br/>
      <b>PineLockOn（#10 桌面防盗追踪）· 8.1 FPS</b><br/>
      <sub><code>MixFormerV2</code> 任意实物免训练锁定 · 激光轨迹尾迹 · <code>:8788</code> 实时告警台</sub>
    </td>
    <td align="center">
      <img src="artifacts/board_verify/pinelockon_alert.png" alt="PineLockOn 溢锅看护膨胀告警" width="100%" /><br/>
      <b>PineLockOn（溢锅膨胀四维告警）· 10.5 FPS</b><br/>
      <sub>面积膨胀 <code>1.62×</code> 瞬时红警 · <code>B25</code> 爆闪 + 可选米家警示灯 · 四维物理哨兵</sub>
    </td>
  </tr>
</table>

### 统一桌面图标家族（4× 超采样 `512→128` RGBA PNG）

> 由 [`tools/generate_icons.py`](tools/generate_icons.py)（纯 `cv2 + numpy`，零 Pillow 依赖）离线生成：统一深石墨超椭圆金属渐变底板 + 顶部玻璃高光环 + 专属强调色光晕，成套辨识度极高（`PineDive Live` 搭配专属森系墨绿独立图标）。

<p align="center">
  <img src="apps/pinedeck/icon.png" width="76" alt="PineDeck Icon" />&nbsp;&nbsp;
  <img src="apps/pinesight/icon.png" width="76" alt="PineSight Icon" />&nbsp;&nbsp;
  <img src="apps/pinelens/icon.png" width="76" alt="PineLens Icon" />&nbsp;&nbsp;
  <img src="apps/pinesketch/icon.png" width="76" alt="PineSketch Icon" />&nbsp;&nbsp;
  <img src="apps/pinelink/icon.png" width="76" alt="PineLink Icon" /><br/>
  <img src="apps/pinedive/icon.png" width="76" alt="PineDive Icon" />&nbsp;&nbsp;
  <img src="apps/divelive/icon.png" width="76" alt="PineDive Live Icon" />&nbsp;&nbsp;
  <img src="apps/pinehome/icon.png" width="76" alt="PineHome Icon" />&nbsp;&nbsp;
  <img src="apps/pinemood/icon.png" width="76" alt="PineMood Icon" />&nbsp;&nbsp;
  <img src="apps/pinelockon/icon.png" width="76" alt="PineLockOn Icon" />
</p>
<p align="center">
  <sub><code>PineDeck</code> · <code>PineSight</code> · <code>PineLens</code> · <code>PineSketch</code> · <code>PineLink</code><br/><code>PineDive</code> · <code>PineDive Live</code> · <code>PineHome</code> · <code>PineMood</code> · <code>PineLockOn</code></sub>
</p>

---

## 10 大独立参赛项目全景与防撞车闭环

| 项目 / MaixApp ID | 核心定位 | 关键端云闭环与防撞车差异点 | 主题色 |
|---|---|---|---|
| **[PineDeck Pro](apps/pinedeck/README.md)**<br/>`pinespark_deck` | 零机械臂 AI Dock · 纸单审单 · 口袋 AI KVM | 区别于单纯遥控或单向语音输入：**视觉 OCR → 强审单 4 步状态机（改字段退回强审）→ 静态命令黑名单硬拦截 → 双通道物理注入**（ASCII 直敲 / 中文 PowerShell UTF-8 Base64 剪贴板，绕过 Win+R 259 字符截断）+ IMU 甩机物理急停 `Esc + Ctrl+Z`；支持 `Shift防IME` 与 O5 口头改字段。 | 冰青 `#38bdf8` |
| **[PineSight Pro](apps/pinesight/README.md)**<br/>`pinespark_sight` | 断网救命 TTC 碰撞引擎 · 3D 手物对齐 · Odradek 雷达 | **默认 `实景+雷达HUD` 不遮画面，一键切 `纯深度热力图`**；`YOLO26Depth` 真实米数 5 区 TTC 预警（左/中/右/头顶防撞头/地面台阶防踩空）+ 暗夜 `B25` 爆闪反向警示；手部深度严格复用同一张深度张量（绝不混用 `HandLandmarks` 相对深度轴）；`YOLOWorld` Odradek 声纳寻物雷达 + `MeloTTS` 离线语音（单声卡分时让出给云端问答）。 | 青碧 `#22d3ee` |
| **[PineLens Pro](apps/pinelens/README.md)**<br/>`pinespark_lens` | 热靴 6 轴物理构图仪 · 场记卡 · O5 双边导演 | **绝不做“拍完毒舌短评”**，聚焦**按快门前**的毫秒级物理守门：`LSM6DSOW` 水平仪 + `YOLO11n-Pose` 切关节/留白/三分法 + `DepthAnything V2` 防头顶长电线杆；零麦克风独占（IMU 冲击/侧键/全绿灯自动截帧）；内置 `:8783` **零外网暗色电影场记工作台**（KPI、筛选、自动轮询、弹窗预览、Excel CSV / DaVinci EDL 导出）。 | 琥珀金 `#f59e0b` |
| **[PineSketch](apps/pinesketch/README.md)**<br/>`pinespark_sketch` | 白纸即系统 · 手绘遥控器 · 活物理关卡 · 视线唇动 | 一张 A4 白纸秒变三种形态：① **手绘按钮遥控器**（单应性追踪 + 离线/VLM 编译 + **动作白名单防越权** + 食指悬停触发 HID/小爱/**米家安全动作**）；② **墨迹物理活关卡**（倾斜机身改重力 + 像素机甲小人 + 添墨救人）；③ **视线 + 唇动 ASD 零唤醒词护盾**（`yolov8n_face` + 478 点 `FaceLandmarks`，低头画画/旁人聊天零误触）。 | 薄荷绿 `#34d399` |
| **[PineLink](apps/pinelink/README.md)**<br/>`pinespark_link` | 安卓跨端 AI 语音副驾 · 双引擎控机 · **50 GB 随身 AI SkyDrive** | 无线 ADB + 免驱 USB/BLE HID 双引擎控机 + **纯 Python 原生矩阵二维码（OpenCV 全图秒解 `:8785`）** + 64 KiB 流式上传 / SHA-256 秒传去重 / AI 视觉标签检索 + Quick Clip 跨端剪贴板 + 网页配对无线 ADB。 | 紫罗兰 `#a78bfa` |
| **[PineDive](apps/pinedive/README.md)**<br/>`pinespark_dive` | **手机的硬件版 Skydive** · 致敬 43K Star 开源 `Freefall` | **`FastDecider` + `BigPlanner` 快慢双脑分离** + 流式逐行 Action DSL + **4 模式硬约束**（`DRY / GUIDE只画不点 / BG无障碍 / DRIVE解锁`）+ 黄色点击穿透引导墨迹 + `PrivacyBlackout` 密码框涂黑 `[MASKED]` + `Esc×2`/`Fn×2`/甩机三重急停 + `:8786` 伴侣页与 `:18786` MCP HTTP。 | 跳伞橙 `#fb923c` |
| **[松手 · PineDive Live 0.3.0](mobile/README.md)**<br/>`pinespark_live` | **真安卓 App + 松果双向扫码联动**（0.3.0 最新版） | 同签名覆盖安装 `PineDive-Live.apk`（119 KB）+ **带步骤编号与标签胶囊的悬浮提示圈（自动避边）** + 松果 **`640px` 实时 `4/4` ArUco 角标绿灯预检** + `LSM6DSOW` 甩机急停闪 `B25` + `88` 项 Robolectric API 30/35 实板 TLS 联调 0 跳过。 | 森系墨绿 `#183832` |
| **[PineHome](apps/pinehome/README.md)**<br/>`pinespark_home` | **米家空间视觉遥控器 2.0** · 扫码直连 · 自然语言控全屋 | 零依赖 MIoT 底座（`RC4-drop1024` + `/miotspec/prop/get` 批量回读）+ V1..12 原生二维码直连 + **`MiniCPM-V-4.7` 指物识别** + `ROOMS` 卡片 `-`/`+` 直调 & `安防` 专页 + 10s 倒计时确认 + `:8787` 自然语言指令条 & 矩阵互跳。 | 米家青绿 `#00c4a7` |
| **[PineMood](apps/pinemood/README.md)**<br/>`pinespark_mood` | **100% 端侧离线情绪氛围导演**（#9 新物种） | 真机实测 `yolov8n_face (0.81ms)` + `face_emotion (0.09ms, 64×64 GRAY)`；**AST 禁导 `MapClient` 零上传人脸**；EMA 平滑 + 2.5s 滞回防抖 + 12s 冷却防闪灯，安全联动米家氛围灯与窗帘 + `B25` 柔光呼吸。 | 玫瑰粉 `#f472b6` |
| **[PineLockOn](apps/pinelockon/README.md)**<br/>`pinespark_lockon` | **任意物体“一指锁定”万能哨兵**（#10 新物种） | 真机实测 `MixFormerV2 (53.0ms)` 无需类别训练，轻触任意实物锁定；四维异常检测（**围栏越界 / 防盗位移 / 溢锅膨胀 ≥1.42× / 丢锁**）+ `B25` 爆闪 + 可选米家警示灯 + **`:8788` 零 CDN 监控台**。 | 哨兵黄 `#eab308` |

---

## `PineCore` 共享底座架构图

```mermaid
flowchart TB
  subgraph Apps["十大独立参赛应用 (/maixapp/apps/pinespark_*)"]
    direction LR
    PD["PineDeck Pro<br/>AI Dock / KVM"]
    PS["PineSight Pro<br/>TTC / 手物 / 雷达"]
    PL["PineLens Pro<br/>构图仪 / 场记台"]
    PK["PineSketch<br/>白纸UI / 控米家"]
    PN["PineLink 2.1<br/>SkyDrive / Quick Clip"]
    PV["PineDive<br/>Freefall 手机Skydive"]
    DL["Dive Live<br/>真安卓双端联动"]
    PH["PineHome 2.0<br/>米家指物 / :8787"]
    PM["PineMood<br/>离线情绪导演"]
    PO["PineLockOn<br/>MixFormerV2 哨兵"]
  end

  subgraph Core["pinecore/ 零硬编码产品级共享底座"]
    direction LR
    UI["ui.py<br/>深石墨设计系统<br/>圆角/胶囊/角标/Toast<br/>手势/倒计时 · telemetry.py"]
    HW["hardware.py<br/>BusyLock · AiIspGuard<br/>ImuTracker(m/s²→g)<br/>Shake/Shock · B25 PWM"]
    AB["audio_bus.py<br/>单声卡分时独占<br/>card 0 Subdevices 1/1"]
    HID["hid_bridge.py<br/>8B 键盘 / 6B 触摸板<br/>中文 Base64 双通道"]
    MAP["map_client.py<br/>严格 TLS CA bundle<br/>禁重定向 · 非思考模式"]
    MJ["mijia_bridge.py<br/>零依赖 MIoT / RC4<br/>qr_matrix V1..12<br/>SafetyGuard 护栏"]
    CFG["config.py<br/>env → pinea → o5<br/>零硬编码脱敏读取"]
  end

  subgraph Board["松果 CAM 真机 (MaixCAM2 · aarch64 · 447 MiB RAM + 512 MiB CMM)"]
    direction LR
    CAM["摄像头 640×480<br/>+ LSM6DSOW IMU<br/>+ B25 补光 / Func 431"]
    NPU["AXera NPU<br/>YOLO26Depth · YOLO11-Pose<br/>DepthAnything · Hand/Face<br/>YOLOWorld · MeloTTS"]
    USB["USB Gadget (dwc3)<br/>GS0=8B /dev/hidg0<br/>GS2=6B /dev/hidg1<br/>RNDIS=1 · NCM=1"]
  end

  Apps --> Core
  Core --> Board
  MAP -->|"HTTPS (enable_thinking=false)"| CLOUD["面壁 MAP 云端<br/>MiniCPM-V-4.7 / OCR-1.0 / VoxCPM2"]
  MJ -->|"HTTPS RC4-drop1024"| MIOT["小米 MIoT 云端<br/>扫码登录 / 设备 / 场景"]
  PL -.->|":8783 局域网"| SLATE["浏览器暗色场记工作台<br/>CSV / CMX 3600 EDL"]
  PH -.->|":8787 局域网"| HOMEWEB["浏览器米家伴侣台<br/>SVG 扫码 / 审计流"]
  PO -.->|":8788 局域网"| LOCKWEB["浏览器万能哨兵台<br/>实时告警 / 预设切换"]
```

---

## 松果 CAM 真机避坑实录（8 条血泪实证）

| # | 踩坑现象 | 真机根因 | 已落地根治方案 |
|---|---|---|---|
| 1 | `Pillow 12.0.0` 绘制中文直接 `SIGSEGV` | 板端内置 Pillow 版本存在原生字形渲染崩溃 | 全仓 AST 红线禁导 `PIL`；全部圆角/胶囊/角标/进度条/Toast 均改用 MaixPy 原生几何 API + `SourceHanSansCN-Regular.otf` |
| 2 | 原厂 USB HID 键盘 8B 报告写入异常 | `/opt/scripts/usb-gadget.sh` 将 `hid.GS0/report_length` 误设为 `6` | `board_setup.py --fix-hid` 幂等修复为 `GS0=8`（`/dev/hidg0`）、保留 `GS2=6`（`/dev/hidg1`）及 `rndis=1`/`ncm=1`；动态读取 `UDC` 状态区分 `USB已连`/`USB待连` |
| 3 | `ImuTracker` 竖放开机 4 秒万向锁翻跳且 `acc_norm≈9.6` | 原生 `LSM6DSOW` 加速度输出单位为 `m/s²`（非 `g`），冷启动 `MahonyAHRS` 收敛慢 | `pinecore/hardware.py` 自动除以 `9.80665` 归一化，并在 `open()` 内执行 30 步高 `kp=25.0` 预热，第 0 帧即稳态 |
| 4 | Python `urllib` 访问云端 MAP 报 TLS 证书验证失败 | 板端 Python 3.13 默认 `cafile=None` 且缺 `/usr/lib/ssl/cert.pem` | `pinecore/map_client.py` 在保留严格证书校验的前提下显式加载 `/etc/ssl/certs/ca-certificates.crt` |
| 5 | `MeloTTS` 加载与 AI-ISP 冲突导致内存紧张 | 单声卡 `card 0 Subdevices: 1/1` 且 NPU `ai_isp=1` 与 TTS 争用资源 | `AudioBus` 分时调度并在加载 `MeloTTS` 前经 `AiIspGuard` 切 `ai_isp=0`，退出/切云端自动恢复 `1` |
| 6 | `HandLandmarks` / `FaceLandmarks` 传入 `dual_buff=True` 报错 | MaixPy 4.12.6 该两模型构造签名仅接受 `model`，无 `dual_buff` 参数 | 移除多余 kwarg；并严格跳过 `HandLandmarks.points` 的第 3 维相对深度，防止与 `YOLO26Depth` 米数混算 |
| 7 | `PineSketch SANDBOX` 初始真机仅 `1.0 FPS` | 每帧全尺寸跑 OpenCV 锁纸 + `72×96=6912` 次 Python `np.mean` + 每帧双重遍历合并线段 | 静态 DEMO 纸全量缓存 + 锁纸降采样 `320×240` 回映射 + `UI 0.15s / SANDBOX 0.20s` 节流 + `np.add.reduceat` 向量化栅格 + 预计算 `surface_segments` → **稳态跃升至 `13.3~14.4 FPS`** |
| 8 | `draw_rounded_rect` 小半径竖标两端外凸像“哑铃” & `PineDeck` `18782` 冲突 | MaixPy `draw_circle(r=2)` 直径略大于 `w=4`；板端重启后 `pinea-toast-server` 可能占 `0.0.0.0:18782` | `_fill_rounded_shape` 对 `w<=6/h<=6/r<=2` 直用锐利矩形；`PineDeck` 启动遇 `EADDRINUSE` 自动平滑回退 `18792`/`18793` 并弹 Toast 提示（桌面直点图标零闪退） |

---

## 最新真机实测基准表（2026-12-25 ~ 2026-12-28）

完整数据见 [`artifacts/board_verify/report.json`](artifacts/board_verify/report.json)。

| 指标项 | 状态 | 实测结果 |
|---|---|---|
| `device_verify.py --check all` | ✅ PASS | `overall_ok: true`（`GS0=8`, `GS2=6`, `rndis=1`, `ncm=1`, `ai_isp=1`, MAP 9 模型） |
| `PineDeck Pro` 烟雾截图 | ✅ PASS | **8.5 FPS**，`RC=0`（无 `--port` 直启自动检测到 `18782` 被占并回退至 `18792`；`KVM` 8.9 FPS / `触控` 9.6 FPS 全验） |
| `PineSight Pro`（实景雷达 HUD） | ✅ PASS | **12.0 FPS**，`RC=0`，居中 5 区 L 角标与距离徽章清晰通透，0 遮挡 |
| `PineSight Pro`（纯深度热力图） | ✅ PASS | **9.8 FPS**，`RC=0`，16×8 伪彩 + 近红→远蓝图例（另验 `手物对齐` 11.1 / `雷达寻物` 9.3 / `云端问答` 12.8 FPS） |
| `PineLens Pro` 热靴构图仪 | ✅ PASS | **9.5 FPS**，`RC=0`，`留白` 括号胶囊与 `景深:开` 清晰，Pitch 游标精准落甜区 |
| `PineSketch`（手绘遥控 `UI`） | ✅ PASS | **13.9 FPS**（旧 6.7 FPS，**+107%**），`RC=0`，4 枚标签胶囊零遮挡（米家示范纸 `--demo-mijia` **11.1 FPS**） |
| `PineSketch`（物理关卡 `SANDBOX`） | ✅ PASS | **13.3 FPS**（旧 1.0 FPS，**13.3× 提速**），`RC=0`，上方手绘按钮零幽灵绿线 |
| `PineSketch`（视线唇动 `GAZE`） | ✅ PASS | **9.6 FPS**，`RC=0`，满高柱槽 + `阈值` 红线 + 状态文字零截断 |
| `PineLink`（`AUTO` / `SkyDrive` / `HID`） | ✅ PASS | `AUTO` **9.5 FPS** / `SkyDrive` **8.7 FPS**（HUD 8.8fps，**`cv2.QRCodeDetector` 全图直解 `http://192.168.31.108:8785`**）/ `HID` **9.3 FPS**，`RC=0` |
| `PineDive`（`GUIDE` / `PRIVACY`） | ✅ PASS | `GUIDE` **10.0 FPS**（HUD 10.1fps，`:8786` 伴侣页实活）/ `PRIVACY` **10.6 FPS**（HUD 10.7fps，`盾:2` 银行卡与密码框 `[MASKED]`），`RC=0` |
| `松手 · PineDive Live 0.3.0` | ✅ PASS | 板端 `--smoke 2.5` **36 帧 / 14.4 FPS** 零异常；`mobile/check.ps1` **85 Java + 24 Python** 全过；Robolectric API 30 & 35 + 实板双向 TLS **`88 passed, 0 skipped`**；APK **119,451 B** 同证书可覆盖安装 |
| `PineHome`（米家空间遥控 2.0） | ✅ PASS | `point` **9.5** / `rooms` **9.1**（HUD 10.0fps 含 `35°C` 遥测、`安防`、`-`/`+`）/ `scenes` **9.6** / `pair` **10.0 FPS**，`RC=0`；**真实 136 B 小米登录二维码板端整图秒解**；`:8787` 过 `node --check` |
| `PineMood`（#9 离线情绪导演） | ✅ PASS | 实跑双 NPU `live` **10.3 FPS**（HUD 9.3fps） / `auto+party` **10.8 FPS**（HUD 9.0fps），`RC=0`；AST 严禁 `MapClient` 零上传人脸 |
| `PineLockOn`（#10 万能哨兵） | ✅ PASS | 实跑 `MixFormerV2` `desk_guard` **8.1 FPS** / `boil_watch` **10.5 FPS**，`RC=0`；`:8788` 告警台过 `node --check` |
| `YOLO26Depth` / `Pose+DA` 独立基准 | ✅ PASS | `YOLO26Depth` 9.33 FPS（0 NaN，CMM 102 MB）；`Pose+DA` 6.79 FPS（`closer_is_larger=True`） |
| `MeloTTS` 离线语音 / MAP 云端 | ✅ PASS | `MeloTTS` 推理 1.36 s（`ai_isp: 1→0→1`）；`MiniCPM-V-4.7-35B-A3B` 1025 ms |
| 板端一致性与收尾健康 | ✅ PASS | `launcher.service=active`；`busy` 锁不存在；`ai_isp=1`；**全部 10 大 `[pinespark_*]` 均已注册**；`wlan0` 在线；剩余空间 `49.5 GB` |
| PC 静态编译 + 全量单测 | ✅ PASS | `compileall` 0 错；`pytest` **153/153 passed**（93 基础 + 16 Spike + 13 PineLink + 7 PineDive + 16 PineHome/MIoT + 8 极致升级/Mood/LockOn）；`:8783/:8785/:8786/:8787/:8788` 五套 Web JS 全过 `node --check` 零 CDN |

---

## 零道具开箱体验 & 满血实拍攻略

### A. 零道具 3 分钟即玩
- **PineDeck Pro**：开机自动预载报销单 `DEMO` 样例，可点底栏「确认武装 → 立即注入」或切 `KVM` / `触控` 查看风险竖条与双圈准星。
- **PineSight Pro**：开机直接运行真实 `YOLO26Depth` 5 区实景雷达 HUD；点「视图 / 深度图」对比热力图。
- **PineLens Pro**：无人入镜时自动叠加演示骨架与 4 颗构图守门灯，晃动板子即体验 `ROLL`/`PITCH` 精密水平仪与 Toast 场记。
- **PineSketch**：追加 `--demo-paper` 或点击底栏「示范纸」，无需白纸也能跑通 4 框识别、像素机甲小人跑跳通关与视线唇动仪表。
- **PineLink**：开机自动预载取件码高危审单样例，可一键切「搜同款 / 存名片 / 切引擎 / 快捷宏」体验双引擎路由与强确认门控（`adb` 可按需 `apt update && apt install -y adb` 安装）。

### B. 满血道具实拍（参赛 90 秒一镜到底）
1. **PineDeck**：用 USB-C 数据线连上笔记本打开记事本/Excel → 对准纸质发票按侧键 `[Fn]` → 审单核对 → 确认注入中文整表 → 猛甩机身演示急停 `Esc+Ctrl+Z`。
2. **PineSight**：暗灯环境走近障碍物演示 `STOP` 告警 + `B25` 爆闪；切 `手物对齐` 伸手抓水杯听厘米级纠偏；切 `雷达寻物` 体验 Odradek 声纳变频。
3. **PineLens**：夹上微单/手机热靴，先故意歪机 5° 看红警，再调平至 `-3°` 甜区触发全绿灯；浏览器打开 `http://192.168.31.108:8783` 一键导 CSV/EDL 拖入 DaVinci Resolve。
4. **PineSketch**：桌上铺 A4 白纸用粗黑马克笔画 4 个框写 `PLAY / NEXT / SHOT / PAGE`，食指悬停 0.35s 遥控电脑切歌；切 `关卡` 现场补画一条黑线桥梁救小人！
5. **PineLink**：手机开无线调试配对一次，对着取件码/名片按 `[Fn]` 展示高危二次确认 → 切 `HID` 免驱直控快门与刷视频滑屏 → 猛甩机身闪灯急停回桌面 → 点「传相册」留档松果 50 GB。

---

## `:8783` 暗色电影场记工作台（`PineLens Pro`）

运行 `PineLens Pro` 时自动在局域网 `http://<松果IP>:8783` 启动零外网依赖单文件工作台：
- 顶部 **4 格 KPI 统计卡**（总镜头 / OK / NG / 达标率）；
- **全部 / OK / NG / 待审** 即时筛选 + **3 秒自动轮询开关**（原生 `fetch('/api/slate')` + 纯 DOM `textContent` 防 XSS）；
- **缩略图弹窗 Lightbox** 放大预览、**时间码一键复制**、移动端 `@media` 自适应排版；
- 一键导出 Excel 直开 **UTF-8-BOM CSV**（含公式注入防护）与 **DaVinci Resolve CMX 3600 EDL** 标记文件（下载接口严格白名单 + 路径穿越拦截）。

---

## 仓库目录结构

> 更多前沿探索详见 **[《新物种创意白皮书 2.0》](docs/proposals/05-next-gen-2026.md)**（含已落地的 `PineMood`/`PineLockOn` 与下一期候选 `PineScope`/`PineCut`/`PineDeskMate`）。

```text
PineSpark-S2/
├── apps/                  # 10 个独立应用（pinedeck/pinesight/pinelens/pinesketch/pinelink/pinedive/divelive/pinehome/pinemood/pinelockon）
├── mobile/                # 「松手 · PineDive Live」安卓客户端源码、构建脚本、验证文档与 UI 实测截图
├── pinecore/              # 零硬编码共享底座（UI/手势/倒计时、遥测、硬件、单声卡锁、HID、MAP、qr_matrix、mijia_bridge）
├── tools/                 # 部署脚本、9 枚超采样图标生成、USB HID 修复、板端自检与 Spike 批量运行工具
├── tests/                 # 153 项 Python 单元测试（底座、10 大应用、Spike、隐私红线与安全拦截）
├── spikes/                # 4 大前沿新物种（PinePulse/PineTangi/PineStage/PineDrop）可证伪 Spike 实现
├── docs/proposals/        # 创意白皮书 1.0 & 2.0（含 05-next-gen-2026.md 离线算力蓝图）
├── artifacts/             # 真机验收报告、实拍截图画廊与 v0.3.0 SHA-256 校验文件（发行 ZIP/APK 见 GitHub Releases）
├── output/pdf/            # PineDive 现场演示 A4 打印样例卡片
├── LICENSE                # MIT 开源协议
└── README.md              # 项目总览与快速上手指南
```

---

## 一键部署、启动、自检与回滚命令

### 1. 松果主屏直接点击
重启/刷新后桌面已注册 **10 枚**新图标：`PineDeck Pro`、`PineSight Pro`、`PineLens Pro`、`PineSketch`、`PineLink`、`PineDive`、`Dive Live`（`0.3.0`）、`PineHome`（米家空间遥控器 2.0）、`PineMood`（情绪氛围导演）、`PineLockOn`（一指锁定万能哨兵）。

### 2. SSH 命令行启动（先停 `launcher.service` 释放摄像头，用后恢复）
```bash
systemctl stop launcher.service

python3 /maixapp/apps/pinespark_deck/main.py                       # 若 18782 被占将自动回退至 18792
python3 /maixapp/apps/pinespark_sight/main.py --mode corridor --view hud   # 或 --view depth
python3 /maixapp/apps/pinespark_lens/main.py
python3 /maixapp/apps/pinespark_sketch/main.py --mode ui --demo-mijia      # 或 --mode sandbox --demo-paper
python3 /maixapp/apps/pinespark_link/main.py --view skydrive       # :8785 含 Quick Clip 跨端剪贴板
python3 /maixapp/apps/pinespark_dive/main.py --mode guide --demo guide_renew
python3 /maixapp/apps/pinespark_live/main.py                       # 松手 · PineDive Live 0.3.0
python3 /maixapp/apps/pinespark_home/main.py --mode point          # PineHome 2.0（或 --mode pair 扫码绑定）
python3 /maixapp/apps/pinespark_mood/main.py --auto --demo-mood party      # PineMood 100% 离线情绪导演
python3 /maixapp/apps/pinespark_lockon/main.py --preset boil_watch         # PineLockOn 万能哨兵 + :8788

systemctl start launcher.service
```

### 3. PC 端一键运维（PowerShell，在仓库根目录执行；绕过 TUN 代理须带 `-b`）
```powershell
# 重新生成 9 枚 4x 超采样桌面图标（纯 cv2 + numpy）
python tools/generate_icons.py

# PC 端编译检查与全量 153 项单测
python -m compileall -q .
python -m pytest -v tests

# 部署单个应用（不触碰旧工程 pineaone / map_*）
$key = "$env:USERPROFILE\.ssh\id_ed25519_pineacam"
python tools/deploy_board.py --app pinesketch --remote root@192.168.31.108 --bind 192.168.31.135 --key $key

# 板端 7 项一键自检
ssh -o BatchMode=yes -b 192.168.31.135 -i $key root@192.168.31.108 "python3 /root/pinespark-s2/tools/device_verify.py --check all"

# 回滚 USB HID 配置并恢复历史备份
python tools/board_setup.py --rollback-hid --restore-legacy --remote root@192.168.31.108 --bind 192.168.31.135 --key $key
ssh -o BatchMode=yes -b 192.168.31.135 -i $key root@192.168.31.108 "systemctl restart usb-gadget.service"
```

---

## 安全红线与已知边界说明

- **零硬编码凭证**：源码、文档、测试不含任何 API Key / Wi-Fi 密码 / Token；运行期动态读取环境变量、`/root/pinea-one/.pinea_app.json` 或 `/root/o5_config.json`。
- **原厂基线备份**：位于板端 `/root/pinespark_backup/`，历史旧项目（如原有 `PineaOne-Studio`、`Pinea-Isle` 及小爱 LX04 工程）零改动。
- **诚实边界**：本轮未接 PC USB 数据线验证宿主机按键/鼠标真实收包，也未在真人入镜及实纸手绘场景下做长时间压测；`PineDeck` 默认 `18782` 端口若被自启的 `pinea-toast-server.service` 占用，现已自动回退至 `18792` 并弹 Toast 提示（也可通过 `--port` 显式指定）。此外，真实米家账号控制物理家电需用户扫码授权后亲自体验（本轮真机已实证拉取并整图解码 136 B 真实小米登录二维码）；`PineMood` 已在真机实跑 `yolov8n_face + face_emotion` 双 NPU 管线，建议真人正脸入镜体验实时微表情联动；`PineLockOn` 已在真机实跑 `MixFormerV2` 跟踪管线，建议在实际锅具或桌面贵重物品上体验一指锁定。
