# 81 号安卓签名包

本次采用 80 号客户端的应用实现、品牌、包名和签名身份。原生识别服务为 `s6.dongfengqi.top:22116`，后台设备上报地址为 `https://s6.dongfengqi.top`，中继由识别服务下发。公开参数见 `scripts/bk-remote/s6-android81-public.json`，服务部署见 `deploy/s6/README.md`。

交付包 `BK-Remote-1.5.3+81-android-arm64-release-signed.apk` 为 64 位安卓版本，应用标识为 `com.bkremote.client`，系统版本码为 `2081`。文件为 29,516,055 字节，SHA-256（文件摘要）为 `963d7e3356a2f08640c918d2137fb7b7ae3b775e14c1cbadf7eef8af979395cc`。签名证书摘要为 `b2d06798be164a0bec891e423d5cc6a6e964ddb8f29246bc9fbafb38043c6835`。

原始 81 号冻结源码清单包含 1,326 项，其内容摘要为 `e096457a2048a58e3d6ad59949d0fbd20c6bb426af6664792dcc220d2e737346`。本里程碑另含部署配置、构建入口、历史构建记录和文档更新，因此新建的完整仓库快照会取得自己的清单摘要。四份参与实际构建的原生桥接源码和原生依赖提交 `b79621c68076ab2ca447c4607e46252441ed5a07` 均已固定。

## 在原签名开发机重建

先递归检出仓库及子模块。沿用 80 号构建使用的安卓开发工具、离线依赖、80 号签名包和本机签名身份。在开发机的 Linux（构建子系统）中执行下列命令。为每次运行选择空的源码及清单目录。

```bash
repo=/mnt/d/demo2/rustdesk
scripts="$repo/scripts/bk-remote"
run_root=$(mktemp -d /home/ai/bk-remote-build/s6-81.XXXXXX)
python3 "$scripts/prepare-candidate-snapshot-20261129.py" snapshot \
  --repo "$repo" --target "$run_root/source" --evidence "$run_root/evidence"
bash "$scripts/build-candidate-android-s6-81.sh" \
  "$run_root/evidence" "$scripts/s6-android81-public.json"
build_run=$(cat /mnt/d/demo2/bk-remote-toolchains/current-android-candidate-full81-20261206.txt)
tree=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["tree_sha256"])' "$run_root/evidence/source-manifest.json")
python3 "$scripts/prepare-android-candidate-signing81.py" "$build_run" "$run_root/evidence" --expected-tree "$tree"
```

在原签名开发机使用 `scripts/bk-remote/Invoke-Android-Candidate-Signing81.ps1`，传入上一步输出的签名清单的 Windows（视窗系统）路径及其摘要，先用 `-Inspect` 检查，通过后再用 `-SignExistingKey` 签名。保留原 APK（安卓安装包）时可直接用上面的文件摘要核验。

## 已验证的行为

- 在安卓 15 模拟器全新安装后，启动被控服务并按系统提示允许屏幕共享，设备即出现在管理员设备列表。手机可以不登录账号。
- 网页使用测试设备的远控密码建立会话；启用安卓无障碍输入后，网页点击和文字输入均在受控端得到确认。
- 使用默认自建配置的 80 号覆盖升级后自动接入新服务。手填的中继会保留，可在「设置 → 服务器档案 → 恢复默认服务器配置 → 保存」切回自动。
