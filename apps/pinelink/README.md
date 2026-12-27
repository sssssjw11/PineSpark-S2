<div align="center">

# PineLink · 松果安卓跨端 AI 语音副驾

**无线 ADB 主引擎 + USB/BLE 免驱 HID 双引擎 · 看现实实物直接操控安卓手机 · 50 GB 相册防穿越互传**

*MaixApp ID：`pinespark_link` · 主题色：电光紫罗兰 `#a78bfa` · 本地 O5 端口：`127.0.0.1:18785`（忙时自动回退）*

</div>

---

## 核心亮点

1. **双引擎无缝降级（`DualPhoneTransport`）**
   - **无线 ADB 主引擎 (`adb_engine.py`)**：直连 Android 11+ 无线调试，支持淘宝搜同款、地图导航、新建联系人、短信转发、拨号、拉起付款码、`uiautomator` 控件检索、中文 Base64 广播无乱码输入。
   - **免驱 HID 备用引擎 (`hid_engine.py`)**：手机未开开发者模式时，经 USB-C OTG 枚举 8B 键盘 + 6B 绝对触摸板实现返桌面（`Win+H`）、返回（`Esc`）、媒体切歌/暂停、蓝牙快门、刷视频手势滑屏；内置蓝牙 5.4 `BleHidStatusProbe` 探针，缺 `dbus`/`bleak` 时优雅提示并回落 USB。
2. **离线 `<5ms` + 云端 `MiniCPM-V-4.7` 规划（`voice_planner.py`）**
   - 常用动作本地毫秒级直达；复杂实物交由 `MiniCPM-V-4.7-35B-A3B`（`enable_thinking=False`）输出 JSON，并经 `ALLOWED_PHONE_ACTIONS` 严格白名单过滤，杜绝模型越权执行。
3. **硬核安全门控 + IMU 甩机物理急停（`safety_guard.py`）**
   - 付款码、拨号、发短信、存联系人以及任何包含「付款 / 转账 / 验证码 / 密码 / 银行卡」等敏感词的步骤，一律不可绕过地强制升级为 `CONFIRM_REQUIRED`；O5 HTTP `/pinelink/confirm` 只认严格 JSON 布尔 `confirmed: true`。
   - 随时**猛甩机身**即可通过 `LSM6DSOW` 触发物理急停：终止队列、双通道连发 `BACK + HOME` / `ESC + GUI + H` 回手机桌面，并短闪 `B25` 补光灯给予确认。
4. **50 GB 随身 AI SkyDrive + 原生真机二维码（2.0 新增）**
   - 内置纯 Python 零依赖 ISO/IEC 18004 二维码编码器（`qr_matrix.py`，ECC-M Version 1..6，零 Pillow，真机截图直接被 OpenCV `QRCodeDetector` 全图秒解出 `http://192.168.31.108:8785`）。
   - `:8785` 手机端零外网 CDN 暗色控制台（`skydrive_hub.py`）：64 KiB 分块流式上传防 447 MiB RAM OOM、SHA-256 哈希去重秒传、松果远程快门实拍入库、`MiniCPM-V-4.7` 自动打标签与关键词检索，并支持网页直填 6 位配对码配对无线 ADB。
   - 双视图一键切换：点击中排「云盘码」或 `--view skydrive` 即展开扫码直连与 50 GB 容量/文件看板。
   - `backup_recent_photos` / `push_photo_to_phone` 严格禁止 `../` 路径穿越、隐藏文件与非媒体后缀，推送后自动广播 `MEDIA_SCANNER_SCAN_FILE` 刷新手机相册。

---

## Android 11+ 无线调试 30 秒配对步骤

1. 打开手机 **设置 → 开发者选项 → 无线调试** 并打开开关（与松果 CAM 连接同一 Wi-Fi）。
2. 点击「使用配对码配对设备」，记下 **配对 IP:端口** 与 **6 位配对码**（仅本次使用，松果绝不落盘保存配对码）。
3. 在松果终端或 SSH 中运行一次配对与连接（若板端尚未安装 `adb`，请先 `apt update && apt install -y adb`）：
   ```bash
   adb pair <手机IP>:<配对端口> <6位配对码>
   adb connect <手机IP>:<调试端口>
   ```
4. 之后 PineLink 启动即自动探测在线设备，状态栏胶囊亮绿显示 `ADB已连`。

> **免开开发者模式（纯 HID 降级）**：用 USB-C OTG 线连接手机与松果 CAM，`PineLink` 切至 `AUTO`（无 ADB 时自动降级）或 `HID` 模式即可直接触发返桌面、快门、切歌、音量调节与刷短视频滑屏。

---

## 本地 O5 HTTP Tool 接口清单

默认监听回环地址 `127.0.0.1:18785`（被占用时自动回退至 `18795 → 18796 → 0`）；如设置环境变量 `PINESPARK_O5_TOKEN`，须携带 `Authorization: Bearer <token>`。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/pinelink/status` | 查询双引擎模式、BLE/USB 状态、当前计划、安全态与审计记录 |
| `POST` | `/pinelink/vision_command` | 提交 `image_base64` / `utterance` / `demo` 生成白名单跨端计划 |
| `POST` | `/pinelink/quick_action` | 离线 `<5ms` 快速路由（低危可传 `execute: true` 直执行） |
| `POST` | `/pinelink/confirm` | 必须传入严格 JSON bool `"confirmed": true` 方可执行高危步骤 |
| `POST` | `/pinelink/abort` | 立即急停并双通道发回桌面指令 |
| `POST` | `/pinelink/sync_photos` | 触发 `backup`（拉取最近 N 张）或 `push`（校验安全根推送） |

---

## 90 秒一镜到底参赛演示分镜

1. **开场（0–20s）**：松果 CAM 屏幕展示深石墨紫罗兰 `PineLink` HUD，点「搜同款」预演桌面耳机直达淘宝搜同款并上滑浏览（低危免打扰）。
2. **高危审单（20–45s）**：对准快递取件码或纸质名片按侧键 `[Fn]` → 屏幕右卡 3 步流转条亮黄进入 `待确认`，强调 `发取件码` / `存名片` 无法被跳过 → 点「确认控机」完成跨端唤起。
3. **免驱降级（45–65s）**：演示拔掉无线调试直接切 `HID` 引擎，用语音快捷宏触发手机快门与刷视频上滑。
4. **物理急停（65–90s）**：猛甩松果 CAM，`B25` 补光灯一闪，手机秒退回桌面；随后点「传相册」把刚才拍摄的素材一键收进松果 50 GB 空间。
