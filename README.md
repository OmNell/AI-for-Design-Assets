# 设计资产工作台

**v1.1.32 · 上传性能优化与稳定性修复 · 2026-12-23**　[全部文档](docs/README.md) · [版本日志](docs/CHANGELOG.md) · [GitHub 历史发布](https://github.com/OmNell/AI-for-Design-Assets/releases)

- [上传与续传](docs/上传模块性能优化报告.md)减少大批量上传时的等待，修复排队、临时目录恢复和主图预览问题。管理员可在[上传资源控制](deploy/README.md#上传资源控制)查看负载，调整分片、并行数和带宽。
- [AI 运营简报](docs/AI运营简报.md#按成员查看和推送)可按成员查看登录、检索、上传及审核记录。钉钉默认只发汇总。管理员核对接收范围后可开启「钉钉简报附带成员操作」，保存并重新生成简报。
- [文件在线预览](deploy/README.md#在线预览)覆盖项目文件夹、NAS 浏览和补充审核。图片与 PDF 可直接查看。Word、PPT 和 Excel 由内网 LibreOffice 转换为 PDF，需另行启用转换服务。

公司内网的设计资产管理系统。业务人员从浏览器上传项目，核对商品、套装和 AI 标签，经两级审核后发布到 NAS。工作台提供资产浏览、自然语言检索、下载、二创、项目变更、使用统计和维护恢复。数据库迁移头为 `0034_briefings`。

| 你现在要做什么 | 从哪里开始 |
|---|---|
| 学习和查阅操作手册 | 登录页或工作台顶栏「帮助」→「操作手册」或「视频教学」。在上传人卡片下载八个空文件夹的模板。见[手册与岗位索引](docs/岗位操作手册.md) |
| 整理文件和发起入库 | [文件夹示例与命名](docs/01-命名规范.md) · [上传、审核、补充和作废](docs/02-入库流程.md) |
| 操作业务页面 | [导航与角色](docs/V1.1-前端改造.md) · [智能检索](docs/04-检索方案.md) · [库内产品二创](docs/库内产品二创-试用与验收.md) |
| 安装、升级或恢复 | [Windows 和 Docker 手册](deploy/README.md) · [字段索引升级](docs/AI检索-字段索引升级.md) · [开关与影响](docs/WP01-WP14功能开关设计.md) |
| 对接接口或排查数据 | [技术架构](docs/03-技术架构.md) · [数据存储](docs/05-数据存储与向量关系.md) · [数据字典](docs/07-数据字典.md) · [接口清单](docs/08-接口清单.md) |
| 验收或接手开发 | [核对清单](docs/V1-规则覆盖矩阵.md) · [现场验收](docs/V1-验收报告.md) · [开发工作包](docs/06-Codex分阶段提示词.md) · [已知边界](docs/QUESTIONS.md) |

## 选择部署方式

从 [GitHub 发布页下载 v1.1.32](https://github.com/OmNell/AI-for-Design-Assets/releases/tag/v1.1.32) 的安装包与同名 `.sha256` 文件。v1.1.31 可直接升级到 v1.1.32，数据库仍为 `0034_briefings`，已有简报、机器人配置和独立帮助资料继续复用。

| 环境 | 安装文件 | 使用说明 |
|---|---|---|
| Windows x64 上的 Docker Desktop，Linux 容器 | `nas-design-workbench-v1.1.32-windows-docker-update.zip` | 含 linux/amd64 主应用镜像。[首次安装](deploy/windows-docker/INSTALL.md)用 `Install.ps1`。已有 v1.1.17 至 v1.1.31 实例按[升级说明](deploy/windows-docker/升级说明.txt)用 `Upgrade.ps1 -Action Apply`。Office 预览需按[第 7 节](deploy/windows-docker/INSTALL.md#7-可选启用-office-预览)从包内 `preview` 目录构建或导入转换镜像并启动。 |
| Windows 原生服务 | `nas-workbench-v1.1.32-windows.zip` | 需要 Python 3.12、NSSM 和依赖源。按[部署手册](deploy/README.md)选择原生安装或原生升级。 |

**操作手册 v1.1.29 · 2026-12-17**　已安装帮助资料的主机请用[独立更新包](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.29/nas-workbench-manual-v1.1.29.zip)和[校验文件](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.29/nas-workbench-manual-v1.1.29.zip.sha256)按说明[单独更新手册](deploy/README.md#单独更新操作手册)。新主机先[安装 v1.1.27 基础包](deploy/README.md#帮助资料一次安装)。视频、解说与章节保持原版。应用日常升级继续复用独立帮助目录或卷。

上传人从「帮助 → 操作手册 → 下载空文件夹模板」取模板。解压后改成真实的 `立项编号-企业名称-项目名称`。总册第 3–4 页有八个同级目录的示例。首次至少放一张单品或套装主图。排队和续传见第 7 页，项目下载见第 22 页。

按现有部署方式选一个应用包，核对 SHA-256，停写并备份数据库、配置、密钥及原安装目录。Docker 在数据卷副本上迁移，保留原卷和镜像。回退前先处理新版新增数据。原生服务回退也需要与旧程序匹配的数据库和密钥。不要让两个实例同时向同一套 NAS 业务区写入。

**升级索引**　原有综合向量继续使用。从旧版升级时，服务启动会执行尚未应用的迁移。升级不会自动付费补建全库字段向量。需要独立字段语义时，由管理员在「AI 设置 → 向量索引 → 独立字段向量」核对估算、构建、校验并启用。历史商品无需重新上传或识图。

## 从文件夹到检索结果

1. 在「企业对照表」按行业和企业维护树、简称及归属。业务访问开放时登录人员可查看，允许编辑时可保存。并发修改后应刷新核对。原管理入口仍有独立的权限要求。
2. 上传**一个项目根目录**，例如 `P2026-0012-青禾食品-中秋礼盒`。新目录使用半角 `-`，已存在的下划线格式仍可解析。历史无号项目使用 `H-青禾食品-中秋礼盒` 并填写实际年份。首批至少有一张非空单品或套装主图。向已有项目补充资料从补充流程进入。
3. 选择已中标、未中标、暂停项目或自研项目，四类上传格式相同。将过程稿放进项目根目录的 `中间过程文件`。预检后核对编号、企业和项目。服务器一次上传一个项目，等待时保留页面，到号自动开始。核对预描述、识别结果及 11 个标签，明确确认未知值与套装关系。新增和替换主图须有对应版本的成功视觉识别证据。
4. 提交冻结待审内容。初审和终审须由不同账号完成。发起人或提交人具备对应角色时可审核本人批次。审核决定和执行进度分开查看，终审通过后仍需完成文件、档案、综合向量及数据库发布。
5. 在「全部资产」区分 NAS 实时目录与工作台正式资产。点击文件旁的「预览」可打开受支持的图片与文档。项目详情可跨目录勾选下载，也能点「下载整个项目」获取当前正式文件 ZIP。NAS 文件浏览可多选文件打包。普通 NAS 文件不会自动获得商品身份。改稿、换图、移动、作废、恢复、物理删除等变更从项目发起，按操作类型申请和审核。
6. 「智能检索」默认快速匹配。切换 AI 搜索后可自动判断，或指定重点字段、值和“优先／必须”。商品按 90、70、50、30 分逐档展开。点击「展开详情」查看其余信息，点击分数核对证据、成员和限分原因。匹配度由[业务评分规则](docs/AI检索-评分规则.md)计算，不能解读为模型概率。低于 30 分不展示。

## 获取源码

```sh
git clone https://github.com/OmNell/AI-for-Design-Assets.git
cd AI-for-Design-Assets
```

已有副本在干净的 `main` 分支执行 `git pull --ff-only origin main`。复核本次发行的源代码可查看标签 `v1.1.32`。文档维护提交可以晚于发行标签。

## 开发环境

使用 Python 3.12、Node 22.12+ 的 22 系列或 24 LTS、npm 10+。SQLite 随 Python 提供。下列示例从仓库根目录运行，保留已存在的配置。**首次体验请使用空的开发目录**，先确认没有 `NASWB_CONFIG` 等环境变量将应用指向真实配置。

### Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "./backend[test]"
.\.venv\Scripts\python.exe -m pip install -r scripts/probe/requirements-dev.txt
if (-not (Test-Path config.yaml)) { Copy-Item backend/config.example.yaml config.yaml }
npm --prefix frontend ci
npm --prefix frontend run build
$env:NASWB_SERVER__HOST = "127.0.0.1"
.\.venv\Scripts\python.exe -m app
```

### macOS 和 Linux

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e './backend[test]'
.venv/bin/python -m pip install -r scripts/probe/requirements-dev.txt
test -e config.yaml || cp backend/config.example.yaml config.yaml
npm --prefix frontend ci
npm --prefix frontend run build
NASWB_SERVER__HOST=127.0.0.1 .venv/bin/python -m app
```

打开 <http://127.0.0.1:8080>，示例用户及开发密码见[开发模板](backend/config.example.yaml)的 `dev_users`。先登录各个演示用户创建本地身份，再用 `demo-admin` 给不同账号分配初审与终审角色。终审还需要模拟正式区写权限。健康接口 `GET /api/health` 应返回版本、运行模式和数据库可用状态。原生包版本可带 `v` 前缀。

开发时另开终端运行 `npm --prefix frontend run dev`。Vite 将 `/api` 代理到 `127.0.0.1:8080`，后端改端口时需核对代理。生产构建会刷新 `backend/app/static`。用后端地址验证正式静态资源和永久链接。

## 配置与持久化

| 配置 | 实际行为 |
|---|---|
| `NASWB_CONFIG` | 默认读取当前目录的 `config.yaml`。配置项按环境变量、YAML、程序默认值依次取值。嵌套用双下划线，例如 `NASWB_SERVER__PORT=8081`。相对数据路径以配置文件所在目录为准。 |
| `mode` 与 `ai.provider` | `dev` 用本地模拟 NAS，`auto` 下使用模拟模型。开发环境显式设为 `bailian` 也会真实计费。`prod` 使用要求签名的 SMB2/3 以及真实模型。生产登录核对共享访问权限，拒绝 Guest 和匿名会话。旧 DSM 配置仅兼容读取。 |
| `bootstrap_admin` 与 `feature_control` | 初次创建影子用户默认授予上传角色。精确匹配初始化管理员账号时追加管理角色，后续登录不重置角色。68 项运行开关的负责人须绑定本地用户 ID 和精确登录名并保持启用及管理员身份。 |
| `server` | 默认 8080 端口，工作台登录默认 8 小时。永久链接基址用固定域名。`share_permanent_links` 关闭时用当前站点复制链接，开启时优先使用配置地址。实际读取还须登录并通过开关及权限检查。HTTP 明文传输有口令和 Cookie 暴露风险，只允许受控内网访问。 |
| `nas` 与 `recovery` | 正式区、临时区、备份区分离，SMB 使用 TCP 445。登录会话与 NAS 空闲会话寿命不同。生产模板默认启用 `recovery.read_only`，限制 NAS 写操作和部分业务，不会冻结整个本地数据库。按部署手册核验后切换。 |
| `paths.data_dir` | 本地 `app.db` 通过 Alembic 升级，启用 WAL、外键和 5 秒忙等待。`secret.key` 与数据库及加密配置成套保管，禁止用新密钥覆盖旧密钥。普通用户 NAS 密码不入库。 |
| 日志与看板 | 默认在配置旁的 `logs/app.log` 每日轮转，保留 30 份归档。若配置位于 `configuration` 目录则取其父目录下的 `logs`。业务操作、文件访问、模型用量、检索意图分别记录，不能从一份文本日志推断所有行为。 |

如果修改模板或 YAML 后设置没有变化，请先检查服务使用的配置路径和环境变量，再核对管理页保存的系统参数和模型设置。覆盖顺序及范围见[运行时配置](docs/03-技术架构.md#121-配置文件改了运行值为什么没变)。

使用[生产模板](backend/config.production.example.yaml)前请阅读[部署和恢复](deploy/README.md)。真实 NAS 测试应使用隔离数据库、独立端口和明确的只读配置。不要把配置、密钥、工作目录、日志、企业档案或原图提交到 Git。

### Mac 本机连接真实 NAS

真实环境的登录和模型配置与开发演示分开。仅在获准的测试实例上使用独立配置、独立 `paths.data_dir` 和本机端口，例如 `127.0.0.1:8081`。确认 `mode: prod`、共享及工作目录正确，核验阶段保持 `recovery.read_only: true`。不要在测试副本与生产服务之间复用正在写入的 SQLite 文件。只读保护仍允许本地状态变化，使用模型仍可能产生费用。

下例中的 `~/workbench-test/config.yaml` 必须事先准备，且测试端口须空闲。先完成前端构建，再从仓库根目录启动。检查环境变量是否覆盖配置文件。

```sh
NASWB_CONFIG="$HOME/workbench-test/config.yaml" NASWB_SERVER__HOST=127.0.0.1 NASWB_SERVER__PORT=8081 NASWB_RECOVERY__READ_ONLY=true .venv/bin/python -m app
```

访问 <http://127.0.0.1:8081/api/health> 检查模式、版本和数据库，再用本人账号进行授权范围内的只读核对。健康接口不证明 SMB 权限或模型均可用。

### NAS 实时文件浏览

在「全部资产」选择 NAS 入口，核对当前账号可读目录及文件。可在不导入资产库的情况下查看目录、文件信息、预览与下载。它与项目及商品数据分开，不能从浏览器直接将普通文件当成已审核的商品。预览和下载各受开关及实际权限限制。测试一次授权查看和一次无权访问，检查[访问记录](docs/07-数据字典.md#access_logs)，区分小图、主动预览与同次下载的范围请求。

## 测试与构建

以下 `python` 指已激活虚拟环境的解释器。默认不访问真实 NAS 或百炼。

```sh
python -m pytest -q
npm --prefix frontend run check
```

默认回归使用模拟环境，排除需要现场 NAS 或百炼的用例。机器人通过模拟请求校验鉴权、群聊和个人投递、回执与防重复处理。真实机器人收件权限、Windows 主机与 Docker Desktop 实机安装、回退及现场 ACL 仍需现场验收。见[进度与验证记录](docs/PROGRESS.md)。

### 检索验收

[匿名题库](backend/tests/search_exam_v21.yaml)用于说明回归口径。将副本中的代号替换为目标隔离库的真实编号，保存在仓库外。已授权的测试账号通过脚本提示输入密码。真实模型会产生费用。

```sh
python scripts/run_exam.py --url http://127.0.0.1:8081 --user 验收账号 --exam 真实题库.yaml --mode both
```

查看[本版实测](docs/AI检索-V2.1验收.md)了解样本限制、对比方法和费用口径。人工检查同色异品、套装成员、场景与包装、快照翻页和权限变化。

### 内网真实 NAS 测试

[测试夹具](backend/tests/nas/conftest.py)会在专用共享的正式区、临时区创建和清理 `wp02-` 开头的随机子目录。必须使用隔离测试区域。测试账号 A 对正式区只读、临时区读写，B 对两个区域均须有写权限。

仅在测试进程设置 `NAS_TEST_HOST`、`NAS_TEST_SHARE`、`NAS_TEST_FORMAL`、`NAS_TEST_TEMP`、`NAS_TEST_BACKUP` 以及 `NAS_TEST_USER_A`、`NAS_TEST_PASSWORD_A`、`NAS_TEST_USER_B`、`NAS_TEST_PASSWORD_B`。通过受控环境注入口令，运行 `python -m pytest backend/tests/nas -m nas -q --tb=short`。结束后取消凭据变量并核对随机目录是否清理。禁止将测试路径指向正式资产。SMB 探针另见[现场手册](scripts/probe/README.md)。

### 真实百炼测试

[测试夹具](backend/tests/bailian/test_ai_manual.py)要求 `BAILIAN_TEST_API_KEY`、`BAILIAN_TEST_MODEL_VISION`、`BAILIAN_TEST_MODEL_TEXT`、`BAILIAN_TEST_MODEL_EMBED`。可选 `BAILIAN_TEST_BASE_URL`。全套还要求 `BAILIAN_TEST_IMAGES` 指向至少 10 张获准外发的 JPG、JPEG 或 PNG 主图。运行 `python -m pytest backend/tests/bailian -m bailian -q --tb=short`，人工核对结果。测试结束后取消进程凭据变量，不公开原图或带身份的记录。

## 使用看板

登录成员在业务开关允许时查看汇总和本人上传。管理员可查团队成员、具体文件、敏感事件和检索分析，导出日报。按北京时间查看日期，明细查询最多 90 天。总量排除系统账号及 `usage.excluded_usernames` 中的配置账号。

上传按实际接收校验完成的人员统计。同一批次同一路径同一内容只计一次。首次入库另按原上传人计。旧记录缺少批次、文件路径或精确时间时不编造明细。敏感操作只展示选定事件，影响级别、执行结果、下载授权和传送完成分别核对。AI 条件调整沿用检索意图，模型消耗按实际调用累计。

## 巡检与备份恢复

巡检与备份默认按北京时间 02:00 和 03:00 运行。管理员在运营管理查看任务和差异，在资产恢复入口核对备份与 NAS 档案。备份含恢复密钥，需限制下载和存储权限。恢复前先核对目标环境、目录、快照时间及密钥，按[数据恢复](deploy/README.md#数据恢复)在独立目录验证，再停写切换。

- 有可信备份时使用 [restore_backup.py](scripts/restore_backup.py) 验证并暂存。备份落后于 NAS 时对比差异，保留旧数据目录和配置以便回退。
- 无完整备份时使用 [rebuild_catalog.py](scripts/rebuild_catalog.py) 检查带发布凭据的正式档案。先看报告，再确认计划。普通文件、审核中批次、账号角色与完整审计历史不能仅靠正式档案重建。恢复后复查索引、缩略图和实际权限。

## Windows 发布与上线验收

使用干净的同一提交运行 [build_release.py](scripts/build_release.py)，再运行 [build_windows_docker.py](scripts/build_windows_docker.py)。以下命令用于构建 v1.1.32，要求本地有 `v1.1.31` 标签及上一版经过核验的 Docker 包。输出文件已存在时使用独立输出目录，勿覆盖正式介质。

```sh
python scripts/build_release.py --version v1.1.32
python scripts/build_windows_docker.py --base dist/nas-design-workbench-v1.1.31-windows-docker-update.zip --base-sha ef558c464c8a473ca3d76464cbd57e858cd2e6ef6707a953f7e2eca8b851bc18 --windows dist/nas-workbench-v1.1.32-windows.zip
```

发布时同步前后端、锁文件、脚本、镜像和目标卷名，检查数据库来源版本及回滚路径。Windows ZIP 清单、Docker 镜像标签和 Git 标签须指向同一源码。逐一核对发布附件的大小和 SHA-256，保留[验收与待办记录](docs/PROGRESS.md)。

**教学资料单独维护**　应用构建无需 `output`。仅当要重新制备教学资料时，才在有原版课堂、完整 PDF 和岗位分册 ZIP 的电脑运行 `python scripts/build_help.py --source output --out dist`。保留独立包及 SHA-256，避免把网页、视频和手册加入应用静态目录或 Docker 镜像。
