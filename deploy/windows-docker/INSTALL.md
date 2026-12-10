# Windows Docker 首次部署 v1.1.22

适用于尚未运行工作台、没有历史工作台数据卷的 Windows x64 主机。已有部署升级请阅读同包的《升级说明.txt》，运行 `Upgrade.ps1`。本包提供 Linux amd64 离线镜像。先在目标机启动 Docker Desktop，切换到本机 Linux containers，并确认 `docker compose version` 可用。

1. 校验发布页提供的 ZIP SHA-256，将 ZIP 完整解压到固定目录。用 PowerShell 进入该目录，执行 `Copy-Item .\config.production.example.yaml .\config.yaml`，再用 UTF-8 编辑 `config.yaml`。
2. 填写 `bootstrap_admin`（初始管理员本人的完整 NAS 登录名）、`nas.host`、共享名、三个区域路径、系统账号和 `server.public_base_url`（公司内可解析的工作台域名，例如 `http://workbench.example.internal:8080`）。管理员账号和后台系统账号应分开。NAS 上预先建立目录和权限。复制出来的配置中，系统密码与百炼 Key 的密文字段保持空白。
3. 核对工作模式。模板默认启用恢复只读模式；首次启用业务写入前，先确认该 NAS 工作区只有一个写入实例，再在本次初始化用的配置中将 `recovery.read_only` 设为 `false`。Windows 防火墙按公司授权内网网段限制 TCP 8080，终端须可通过公司内网访问 NAS。工作台默认使用 HTTP。
4. 运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\Install.ps1 -ConfigPath .\config.yaml`。看到 `Workbench 1.1.22 is healthy` 后访问工作台，或运行 `Invoke-RestMethod http://127.0.0.1:8080/api/health` 核对版本和数据库状态。
5. 使用上面指定的初始管理员 NAS 账号登录。到「NAS 存储设置」填写系统账号密码，完成连接核对并保存；如页面提示重启，在安装目录执行 `docker compose restart web`。在模型设置中配置公司自己的百炼 API Key 和模型，进行连通性测试。

安装脚本将配置写入新建命名卷 `nas-design-workbench-state-v122-clean` 的 `/state/configuration/config.yaml`，并将数据库、加密密钥存入 `/state/data`。原始 YAML 只作为首次初始化输入。请保留安装目录供后续升级定位 Compose 文件。

在原目录用 `docker compose ps` 查看状态，`docker compose logs --tail 80 web` 查看启动日志，`docker compose stop web` 和 `docker compose start web` 用于停启。安装中断可用原配置重跑同一命令。遇到已有工作台容器、其他工作台数据卷或外部写入的内容，先核对已有部署和备份。安装器会保留已有数据。
