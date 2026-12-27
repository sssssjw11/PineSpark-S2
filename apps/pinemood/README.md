# PineMood · 100% 端侧离线情绪氛围导演

**榨干松果 CAM 板载 `yolov8n_face.mud` (`0.81 ms`) + `face_emotion.mud` (`0.09 ms`) 的零上传隐私情绪灯光导演**：无需云端 API、绝不上传任何人脸照片，端侧实时识别 7 类微表情并经 **EMA 平滑 + 2.5s 滞回防抖 + 12s 冷却窗**，安全联动米家氛围灯与窗帘（`MijiaSafetyGuard` 严禁触碰门锁/插座等敏感设备）。

## 核心特性
- **严格隐私红线**：整个 `apps/pinemood/` **AST 静态禁止导入 `MapClient`**，人脸仅停留在板端 NPU 内存并即时丢弃；
- **真实灰度输入签名**：裁剪人脸后缩放至 `64×64` 并转换 **`image.Format.FMT_GRAYSCALE`** 喂给 `face_emotion.mud`；
- **防闪灯迪厅**：`MoodStateMachine` 内置 EMA 平滑、`2.5s` 持续保持进度与 `12s` 触发冷却，支持「建议模式 / 自动导演」一键切换；
- **零道具演示**：支持 `--demo-mood {relax,party,focus,sleep}` 展示平滑微表情概率与米家联动闭环。

## 快速启动
```bash
systemctl stop launcher.service
python3 /maixapp/apps/pinespark_mood/main.py
python3 /maixapp/apps/pinespark_mood/main.py --auto --demo-mood party
systemctl start launcher.service
```
