# 微软桌面待命采样入口

本工具是第四候选冻结后的独立验收工具，不属于产品运行代码。它只读取已安装候选及系统进程信息，不安装软件，不启动、停止或重启产品服务，不更改停服意图，不读取密码、令牌或私有运行配置。

## 门禁与范围

入口位于 `D:\demo2\rustdesk\tools\bk_v11_windows_standby.py`。开始前必须提供已成功完成的候选构建结果与明确的源码树摘要；工具重新计算安装外壳、公开载荷清单和候选载荷的摘要，并核对实际安装目录、主程序品牌和版本、主程序与原生动态库摘要、实际系统服务账户、进程路径及创建时间。系统查询权限不足时拒绝正式计时，不自动提权。

正式观察默认每15秒采样，默认24小时，允许24至168小时。每次采样重新核对实际安装版本、进程身份、全部载荷文件元数据，以及主程序、动态库和执行数据的摘要；结束前再次计算全部载荷摘要。文件、系统启动身份、进程集合发生变化，或观测间隔超过45秒，都会结束该观察窗并记录异常；时钟突变也会中断。查询进程状态使用进程创建标识，不以可能复用的进程号判断。查询已消失或身份变化的采样进程时，主状态直接显示中断；无法确认时显示未知。

**本工具保守地固定所有来自该安装目录的产品进程集合。正式后台待命前应关闭产品界面，确认实际接收系统服务已按测试前置条件运行，再开始采样。正常打开或关闭界面也会改变进程集合并中断这个观察窗；这表示连续观测条件改变，不表示后台功能故障。本工具不负责验证界面开关时的生命周期行为，该场景另行验收。**

记录包含进程累计处理器时间、工作集和私有内存、句柄与线程数。每份资源都先核对资源查询对象与此前系统查询的创建时间及实际路径；不符或无权读取时写未知。账号续期、原生在线、屏幕、输入、文件权限与真实维护会话始终分别写“未观测”，不从进程存活推断。即使完整观察窗结束，`formal_acceptance_pass`（正式验收通过）仍为假，必须与其他实际业务证据一起审核。

## 可执行入口

每个预检或正式作业使用一个尚不存在的结果目录。以下源码树和候选结果对应本轮第四候选；未来候选须更换成真实来源，不能沿用旧摘要。

先仅执行预检：

```powershell
python D:\demo2\rustdesk\tools\bk_v11_windows_standby.py preflight --candidate-receipt D:\demo2\bk-v75-20261129-r4\windows-build\output.json --expected-source-tree d19d6137d1144b9f9984c38bcd07550a08571d13d820f5ea115037cdb2a613de --output D:\demo2\bk-remote-toolchains\evidence\windows-standby-preflight-new
```

实际候选安装、服务运行和测试前置条件均已满足后，使用另一个新目录开始正式观察：

```powershell
python D:\demo2\rustdesk\tools\bk_v11_windows_standby.py start --candidate-receipt D:\demo2\bk-v75-20261129-r4\windows-build\output.json --expected-source-tree d19d6137d1144b9f9984c38bcd07550a08571d13d820f5ea115037cdb2a613de --duration-hours 24 --output D:\demo2\bk-remote-toolchains\evidence\windows-standby-run-new
python D:\demo2\rustdesk\tools\bk_v11_windows_standby.py status --output D:\demo2\bk-remote-toolchains\evidence\windows-standby-run-new
python D:\demo2\rustdesk\tools\bk_v11_windows_standby.py stop --output D:\demo2\bk-remote-toolchains\evidence\windows-standby-run-new
```

`preflight/start/status/stop`（预检/开始/查询/结束）中，结束只写该采样作业的停止请求，不按进程号结束产品或其他进程。后台采样进程在正式开始前重复全部门禁；预检成功不等于已经计时。状态文件提供作业唯一编号、创建时间、正式开始和计划结束时间、实际结束时间、样本数、日志位置和退出码。结果文件为 `request.json`（请求）、`preflight.json`（预检）、`launcher.json`（启动）、`verified-inputs.json`（已核实输入）、`status.json`（状态）、`samples.jsonl`（样本）、`events.jsonl`（事件）与 `worker.log`（采样进程日志）。

## 本轮真实验证

2026年11月29日21:28首次、21:40修订后再次使用已经生成的第四候选真实构建结果执行完整预检，当前实际安装版本是1.5.3+74，均按“安装版本不是候选”拒绝；正式开始为空，样本数0。没有启动24小时待命。最终修订后的证据目录：

`D:\demo2\rustdesk\.local\implementation-20261129\standby-tool-review-20261129\windows-candidate-preflight-v2`

21:31修复独立审查的状态误报及资源进程号复用问题后，6项回归在开发电脑实际执行通过。其中资源归属回归对新建且自有的实际系统命令进程，分别提供正确身份、旧创建时间及错误路径；后两者均返回未知，没有把资源归属给错误身份。日志与摘要：

`D:\demo2\rustdesk\.local\implementation-20261129\standby-tool-review-20261129\windows-tool-regression.log`

`D:\demo2\rustdesk\.local\implementation-20261129\standby-tool-review-20261129\windows-tool-regression.json`

当前工具摘要：`538508a3b8328aac929186a945cb466c328294a01822c74f7b2b64af6a7c88fe`；回归源码 `tools/test_bk_v11_windows_standby.py`（工具回归）摘要：`930a60dcb42f15ccb5d7634d420d20ff6a32417c8fa1292aad4b7c37aead327c`。采用 SHA-256（256位安全散列算法）。独立审查关闭记录由协调者另行保留。
