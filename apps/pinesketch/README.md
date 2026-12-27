# PineSketch（白纸即系统 · 手绘实体遥控器 · 白纸物理活关卡 · 视线唇动零唤醒词）

> 参赛方向：火种计划 S2（PineSpark-S2）  
> MaixApp ID：`pinespark_sketch`

## 1. 核心爆点（一眼就想转发）

把一张普通 A4 白纸和一支黑马克笔，变成：
1. **模式 A · 白纸即真实遥控器**：在纸上画 4 个方框写上 `PLAY / NEXT / SHOT / PAGE` -> OpenCV 自动锁纸透视矫正 -> 新墨稳定 `600ms` 自动触发 `MiniCPM-V-4.7`（`enable_thinking=False`）编译控件（无 Key 时离线轮廓兜底）-> `HandLandmarks` 21 点食指尖经**同一单应性矩阵**映射回纸面 -> 悬停 `350ms` 真实执行 **USB HID 快捷键** 或联动 **小爱音箱 LX04**，伴随屏上涟漪与 `B25` 确认闪灯！
2. **模式 B · 白纸即活体物理关卡**：同一张纸上的黑线秒变静态碰撞平台、台阶与斜坡 -> 固定步长 2D 物理小人自动跑跳冲刺终点星标 -> **现场添墨画桥救小人** -> 倾斜松果机身经 `ImuTracker` 实时偏转重力方向！
3. **模式 C · 视线 + 唇动 ASD 零唤醒词护盾**（借鉴香橙派 `physical-ai`）：`FaceLandmarks` 478 点计算鼻尖/双眼中线偏航与上下内唇(13/14)张合方差，仅当 `looking_at_cam and lip_active` 持续满足才激活语音态——低头画画或转头和旁人说话 **零误触发**！

## 2. 模块结构

| 文件 | 职责 |
|---|---|
| `paper_tracker.py` | OpenCV 降采样（`320×240` 回映射）白纸四角检测、纯 NumPy/CV2 双向单应性矩阵、增量墨迹差分与 `600ms` 稳定防抖、内置 `demo_canvas.png` 加载 |
| `ui_compiler.py` | `MiniCPM-V-4.7` 控件编译、**严格动作白名单 `ALLOWED_ACTIONS`**（绝不允许任意命令执行）、离线轮廓编译兜底、食指尖 2D 安全解析、`350ms` 悬停触发 + 冷却 + 多层涟漪 |
| `physics_sandbox.py` | 向量化墨迹二值化碰撞栅格（`np.add.reduceat`）、预计算 `surface_segments` 线段合并、固定步长 2D 重力/跳跃物理引擎、自动寻路小人、添墨温和挤出防卡死、`ImuTracker` 倾斜改重力 |
| `gaze_asd.py` | 478 点人脸网格扁平数组安全解析、视线偏航/俯仰估算、上下唇 13/14 活跃度方差 ASD 门控 |
| `assets/make_demo_canvas.py` | 纯 `cv2 + numpy` 可复现生成 `assets/demo_canvas.png`（零 Pillow 依赖） |
| `main.py` | 640×480 薄荷绿主题 HUD（静态 DEMO 纸缓存 + `UI 0.15s / SANDBOX 0.20s` 节流提速，真机 `SANDBOX` 稳态 >13 FPS）：像素机甲小人 + 跳跃尾迹 + 呼吸双环 `GOAL` 星标 + 圆角重力罗盘卡 + `GAZE` 双层刻度圆环与动态唇动能量柱状电平条，`TouchFeedback` + `ToastBanner` |

## 3. 安全与硬件约束

- **零任意命令风险**：VLM 输出 `action` 必须命中 `ALLOWED_ACTIONS`（仅映射固定 8B Boot Keyboard Usage ID 与 LX04 桥接动作），一切未知/含特殊字符的动作立即拦截并记录审计列表；
- **零深度混用**：`extract_index_fingertip_2d` 严格跳过 `HandLandmarks` 前 8 个角点与每点第 3 维相对深度分量；
- **内存严控**：447 MiB OS RAM 下，模式切换立即释放无关 NPU 模型引用并 `gc.collect()`；
- **零硬编码密钥 / 零板端 Pillow**：通过 `pinecore.config` 动态读密钥，板端仅用原生 `sourcehansans` 字体。

## 4. 一镜到底参赛分镜剧本（建议 90 秒）

1. **00:00–00:20 白纸画按钮**：桌上放一张空白 A4 纸，马克笔现场画 `PLAY / NEXT / SHOT`，停笔不到 1 秒松果屏上亮起青色识别框；食指直接戳纸上 `NEXT` 悬停 0.35 秒 -> 电脑音乐秒切下一曲 / 小爱同步响应，B25 灯轻闪！
2. **00:20–00:50 画踏板救小人**：点「关卡」切换物理模式，墨迹瞬间长出实体平台，小人自动冲向终点；在断桥处现场补画一条黑线桥梁，松果刷新碰撞地图，小人踩着新画的桥稳稳跃向星标！再左右倾斜松果展示重力倾斜滑行。
3. **00:50–01:15 视线唇动零唤醒词**：点「视线」切入 ASD 护盾，低头画画与转头对朋友说话始终保持「静音守护」；一抬头直视镜头开口，状态秒变「麦已激活」！
4. **01:15–01:30 零道具开箱彩蛋**：演示拔掉白纸点击「示范纸」，内置 `demo_canvas.png` 立刻跑通全流程。

## 5. 运行示例

```bash
# 重新生成测试画板（零 Pillow）
python apps/pinesketch/assets/make_demo_canvas.py

# PC 安全演练
python apps/pinesketch/main.py --dry-run --demo-paper --smoke-sec 0.2

# 真机无人值守烟雾截图
python3 /maixapp/apps/pinespark_sketch/main.py --demo-paper --mode ui --smoke-sec 3 --save-frame /tmp/pinesketch_ui.png
```
