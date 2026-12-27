# PineLockOn · 任意物体“一指锁定”万能哨兵

**基于松果 CAM 板载 `MixFormerV2` 单目标追踪器（真机实测 `53.0 ms / ~18 FPS`，无需任何类别训练！）的四维物理异常哨兵**。轻触屏幕任意位置（或按侧键 `[Fn]` 锁居中）即可锁定锅盖、钥匙、电脑、萌宠或 3D 打印件，实时守护越界、移动、膨胀（溢锅）与丢失四种风险，并支持 `B25` 爆闪、米家安全灯光警示与 **`:8788` 零外网 CDN 暗色告警监控台**。

## 4 大一键预设
| 预设 | 检测维度 | 典型场景 |
|---|---|---|
| **溢锅看护 (`boil_watch`)** | 面积膨胀 ≥ `1.42×` / 越出灶口区 | 煮面/煮奶防溢锅 |
| **桌面防盗 (`desk_guard`)** | 位移 ≥ `38 px` / 连续丢锁 | 咖啡厅临时离座护手机/耳机 |
| **萌宠禁区 (`pet_fence`)** | 越出绿色电子围栏 | 猫咪上灶台/窗边预警 |
| **打印监工 (`print_watch`)** | 位移 + 面积膨胀 + 围栏 | 3D 打印炒面/脱落预警 |

## 快速启动
```bash
systemctl stop launcher.service
python3 /maixapp/apps/pinespark_lockon/main.py --preset boil_watch
python3 /maixapp/apps/pinespark_lockon/main.py --preset desk_guard --demo-alert
systemctl start launcher.service
```
浏览器访问 `http://<松果IP>:8788` 查看实时布防画面、四维告警日志、切换预设与静音复位。
