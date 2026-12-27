<div align="center">

# PineDive · 手机的硬件版 Skydive

**深度致敬 43K Star 开源平替 `Freefall` · 快慢双脑分离 · 流式 Action DSL · 点击穿透引导墨迹 · 密码框隐私涂黑 · 三重物理急停**

*MaixApp ID：`pinespark_dive` · 主题色：跳伞霓虹橙 `#fb923c` · 伴侣控制台：`:8786` · MCP HTTP：`:18786`*

</div>

---

## 与 OpenAI Skydive / 开源 Freefall 的架构对齐与创新

| 维度 | OpenAI Skydive（闭源桌面） | Freefall（43K Star 开源桌面） | **PineDive（松果 CAM 硬件版手机 Skydive）** |
|---|---|---|---|
| **目标设备** | macOS / Windows 桌面 | macOS 主力 + 实验 Linux/Win | **安卓手机（跨分辨率 `0..1000` 原子几何 + 零道具仿真手机屏）** |
| **大脑架构** | 云端绑定订阅 | Fast Decider + Big Planner | **端侧 `<3ms` `FastDecider` + 面壁 `MiniCPM-V-4.7` 流式 `BigPlanner`** |
| **执行语法** | 封闭内部协议 | 逐行流式 Action Grammar | **`StreamingActionParser`（边吐一行边安检边画墨迹/执行）** |
| **运行模式** | 单一操控 | DRY / GUIDE / BG / DRIVE | **四模式硬约束（`GUIDE` 只画不点，`DRIVE` 需显式解锁）** |
| **点击穿透墨迹** | 原生覆盖层 | Wayland/Android SVG 墨迹 | **真机 640×480 原生几何墨迹 + `:8786` Web 伴侣 SVG 叠加层** |
| **隐私安全** | 需手动关窗口 | 密码管理器整帧黑屏 | **`PrivacyBlackout` 自动涂黑密码管理器/密码框/软键盘区 + 日志 `***` 脱敏** |
| **物理急停** | 软件停止 | `Esc × 2` | **三重急停：`Esc×2` / 松果 `[Fn]×2`（1s） / 猛甩机身 `LSM6DSOW` + 闪灯** |

---

## 7 大核心模块

1. **`action_dsl.py`**：白名单动词（操控类 + 墨迹引导类 + 语音/任务类）、坐标 `0..1000` 归一化钳位、`#N` 元素寻址、`StreamingActionParser` 流式逐行解析与敏感 `type` 日志脱敏。
2. **`privacy_shield.py`**：纯 `cv2 + numpy` 零 Pillow 实现密码管理器整帧遮罩、`is_password=True` 密码框精确黑块 `MASKED` 及可选底部 35% 软键盘防偷窥。
3. **`phone_bridge.py`**：`PhoneGeometry` 原子坐标互转（兼容任意直板/折叠屏分辨率）+ 内置 `SyntheticPhoneScreen`（4 套高质感暗色仿真安卓屏：`settings` / `shop` / `wechat` / `bank_login`）。
4. **`decider_planner.py`**：`<3ms` `FastDecider`（问话相关性 / 高危不可逆边界 / Changed-Frame 省流差分 / 防死循环）+ `BigPlanner`（面壁 `MiniCPM-V-4.7` 强制 `enable_thinking=False` + 4 套零道具剧本）。
5. **`session_brain.py`**：线程安全四模式状态机 + `DoubleTapStopDetector` + `ShakeDetector`。
6. **`companion_server.py`**：`:8786` 零 CDN 纯 DOM `textContent` 防 XSS 伴侣墨迹控制台 + `:18786` 对标 `freefall mcp --http` 的受控 API（支持 Bearer Token 与严格 JSON bool 校验）。
7. **`main.py`**：640×480 跳伞霓虹橙深石墨硬件 HUD。

---

## 90 秒一镜到底参赛演示分镜

1. **开场（0–20s）**：默认进入 **`GUIDE` 引导模式**（`guide_renew`），屏幕左卡在仿真手机屏上直接画出 Freefall 标志性 **黄色引导箭头 + 双层目标圆圈**，强调「只画不点、绝不误触」。
2. **隐私盾（20–45s）**：点「切剧本」到 `privacy_guard` 网银登录页，**密码框瞬间被 `PrivacyBlackout` 实心涂黑 `[MASKED]`**，同时高危确认按钮亮黄拦截。
3. **高危发消息（45–65s）**：切至 `wechat_send` 演示输入“我马上到会议室”后，`FastDecider` 在「发送」按钮前强制挂起，未点「确认放行」绝不发消息。
4. **伴侣控制台 + 三重急停（65–90s）**：浏览器打开 `http://<松果IP>:8786` 展示 SVG 点击穿透墨迹与可折叠 `pd.` 悬浮栏，连续双击 `Esc` 或猛甩松果 CAM，补光灯一闪秒停回桌面！
