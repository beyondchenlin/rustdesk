# 香港远控服务部署

81 号安卓包使用 `s6.dongfengqi.top`。这里保存线上容器的等效声明及两份实际生效的代理配置。生产镜像为 `lejianwen/rustdesk-server-s6:v0.1.2`，其摘要已固定在 `compose.yaml`，镜像标签记录的源码提交是 `cdffe9b45cdddd59f4f99917d393a9797162e4f7`。组织的 [原样派生仓库](https://github.com/aisaasinfra/rustdesk-server-s6) 在本次记录时与上游 `forapi` 分支同为 `fb8b5b9cf494d045f0feb370d83913b1a7506388`。

## 恢复到新主机

1. 配置域名及证书续期。证书链和私钥的目标路径见两份代理配置。创建验证目录 `/var/lib/lejianwen-s6-acme/.well-known/acme-challenge/`。新机器首次签发证书时，先提供该目录的 80 端口域名验证，再启用两份完整代理配置。续期成功后检查配置并重新加载代理。
2. 准备 `/opt/lejianwen-s6-trial/server` 及 `/opt/lejianwen-s6-trial/api` 两个持久目录。迁移既有系统时，先从受控备份恢复服务器身份密钥和两个数据库。可使用停服快照或数据库自带备份功能。预置在安卓包及网页配置中的公钥必须与恢复的服务器公钥一致。主机地址相同也不能替代原身份密钥。
3. 在本目录执行 `docker compose config --quiet`。在新主机确认同名容器和本项目端口空闲、持久卷准备好后，再执行 `docker compose up -d`。当前线上容器由独立部署管理，日常重启使用 `docker restart lejianwen-s6-trial`。管理数据库、登录凭据、私钥及备份均保存在受控环境。香港主机安装的是独立命令 `docker-compose`，可用 `docker-compose config --quiet` 和 `docker-compose up -d` 执行相同操作。
4. 将 `nginx/http.conf` 纳入网站代理的 `http` 上下文，将 `nginx/stream.conf` 纳入 `stream` 上下文。当前主机分别使用 `/www/server/panel/vhost/nginx/s6-dongfengqi.conf` 与 `/www/server/panel/vhost/nginx/tcp/s6-dongfengqi-web-legacy.conf`。保留其他域名的配置。代理需支持响应内容替换、加密流及加密握手预读。执行 `nginx -t` 成功后再 `nginx -s reload`。
5. 公网开放网页端口 80、443，原生识别与中继端口 22115–22117（其中 22116 同时开放数据报和连接传输），以及旧网页兼容端口 22118、22119。23114、23118、23119 和 23218、23219 仅监听本机。

## 验证

- 打开 [管理入口](https://s6.dongfengqi.top/_admin/) 及 [新版网页控制](https://s6.dongfengqi.top/webclient2/)，确认页面正常。首页应跳转到管理入口。
- 在外部网络分别对 `wss://s6.dongfengqi.top/ws/id`、`wss://s6.dongfengqi.top/ws/relay`、`wss://s6.dongfengqi.top:22118/`、`wss://s6.dongfengqi.top:22119/` 发起标准网页套接字握手，均应返回 101 且握手签名匹配。旧端口同时接受明文网页套接字。
- 设备启动被控服务后，管理员在「系统 → 设备管理」确认最近心跳。用自有测试设备实际查看远端画面及验证输入，可验收密码或本机批准流程。
