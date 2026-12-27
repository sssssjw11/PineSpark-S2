# PineSight Pro（PineSpark-S2 · `pinespark_sight`）

> **断网救命 TTC 碰撞引擎 + 暗夜双向警示 + 同一深度张量 3D 手-物对齐 + Odradek 开放词表雷达**

零道具开机即可在松果 CAM 上实跑真实米数 3D 走廊避障的端侧安全辅助系统。断网、地下车库、电梯口照常秒级预警；切换模式即可解锁厘米级 3D 手-物抓握引导与死亡搁浅风格 Odradek 开放词表寻物雷达。

---

## 核心技术亮点

1. **真实米数 5 区 3D 走廊（`depth_corridor.py`）**
   - 主用 `nn.YOLO26Depth("/root/models/yolo26n_depth_640x480.mud")` 直接输出真实米数，严格按官方签名 `get_distance(depth, x, y, image_width, image_height, fit)` 调用（第 4/5 参数永远是源图宽高，而非检测框宽高）。
   - 融合 `ImuTracker`（`maix.ext_dev.imu` + `calib_gryo=True` + `MahonyAHRS`）的 Pitch / Roll 姿态补偿，划分 **左 / 中 / 右 / 悬空防撞头 / 地面台阶防踩空** 5 个安全区。
   - 每区取低分位数（P15）防单像素飞点，地面区同时检测历史基线骤降与上下沿深度落差以识别向下台阶/坑洞防踩空。
2. **借鉴 `adas-zero` 工程纪律的 TTC 碰撞引擎（`ttc_engine.py`）**
   - 追踪各扇区接近速率 `v = -dd/dt`（EMA 平滑），计算 **TTC（Time-to-Collision）碰撞倒计时** 与 `CLEAR / CAUTION / STOP` 三级风险（同时具备静止极近硬红线兜底）。
   - 内置完整**误报抑制规则引擎**：低置信深度过滤（`low_confidence_depth`）、剧烈甩头角速度抑制（`head_shake_veto`）、连续帧确认（`unconfirmed_frames`）、冷却期去抖（`cooldown_active`，且 `CAUTION -> STOP` 紧急升级可击穿冷却）。
   - 每次判定与抑制原因自动写入 `.jsonl` 审计日志；底栏大黄按钮 **「误报反馈」** 一键写入 `false_positive_feedback` 快照样本用于赛后调参。
   - **暗夜双向警示**：环境暗且有目标快速逼近时，输出 `B25` 补光灯高频 PWM 频闪参数反向警示来车与行人。
3. **同一深度张量 3D「手-物对齐」（`hand_guide.py`）**
   - **硬红线保证**：目标深度 `d_obj` 与手心深度 `d_hand` 严格采样自 **同一张 `YOLO26Depth` 深度张量**，手部仅取 `HandLandmarks` 2D 关键点 `(x, y)` 质心，**严禁混用任何手部相对深度轴**！
   - 利用针孔相机 FOV 模型将像素差与深度差换算成厘米级 `(dx_cm, dy_cm, dz_cm)` 向量，输出高对比箭头与简洁中文语音引导（如「向右8厘米，往前伸12厘米」/「已对齐，可以抓握」）。
4. **隐藏大招：Odradek 开放词表 3D 雷达（`odradek_radar.py`）**
   - 融合 `nn.YOLOWorld` 开放词表 + `YOLO26Depth` 真实米数 + `ImuTracker` 陀螺仪准星 HUD。
   - 锁定目标后越靠近，声纳脉冲间隔越短（`1.25s → 0.12s`）、音调越高（`520Hz → 1600Hz`）、`B25` 战术灯频闪越急促；内置纯 Python PCM 正弦波蜂鸣 WAV 生成器（免外置音频素材）。
   - 当板端缺乏自定义词表特征或模型时自动优雅回退到**中心准星测距雷达**，零道具照常可玩。

---

## 单声卡与 AI-ISP 严格保护

- 松果 CAM 为单声卡设备（`card 0 Subdevices: 1/1`），本项目通过 `pinecore.AudioBus` 严格分时调度：
  - 离线快脑态独占声卡运行声纳脉冲 / `MeloTTS`；
  - 加载 `melotts-zh.mud` 前必经 `AiIspGuard` 保存并关闭 `npu/ai_isp=0`，退出 `finally` 自动恢复原值；
  - 点击「问云端」切入 `CLOUD_QA` 前显式卸载 `MeloTTS` 并释放离线声卡租约，避免并发报错。
- 界面采用 `pinecore/ui.py` 深石墨硬件 HUD 与 MaixPy 原生 `sourcehansans` 字体，绝不在板端动态调用 Pillow 渲染文字。
- **双视图防撞走廊**：默认 `--view hud`（**实景 + 雷达 HUD**，清晰保留摄像头画面 + 5 区 L 型安全角标 + 深炭黑圆角距离光点徽章 + 底部航电 3 段距离/TTC 威胁槽），一键或 `--view depth` 切换为 **纯深度热力图**（带近红→远蓝图例）；`HAND_GUIDE` 加箭头向量与口令胶囊，`ODRADECK` 升级双环刻度准星，`CLOUD_QA` 升级气泡卡片，底栏 `误报反馈` 琥珀描边 / `问云端` 主强调 / `退出` 低调描边，全接 `TouchFeedback` + `ToastBanner`。

---

## 一镜到底 90 秒实拍分镜剧本

| 时间 | 画面动作 | 旁白/字幕卖点 |
|---|---|---|
| `0:00-0:18` | 拔掉网线开机，2.4 寸屏直出 5 区伪彩深度 HUD，人走向镜头触发 `中侧立即停步 (TTC 1.1s)` 与声纳急响 | 「断网照样救命：端侧真实米数 TTC 碰撞引擎」 |
| `0:18-0:34` | 故意快速甩头晃动相机，顶部未乱报；低头对准台阶边缘，底部 `台阶!落差` 变红 | 「借鉴 `adas-zero` 误报抑制 + 俯仰补偿防撞头/防踩空」 |
| `0:34-0:48` | 关灯暗夜场景推近障碍，松果 `B25` 补光灯以 10Hz 高频爆闪反向警示 | 「不只是提醒佩戴者，更让来车暗夜里先看见你」 |
| `0:48-1:08` | 切至 `手物对齐`，锁定桌面水杯后伸手靠近，屏幕实时箭头与 `dX/dY/dZ` 厘米级语音纠偏 | 「同一深度张量手-物对齐，杜绝跨坐标系深度乱算」 |
| `1:08-1:30` | 切至 `雷达寻物`（Odradek 模式），陀螺仪准星锁定物品并越靠越近，声纳与战术灯频闪急促拉满；点一下「误报反馈」展示审计日志落盘 | 「彩蛋级开放词表 3D 雷达 + 可审计 JSONL 样本闭环」 |

---

## 运行与测试

```bash
# 纯 PC 演练（验证 5 区走廊、TTC、误报抑制、JSONL 与手物对齐）
python apps/pinesight/main.py --dry-run --audit-log ./tmp_audit.jsonl

# 板端无人值守烟雾截图验收（阶段 3 部署后）
python3 /maixapp/apps/pinespark_sight/main.py --smoke-sec 3 --save-frame /tmp/pinesight_smoke.jpg

# 运行单元测试
python -m pytest -v tests/test_pinesight.py
```
