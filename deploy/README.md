# NAS 设计资产工作台 · Windows 内网部署和运维

**v1.1.31 · 2026-12-22**　[Windows Docker 部署](#windows-docker-离线部署) · [Windows 原生部署](#windows-原生服务部署前准备) · [Office 在线预览](#在线预览) · [升级与回滚](#软件升级和回滚)

[下载 v1.1.31 应用包和校验文件](https://github.com/OmNell/AI-for-Design-Assets/releases/tag/v1.1.31)。请选择与现有部署方式相同的包。升级前先暂停写入并备份数据、配置和密钥。[版本变更日志](../docs/CHANGELOG.md)

**从 v1.1.30 升级**　可直接使用 v1.1.31 对应应用包，数据库迁移头保持 `0034_briefings`。请沿用原配置、密钥和独立帮助资料。此版本不重复发布视频、手册和基础帮助包。

**升级后核对**　在「使用看板 → AI 运营简报」重新生成日报，展开成员查看登录、检索和上传记录。历史快照保持原样。「钉钉简报附带成员操作」默认关闭。管理员确认接收范围后按[简报说明](../docs/AI运营简报.md#按成员查看和推送)开启、重新生成并核对钉钉预览。

| 核对项 | Windows Docker Desktop | Windows 原生服务 |
|---|---|---|
| 使用条件 | Windows x64、本机 Linux 引擎、Docker Compose、Windows PowerShell 5.1+ | Windows x64、PowerShell 管理权限、Python 3.12、NSSM、依赖下载源 |
| 新装 / 升级 | 包根目录 `Install.ps1` / `Upgrade.ps1 -Action Apply` | `deploy/install.ps1` / `deploy/upgrade.ps1` |
| 运行配置 | 活动命名卷内 `/state/configuration/config.yaml` | 安装根下 `configuration/config.yaml` |
| SQLite 与密钥 | 活动卷内 `/state/data/app.db`、`/state/data/secret.key` | 安装根下 `data/app.db`、`data/secret.key` |
| 健康接口 | `/api/health` 版本 `1.1.31` | `/api/health` 版本按 `RELEASE.json` 返回 `v1.1.31` |
| 回退依据 | 前一套生效的 Compose 文件、镜像和数据卷 | 升级前数据库快照、匹配的配置、密钥及原发布目录 |

两种部署均使用生产模式和单实例写入。内网 HTTP、防火墙、SMB 签名、三区权限、功能开关及备份核验对两者都适用。服务健康并不表示业务权限、NAS 写入或百炼调用已验证。Windows 实机安装、升级、回退须按现场环境验收，见[验证记录](../docs/PROGRESS.md)。

## 在线预览

在项目文件夹或 NAS 工作目录中找到文件，点击「预览」。文件详情、永久链接、历史版本和补充审核也提供相应入口。可缩放图片，文档可在预览框内阅读或在新标签页打开。无内嵌 PDF 阅读器的浏览器可能下载预览件。NAS 内容变化时先确认提示，审核按冻结版本校验。

| 文件 | 查看条件 |
|---|---|
| PDF | 无需转换服务。正式库和 NAS 原始 PDF 需同时开启相应预览与下载功能 |
| JPG、JPEG、PNG、BMP、GIF、WebP、TIF、TIFF | 无需转换服务。新增图片格式生成静态 JPEG，多页或动图只取第一帧。资料图上限 48 MiB、2,400 万像素。主图和二创的原有格式要求不变 |
| DOC、DOCX、PPT、PPTX、XLS、XLSX、ODT、ODP、ODS、RTF | 内网 LibreOffice 按需生成 PDF。版式、字体和分页可能有差异。演示动画不播放，表格按打印版式展示 |

文档源文件与生成的 PDF 各限 50 MiB。加密、损坏、展开过大或超过 45 秒转换时限的文件可能无法预览。转换进入工作台计算队列，等待不计入转换时限。预览不会修改 NAS 文件。

- **Windows Docker** 主应用支持离线安装，包内 `preview` 目录提供构建文件。先安装或升级主应用，再按 [INSTALL.md 第 7 节](windows-docker/INSTALL.md#7-可选启用-office-预览) 构建或导入 `nas-workbench-office:1` 镜像并启动服务。首次构建需联网，离线主机可导入在其他电脑用同一包构建的镜像。运行时转换容器禁用网络，仅挂载通信卷 `nas-design-workbench-office-v1`，与数据库、帮助卷及 NAS 凭据隔离。
- **Windows 原生服务** 在主机安装含 Writer、Impress 和 Calc 的 LibreOffice 与中文字体。默认查找 `%ProgramFiles%\LibreOffice\program\soffice.com` 等位置。自定义安装时，将服务进程环境变量 `NASWB_SOFFICE` 设为可执行文件绝对路径，然后重启工作台。使用低权限服务账号，限制其临时目录访问与出网。原生方式由该账号运行转换进程，处理不受信任的文件时优先使用隔离容器。

从源码单独验证转换器时，在仓库根目录的 PowerShell 组装与发布包相同的临时构建目录。下列命令只构建转换镜像。

```powershell
$stage = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
Copy-Item -Recurse -LiteralPath .\deploy\windows-docker\preview -Destination $stage
Copy-Item -LiteralPath .\backend\app\services\office_converter.py -Destination $stage
docker compose -f (Join-Path $stage 'compose.yaml') build office
```

## 帮助资料一次安装

**已能看视频的主机直接[单独更新操作手册](#单独更新操作手册)。** 新主机先安装工作台，再安装一次基础帮助包 `nas-workbench-help-v1.1.27.zip`，最后应用手册更新包。Windows 原生服务和 Docker Desktop 共用这两份资料包。工作台从 v1.1.28 起提供帮助入口，资料未就绪时登录与业务照常运行。

1. 在工作台主机上核对独立 ZIP 的 SHA-256，完整解压到应用安装目录以外的本地目录。打开管理员 Windows PowerShell，进入解压目录。
2. 按当前部署方式选择下列一条命令。原生服务使用自定义根目录时，在命令末尾追加 `-Root 'D:\NASDesignWorkbench'`，替换为实际安装根目录。
3. 刷新登录页，在「帮助」打开「操作手册」，尝试阅读和下载 PDF。登录后从上传页面打开「视频教学」，核对是否从上传课开始播放，试搜「钉图」跳到对应片段。浏览器若限制自动出声，点「开启解说」。也可直达 `/help/`。
4. 保留两个资料包和摘要。日常升级只安装应用，保持帮助目录或卷不变。基础安装脚本重复执行时仅补齐同版缺件，拒绝覆盖已升级的手册。若安装后仍显示未就绪，检查卷名、目录位置与读取权限，再刷新页面。

```powershell
# Docker Desktop
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install-Help.ps1 -Target Docker

# Windows 原生服务
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install-Help.ps1 -Target Windows
```

**存放与隔离**　原生服务从安装根目录下的 `help` 读取，默认路径是 `%ProgramData%\NASDesignWorkbench\help`，与 `releases` 并列。Docker 单独使用 `nas-design-workbench-help` 卷，应用按只读方式挂载到 `/workbench-help`。该卷不在业务卷、业务库备份或镜像内。回退到 v1.1.27 时旧应用没有入口，资料可保留待下次升级沿用。在开发环境可用 `NASWB_HELP_DIR` 指向解压后的 `help` 目录。

登录前也允许查阅教学资料。只使用适合授权内网全员查看的样例，不把正式项目、NAS 目录、系统配置或内部日志设为资料目录。服务只开放包内明确列出的 16 个文件。

## 单独更新操作手册

[下载独立更新包](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.29/nas-workbench-manual-v1.1.29.zip) 和[同名校验文件](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.29/nas-workbench-manual-v1.1.29.zip.sha256)。只需更新图文时，保持应用和原帮助目录或卷可用。新主机需先用留存的基础包安装帮助资料。

`nas-workbench-manual-v1.1.29.zip` 更新帮助首页、完整手册、五份岗位分册和一张交接检查表。视频、封面、分课目录和解说沿用 v1.1.27。更新包依赖上面的基础帮助包。无需重建镜像或重启工作台。

在工作台主机的管理员 PowerShell 中进入下载目录。核对同名 `.zip.sha256` 来自可信发布渠道。校验失败时停止。把更新包解压到安装根以外的新目录。

```powershell
$zip = 'nas-workbench-manual-v1.1.29.zip'
$expected = ((Get-Content -LiteralPath "$zip.sha256" -Raw).Trim() -split '\s+')[0]
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash -ne $expected) { throw '手册包校验失败' }
Expand-Archive -LiteralPath $zip -DestinationPath '.\manual-v1.1.29' -ErrorAction Stop
Set-Location '.\manual-v1.1.29'
```

按部署方式只执行下面一条。原生服务安装根有变时追加 `-Root 'D:\NASDesignWorkbench'`，替换为实际路径。

```powershell
# Docker Desktop
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Update-Manual.ps1 -Target Docker

# Windows 原生服务
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Update-Manual.ps1 -Target Windows
```

- **检查结果**　刷新登录页或工作台顶栏的「帮助 → 操作手册」，也可访问 `/help/?view=manual`。确认手册 v1.1.29、视频 v1.1.27。试读上传分册中的四类项目和排队说明，下载业务分册，播放原视频。
- **下载模板**　在「上传人操作手册」卡片点击「下载空文件夹模板」。解压 `上传项目空文件夹模板-v1.1.29.zip`，确认项目目录内有八个空子文件夹，包括 `05 详情页` 和 `中间过程文件`。模板嵌在首页中，无需单独挂载或开通下载路由。
- **中断与异常**　脚本校验更新包和原资料，先将旧首页与七份 PDF 备份到帮助目录或原帮助卷中的 `.manual-v1.1.29.rollback.zip`，再逐文件替换，最后更新首页。该备份不通过 `/help/` 开放。进程中断后可重试同一命令。遇到缺失文件、未知内容或摘要异常时，核对基础包、更新包和备份。不要清空帮助卷或将 ZIP 直接覆盖到应用目录。
- **回退手册**　在同一解压目录，给刚才执行的更新命令追加 `-Action Rollback`。脚本恢复 v1.1.27 首页与 PDF，校验后清理回退包。此操作只涉及帮助资料。应用升级或回退也不会自动改变手册版本。

## Windows Docker 离线部署

Windows Docker Desktop 使用 Linux 容器（linux/amd64）。下载离线部署包及校验文件，用 `Get-FileHash -Algorithm SHA256` 核对 ZIP，再解压到新的固定目录。安装文件为 `nas-design-workbench-v1.1.31-windows-docker-update.zip`。

首次部署按包内 `INSTALL.md` 填写生产配置后运行 `.\Install.ps1`。模板默认 `recovery.read_only: true`，系统密码和 API Key 的密文字段须留空。登录后通过管理页配置凭据。完成唯一写入实例和历史资产核验后方可启用写入。安装时配置只复制一次，后续改动须作用于活动卷内的运行配置并重启。已有 v1.1.17（含送审热修版）至 v1.1.30 的工作台 Docker 实例使用下面的升级步骤，保留原安装目录和历次实际使用的升级目录。

在维护窗口暂停写入。按包内《升级说明.txt》先运行 `.\Upgrade.ps1 -Action Status` 记录当前镜像、运行状态及卷名，再执行 `.\Upgrade.ps1 -Action Apply`。脚本不传参数会默认执行升级。脚本从当前活动数据卷复制出新卷，再启动新版本检查并执行尚未应用的数据库迁移。请预留一份现有数据卷及新镜像的空间。升级沿用目标电脑的数据、配置和密钥。首次部署卷名为 `nas-design-workbench-state-v131-clean`，升级卷名为 `nas-design-workbench-state-v131-` 加随机编号。升级后的停启均使用当前升级目录的 `Upgrade.ps1 -Action Stop` 和 `Upgrade.ps1 -Action Start`，不要用新装的单份 `compose.yaml` 重建实例。

核对 `/api/health` 返回版本 `1.1.31`。按[在线预览](#在线预览)完成服务配置后，用普通成员账号分别打开 PDF、图片和多页 Office 文件。用原账号核对历史项目、批次、企业对照表和看板上传明细。选择库内同色的两类商品，先搜品类，再搜主色加品类。对比「AI 自动判断」和人工指定重点的结果，点击匹配度核对评分依据，检查仅同色的商品是否误排在目标品类前面。升级后可沿用综合向量，独立字段向量需手动构建和启用。

如需回退，在同一升级目录运行 `.\Upgrade.ps1 -Action Rollback`，服务将使用升级前的镜像和数据卷。升级后产生的写入留在新版卷中，恢复业务前应核对两套数据的差异。脚本只回退升级实例，不回退 NAS 文件或合并新增记录。请保留 `compose-*.yml` 覆盖文件、原始目录和历次升级目录。

## Windows 原生服务部署前准备

安装文件为 `nas-workbench-v1.1.31-windows.zip`。

- 一台公司管理的 64 位 Windows 主机，支持本机 ACL 的 SSD 数据盘，系统范围安装 Python 3.12。原生包自带已编译的前端，目标机无需 Node。公司断网时由 IT 在系统安装前准备批准的 Python 软件包镜像，并配置 pip 访问。
- 一份原生服务 ZIP 和通过独立可信渠道取得的 SHA-256。NSSM 从公司批准的软件源或 NSSM 官方发行渠道取得，使用经 IT 核准的 Windows x64 二进制。记录二进制的 SHA-256 及文件属性的 `ProductVersion`，安装脚本同时检查两项。安装命令从已验证的解压目录运行。
- 配置固定内网 DNS，例如 `nas-workbench.company.local` 指向 Windows 主机内网 IP。设置中的 `public_base_url` 必须使用实际域名和 `http://域名:8080`。服务主机换 IP 时改 DNS，原项目、商品和文件链接继续使用原域名及短 ID。
- 从另一台授权电脑通过该域名打开一条资产链接，验证登录后能回到资产、有权限的账号能访问、无权限的账号会被拒绝。验证通过后在运行配置中设置 `server.share_permanent_links: true` 并重启，工作台开始提供「复制内网链接」。本机测试可使用默认值 `false`。
- 准备公司批准的私有 IPv4 网段清单、独立的初始管理员 NAS 账号、系统账号和至少三名互相独立的测试账号。服务主机须能访问 NAS 的 TCP 445，NAS 须启用 SMB2/3 并支持签名。百炼使用 HTTPS。

**HTTP 风险确认**
工作台采用 HTTP。NAS 登录口令和工作台 Cookie 在局域网链路上可能被明文监听或劫持。IT 应隔离工作台网络，按客户端来源和网段限制 TCP 8080，检查现有防火墙策略、代理和公网映射，在授权与拒绝网段分别验证。禁止公网和访客网接入。原生安装器必须显式指定 `-AcceptHttpRisk`。Docker 包映射 8080，不会代为限制 Windows 入站来源。工作台到 NAS 使用要求签名的 SMB 会话，百炼连接继续使用 HTTPS。

## 群晖目录和权限

| 身份 | `/设计资产/` | `/工作台临时区/` | `/_工作台备份/` |
|---|---|---|---|
| 普通员工、初审 | 授权范围内只读 | 本人上传批次读写 | 无权限 |
| 终审 | 审批通过后按本人 NAS 权限写入 | 按授权范围读写 | 无权限 |
| 管理员个人账号 | 按个人 NAS ACL，管理角色本身不授予正式写权限 | 按 ACL 读取和清理终态批次 | 常规 SMB 无权限，工作台管理员可下载验证通过的归档 |
| `wb-system` | 只读巡检和灾难恢复 | 无权限 | 读写，保留历史备份 |

上述名称为默认路径。配置 `nas.work_root` 时，三区在同一工作根内派生，根路径不重叠。临时区和正式区要同共享、同卷，并核对跨区移动。让 NAS 管理员检查组成员、继承和实际有效权限。恢复 ZIP 含密钥，应限制备份区读取范围。缩略图与数据盘预留按实际图片数量、备份规模及 WP12 物理历史版本估算。

## 安装

下列安装脚本只适用于 Windows 原生服务。默认安装根为 `%ProgramData%\NASDesignWorkbench`，主机须空出 TCP 8080。

1. 将 ZIP 和校验值交给 IT。先用 `Get-FileHash -Algorithm SHA256` 比对批准值，再解压到受控暂存目录。
2. 在提升权限的 Windows PowerShell 中进入解压目录，填写经核验的实际值后执行安装命令。

   ```powershell
   .\deploy\install.ps1 -Package 'D:\Staging\nas-workbench-v1.1.31-windows.zip' -PackageSha256 '<批准的 SHA-256>' -Nssm 'D:\Staging\nssm.exe' -NssmSha256 '<批准的 NSSM SHA-256>' -NssmVersion '<文件属性 ProductVersion>' -AllowedCidrs @('10.42.10.0/24') -AcceptHttpRisk
   ```

   网段仅为命令示例。需要自选目录时传 `-Root 'D:\NASDesignWorkbench'`。已有目录或服务应走升级/恢复流程。
3. 按提示输入初始管理员 NAS 登录名、固定域名地址、群晖地址、共享名、系统账号、工作根目录和系统账号密码。工作根目录输入共享内相对路径，三个业务区自动派生。回车可保留原有共享顶层三区布局。密码使用隐藏输入，配置写入加密值。安装器初始化 SQLite 和密钥。服务以 LocalService 运行，使用发布目录自己的虚拟环境和后端工作目录，端口 8080，单进程，开机自启，异常退出自动重启。
4. 检查 `logs/service.stdout.log` 和 `logs/service.stderr.log`。NSSM 在启动和运行期间按约 10 MiB 轮换这两类日志，应用日志按天轮换。浏览器从授权网段访问固定域名。确认看到首页并验证 `/api/health` 的生产模式和数据库状态。
5. Windows 防火墙只创建一个工作台入站规则，适用 Domain 和 Private 配置文件，仅向填入的公司网段开放 TCP 8080。检查 GPO、默认入站策略及其他既有规则是否额外放行。不要使用 Any。

原生服务首次安装时，生产配置默认开启恢复只读模式。核对历史资产并确认同一 NAS 工作区只有本实例写入后，在安装根目录的 `configuration/config.yaml` 中将 `recovery.read_only` 设为 `false`。在管理员 PowerShell 中运行 `Restart-Service -Name NASDesignWorkbench`，复查健康状态后再开放上传或企业对照表编辑。

## 首次登录和日常运营

以下步骤适用于两种生产部署。使用真实账号做现场验证，涉及模型请求、测试写入或下载时先确认业务授权。

1. 初始管理员用 NAS 账号登录，在「管理」分配上传、初审、终审、管理员角色。符合角色的提交人可参与本人批次审核，同轮初审和终审须由不同账号执行。管理员身份不自动获得审批或正式区写入权限。
2. 登录成员在「工作区 → 企业对照表」按行业和企业两层树新增标准名、维护别名。保存会检查修订，删除保留历史引用。恢复只读或 `ops.company_map_edit` 暂停时无法编辑。上传前按[命名规范](../docs/01-命名规范.md)准备短横线分隔的新项目目录，核对[入库流程](../docs/02-入库流程.md)。
3. 管理员维护固定 11 个标签的填写说明和排序。品类、材质、主色、风格、节日场景、受众群体、使用场景、尺寸、工艺、物料名称、结构的字段身份固定。进入「设置」的 AI 设置页配置百炼接口、识图、文本和向量模型，检查三项连通性。模型调用可能计费。
4. 历史库启动后先核对综合向量和正式模型代次。新库先完成首次正式入库。需要独立字段语义时，在「AI 设置 → 向量索引 → 独立字段向量」估算用量和费用，设定每秒调用上限并确认构建。校验覆盖、模型、维度及失败数后启用。可回到综合向量，无需回退软件或重新识图。详见[字段索引手册](../docs/AI检索-字段索引升级.md)。
5. 登录成员可查看「使用看板」汇总和本人上传明细。团队成员、全部上传、敏感操作、检索分析及日报 CSV 导出限管理员。检查历史记录时区分旧数据只保留日期和新数据附带文件明细两种情况。`usage.excluded_usernames` 可从统计中排除专用测试账号，不应据此判断其操作没有审计记录。
6. 在「管理 → 运营管理」核对巡检和备份。默认北京时间 02:00 巡检、03:00 备份，升级后以已保存系统参数为准。发布后合并备份另由 `recovery.backup_on_publication` 控制，默认关闭。另核对恢复状态和对应功能开关。修复损坏档案需按流程提交并双审。管理员用本人 NAS 会话预览并确认可清理的终态临时批次或孤儿文件。

## 上线自检

从已安装版本运行 `scripts/preflight_check.py`。在安装目录读取 `installation.json` 的 `release` 找到发布目录，使用其中的 `.venv\Scripts\python.exe`。这组命令用于原生服务包。在实际发布目录使用尚不存在的报告路径。

```powershell
.\.venv\Scripts\python.exe .\scripts\preflight_check.py --config 'C:\ProgramData\NASDesignWorkbench\configuration\config.yaml' --package '<原生服务 ZIP>' --package-sha '<批准的 SHA-256>' --report 'D:\Staging\preflight.json'
```

现场执行时加 `--network` 检查 DNS、HTTP、SMB TCP 445、系统账号 SMB 认证和共享访问。生产配置同时使用 `--network --test-ai` 时会发送真实百炼测试请求。默认的本机校验不代表内网已通过。若要测同卷 rename，先由 NAS 管理员建立获批的 `_WP14验收` 开头的专用测试目录。同时加 `--network --write-probe` 及 `--employee`、`--final-reviewer`、`--temp-test-dir`、`--formal-test-dir`、`--backup-test-dir`，按提示输入测试身份密码。终审身份验证临时区移动到正式区。系统账号只可在授权备份测试目录写入，正式区禁止写入、临时区禁止访问的实际群晖权限由 IT 从有效 ACL 核对。NAS 容量、网络拒绝测试、设备隔离和既有永久链接须现场验收。逐项检查报告中的 `SKIP` 与 `MANUAL`。退出码为 0 只表示没有 `FAIL`。源码中的 WP00 双账号探测使用独立测试共享，不能代替真实跨区移动验证。

## NAS 存储设置

Windows 安装器配置 SMB 连接参数并指定初始管理员。公司内部署完成后，以管理员登录，在左侧系统导航打开「NAS 存储设置」。现有已绑定的三区直接显示在运行状态中。

1. 输入群晖私网 IPv4 或内网域名和一个普通 SMB 共享名。域名须通过内网 DNS 唯一解析为一个 RFC1918 IPv4。连接使用 TCP 445 和要求签名的 SMB 会话。
2. 输入当前管理员本人的 NAS 密码，测试 SMB 身份认证和共享访问。浏览授权目录，选择一个现有工作目录。也可输入共享内相对路径，例如 `部门/工作台`。NAS 管理员应提前建立其中的 `设计资产`、`工作台临时区`、`_工作台备份`，按上文权限表配置 ACL。浏览器中的目录选择只读取目录元数据。
3. 检查目录、影响和系统账号授权。普通员工和终审可分别使用经授权的实际测试账号检查。界面上的读写授权结果来自不写入数据的访问检查。实际继承 ACL、读写和清理效果请在已批准的隔离 NAS 目录现场验收。此前系统密码未变时可留空。换账号、地址或已固定的解析地址时重新输入系统账号密码。
4. 确认保存后，工作台显示「待重启」并暂停业务入口。原生服务在维护窗口以提升权限的 PowerShell 执行 `Restart-Service -Name NASDesignWorkbench`。Docker 首次安装可在原安装目录执行 `docker compose restart web`，已升级实例应在最新升级目录用 `Upgrade.ps1` 的 `Stop`、`Start` 动作。重启后重新登录并打开「NAS 存储设置 → 刷新状态」。复检通过后才启用新会话池。复检失败会恢复原 YAML 并显示「应用失败」。原生服务检查 `logs/service.stderr.log`，Docker 查看当前容器日志。
5. 已有资产、历史或批次记录时，根目录和共享变更必须走独立迁移。修改地址须验证原 NAS 的 SMB 身份及可用资产样本。上传、审核、入库、恢复、巡检或备份尚未结束时先结束工作，配置中心会列出冲突。

原生服务受管配置位于 `configuration/config.yaml`，其目录 ACL 仅允许管理员、系统和服务身份写入，安装根、应用程序及 NSSM 继续按原权限保护。旧版升级在停机和快照后将配置迁至受保护子目录，保留数据目录、密钥和旧配置备份。新版读取旧配置时忽略已退役的 DSM 字段，旧版回滚使用升级前的配置。安装根路径下原来的 `config.yaml` 是旧版布局。升级失败时回到原布局和原快照。

配置变更前的 YAML 副本位于本机 `data/nas-settings-previous.yaml`，由 `data/nas-settings-state.json` 记录校验值。外部编辑导致自动恢复无法确认时，由运维保持服务停止，核对副本与日志，再决定回退。恢复旧连接前须确认服务启用后没有在新根产生数据，或确认目标仍为同一套 NAS 资产和目录。旧的完整备份恢复流程也可获得运行时原配置。若按旧手工安装方式运行，配置文件所在目录须专用于工作台服务且可原子替换。

## 软件升级和回滚

V1.1.31 沿用 V1.1.30 的 `0034_briefings`。从 V1.1.30 升级无需新建表或重建索引。

V1.1.30 迁移至 `0034_briefings`，新增简报快照、逐目标回执和访问时间索引。保留旧项目、原向量与独立帮助卷。V1.1.29 迁移至 `0033_project_categories`，保留旧分类并允许暂停项目和自研项目。V1.1.27 与 V1.1.28 的 Alembic 目标为 `0032_search_fields`，保留全部综合向量和已审核字段。已发布的 V1.1.24 到 V1.1.26 使用 `0031_usage_upload_details`，V1.1.20 到 V1.1.23 使用 `0030_usage_dashboard`。从 V1.1.19 升级时，在 `0029_product_remix` 上自动执行新增迁移。从 V1.1.18 或 12 月 7 日的送审热修升级时，由 `0028_action_receipts` 开始。从 V1.1.17 升级时，由 `0027_company_map_retirement` 开始。从 V1.1.16 升级时，按顺序执行以下迁移。

- `0026_todo_acknowledgements` 保存每个账号已确认的提醒。
- `0027_company_map_retirement` 增加企业和行业的删除标记。现有条目升级后仍可选择，历史项目和审核记录保留原归属。成员从对照表删除条目时，NAS 目录和原编号会保留。
- `0028_action_receipts` 登记正在处理的业务请求，为操作日志的对象查询和任务类型查询增加索引。
- `0029_product_remix` 新增二创会话、操作回执、消息、方案确认和生成记录五张表。原账号、资产、审核记录与 NAS 文件继续沿用。
- `0030_usage_dashboard` 新增统计覆盖、每日活跃、上传、搜索与首次入库五张表。首次迁移时记录采集起点。默认按北京时间统计，迁移前的日期显示「未采集」。
- `0031_usage_upload_details` 保留上传完成时刻、批次号、项目文件夹名与文件相对路径，并为按账号查上传及按时间查日志增加索引。升级时会在本地数据库核对历史批次清单，文件键、内容指纹和大小一致时补齐文件信息。旧记录只保留上传日期，无法核实的文件仍计入原统计。
- `0032_search_fields` 新增字段代次、向量内容、商品映射和搜索修订号，自动创建缓存失效触发器。Windows 原生和 Docker 都通过 Alembic 升级 SQLite。升级后可立即沿用综合向量，无需重新上传、识图或补录资料。管理员在向量索引管理中核对估算与限速，明确建立候选并通过完整性校验后启用。切换综合模型时先沿用新模型的综合向量，字段索引按新模型重新估算、构建和启用。回退检索可选择「回到综合向量」。

**升级检查** Windows Docker 禁止同版本覆盖。请保留原数据卷、镜像和历次部署目录。先用隔离副本验证升级、备份恢复和回退。

核对 `/api/health` 与新包的版本一致。用测试批次提交审核，刷新后核对送审单号，并在运营管理的操作日志中按单号查找结果。再到「工作区 → 企业对照表」检查原有行业、企业、别名及编号。从 V1.1.11 或更高版本升级可沿用原功能开关配置。从 V1.1.10 升级还需绑定开关负责人。公司已确认的节假日和调班日期可按「审核工作日历」配置。

从正式 V1.1.18 升级时，WP10 的「库内产品二创」默认关闭。需要开放时，由绑定负责人在「管理 → 功能开关」单独启用，并检查正式资产浏览及预览已开启。参考图外发由部署配置 `remix.allow_images` 单独控制，默认关闭。已启用过二创的内部试用库会沿用其保存的开关状态。若将这类实例用作隐藏发布，负责人应先关闭二创并用普通账号复核。[二创使用和模型环境](../docs/库内产品二创-试用与验收.md)

从 V1.1.9 等更早版本升级时，迁移会先补齐项目和企业的外键，再升级到当前版本。在停止旧服务并制作升级前快照后执行升级。失效的本地企业引用会置空，原档案编号会保留以供恢复核验。回退时使用升级前的应用和与其对应的数据库快照。

### 原生服务升级与回滚

1. 使用新的已验证解压目录运行 `deploy/upgrade.ps1 -Package <路径> -PackageSha256 <批准值>`。确认管理的安装状态和当前版本。
2. 在维护窗口通知业务暂停访问，确认没有额外放行 8080 的防火墙规则、GPO 或代理。脚本准备新虚拟环境，停止旧服务、核验进程退出并暂停托管防火墙规则，生成与恢复工具兼容的升级前快照，再迁移数据库和切换 NSSM 路径。回环检查成功后恢复原来的托管规则状态。旧版本保存在 `releases/`。核对 `logs/upgrades.log`、原数据和链接。
3. 健康检查失败时脚本尝试恢复旧应用、数据库、配置和密钥，失败升级数据另存在受限备份目录。核对是否有新业务写入，再决定手动回退。手动介入前停止工作台并确认进程退出，验证 `backups/pre-upgrade-*.zip`，由 IT 使用原发布虚拟环境执行 `deploy/ops.py rollback --root <安装目录> --package <快照> --service-stopped` 恢复，再通过 `common.ps1` 的服务切换函数加载旧版本。用 `icacls` 核验 LocalService 的密钥权限，并同步 `installation.json` 到旧版本。回滚必须使用与旧应用兼容的升级前数据库。
4. `0011–0020` 的老库迁移先在隔离副本执行。由开发环境或手工服务迁入时，先按照下节备份恢复步骤放入受管安装，核对配置、状态和 ACL，由 IT 决定切换窗口。

默认卸载只处理托管服务、应用和自己的防火墙规则。运行 `deploy/uninstall.ps1` 时会要求确认。保留数据、配置、密钥、日志、备份和 NAS 文件。若需要彻底清理本机数据，由 IT 另行确认及保留可恢复备份。

## 功能开关上线与恢复

在受保护的活动配置中同时填写 `feature_control.user_id` 和 `feature_control.username`。两项取自同一个已登记、启用、具备 `admin` 角色的非系统账号。ID 为正整数，登录名精确匹配。姓名、初始管理员身份和角色表不能替代负责人绑定。重启后由此账号进入「管理 → 功能开关」核对身份。只填一项会导致配置校验失败。

首次没有开关记录时，`catalog.remix` 默认关闭，其余项默认开启。升级沿用已保存状态。暂停普通登录仍允许绑定负责人经正常认证进入管理。原有设置损坏时，可控项处于暂停状态，负责人核对后按需重新启用。见[功能开关和依赖](../docs/WP01-WP14功能开关设计.md)。

暂存备份时检查 `restore-report.json` 的 `feature_controls`，核对绑定身份、可读的当前修订、暂存修订及逐项差异。由负责人在隔离环境复核后再切换。原库不可读时按运维记录核对。退回不支持开关的旧版本前要核实暂停项，避免意外重新开放。

## 审核工作日历

在运行的 `config.yaml` 的 `review.calendar_overrides` 中录入公司已确认的排班例外。工作台按北京时间计算审核期限，标为 `holiday` 的日期跳过，标为 `workday` 的日期计入工作日。未登记的日期按周一至周五计算。重启服务后，待审批次按新日历计算超期提醒。以下日期用于说明配置格式。

```yaml
review:
  calendar_overrides:
    "2027-01-01": holiday
    "2027-01-09": workday
```

## 数据恢复

本节的 Python 和 PowerShell 示例按原生服务发布目录编写。Docker 实例如只需回到升级前状态，请使用本次升级包的 `Rollback`。数据库灾难恢复需在隔离环境使用对应版本恢复工具，不能将原生部署脚本直接指向活动 Docker 卷。

### 先核验再恢复

在管理员的「资产恢复与索引管理」中先选择「检测资产状态」，核对本地项目、商品、文件、最近备份和 NAS 状态。只读探测和历史报告不要求执行恢复。可用操作受 `recovery.scan`、`recovery.stage`、`recovery.apply` 分别控制。

- 有有效备份时优先「核验并暂存数据库备份」。暂存结果在隔离目录，不会自动覆盖正在使用的数据库。核对撤销会话数、备份与迁移后的版本、资产清单、密钥、开关及差异报告，再决定停机切换。
- 备份过早或档案缺失时使用「扫描 NAS 已入库资产」，逐项处理冲突与待确认项目。只有执行获准的档案恢复计划才会写入目标数据库，并按需补齐派生数据。计划、档案、凭据和向量条件仍须通过校验。
- 恢复后再次扫描并确认正式资产一致。恢复只读模式下不写 NAS 备份区。生产库没有已发布资产或尚未核验一致时，备份也可能被拦截，应先按界面原因处理。备份保护与 `ops.backup_*` 各项开关分别生效。
- 仅需暂停独立字段检索时先使用「回到综合向量」。不要为此覆盖数据库。恢复完整备份后核对综合模型、启用的字段代次及覆盖情况。仅由 NAS 档案重建时，不应假设存在此前的字段缓存和任务历史。

### 场景 A · 存在数据库备份包

先从安装版本的目录运行下列命令。候选列表中的清单验证只检查 ZIP 结构和备份格式。选择最近的候选后，恢复工具会逐个核对文件 SHA-256、SQLite 完整性与外键、资产身份清单以及密文与密钥。候选损坏时可以重新选择较早的备份。

```powershell
.\.venv\Scripts\python.exe .\scripts\restore_backup.py --list-nas --config '<目标配置.yaml>'
.\.venv\Scripts\python.exe .\scripts\restore_backup.py --nas-backup '<列表中的备份名>' --config '<目标配置.yaml>' --target '<尚不存在的新目录>' --service-stopped --compare-nas
```

已有本地 ZIP 时用文件路径替换 `--nas-backup '<备份名>'`。工具在新目录中迁移数据库、废止原登录会话，并保存 `source-config.yaml`、可启动的 `config.yaml` 和 `restore-report.json`。目标配置提供新环境的监听地址、域名和 NAS 路径。隔离配置启用 `recovery.read_only`。用回环地址和独立端口启动验证实例，核对人员与角色、审核历史、原链接、两种搜索和预览下载。查看 `nas-difference.json`，在隔离恢复库补齐晚于备份的已发布档案，处理计划中的冲突。只能从保护的本机目录启动恢复实例。

恢复工具需停服确认，暂存目标应与运行数据路径完全独立。暂存成功但 `--compare-nas` 失败时退出码为 2，先保留恢复目录并检查 NAS 权限。若需重新比较或按计划补齐，以下示例均指向含 `app.db` 的隔离数据目录，报告文件名不可重复。先核准差异及冲突，备份隔离库并停止目标服务后再运行第二条，补建向量可能计费。

```powershell
.\.venv\Scripts\python.exe .\scripts\rebuild_catalog.py --config '<目标配置.yaml>' --compare-data '<隔离目录>\data' --report '<新差异计划.json>'
.\.venv\Scripts\python.exe .\scripts\rebuild_catalog.py --config '<目标配置.yaml>' --compare-data '<隔离目录>\data' --apply-plan '<已核准的差异计划.json>' --service-stopped --report '<新应用报告.json>'
```

### 场景 B · SQLite 和全部备份丢失

先以系统账号只读扫描，输出新报告。省略目标目录时仅生成计划。

```powershell
.\.venv\Scripts\python.exe .\scripts\rebuild_catalog.py --config '<config.yaml>' --report '<新的计划.json>'
```

有匹配的发布凭据、唯一最新版本和完整 SHA-256 才自动选中。新版在双审、档案、文件及正式向量通过后，先用本轮终审会话写入并读回恢复凭据，再提交 SQLite 的可见状态。SQLite 完好时，若提交中断，由本轮终审继续原批次。SQLite 和全部备份损毁时，可用已落盘凭据重建，再通过向量门禁。旧版本曾经发布但缺少凭据时，SQLite 尚存可在巡检后发起档案双审修复。SQLite 和备份均已损毁的旧档案仍需独立证据。人工选项 `--selection` 使用按项目编号索引的 JSON，各条含计划报告中的 `path`、`manifest_sha256` 与独立证明发布已完成的 `basis`。有两个冲突版本时请保留双方证据。凭据可信度依赖正式档案 ACL 和现场对未经工作台改动的审计。

加 `--target <尚不存在的隔离目录>` 重建原始项目、商品、文件、关系、标签、历史和链接。原始 NAS 正式区全程只读。显式加 `--rebuild-derived` 可生成缩略图并使用当前配置的模型走正式向量门禁。生产配置会调用真实百炼，使用前完成授权。派生失败的项目保持隐藏。处理后可用同样的来源与批准清单执行 `--resume-derived <原隔离目录>` 补跑。密钥也遗失时可加 `--prompt-system-password` 临时输入只读系统身份。数据库没有可证明的原会话、用户角色、审核记录、日志与调度历史时，报告列出缺失项。正式启用前由 IT 独立核准角色和启动配置。

### Windows 托管服务恢复切换

1. 在维护窗口停止原业务实例、隔离验证实例和目标 Windows 服务。加载目标版本的 `deploy/common.ps1`，使用 `Stop-Workbench <目标发布目录>` 核验目标服务、进程和端口已退出。记录现有防火墙规则状态，停用对客户端的工作台入站规则。
2. 在安装根的受保护 `backups` 下保留原 `data` 整个目录和原 `configuration/config.yaml`，包括 SQLite 的 WAL/SHM、密钥和 NAS 配置状态。原库可用时，还可先运行 `deploy/ops.py snapshot --root <安装根> --package <新的本机快照.zip> --service-stopped`。把隔离库的 `data` 复制到空的安装根 `data`，再把隔离配置复制到 `configuration/config.yaml`。设置 `paths.data_dir: ../data`，核对实际内网域名和端口 8080，保持 `recovery.read_only: true`。
3. 对安装根运行 `Protect-Directories`，用 `icacls` 核验数据、配置和密钥 ACL，并按安装流程为 LocalService 授权密钥。用当前发布的 `deploy/ops.py migrate --root <安装根>` 核验配置、密钥及数据库。启动服务后运行 `Test-Workbench <安装根> <目标发布目录>`，再用授权账号复核资产权限、链接和检索。确认同一套 NAS 正式资产只留一个写入实例后，才设置 `recovery.read_only: false`、重启并恢复原入站规则。
4. 开放业务写入前如验证失败，重新停机并把尝试切换的 `data` 和配置另存到受保护目录，再成对恢复原数据目录、原配置及原密钥。核验 LocalService ACL 和健康检查后按原规则恢复服务。已开放写入时，先停止写入并核对切换后的变更，再决定如何回滚。

## 常见问题及签署项

| 情况 | 检查位置 |
|---|---|
| 服务启动或停机失败 | NSSM 路径、应用错误日志、8080 监听进程及 LocalService 的数据目录 ACL |
| SMB 登录失败 | NAS TCP 445、SMB2/3、签名策略、账号状态和共享访问权限 |
| NAS 会话超时或上传慢 | 重新登录后按原设备流程恢复，检查固定分片大小、SMB ACL、共享路径和带宽 |
| 百炼失败 | 模型名、HTTPS、密钥状态、维度及并发。核对任务中心原因 |
| 旧链接打不开 | DNS 后缀、固定域名、源路径、角色与 NAS ACL，以及恢复报告中的冲突或隐藏状态 |
| 回滚失败 | 先停止服务，保留失败目录，核对升级前快照及其应用版本再恢复 |

签署人填写 Windows 安装、首次登录、开机自启、失败重启、升级回滚、卸载留存、授权网段及拒绝网段、实际 SMB ACL、同卷移动、百炼模型和维度、两类恢复、真实性能与 HTTP 风险确认。每项记录时间、环境、账号角色、证据和阻断项。现场上线的批准与软件发布分开记录。若缺少实机结果请标为待验，保留阻断项及回退措施。
