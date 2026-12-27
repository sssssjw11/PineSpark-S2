# PineHome · 松果米家空间视觉遥控器

**面向「火种计划 S2」的零重依赖米家 MIoT 硬件控制器**：手机米家 App 扫码即绑（零明文密码、`0600` 本地存储、`passToken` 静默续期），把松果 CAM 变成能**对着家电指着控、甩动机身切场景、白纸画按钮遥控**的桌面智能家居中枢。

## 核心特性

1. **纯 Python 零依赖米家 MIoT 底座（`pinecore/mijia_bridge.py`）**
   - 原创 MIT 洁净实现，纯标准库 TLS + `RC4-drop1024` + `SHA-256 / SHA-1` 协议签名；
   - 无需安装 `cryptography` / `pycryptodome` / `mijiaAPI` 即可直接在松果板端 Python 3.13 运行；
   - 支持家庭 / 房间 / 设备与手动场景拉取，`miot-spec.org` 物模型解析与本地缓存；
   - 离线/未扫码态自动启用内置**演示全屋**（3 房间、7 设备、4 场景），零门槛即点即玩。
2. **原生二维码扫码直连（`pinecore/qr_matrix.py`）**
   - 升级至 ISO/IEC 18004 **Version 1..12（ECC-M/L）**，完整支持 136 B+ 小米真实登录 URL；
   - 松果屏幕与 `:8787` 网页端均可直接高清出码，零 Pillow、零第三方 QR 包。
3. **4 大原生触控视图（640×480 深石墨 HUD）**
   - **`POINT` 指物控**：对准家电按侧键 `[Fn]` 触发 `MiniCPM-V-4.7` 识物（严格白名单校验 `matched_did` 防幻觉），底部浮卡一键开关与调亮/调温；
   - **`ROOMS` 设备台**：按房间筛选，2×2 圆角卡片展示状态进度条与风险标牌；
   - **`SCENES` 一键场**：一键触发场景，并支持绑定 `LSM6DSOW` 甩机触发（仅允许安全场景）+ `B25` 补光反馈；
   - **`PAIR` 扫码绑**：高清展示米家登录码或 `:8787` 伴侣页地址，含倒计时进度条与脱敏账号显示。
4. **统一高危安全护栏（`MijiaSafetyGuard`）**
   - **高危强拦截 (`blocked`)**：智能门锁、断路器、燃气阀、摄像机、安防警戒类设备与「开锁/撤防」场景严禁来自白纸/甩机/语音/视觉自动触发；
   - **敏感二次确认 (`confirm`)**：插座、热水器、取暖器、离家全关等需人工显式点击确认（Web API 强制校验严格 JSON 布尔 `confirmed: true`）。
5. **`:8787` 零外网 CDN 暗色伴侣控制台（`apps/pinehome/home_server.py`）**
   - 纯 DOM `textContent` + SVG 矢量二维码，严禁 `innerHTML`；支持扫码登录、房间筛选、滑杆调光、甩机绑定与安全审计日志。
6. **打通 `PineSketch` 白纸手绘遥控**
   - 白纸上写「开灯 / 风扇 / 空调 / 窗帘 / 回家 / 观影」，食指悬停即可联动米家设备，门锁/开锁等高危词条被动作白名单硬拦截。

## 快速启动

```bash
# 松果 CAM 主屏点击图标「PineHome」，或 SSH 启动：
systemctl stop launcher.service
python3 /maixapp/apps/pinespark_home/main.py --mode point
python3 /maixapp/apps/pinespark_home/main.py --mode pair
systemctl start launcher.service
```

PC 端无硬件冒烟测试：
```powershell
python apps/pinehome/main.py --dry-run --smoke-sec 0.2
```

## 安全与隐私边界

- 源码与仓库不含任何账号、密码、Token 或活体二维码票据；
- `.gitignore` 默认忽略 `*mijia*auth*.json` 与 `miot_spec_cache.json`；
- 在线扫码后会话以 `0600` 权限仅保存于设备本机 `/root/.config/pinespark/mijia_auth.json`（PC 端 `~/.config/pinespark/mijia_auth.json`）。
