# PineDive Live 0.3.0 · 验证与复现

[使用说明](README.md) · [现场操作](DEMO.md) · [已验证的安装包](../apps/divelive/PineDive-Live.apk)

## 交付版记录

| 范围 | 实际做过的验证 | 仍需确认 |
| --- | --- | --- |
| 软件包 | 包名 io.pine.dive，versionCode 4，minSdk 26，targetSdk 35。**119451 字节**。APK v2、v3 签名验证通过，与 0.2.0 / 0.2.1 使用同一签名证书，可直接覆盖安装。 | 个人调试签名，正式发布需管理发布签名。 |
| MaixCAM2 | 已部署 `0.3.0` 到 `pinespark_live` 并注册。屏幕、触屏、按键监听、`LSM6DSOW` IMU 与 `B25` 补光初始化成功，2.5 秒启动测试绘制 **36 帧（14.4 FPS）**；结束后恢复 `launcher.service=active`、`ai_isp=1`、无 `busy` 锁。 | 没有让真实手机和镜头完成光学配对，也未人工按实体 Fn / 实甩计时。 |
| 安装码 | 从实板绘制的安装页解出二维码，在局域网取回 `0.3.0` APK，与本地 **119451 B / SHA-256 逐字节一致**。退出后再访问已关闭。 | 手机浏览器下载权限与安装提示因系统而异。 |
| 安卓应用 | Robolectric 4.14.1，API 30 和 35，原生绘制，**88 个用例通过，0 跳过**（含新增 `ringBadgeAndEdgeClamping` 四角避边与双端实板 `BoardTest`）。320 dp 宽、1.35 倍字号另测布局。 | 没有实体安卓手机。语音用受控结果，计算器和设置用模拟控件树。AndroidKeyStore 在联调中替换为临时测试身份。 |
| 单元测试 | Java **85 项断言**（含 700 种金额与人数的守恒遍历）；Python **24 个用例**（含新增 `test_probe_markers` 与 `test_shake_stop_calls_bridge_stop`）；工作区回归 **129 项全部通过**。 | 129 个工作区回归用例不在独立发行包内。 |
| 光学定位 | 将安卓绘制的 [四角标记画面](checks/android-anchors.png) 变换到 6 组模拟镜头视角，检查校正、重复页、坐标映射和缺标拒绝。另跑 3 个随机橙点的双端往返。 | 样本为合成投影。不能推断真实屏幕反光、自动曝光、摩尔纹条件下的准确率。 |
| 安卓与实板 | 真实板端识别测试二维码并建立 TLS，完成分账草稿、暂停、停止、设置入口单次确认、看屏圈点、放大微调、偏差自检和仅文本找设置。API 35 这一轮启用实际面壁模型。 | 两端坐标以测试画面为基准，点击事件通过程序触发。 |
| 浏览器 | Playwright 查看桌面 1366 × 768、手机 390 × 844 和 320 像素宽的页面。切换、按键、金额校验、临时出题、核对尾差和纯取景模式已验证。离线页把素材放在文件内，检查过程中本地静态服务仅收到页面请求。另有三页 A4 横版，逐页渲染检查。 | 浏览器打开的是本地测试服务，具体文件管理器的 HTML 打开方式仍可能不同。 |

本版 APK 的 SHA-256 为 `e0529a98ea553f3bb33074a8fc985f93f5b8fadc827bb99e78de012e8307d0bf`。签名证书 SHA-256 为 `b60a67af9755b9ee1c990a22083b9acf69d8ac1e9c3b31b2c3e0357917adcab9`。

## 实际模型读过什么

所有图均为测试素材。正式提取提示只写字段要求，不含样张答案。下面的金额、时间和坐标来自实板配置的模型或其结果的本地换算。识别只交出建议，不会因此产生支付、真实日历事件或系统计时器。

| 输入 | 观察到的结果 |
| --- | --- |
| [固定小票](test-receipt.jpg) | 识别 268.00 元，手机收到 268 ÷ 4 的预览。 |
| [现场出题网页生成的另一张小票](checks/challenge.png) | 小计 181.38，优惠 6.00，实付 175.38。交给实板后生成 175.38 元 5 人平摊。 |
| [包装](sample-timer.png) | 识别 480 秒。手机输入「再少两分钟」后为 360 秒。 |
| [海报](sample-event.png) | 创客分享会，2027-05-23 14:00。提前半小时变为 13:30，标题保留。 |
| 另一组独立样张 | 正确读到 137.56 元、11 分 30 秒及 Paper Garden 于 2028-03-16 09:45 开始。两种做法有不同时间、没有年份的海报、只有标价的菜单均没有产生草稿。6 张符合预期。见 [board_blind.py](tests/board_blind.py)。 |
| 合成安卓界面 | 在 786 × 1704 画面中，模型返回位置映射到 (128, 958)，落在目标「小票分账」卡内。另一次纯手动指点微调后映射到 (498, 997)，落在「包装计时」卡内。 [模型结果](checks/android-live-model.png) · [本地结果](checks/android-live-coach.png) |
| 「这副无线耳机怎么才能让手机发现呢」 | 模型从有限集合中建议「蓝牙设置」，应用停在核对页。 |

曾遇到模型用数组表示坐标。校验器拒绝了该结果，调整提示为单点整数后再测通过。模型结果存在波动，重复运行可能不一致。板端与启动器并行做离屏测试时，Maix 驱动曾打印 AX_POOL 初始化警告。独占显示、相机的启动和释放测试通过，离屏测试也执行到断言结束。

## 从独立包复现

解压后在含 apps、mobile、pinecore 和 tools 的根目录运行。Windows 本轮使用 JDK 21、Android SDK 35、Build Tools 35.0.0、Python 3、NumPy 与 OpenCV 4.12。需要含 aruco.ArucoDetector 和 QRCodeEncoder_create 的 OpenCV，避免同时装多个 cv2 包。二维码库 [Nayuki 1.8.0](https://github.com/nayuki/QR-Code-generator) 随包附[许可](vendor/LICENSE-qrcodegen.txt)。

**先校验，再构建。** 以下顺序会先验证发行文件。build.ps1 会用新机器自己的调试签名重建、覆盖解压目录中的 APK。要保留发行版，请另解压一份用于编译。不要把生成的密钥放进发布包。

~~~powershell
python mobile/verify_files.py
./mobile/check.ps1
python tools/deploy_board.py --app divelive --dry-run
./mobile/build.ps1
~~~

**安卓界面测试**使用 Gradle 8.9、Android Gradle Plugin 8.7.3。把 ANDROID_HOME 指向 SDK。首次需联网获取依赖。下例假设 gradle 已在 PATH。测试工作目录使用全英文路径，避免原生库和 JDK 处理中文路径的兼容问题。

~~~powershell
./mobile/check-android.ps1 -Scratch D:/tmp/pinedive
~~~

没有指定板卡时，默认跳过两项联调用例。本轮纯本地实测为 84 个通过、2 个跳过。缓存完备时可加 -Offline。输出目录包含安卓绘制样图与 JUnit 测试结果。仅生成 HTML 可用 `python mobile/build_cards.py`，安装 ReportLab 后附加 `--pdf` 同时生成三页 A4。

**实板复现**需要已有 SSH 授权、已核对的主机指纹、MaixPy 与支持 OpenCV 角标的松果 CAM。仅向自己的目标板部署。把以下 PowerShell 变量设为自己的登录地址、电脑局域网 IPv4 和已有 SSH 私钥路径。部署只更新 Dive Live 目录和启动器应用索引。板端自行配置模型访问，沿用 PineCore 配置或 PINESPARK_MAP_API_KEY。发行包不含私钥或服务凭据。

~~~powershell
python tools/deploy_board.py --app divelive --remote $board --bind $lan --key $identity
python mobile/tests/board_download.py --remote $board --lan $lan --key $identity
./mobile/check-android.ps1 -Scratch D:/tmp/pinedive -Board $board -Lan $lan -Identity $identity
~~~

加 `-WithModel` 才会让联调调用真实模型。另可在板端应用目录运行 `python3 board_blind.py --model` 复测 6 张独立样本，需先将 [board_blind.py](tests/board_blind.py) 单独复制到该目录。不加 --model 只生成内存测试图。这两种模型验证均可能使用接口额度。建议在应用未运行时进行，项目不会读取真实手机相册。

## 真手机最后一轮

- [ ] 安装并生成 AndroidKeyStore 证书，用松果相机实际扫描一次手机配对码。确认断开、过期、重扫正常。
- [ ] 使用本机语音引擎说「屏幕老是自己黑」与「五个人分」。后一条应在已有分账预览时测试。语音结果返回前在松果停止，检查旧结果不会恢复任务。
- [ ] 检查目标厂商可选的无障碍与悬浮显示开关。启动计算器时保留旧算式，确认不会自动清屏。再用空白算式测试只指路、切换应用、暂停和停止。
- [ ] 在真实手机屏幕上换三个角度做橙点自检。再用不含个人信息的页面测试手机圈点与明显换页后的拒绝。记录机型、亮度、距离和误差。
- [ ] 查看时钟和日历草稿交接。在确认内容前避免保存或启动。用完关闭测试连接，按需要在系统撤销额外权限。

[安卓主流程](android/src/io/pine/dive/Main.java) · [受限菜单导航](android/src/io/pine/dive/Journey.java) · [按键核验](android/src/io/pine/dive/Flight.java) · [松果主流程](../apps/divelive/main.py) · [透视与微调](../apps/divelive/optics.py) · [模型返回校验](../apps/divelive/reader.py) · [连接协议](../apps/divelive/wire.py)
