# 安卓待命采样操作说明

## 范围与当前结论

本文时间采用开发与测试电脑本地时间（东八区）；机器记录另存带时区的时间。

本文对应第四候选源码树 `d19d6137d1144b9f9984c38bcd07550a08571d13d820f5ea115037cdb2a613de`。采样工具独立维护，不进入该产品冻结树。

已签安装包已于 2026-11-29 22:06:09 复制到测试电脑 **DESKTOP-MK0M4SP（测试电脑）**，接收摘要核对成功，**尚未在手机上安装**。运行环境准备与公开包验签证据见下文。实际手机接入、现场授权、正式待命计时及二十四小时观察均未执行。

此入口只观察指定真实安卓进程、实际前台后台组件及资源。即使完整观察达到二十四小时，仍不证明账号凭据持续刷新、原生在线、屏幕或输入权限、文件权限、真实远控维护成功。这些结果必须分别实测并写入正式验收矩阵。

## 已准备的准确路径

| 项目 | 测试电脑上的绝对路径 |
| --- | --- |
| 已签安卓安装包 | `D:\demo2\bk-v75-20261129-r4\android-package\BK-Remote-1.5.3+75-android-arm64-release-signed.apk` |
| 七字段公开制品清单 | `D:\demo2\bk-v75-20261129-r4\android-package\android-standby-artifacts.json` |
| 接收校验回执 | `D:\demo2\bk-v75-20261129-r4\android-package\transfer-result.json` |
| 独立采样工具 | `D:\demo2\bk-remote-toolchains\android-standby-20261129\bk_v11_android_standby.py` |
| Python（脚本运行器） | `C:\Users\ai\AppData\Local\Programs\Python\Python312\python.exe` |
| ADB（安卓设备桥） | `D:\demo2\bk-remote-android-sdk\platform-tools\adb.exe` |
| AAPT2（安卓包元数据工具） | `D:\demo2\bk-remote-android-sdk\build-tools\35.0.0\aapt2.exe` |
| APK Signer（安卓包验签器） | `D:\demo2\bk-remote-android-sdk\build-tools\35.0.0\lib\apksigner.jar` |
| Java（便携运行环境） | `D:\demo2\bk-remote-toolchains\android-standby-20261129\runtime-temurin-17.0.21.1+2\jdk-17.0.21.1+2-jre\bin\java.exe` |
| 运行环境来源及校验记录 | `D:\demo2\bk-remote-toolchains\android-standby-20261129\runtime-verification.json` |
| 宿主公开安装包验签结果 | `D:\demo2\bk-remote-toolchains\android-standby-20261129\host-public-artifact-verification.json` |

宿主清单摘要为 `8f333fc605c885b42559befe73625ac9f11543cd3910289372c044b0db77b09f`，已由采样工具本身严格解析。清单是实际制品生成结果，无须手填应用标识、证书摘要、版本或文件散列。它固定应用标识 `com.bkremote.client`、版本名称 `1.5.3`、版本码 `2075`、上述第四源码树，以及全部安装包分片集合。

- 已签安装包 SHA-256（安全散列）为 `aff5f7bedfc403fde5ac8194a9c5fd870b31b7f81b0d3f8704618bd1a593fa3c`。
- 长期签名证书 SHA-256（安全散列）为 `b2d06798be164a0bec891e423d5cc6a6e964ddb8f29246bc9fbafb38043c6835`。
- 采样工具 SHA-256（安全散列）为 `d597f3dbdd452a2e5aa0500edee57771e07062a5ca6a3fbbe2571e59ca5075d6`。

宿主设备桥已实际运行版本查询，版本为 `37.0.1-15733141`。手机直接连接测试电脑的微软系统；不要求将手机转接进开源子系统。开发电脑已有开源系统运行环境不作为微软宿主运行材料。

## 用户必须在现场完成的动作

1. 将用于本次验收的真实安卓手机用可传数据的线连接测试电脑，解锁手机。启用设备桥所需的开发者选项与 USB（通用串行总线）调试，并在手机弹窗中核实并允许本次测试电脑连接。只有手机用户能完成该系统确认；不在聊天或日志中收集口令。
2. 安装或覆盖升级上述同长期证书候选后，现场打开应用。覆盖升级保留设置必须另行实测；采样工具不会用卸载清数据解决签名或升级失败。
3. 在应用中按测试意图开启被控功能，按安卓系统弹窗完成屏幕捕获、无障碍输入以及实际所需的文件目录授权。每项权限独立；手机要求重新授权时现场处理。工具不会启动、重启应用或接收组件，不会自动授权，也不会改用户停服意图。
4. 若本次要验证账号后台会话，应先完成经过核验的自建账号配置、本机明确加入及真实接收身份登记。账号服务域、识别公钥、受众和持钥证明必须成立。进程待命采样可以独立执行，但不能据此把账号链路标为通过。

电脑侧工具下载、验签、脚本运行和报告整理已经由开发工作准备，无须用户提供新的运行环境、签名私钥或普通配置中的密码。

## 一次设置本次命令变量

在测试电脑普通 PowerShell（命令行）窗口执行。下面只设置当前窗口变量，不写入系统环境变量，不需要管理员权限。

```powershell
$BkPython = 'C:\Users\ai\AppData\Local\Programs\Python\Python312\python.exe'
$BkSampler = 'D:\demo2\bk-remote-toolchains\android-standby-20261129\bk_v11_android_standby.py'
$BkAdb = 'D:\demo2\bk-remote-android-sdk\platform-tools\adb.exe'
$BkAapt2 = 'D:\demo2\bk-remote-android-sdk\build-tools\35.0.0\aapt2.exe'
$BkJava = 'D:\demo2\bk-remote-toolchains\android-standby-20261129\runtime-temurin-17.0.21.1+2\jdk-17.0.21.1+2-jre\bin\java.exe'
$BkSigner = 'D:\demo2\bk-remote-android-sdk\build-tools\35.0.0\lib\apksigner.jar'
$BkArtifacts = 'D:\demo2\bk-v75-20261129-r4\android-package\android-standby-artifacts.json'
$BkApk = 'D:\demo2\bk-v75-20261129-r4\android-package\BK-Remote-1.5.3+75-android-arm64-release-signed.apk'
$BkEvidence = 'D:\demo2\bk-remote-acceptance-evidence\android-standby-real'
New-Item -ItemType Directory -Path $BkEvidence -Force | Out-Null
$BkCommon = @(
  '--adb', $BkAdb,
  '--artifacts', $BkArtifacts,
  '--aapt2', $BkAapt2,
  '--java', $BkJava,
  '--apksigner-jar', $BkSigner,
  '--interval', '15',
  '--duration', '86400'
)
```

## 连接与安装准备

本轮已于 2026-11-29 22:36:54 正常启动宿主设备桥，实际唯一监听为 `127.0.0.1:5037`，进程编号为 `6128`，创建时间及可执行路径已核对。启动前该端口没有监听，未停止任何既有服务；仅在子进程中隔离远程连接覆盖环境，并关闭 mDNS（多播自动发现）的自动连接。没有启用手机网络调试，没有读取、复制或替换宿主密钥。

该次真实宿主设备枚举退出码为零，数量为零：没有已连接、等待授权或已授权的手机。该结论来自微软宿主设备桥，未使用开源子系统空清单代替。证据为 `D:\demo2\bk-remote-toolchains\android-standby-20261129\host-bridge-start-final.json`。

连接手机并完成现场信任后，读取实际设备状态：

```powershell
& $BkAdb -H 127.0.0.1 -P 5037 devices
```

电脑重启或桥进程退出后，由执行者先核对真实监听与程序身份，再使用同一受限准备脚本 `D:\demo2\bk-remote-toolchains\android-standby-20261129\prepare-local-adb.py` 恢复本机桥。该脚本遇到已有端口监听便停止，不结束或覆盖既有服务。采样工具本身不启动设备桥或产品组件。

仅有一台已授权真实手机时，采样入口会自动确定目标。没有设备、手机仍未授权、设备离线、模拟器或多台未明确选择时均拒绝。存在多个真实手机时，依据上述实际输出，将唯一选定序列号作为 `--serial`（手机序列号）附加到本次参数，不猜测或预置号码。

以下覆盖安装命令**本轮尚未执行**。只有手机已经连通且确认该手机是本次验收对象后执行；若已有应用版本或签名不兼容，应记录实际错误并停止该覆盖步骤，不卸载、不清除现有数据。

```powershell
& $BkAdb -H 127.0.0.1 -P 5037 install -r $BkApk
```

完成安装后，在手机上明确打开应用、开启本次需要保持的接收组件并完成系统现场权限。工具不会代替这些操作。

## 预检与正式开始分开

每次预检和每次采样使用一个**新目录**。预检目录不能复用为正式采样目录。

```powershell
$BkPreflight = Join-Path $BkEvidence ('preflight-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
& $BkPython $BkSampler preflight @BkCommon --run-dir $BkPreflight
```

`preflight_ready`（预检就绪）只表示门禁已通过，计时尚未开始。预检必须确认：

- 真实手机唯一且已授权。
- 清单、实际候选文件、版本、证书及完整安装分片集合一致。
- 应用进程实际运行，实际前台接收组件属于同一进程。
- 目标进程创建标识和手机启动标识均可取得且一致。系统拒绝这些读取时拒绝正式计时，不能把未知身份当作连续进程。

预检通过后，开始新的二十四小时观察：

```powershell
$BkRun = Join-Path $BkEvidence ('standby-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
& $BkPython $BkSampler start @BkCommon --run-dir $BkRun
& $BkPython $BkSampler status --run-dir $BkRun
```

`start`（启动采样）返回创建了采样任务，不代表已经开始或完成二十四小时计时。后续工作进程会再次预检，只有 `phase=sampling`（正在采样）且 `timer_started=true`（计时已开始）才进入观察窗。正常后台采样每十五秒进行一次；当前窗口可继续做其他工作。

## 查询与停止

保留本次返回的任务编号、创建时间及准确目录。关闭命令窗口后，可重新设置前述变量并将 `$BkRun`（本次任务目录）赋为实际已生成的完整路径，再查询或请求停止。

```powershell
& $BkPython $BkSampler status --run-dir $BkRun
& $BkPython $BkSampler stop --run-dir $BkRun
& $BkPython $BkSampler status --run-dir $BkRun
```

停止操作只写入该任务编号和创建时间绑定的停止请求，不结束应用、不停止手机接收服务。采样进程消失或创建标识不符时，查询主状态为 `worker_unavailable`（采样进程不可用），同时保留文件中原状态；不能继续显示为有效采样。

## 证据与结果解释

每个任务目录记录下列公开证据。设备桥的完整系统输出、环境变量、账号配置、密码、令牌和全量系统日志不进入采样证据。

| 文件 | 含义 |
| --- | --- |
| `job.json`（任务配置） | 任务编号、创建时间、采样工具摘要、公开工具与制品路径 |
| `verified-preflight.json`（预检证据） | 真实手机、候选及安装分片摘要、进程和组件身份；预检拒绝时不存在 |
| `state.json`（当前状态） | 实际阶段、开始及最后采样时间、单调持续时长、样本数、任务与进程身份 |
| `samples.jsonl`（样本记录） | 每十五秒的同一实际进程与系统组件、资源观测；拒绝时不建立有效样本 |
| `events.jsonl`（事件记录） | 断线、重启、身份改变、观察间隔及系统背景策略变化 |
| `result.json`（结束结果）及 `exit-code.txt`（退出码） | 拒绝、中断、主动结束或完成；包含真实结束时间与边界 |

退出码 `0` 表示相应预检或观察命令成功；`2` 表示主命令预检拒绝；`3` 表示工作进程启动失败、后台二次预检拒绝或观察中断；`4` 表示请求停止。查询与停止请求的命令返回成功，不等于原采样任务成功，必须查看任务结束结果。

`observed_24h_window=true`（达到连续二十四小时观察窗）只在十五秒协议、同一真实进程与设备启动身份、实际连续时长达到八万六千四百秒且结束时安装文件仍匹配时产生。手机断开、进程重启、设备重启、程序或制品改变、采样间隔断裂均留下中断，不累计拼接多段时长。

`unknown`（未知）与资源字段的 `null`（未取得）均不能解释为已授权、在线或零消耗。账号刷新、原生在线、屏幕、输入、文件和真实会话始终单独保留未知，正式四向远控和真实维护必须另行验收。

## 本轮已验证与尚未执行

- 采样工具五项不同回归：开源系统五项通过；微软系统四项通过、一项仅适用于开源系统而跳过。不能将两端运行相加称为十个不同用例。
- 实际无安卓设备情况下，开源系统设备桥的预检和启动请求均已拒绝，未开启计时、未生成有效样本。
- 四项独立审查问题已经关闭：首次身份缺失、退出工作进程的查询状态、单次采样过程中进程编号复用、非十五秒协议间隔。
- 2026-11-29 22:34:06，测试电脑使用该采样工具原有制品校验函数，实际完成候选完整摘要、版本与签名证书核验，退出码为零；该结果仅针对电脑上的公开文件，不代表手机已安装。
- 2026-11-29 22:38:55，测试电脑用完整真实路径执行 `preflight`（预检），明确返回 `no_android_device`（没有安卓设备）、退出码二、样本零、计时未开始。证据目录：`D:\demo2\bk-remote-acceptance-evidence\android-standby-host-20261129\preflight-20261129-223854`。没有启动真实二十四小时任务。
- 正式手机安装、覆盖升级、启动与权限、实际后台待命、二十四小时观察、账号后台续期、四向真机及至少两小时真实维护均未由本工具完成。

审查与回归证据目录：`D:\demo2\bk-remote-acceptance-evidence\android-standby-tool-20261129\review-fixed-214456`。独立工具两个版本控制源文件为 `tools/bk_v11_android_standby.py`（采样工具）和 `tools/test_bk_v11_android_standby.py`（采样回归）；回归源摘要 `d74b1dcb6abd98d0edf65b1c41084e18fcf8d5998ad995f154f0eecd6fd5a311`。

## 运行环境来源

便携运行环境来自 [Eclipse Temurin（运行环境发行版）17.0.21.1+2 官方发布页](https://github.com/adoptium/temurin17-binaries/releases/tag/jdk-17.0.21.1%2B2)，使用微软系统、六十四位、运行环境压缩包，版本与既有开源系统运行环境的版本主干一致。只解压到本次工具目录；未执行系统级安装、未修改全局环境变量、未改变产品依赖。

[官方完整文件校验值](https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/OpenJDK17U-jre_x64_windows_hotspot_17.0.21.1_2.zip.sha256.txt)经加密连接实际取得。完整压缩包大小为 43,874,958 字节，SHA-256（安全散列）为 `739d8f2fd286dc2736d55cc8c9260980baefd275ad48cda242335bb0f08e0795`。开发电脑于 22:26:51 核验完成，任务退出码为零；测试电脑于 22:32:21 完整接收并重算相同摘要。受限单文件传输入口于 22:32:22 自动关闭。

测试电脑实际运行 `java.exe`（运行程序）的摘要为 `5fb34863f076d9478f4b0e0c0501296323d07dca7f3181c579a95fea1f8408e6`；版本查询返回 `Temurin-17.0.21.1+2`。完整解压树包含 316 份文件，树摘要为 `dd88f5592bc12ebdee8db9b806f8ec99c5bf88dad7347f890b411073566727c2`。逐文件摘要保存在运行环境校验记录中。

开发电脑的下载回执为 `D:\demo2\bk-remote-toolchains\android-standby-20261129\runtime-download\download-receipt.json`；测试电脑的接收回执为 `D:\demo2\bk-remote-toolchains\android-standby-20261129\runtime-transfer-result.json`。归档与解压文件均为公开工具材料，没有复制宿主私钥或安卓签名私钥。
