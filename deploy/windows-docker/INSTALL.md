# Windows Docker 首次部署 v1.1.32

第 1 至 6 节用于首次安装，第 7 节适用于首次安装和升级后的 Office 预览。已有工作台容器或历史数据卷时，请先核实来源。使用工作台 Windows Docker 包安装的 v1.1.17 至 v1.1.31 实例请阅读同包《升级说明.txt》，运行 `Upgrade.ps1`。迁移其他部署方式时先制定备份恢复方案，勿用首次安装程序接管旧卷。

在「管理 → 运营管理 → 系统参数 → 上传资源控制」查看队列和资源使用情况。新装默认每片 16 MiB、并行 2 个文件，默认不限速，自动调节默认关闭。升级保留已保存的参数，旧批次沿用创建时的分片大小和并行上限。

## 1. 主机与网络准备

- Windows x64，Windows PowerShell 5.1 或以上，Docker Desktop 正在运行且使用本机 Linux 容器。检查 `docker context show`、`docker info --format '{{.OSType}}'` 和 `docker compose version`。安装程序只接受本机命名管道端点及 Linux 引擎。
- 离线包提供 `nas-design-workbench:1.1.32` 镜像，平台为 `linux/amd64`。安装无需在线拉取镜像。生产登录仍需要能从容器访问内网 DNS、NAS 和 SMB TCP 445。使用 AI 时还需要通过 HTTPS 访问已配置的百炼接口。使用钉钉企业内部应用机器人时才需要从容器通过 HTTPS 访问 `api.dingtalk.com`。
- Compose 发布主机 TCP 8080。请在部署前按授权内网网段设置入站访问策略并验证，Docker 安装脚本不负责配置 Windows 防火墙。内网 HTTP 会明文传输登录信息和 Cookie，避免公网、访客网络或未授权代理转发。
- 在同一共享中准备三个不重叠的业务区。正式区和临时区应同卷，核对实际跨区移动权限。员工按授权读取正式区、写入临时区。终审须能按流程写入正式区。独立系统账号只读正式区、读写备份区，禁止访问临时区。

## 2. 核验安装包与配置

对照发布页和 .sha256 文件核对 ZIP 摘要，完整解压到本机固定路径。命令中的磁盘和目录为示例，建议路径不含逗号。请保留安装目录，后续升级要读取原 Compose 文件。

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath 'D:\Staging\nas-design-workbench-v1.1.32-windows-docker-update.zip'
```

首次在解压目录运行 `Copy-Item .\config.production.example.yaml .\config.yaml`，用 UTF-8 编辑副本。核对以下字段。

| 字段 | 填写要求 |
|---|---|
| `mode`、`bootstrap_admin` | 保持 `prod`，填写初始管理员本人的完整 NAS 登录名，不使用开发账号。 |
| `server.port`、`server.public_base_url` | 端口 8080，使用公司内网固定域名，如 `http://workbench.example.internal:8080`。不填 IP 或业务路径。 |
| `nas.host`、`nas.share`、`nas.system_user` | 替换模板地址，填写真实 NAS、共享名、系统账号。初始管理员与系统账号须分开。 |
| `nas.root_path`、`nas.temp_path`、`nas.backup_path` | 默认分别为 `/设计资产`、`/工作台临时区`、`/_工作台备份`。若配置 `nas.work_root`，上述三区须与该工作目录派生路径一致。 |
| `nas.system_password_enc`、`ai.api_key_enc` | 首次安装保持空字符串，启动后从管理界面录入。不要在 YAML 填写明文或复制其他实例的密文。 |
| `recovery.read_only` | 模板默认为 `true`。确认没有要恢复的旧数据、已核对备份且同一 NAS 工作区只有该实例写入后，才可在初始化前改为 `false`。若先以只读模式验收，后续须改活动卷内的运行配置并重启。 |

## 3. 安装与核验

在解压目录执行以下命令。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install.ps1 -ConfigPath .\config.yaml
docker compose ps
Invoke-RestMethod http://127.0.0.1:8080/api/health
```

看到 `Workbench 1.1.32 is healthy` 后核对健康接口版本、`mode=prod` 及 `database_available=true`。健康检查不能证明 NAS 权限和百炼模型已可用。

1. 用初始管理员 NAS 账号登录「NAS 存储设置」，填写系统账号密码，核对连接与目录后保存。出现「待重启」时在首次安装目录执行 `docker compose restart web`，重新登录并确认应用成功。
2. 进入「设置」的 AI 设置页，配置百炼密钥、视觉、文本和向量模型。按授权做连接测试，真实请求可能计费。新库先完成正式入库，再按需构建字段索引。
3. 分配上传、初审和终审角色，确认同一轮两级审核由不同账号执行。管理功能开关时，在运行配置同时绑定已有管理员的 `feature_control.user_id` 和精确 `feature_control.username`，重启并核验。
4. 放开业务写入前检查历史项目、账号权限、企业对照表和备份。以普通账号和管理员分别核对看板可见范围。从授权与拒绝网段各核对一次实际访问结果。

## 4. 核对 AI 运营简报

管理员从「使用看板 → AI 运营简报」进入。AI 总结、定时计划、规则告警和钉钉推送默认关闭。恢复只读环境暂停生成与投递。允许写入后，选择有统计记录的日期，生成一份日报，核对数据与「钉钉预览」。新库尚无可用数据时会标明采集范围。

- 在「简报设置」选择统计模块与计划，定时任务按北京时间执行。AI 总结沿用工作台的百炼文本模型，模型不可用时保留本地汇总。
- 勾选「人员活跃」「检索」「上传与文件」后生成日报，展开「成员操作」查看登录时间、检索词及上传项目与文件示例。成员记录由本机整理，简报模型只接收汇总指标。
- 「钉钉简报附带成员操作」默认关闭。开启后，所有勾选「简报」的目标都可能收到成员姓名和操作示例。先核对接收范围，保存后重新生成简报并检查预览。旧报告内容不变。
- 尚未申请机器人时保留钉钉关闭即可。获准接入后，请通过可信内网的 HTTPS 管理入口填写 Client ID、Client Secret、Robot Code，添加群聊 openConversationId 或企业成员 userId。保存后先「验证应用凭据」。向授权目标点击并确认「发送测试」会实际发出消息，即使推送开关仍关闭。
- 启用钉钉后，自动推送定时简报和规则告警分别控制。开启「自动记录告警」且接收人勾选「告警」时会自动发送告警。首次开启前请核对接收范围。只需站内告警时，取消全部接收人的「告警」选项。

## 5. 单独安装帮助资料

工作台应用包不含教学视频和手册。安装脚本自动创建或复用独立的本地命名卷 `nas-design-workbench-help`。应用在 `/workbench-help` 只读挂载该卷，资料尚未安装时也能启动和登录。后续应用升级或回退保留该卷，无需重复安装资料。

首次提供培训内容时，先核对独立基础帮助包 `nas-workbench-help-v1.1.27.zip` 的摘要，完整解压，在帮助包目录打开 PowerShell 运行以下命令。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install-Help.ps1 -Target Docker
```

在登录页和登录后的顶栏分别打开「帮助」。检查手册能打开，教学视频可播放、选课和拖动进度。登录前也能查看资料，请只使用适合内网全员阅读的内容。另存帮助包供新主机恢复。业务数据卷和备份不包含本卷中的资料。若卷归属校验失败，先检查卷的来源，不要改标签或删除卷。

**图文手册更新**　已有完整基础帮助资料时，校验并解压独立的 nas-workbench-manual-v1.1.29.zip。在该包目录依照 README.txt 运行以下命令。它只更新帮助首页和七份 PDF，保留原视频。刷新「帮助 → 操作手册」，核对版本和上传人空模板。需要回退手册时在同一条命令末尾追加 -Action Rollback。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Update-Manual.ps1 -Target Docker
```

## 6. 数据与日常维护

首次安装使用命名卷 `nas-design-workbench-state-v132-clean`。服务通过 `NASWB_CONFIG` 读取 `/state/configuration/config.yaml`。SQLite 和密钥在 `/state/data`。解压目录下的 YAML 仅作初始化输入，修改它、重复安装或仅重启容器不会重写卷内配置。

手工调整运行配置前先备份并停服，确认当前活动卷，在受保护的管理环境中只修改所需配置，保留原有密文、路径和文件权限。配置目录、数据和密钥须配套保存。操作完成后启动并重新核验健康、权限和业务状态。不要把卷内容、配置或导出备份上传到代码仓库。

首次部署且未升级时在本目录使用 `docker compose logs --tail 80 web`、`docker compose stop web` 和 `docker compose start web`。升级后请改用最新升级目录的 `Upgrade.ps1` 管理实例，保留历次生效的覆盖文件。

首次安装中断时，保留日志、原路径与配置，确认是本安装程序创建的同版卷后按原命令重试。若提示已有工作台、旧数据、不匹配卷或不同配置，先核对现有容器、卷和备份。不要通过删除卷、改标签或清空数据来跳过保护。

## 7. 可选启用 Office 预览

先按安装或升级说明完成 v1.1.32 主应用部署。脚本自动创建并校验独立通信卷 `nas-design-workbench-office-v1`，Web 服务只读挂载到 `/run/preview`。如发现同名卷的来源或用途不符，脚本会停止，请先核实卷归属。PDF 与图片不依赖转换服务。

在**新版部署包解压根目录**打开 Windows PowerShell。首次构建需要访问 Debian 镜像和软件仓库。

```powershell
docker compose -f .\preview\compose.yaml build office
docker compose -f .\preview\compose.yaml up -d --no-build --pull never office
docker compose -f .\preview\compose.yaml ps
```

服务器离线时，在可联网的 Linux 容器环境使用同一包执行第一条构建命令，再执行 `docker image save -o nas-workbench-office-v1.tar nas-workbench-office:1`。将生成的 TAR 安全传到服务器，执行 `docker image load -i .\nas-workbench-office-v1.tar`，然后执行上面的第二、三条命令。

待服务健康后，用普通成员账号进入项目文件夹，分别预览一份中文 Word、一份多页 PPT 和一份 PDF。若仅 Office 不可用，检查转换容器状态、通信卷名称和 Web 容器的 `NASWB_OFFICE_SOCKET=/run/preview/office.sock`。容器运行时禁用网络，仅接收文件内容及扩展名，不需要挂载 NAS 或工作台数据卷。相同协议版本可复用原服务，建议定期重建镜像以更新 LibreOffice。要单独暂停转换，执行 `docker compose -f .\preview\compose.yaml stop office`。
