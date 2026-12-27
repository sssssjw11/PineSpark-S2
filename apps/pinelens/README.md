# PineLens Pro（热靴 6 轴物理构图仪 · 决定性瞬间 · 影视场记工作流）

> 参赛方向：火种计划 S2（PineSpark-S2）  
> MaixApp ID：`pinespark_lens`

## 1. 差异化定位（为什么不撞车）

- **绝不做“拍完毒舌短评”**：灵魂锚定在 **按快门之前** 的端侧毫秒级物理构图守门 + 专业场记工作流；
- **零麦克风独占**：通过 **IMU 机械快门微震动峰值 + 侧面 `Func` 键(431) + 触屏 + 全绿灯自动触发** 完成截帧，把单声卡完整留给 O5 全双工双边导演；
- **端侧 + 云端真闭环**：端侧 6 轴水平仪 + `YOLO11-Pose` 切关节/留白/三分法 + `DepthAnything V2` 头顶 3D 相对景深防电线杆干扰 -> 截帧后异步调用 `MiniCPM-V-4.7`（`enable_thinking=False`）给出 `OK/NG` 导演判定 -> 一键局域网导出 **CSV 场记卡** 与 **CMX 3600 / DaVinci Resolve EDL 标记文件**。

## 2. 模块结构

| 文件 | 职责 |
|---|---|
| `horizon_imu.py` | 复用 `ImuTracker`（`from maix.ext_dev import imu`、`calib_gryo=True`）做 Roll/Pitch 电子水平仪与 `ShutterShockDetector` 震动触发 |
| `composition_guard.py` | `YOLO11` 17 点扁平骨架安全解析、切关节红警、头顶留白甜区（6%–18%）、三分法偏移、`DepthAnything V2` 相对景深防“头顶长电线杆”、全绿灯触发 `FillLight` B25 短闪 |
| `moment_slate.py` | `MiniCPM-V-4.7` 异步 `OK/NG` 审片、CSV（含公式注入防护）与 CMX 3600 EDL 导出、零外网依赖暗色电影工作台 `:8783`（顶部 4 格 KPI、OK/NG/待审筛选、3 秒自动轮询、缩略图 Lightbox 弹窗、时间码一键复制、移动端响应式、路径穿越与 XSS 防护） |
| `director_tools.py` | `127.0.0.1:18783` O5 本地 Tool Server（`/pinelens/metrics`、`/pinelens/capture`、`/pinelens/slate`、`/pinelens/guide`），严格布尔解析与 `hmac.compare_digest` 令牌鉴权 |
| `main.py` | 640×480 徕卡琥珀金主题热靴 HUD：红点 `● S01-A01` 场号胶囊、精密电子水平仪（左右刻度标尺 + `±2°` 翡翠绿卡槽）、左卡大号倾角 + 迷你垂直 Pitch `-8°~+3°` 甜区游标条、右卡 **4 颗构图守门胶囊指示灯（`水平` `留白` `关节` `背景`）** + `场记 N`、`快门截帧` 唯一主 CTA、低调 `退出`、`TouchFeedback` + `ToastBanner` |

## 3. 安全与硬件说明

- **USB HID 手机快门默认关闭**（`--enable-hid-shutter` 才开启），使用 Boot Keyboard Page `0x07` `0x80`（Volume Up），不同品牌手机兼容性需真机实测；
- **`DepthAnything V2` 仅作相对景深分层**，绝不宣称输出绝对米数；不同场景若出现值越小越近，可通过 `CompositionConfig.closer_is_larger` 切换；
- **零硬编码密钥**：从环境变量或板端既有配置按 `pinecore.config` 优先级读取，无 Key 自动进入离线指标判定模式；
- **内存控制**：支持「景深开关」一键卸载 `DepthAnything` 并 `gc.collect()`，守住 447 MiB OS RAM 预算。

## 4. 热靴实拍一镜到底分镜剧本（建议 90 秒）

1. **00:00–00:15 痛点开场**：松果插在微单/手机兔笼热靴上，故意歪拿机身 5° -> 电子水平仪瞬变红警并提示「地平线歪 +5.0° 左高右低」。
2. **00:15–00:35 实时构图守门**：被拍者站在灯杆前，松果识别骨架并弹出「切关节红警:左膝/右膝」与「头顶疑似长出电线杆/立柱」；调整机位至 `-3°` 仰角甜区并侧移半步。
3. **00:35–00:55 决定性瞬间**：全绿灯进度条填满 -> B25 眼神光短闪，自动截帧入场记 `#1`；再轻按机身侧键演示手动截帧与 O5 导演语音提问“刚才这条 OK 吗？”。
4. **00:55–01:20 场记导出导入 DaVinci**：手机/笔记本打开局域网 `http://<松果IP>:8783`，一键下载 CSV（Excel 直开无乱码）与 CMX 3600 EDL，拖入 DaVinci Resolve 时间线直接看到绿/红场记标记点！
5. **01:20–01:30 收尾金句**：“别等拍完才吐槽废片，把电影摄影指导装在热靴上。”

## 5. 运行示例

```bash
# PC 安全演练
python apps/pinelens/main.py --dry-run --smoke-sec 0.2

# 真机无人值守烟雾截图
python3 /maixapp/apps/pinespark_lens/main.py --smoke-sec 3 --save-frame /tmp/pinelens_hud.png
```
