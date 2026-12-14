# NAS 设计资产工作台

公司内网设计资产工作台。当前源码版本为 **V1.1.26**，涵盖 WP00–WP14。业务流程从项目文件夹预检和分片上传开始，经主图预描述、AI 打标、人工核对和两级审核，完成正式入库后可浏览、检索与下载。

V1.1.26 将 AI 搜索结果分为直接匹配、含匹配单品的套装和相关设计。支持只查单品、排除套装和按同一成员的属性核验套装。[变更日志](docs/CHANGELOG.md#v1126--2026-12-14) · [部署手册](deploy/README.md)

[v1.1.26 发布页](https://github.com/OmNell/AI-for-Design-Assets/releases/tag/v1.1.26)

- [Windows 原生服务包](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.26/nas-workbench-v1.1.26-windows.zip) · [SHA-256 校验文件](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.26/nas-workbench-v1.1.26-windows.zip.sha256)
- [Windows Docker 离线部署包](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.26/nas-design-workbench-v1.1.26-windows-docker-update.zip) · [SHA-256 校验文件](https://github.com/OmNell/AI-for-Design-Assets/releases/download/v1.1.26/nas-design-workbench-v1.1.26-windows-docker-update.zip.sha256)

「库内产品二创」新安装时默认关闭。需要启用时，由绑定的开关负责人在「管理 → 功能开关 → WP10」开启。业务人员可选择已入库图片，与模型讨论设计方向，确认方案后生成提示词，导出原图与提示词。将参考图发送给视觉模型另由 `remix.allow_images` 控制，默认关闭。[试用说明与业务验收步骤](docs/库内产品二创-试用与验收.md)

工作台提供 WP01–WP14 共 68 项独立功能开关。负责人可在「管理 → 功能开关」预览启停影响、保存原因并查阅变更历史。

## 获取源码

在新电脑上克隆仓库，默认检出 GitHub 的 `main` 分支：

```sh
git clone https://github.com/OmNell/AI-for-Design-Assets.git
cd AI-for-Design-Assets
```

已有副本可切换到 `main` 后执行 `git pull --ff-only origin main`。需要检出固定版本时使用标签 `v1.1.26`。前后端版本可分别在 `backend/pyproject.toml` 和 `frontend/package.json` 中核对。

## 开发环境

- Python 3.12。
- Node.js **22.12 或以上的 22 LTS**（也可使用符合依赖要求的较新 LTS），npm 10 或以上。Vitest 5 要求 Node 22.12+，架构文档原先的 Node 20 已记入 `docs/QUESTIONS.md`。
- SQLite 随 Python 提供，无需额外安装数据库或外部服务。
- 公司内网真实 NAS 不影响骨架启动及默认测试。

从仓库根目录执行。Windows PowerShell：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "./backend[test]"
.\.venv\Scripts\python.exe -m pip install -r scripts/probe/requirements-dev.txt
Copy-Item backend/config.example.yaml config.yaml
npm --prefix frontend ci
npm --prefix frontend run build
.\.venv\Scripts\python.exe -m app
```

macOS / Linux：

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e './backend[test]'
.venv/bin/python -m pip install -r scripts/probe/requirements-dev.txt
cp backend/config.example.yaml config.yaml
npm --prefix frontend ci
npm --prefix frontend run build
.venv/bin/python -m app
```

已有 `config.yaml` 时保留现有文件，不重复复制。浏览器访问 <http://localhost:8080>，未登录时应进入中文登录页；使用下方示例假账号登录后，可看到角色导航、服务版本和运行状态。启动命令读取配置中的 `server.host` 和 `server.port`。默认监听 `0.0.0.0:8080`，仅本机开发时可改成 `127.0.0.1`。

可单独热更新前端：另开终端执行 `npm --prefix frontend run dev`，访问终端输出的 Vite 地址（默认 5173）；Vite 将 `/api` 请求代理给本机 8080 后端。

## 配置与持久化

- 默认读取当前工作目录的 `config.yaml`；`NASWB_CONFIG` 可指定其他文件。
- 优先级：环境变量 > YAML > 默认值。例如 `NASWB_MODE=dev`、`NASWB_SERVER__PORT=8081`；嵌套字段使用双下划线。
- 结构按架构 §12.1，增加 `mode: dev|prod` 与 `bootstrap_admin`；bootstrap_admin 在该账号首次成功登录并创建影子用户时追加 admin；不会反复覆盖管理员后来调整的角色。缺失文件、未知字段或非法值会阻止启动。
- `paths.data_dir` 默认 `./data`；相对路径以配置文件所在目录为准。日志也位于该目录下的 `logs/`，每天滚动，保留 30 个归档。
- 首次启动自动生成 `data/secret.key`、通过 Alembic 创建 `data/app.db`。SQLite 启用 WAL、`busy_timeout=5000` 和外键检查。每次启动执行 `upgrade head`，重复启动不会重建已有表或密钥。
- 首个迁移包含 `users`、`sessions`、`settings`、`oplog`、`jobs`，WP04 的 `0002_upload` 增加 `projects`、`batches`、`batch_files`、`preflight_acks`。`projects` 本包仅查重，不在上传时创建正式项目。`oplog` 数据库触发器禁止 UPDATE/DELETE。
- WP05 的 `0003_thumbnails` 增加 batch_files.thumb_status/thumb_error 和 jobs 状态/调度时间索引；启动自动迁移。
- WP06 的 `0004_ai` 增加 tag_fields、batch_products、company_industry_map、ai_calls、ai_alerts，并初始化业务文档9.5的11个自由文本字段。
- 密钥 POSIX 权限为 `0600`；Windows 使用受保护 DACL，仅当前服务身份、管理员组及 SYSTEM 可访问。应部署在支持权限控制的本地文件系统，权限设置失败会中止启动。Windows ACL 分支尚待在实际 Windows 环境验证。
- 密钥与数据库应一并备份；已有密钥无效时会报错，不自动覆盖。删除 `data/` 并重新启动会创建全新数据库与密钥，旧密钥加密的内容无法用新密钥解密。
- 普通 NAS 密码不写配置；`nas.system_password_enc` 和 `ai.api_key_enc` 只放密文。prod 登录时使用本人 SMB；只有显式使用系统会话才解密系统账号密码，不连接百炼。

### Mac 本机连接真实 NAS

使用独立的本机配置，设置 `mode: prod`、`server.host: 127.0.0.1`、`server.port: 8081`，并填写 `nas.host`、共享文件夹名称和业务区域。保留该环境原有的数据路径。构建前端后，在仓库根目录启动：

```sh
NASWB_CONFIG="$HOME/nas-workbench-real-test/config.yaml" .venv/bin/python -m app
```

打开 <http://127.0.0.1:8081>，使用本人 NAS 账户登录。工作台直接连接 SMB TCP 445，要求 SMB 签名并拒绝匿名与 Guest 会话。旧配置中的 `dsm_port`、`dsm_https`、`dsm_verify_ssl`、`dsm_ca_file` 仍可读取，解析时忽略这些字段和旧 DSM 测试环境变量。部署升级时保留 NAS 地址、共享、工作目录和原数据。

### 加密工具与操作日志

加密工具可在 Python 中使用。真实凭据应留在内存中。

```python
from app.config import load_settings
from app.services.crypto import SecretCipher

cipher = SecretCipher(load_settings().paths.data_dir)
# cipher.encrypt(内存中的字符串) -> 密文字符串
# cipher.decrypt(密文字符串) -> 内存中的明文
```

业务服务可用 `with database.session() as session:` 获取事务，再调用 `OplogService(session).write(...)`。`user` 为用户 ID 或 `None`，`object_id` 为字符串或 `None`，`before/after` 为可 JSON 序列化对象。日志写入只 flush，由调用方事务统一提交/回滚；登录、注销和角色变更会追加操作日志，不记录密码或原始令牌。

## 测试与构建

仓库根目录，一条命令执行全部 Python 测试（包含 WP00）：

```sh
python -m pytest -q
```

这里的 `python` 指已激活 `.venv` 的解释器；也可使用上面的完整解释器路径。默认排除 `nas` / `bailian` 标记测试。本包所有新增测试使用 dev 模式与本地临时目录，不访问外部服务。

一条命令执行前端测试与构建：

```sh
npm --prefix frontend run check
```

输出为 `backend/app/static/`，已忽略 Git；部署或新检出后必须先构建。前端锁文件随仓库提交，使用 `npm ci` 复现。

手动迁移（默认启动也会自动执行）：

```sh
python -m alembic -c backend/alembic.ini upgrade head
python -m alembic -c backend/alembic.ini current
```

检查后端：

```sh
curl http://localhost:8080/api/health
```

成功示例为 `{"version":"1.1.26","mode":"dev","database_available":true}`。数据库不可用时返回 503。API 错误采用 `{code,message,detail}`，敏感内部信息留在服务端。非 `/api` 页面路由回退到 `index.html`。未知 API 和缺失的 `/assets/` 资源返回结构化 404。前端未构建时首页返回 404，health 仍可用。

重建验收：停止后端，将开发环境的 `data/` 移至临时备份位置或删除，再启动；应自动生成新数据库及新密钥，health 恢复正常。此操作仅针对可丢弃的开发数据。

## 前端工作台

界面采用 React 18、Tailwind CSS 3.4 和项目内的共享 UI 组件。页面以 Chrome 与 Edge 桌面环境为主。登录后进入工作台首页，使用左侧导航进入资产、入库、待办与检索。资产浏览支持目录筛选、列表与缩略图切换，以及选中对象的侧栏详情。固定永久链接、权限和已有下载接口沿用现有实现。

`npm --prefix frontend run check` 执行 Vitest、TypeScript 检查和 Vite 生产构建。管理和审核操作的验证步骤见 `docs/PROGRESS.md`。

技术文档见 `docs/`，进度及手动验收记录见 `docs/PROGRESS.md`；NAS 探路详见 `scripts/probe/README.md`。

## WP02 · NAS 文件接口与会话池

本节介绍 WP02 文件模块；WP03 登录接口见下方，应用启动仍不会自动登录 NAS。已有开发环境先执行 `python -m pip install -e "./backend[test]"` 更新依赖。首次复制示例配置可直接使用假账号；已有配置请补充下面的新字段，不覆盖真实配置。

```yaml
nas:
  # 保留原有 host/share/root_path/temp_path/backup_path 等字段
  idle_minutes: 30
  timeout_s: 30
paths:
  data_dir: ./data
  dev_nas_dir: ./devdata/nas
dev_users:
  - username: demo-uploader
    password: demo-uploader-only  # 假密码，严禁在 dev_users 填真实 NAS 凭据
    permissions: {formal: read, temp: write, backup: none}
  - username: demo-final
    password: demo-final-only
    permissions: {formal: write, temp: write, backup: none}
```

权限键为 `formal`（正式）、`temp`（临时）、`backup`（备份）；值为 `read`（只读）、`write`（读写）、`none`（无权限），缺项默认无权限。三个区域根由 `nas.root_path/temp_path/backup_path` 配置，必须不重叠。`paths.dev_nas_dir` 的相对路径仍以配置文件目录为准。

调用示例（在激活的 Python 环境中）：

```python
from app.config import load_settings
from app.services.nas import Region
from app.services.nas.factory import create_paths, create_session_pool

config = load_settings()
paths = create_paths(config)
with create_session_pool(config) as pool:
    fs = pool.open(1, "demo-uploader", "demo-uploader-only")
    path = paths.join(Region.TEMP, "开发演示.bin")
    with fs.open_write(path) as stream:
        stream.write(b"abc")
    with fs.open_write(path, append=True) as stream:
        stream.write(b"def")
    with pool.get(1).open_read(path, offset=2) as stream:
        assert stream.read() == b"cdef"
    fs.delete(path)
    pool.close(1)
```

接口约定：

- `list(path) -> list[str]` 返回排序后的直接子项名；`stat(path) -> NasStat(size,is_dir,mtime)`，mtime 为 Unix 时间；`exists` 仅在不存在时返回 False，权限和断网异常仍抛出。
- 所有运行时路径均为共享文件夹内的相对路径，通过 `create_paths(...).join(Region, ...)` / `safe_join` 构造；拒绝绝对路径、盘符、UNC、`..`、空片段及非法字符。配置根允许文档中的一个前导 `/`，不代表运行时允许绝对路径。
- `open_read(path, offset=0)`、`open_write(path, append=False)` 返回需关闭的二进制流，推荐 `with`；普通写会截断旧文件，追加写保留旧内容；不自动创建父目录。
- `mkdir(path, recursive=False)` 需显式开启递归，目标已存在报 `NasAlreadyExists`；`rename` 使用同共享文件夹的服务端改名，不降级为复制；`delete(path, recursive=False)` 可删文件或空目录，非空目录需显式递归。
- 禁止删除/改名三个区域根；LocalFs 拒绝符号链接/联接点，SmbFs 拒绝路径上的重解析点。不接受 DFS、其他服务器/共享文件夹路径；LocalFs 是受控开发模拟器，不作为多用户本机操作系统沙箱。
- 统一异常为 `NasPermissionDenied`、`NasNotFound`、`NasAlreadyExists`、`NasUnavailable`；错误消息为中文，不包含原始凭据或上游请求对象。
- `SessionPool.open/get/close/system` 线程安全；取不存在或空闲过期的用户会话抛 `NasSessionExpired`，要求重新登录。池有后台回收线程，默认每 30 秒扫一次，`get` 也会同步检查。`get` 和实际文件操作均刷新活动时间；打开的文件流阻止空闲回收，使用完必须关闭。应用结束调用 `shutdown()`，或使用上下文管理器。
- 每个 SmbFs 以本人凭据、私有缓存建立独立 SMB 连接；使用 NTLM 并要求签名。每次登录独立建连接，会话成立后释放普通用户密码引用。登录后的文件操作复用已验证的设备会话。
- SMB 断线后返回会话失效，保存上次确认的偏移。重新登录后校对尺寸与分片边界再继续。已发出的变更和读写不自动重放。
- `system()` 采用独立实例：dev 使用固定权限（正式只读、备份读写、临时无权限）；prod 解密 `nas.system_password_enc` 后建立系统账号连接，同时保留上述权限上限，实际 NAS ACL 仍须正确配置。普通用户文件操作从不回退系统账号。

### 内网真实 NAS 测试

默认 `python -m pytest -q` 排除 nas/bailian；即使只指定 `backend/tests` 也使用根测试配置。真实测试与本地实现共用 `backend/tests/nas/test_contract.py` 中的同一套参数化用例，并核对测试账号的设备会话与目录权限。

先由管理员创建**专用测试共享文件夹内的三个空区域目录**，例如 `WP02测试/正式`、`WP02测试/临时`、`WP02测试/备份`。不要指向公司正式资产目录。账号 A 对正式区只读、临时区读写，B 对正式区及临时区读写；两账号对测试目录需有列目录/遍历权限。备份区不参与写测试。测试将在正式测试区创建 UUID 子目录、写入并删除测试文件，因此 B 必须是被授权的终审测试账号。NAS 实际 ACL 是 prod 的最终权限执行点。

Windows PowerShell（当前进程环境变量，不写配置/源码）：

```powershell
$env:NAS_TEST_HOST = "192.168.0.177"
$env:NAS_TEST_SHARE = "专用测试共享"
$env:NAS_TEST_FORMAL = "WP02测试/正式"
$env:NAS_TEST_TEMP = "WP02测试/临时"
$env:NAS_TEST_BACKUP = "WP02测试/备份"
$env:NAS_TEST_USER_A = "测试上传人"
$env:NAS_TEST_USER_B = "测试终审"
$env:NAS_TEST_PASSWORD_A = [Net.NetworkCredential]::new("", (Read-Host "账号 A 密码" -AsSecureString)).Password
$env:NAS_TEST_PASSWORD_B = [Net.NetworkCredential]::new("", (Read-Host "账号 B 密码" -AsSecureString)).Password
# 自签名证书时设置受信 CA，证书名称须与 HOST 匹配：
python -m pytest backend/tests/nas -m nas -q --tb=short
Remove-Item Env:NAS_TEST_PASSWORD_A, Env:NAS_TEST_PASSWORD_B
```

macOS/Linux（bash；zsh 用 `read -s 'NAS_TEST_PASSWORD_A?账号 A 密码：'` 等同义语法）：

```bash
export NAS_TEST_HOST=192.168.0.177
export NAS_TEST_SHARE='专用测试共享'
export NAS_TEST_FORMAL='WP02测试/正式'
export NAS_TEST_TEMP='WP02测试/临时'
export NAS_TEST_BACKUP='WP02测试/备份'
export NAS_TEST_USER_A='测试上传人'
export NAS_TEST_USER_B='测试终审'
read -r -s -p '账号 A 密码：' NAS_TEST_PASSWORD_A
read -r -s -p '账号 B 密码：' NAS_TEST_PASSWORD_B
export NAS_TEST_PASSWORD_A NAS_TEST_PASSWORD_B
python -m pytest backend/tests/nas -m nas -q --tb=short
unset NAS_TEST_PASSWORD_A NAS_TEST_PASSWORD_B
```

显式选择 nas 后缺少必要环境变量会报错，不会跳过并假装通过。不要加 `--showlocals`、输出完整环境或开启协议调试日志；测试报告仅记通过/失败、中文错误与现场权限。每个用例只清理本次创建的 UUID 子目录；网络断开或权限错误可能残留，请按前缀确认后人工清理，不能删除测试父目录。

现场验收需确认：全部 nas 用例通过；A/B 同时连接时 ACL 分别生效；A 不能把文件移入正式测试区、B 能用本人会话完成移动。也请继续填写 WP00 的 `scripts/probe/RESULT.md`（20MiB 与 rename <1 秒的性能验收属于探路脚本）。本次开发未连接真实 NAS，不能用本地测试结果替代内网验收。

实现参考：[smbprotocol 1.16.1 官方连接缓存实现](https://github.com/jborean93/smbprotocol/blob/v1.16.1/src/smbclient/_pool.py)。

## WP03 · 登录、角色与界面框架

更新依赖后重新构建、重启后端：

```sh
python -m pip install -e './backend[test]'
npm --prefix frontend ci
npm --prefix frontend run check
python -m app
```

首次使用复制最新 `backend/config.example.yaml`。已有配置请仅合并 dev_users 和 bootstrap_admin，不覆盖真实 NAS 配置；切勿在 dev_users 填写真实密码。示例为：

| 假账号 | 假密码 | 首次登录的工作台角色 |
|---|---|---|
| demo-admin | demo-admin-only | 上传人 + 管理员（示例 bootstrap_admin） |
| demo-uploader | demo-uploader-only | 上传人 |
| demo-final | demo-final-only | 上传人；其模拟 NAS 正式区可写，但仍需管理员授予终审角色 |

默认所有新 NAS 账号为 uploader。bootstrap_admin 必须与用户名精确匹配，仅在首次创建影子用户时追加 admin；后续登录不会自动恢复被撤销的管理员角色。prod 部署前将示例 bootstrap_admin 改为真实项目负责人的 NAS 账号。角色表仅列出已成功登录过的用户，不从 NAS 拉取整个公司目录。

- `/api/auth/login`：POST JSON `{username,password}`，验证后建立本人 NAS 会话、创建/读取用户并签发 256 位随机令牌；响应只有用户信息。数据库仅保存令牌 SHA-256，浏览器使用 HttpOnly、SameSite=Lax、Path=/ Cookie，有效期来自 `server.session_hours`；HTTPS 请求启用 Secure，架构中的内网 HTTP 保持可用。
- `/api/auth/me`：GET，返回 `id/username/display_name/roles/enabled`；所有已登录接口检查有效令牌、启用状态及 NAS 会话。未知/过期令牌返回 401；NAS 会话失效返回 `nas_session_expired`，页面提示“NAS 连接已超时，请重新登录”。过期 NAS 会话对应的旧令牌被作废，重新登录不能让这些旧令牌恢复有效。
- `/api/auth/logout`：POST，仅作废本次登录令牌并关闭对应 NAS 连接。同账号其他设备的登录与连接继续有效。应用进程重启后，旧 Cookie 因 NAS 会话不存在而要求重新登录。
- `/api/admin/roles`：GET 全部已登记用户，PUT JSON `{user_id,roles,enabled}` 更新一人；仅 admin 可用。角色仅四种、可多选：uploader、first_reviewer、final_reviewer、admin。初审/终审继承上传能力，admin 不自动继承审核权限。停用用户即撤销其全部令牌并关闭 NAS 会话；已登录请求每次重新检查数据库角色，授予角色后重新登录即可刷新导航。
- 管理员允许编辑自己的角色/启用状态，未增加文档没有规定的“最后一个管理员”业务限制；操作前请保留另一位可用管理员。bootstrap_admin 不会在每次登录时重新加权，重新启用需由其他管理员操作。
- 工作台角色不能授予 NAS ACL。dev 模式从 dev_users 模拟权限，prod 仍由本人 SMB 连接和群晖 ACL 实际执行文件权限。
- 上传及首页我的批次已在 WP04 实现；待初审、待终审、项目、搜索、设置仍为建设中占位。管理页可维护角色。组件样例 `/components` 仅 dev 模式显示，prod 直接访问跳回首页。
- V1.1 使用 `src/components/ui/` 的共享控件、表格、空状态及弹窗。组件样例仍是开发模式入口。
- 退出或任一 API 返回 401 时清除内存用户及角色缓存，守卫跳转登录；令牌、用户名密码不写 localStorage。表单提交后清空密码字段；SMB 建连后释放普通用户密码。生产环境百炼使用 HTTPS。工作台内网 HTTP 登录页提示口令及 Cookie 明文传输风险，写接口拒绝跨站浏览器请求。

手动验证：

1. 浏览器打开 <http://localhost:8080>，使用 demo-uploader 登录一次再退出；用错误密码重试应提示失败。退出后访问 `/projects` 或 `/admin/roles` 应进入登录页。
2. 用 demo-admin 登录，管理 → 角色表，给 demo-uploader 勾选初审并保存；对方重新登录后应出现“待初审”。普通账号直接请求 GET/PUT `/api/admin/roles` 返回 403。
3. 在开发模式的组件样例页打开弹窗，测试 Escape、关闭按钮和回到触发按钮的键盘焦点。
4. 测试令牌和 NAS 超时的自动化用例位于 `backend/tests/integration/test_auth_roles.py`；默认测试无真实 NAS 依赖。
5. 内网 prod 验证：配置真实 NAS 主机、共享及区域根与 bootstrap_admin，`mode: prod` 后重启；在登录页输入本人真实 NAS 凭据，应完成 SMB 认证、共享连接和工作台角色校验。本包未在真实 NAS 上执行此项，不能把 dev 测试视作通过。

## WP04 · 文件夹预检与分片上传

沿用上面的安装、测试、构建和启动命令，无新依赖。重启会自动应用最新 Alembic 迁移；升级前备份现有数据库与密钥。默认配置为：

```yaml
upload:
  chunk_mb: 8
  parallel_files: 3
  fingerprint_algorithm: sha256
```

前端从批次响应读取分片字节数和并行文件数；主图优先，其余按文件大小递增，每个文件内部顺序发送。网络/服务暂时错误自动重试三次；409 按响应 `detail.bytes_received` 对齐。每次只读取当前分片，不把整个 2GB 文件装入内存。

浏览器操作：

1. 用拥有上传能力的 dev 账号登录，进入“上传”，先选是否中标，再拖入一个 `立项编号-企业名称-项目名称` 文件夹，使用半角短横线 `-`。只能有一个顶层文件夹；Chrome/Edge 的“选择文件夹”优先使用目录选择 API，保留空目录，其他浏览器回退 `webkitdirectory`。回退无法枚举空目录，页面会提示改用拖入。
2. 左侧树和右侧问题清单按红/黄/灰显示拦截、提醒、忽略。首次入库至少需要一张商品主图，支持 jpg/jpeg/png（扩展名不区分大小写）；套装/单品必须平铺，其他目录及文件原样保留。Thumbs.db、.DS_Store、desktop.ini、`~$` 文件不上传；空文件和空目录可上传。每类提醒都需勾选“我已知晓”，后端会再次校验并记录 `preflight_acks`。
3. 第一段恰为大写 `H` 时，必须填写项目实际所属年份，创建时原子发放 `H{年份}-{四位流水}`；页面和临时区使用新名称，本地目录无需改名。已存在的正式项目编号可转为「补充到这个项目」，补充沿用正式项目的归属。
4. 在「项目归属」核对文件夹中的名称和归属企业。文件夹第二段可填写实际分部或子项目名称。唯一匹配标准名或别名时会推荐企业，也可手选企业，或将归属留给终审。确认中标状态、文件数和总大小后开始上传。页面显示总进度、平均速度、预计剩余时间及逐文件状态。同一账号已有活动上传时，后续批次排队，保持排队页打开可自动轮询并依次开始。
5. 暂停、关闭页面或网络中断后，从首页“继续上传”重新拖入原文件夹，先比对路径、大小和浏览器修改时间（毫秒）。已完成且未变化的文件跳过，未完成的按服务端偏移续传。新增、缺失、变动及目录变化会先展示；明确确认差异后，缺失文件删除、变动文件从零重传，其他文件保留。
6. 全部文件完成进入“已暂存”。“确认，开始 AI 处理”启动打标。发起人可以在终审通过前填原因并确认终止，记录为“已终止”并释放批次锁，保留临时文件和历史。

以最外层文件夹为例， `P2026-0012-青禾食品-中秋礼盒-二期` 的立项编号为 `P2026-0012`，企业为「青禾食品」，项目为「中秋礼盒-二期」。上传前请在预检页核对三项。编号可带数字后缀，企业段如需包含短横线，请使用不含短横线的别名并在项目归属处选择对应企业。历史项目可用 `H-青禾食品-中秋礼盒` 申请编号。

新建项目时，旧的 `编号_企业_项目名` 格式会自动转换为短横线格式。若转换会改变识别出的编号或企业，预检会提示调整名称。本地目录、已入库项目和已有批次的原路径不变，补充和续传沿用原有目录。内部文件和子目录名不受影响。

文件仅写入 `nas.temp_path/{batch_no}/{项目文件夹名}/{相对路径}`；实际根由配置和后端 ID 拼接，不接收浏览器完整 NAS 路径。所有写入、重读、截断修复和删除均通过上传人 NasFs，不使用系统账号或正式区。

主要接口：

| 接口 | 用途 |
|---|---|
| POST `/api/batches/precheck` | 接受 `folder_name`、`files` 和可选的 `company_id`。省略归属时按原名匹配，传企业 ID 手选归属，传 `null` 留待终审。清单项为 `{rel_path,size,mtime,is_dir}`，目录可省略 size/mtime。返回名称、归属 ID、推荐路径、编号状态、预检问题和路径前缀字符数。 |
| POST `/api/batches` | 上述清单加 `kind: ingest`、`won`、`acks` 规则编号数组、`historical_year`（历史 H 批次必填）；返回批次及会话绑定的上传令牌 |
| PUT `/api/batches/{id}/files/{file_id}/chunks/{index}` | `application/octet-stream` 原始字节，index 从 0 开始；同分片重复提交先核对已存内容，不重复追加 |
| GET `/api/batches/{id}/upload-state` | 服务端偏移、文件状态、排队及批次状态 |
| POST `/api/batches/{id}/files/{file_id}/complete` | 校验大小、计算指纹，全部完成后已暂存 |
| POST `/api/batches/{id}/resume` | 清单加 `acks`、可选 `accept_changes: true`；有差异时先仅返回差异，接受后重新签发令牌 |
| POST `/api/batches/{id}/pause`、`/cancel`、`/confirm` | 暂停、填写 `{reason}` 后终止并保留临时目录、确认进入 AI 状态 |
| GET `/api/batches`、`/api/batches/{id}` | 本人列表及详情 |

上传令牌通过 `X-Upload-Token` 传递，数据库只存哈希。分片、完成、状态和暂停均要求同一有效登录会话。已开始的分片可写到安全检查点，退出、到期或掉线后不得开启新分片。重新登录并核对清单后，从上次确认偏移继续。

页面离开时尽力发送暂停；浏览器强退无法保证通知，后台每 5 秒检查，连续 60 秒没有上传/轮询请求则记“上传中断”并释放会话保留。服务停止和启动也会记录中断，包括排队批次；进度、清单、已完成指纹仍在库中。超慢网络或后台标签页冻结也可能触发中断，重新登录并续传即可。单进程部署；不要启动多个 Uvicorn worker 共享上传目录。

所有上传文件均计算完整 SHA-256。服务重启后从 NAS 流式补算丢失的增量状态。旧摘要保留算法标记，继续或确认未结束批次时由本人补算，同时保留原值。NAS 已写但数据库未提交的尾部会在续传时按确认偏移校正。

验收建议：在 dev 模式准备一个含中文、`05 详情页/空目录`、Thumbs.db、主图及 2GB 资料文件的项目，故意缺少 `04授权文件`。核对提醒知晓后可上传、空目录存在、垃圾文件不存在，抽查三个文件的完整 SHA-256；再测试半途关闭浏览器、重新登录/拖入续传，以及终止后临时目录保留、同编号可以重新发起。分别测试非三段名称、套装/单品子目录、系统保留名会拦截。`H-企业-项目名` 应获新编号。本机已验证 2GB 浏览器上传和三个完整摘要一致；真实 NAS 的 ACL、SMB 掉线后重新登录及性能仍需公司内网验收，不能用 dev 速度代替。

## WP05 · 后台队列与三档主图缓存

先更新 Python 依赖（新增约定栈内的 Pillow），然后执行全量测试、前端 check 并重启。启动自动应用最新 Alembic 迁移。已有 config.yaml 可不修改，默认 4 个后台工作线程；要调整可增加：

```yaml
jobs:
  workers: 4
```

`services/jobs` 使用 jobs 表与条件 UPDATE 抢占，处理函数在注册表登记。每类并发上限独立：缩略图 2、AI 类默认 3、入库/入库后操作/巡检/备份各 1。默认失败重试为 AI 类 3 次、其他 1 次，即最多执行 4/2 次；损坏图片、权限拒绝和会话缺失等明确不能重试的失败直接记录原因。定时任务到 scheduled_at 后执行。`enqueue(..., session=...)` 可与业务更新使用同一数据库事务，未提交或回滚的文件完成不会留下可执行任务。本包仅登记 thumb 处理器，未提供 AI 调用或其他业务任务。

主图 complete 与 thumb 入队同事务完成，重复 complete 不重复入队。任务参数只记录批次/文件 ID 和源版本摘要，读取路径从数据库重新拼接；执行时从 SessionPool 获取任务绑定的上传人本人登录连接，活动执行保留连接直至完成，不使用系统身份。主图范围是套装/单品下平铺的 jpg/jpeg/png；资料夹内图片不生成缓存。

Pillow 直接读取本人 NasFs 流，按 EXIF 方向转正，保留比例生成以下 JPEG：

| size 参数 | 本地文件 | 最长边上限 |
|---|---|---|
| 300 | `data/thumbs/batch/{batch_id}/{batch_file_id}/300.jpg` | 300px 缩略图 |
| 1600 | 同目录 `1600.jpg` | 1600px 预览图 |
| 1024 | 同目录 `1024.jpg` | 1024px 送审图 |

小于目标的小图不放大；透明图合成白底，灰度/CMYK 转 RGB，动画 PNG 取首帧。三档都移除 EXIF、ICC、XMP、原注释等元数据；本包不把任何图像发送外部。原件不在本地另存，临时目录只含派生 JPEG。核对主图完整指纹后发布三档，任务 done 后才允许访问；损坏图片在 batch_files.thumb_error 与 jobs.error 记录中文原因，不改变文件上传 done 或批次已暂存。超出 Pillow 安全像素上限的图片也会安全失败，不能以此宣称支持任意大像素源图。

- `GET /api/batches/{id}/thumbs/{batch_file_id}/{size}`：返回 image/jpeg；仅批次 owner、该批次指定且仍具相应角色的初审/终审、管理员可访问。验证有效工作台 Cookie 与启用状态；本地缓存读取不需要仍有 NAS 连接，不接受上传令牌。使用 private/no-store，防止浏览器复用到其他账号。
- 未生成时 404，`detail: {retryable: true}`；永久失败 404，`detail: {retryable: false, reason: "图片损坏或无法解码"}`。无对应主图、文件不属该批次或批次已终止也为不可重试 404。非法 size 返回 422，越权 403，未登录 401。
- `GET /api/admin/jobs`：管理员查看 ID、类型、状态、attempts、操作人 ID、错误原因和时间，不暴露任务 payload。`POST /api/admin/jobs/{id}/retry` 仅允许失败任务重新排队，清零本轮 attempts；仍使用原 run_as_user_id，不能借管理员 NAS 连接。更改与执行状态均追加 oplog。
- 上传进度页在每个已完成的主图行显示 300px 缩略图，生成中每秒重试；损坏显示原因。图片请求 401 只提示重新登录查看，不会删除已接收的分片。取消、文件变化与卸载会中止图片请求并释放 Blob URL；终止后后台任务也不能重新发布旧缓存。

**重启恢复需要本人身份：**running 的 thumb/AI 类恢复 queued；其他有副作用的任务标 failed 等待人工处理。缩略图仍必须读 NAS，重启后不能从磁盘找回用户密码，执行取不到连接会失败并明确记录“操作人会话已失效”。上传人重新登录后，这一原因的缩略图任务会自动重排并继续；其他失败需管理员重试。恢复/重试不影响已暂存批次，也不改变原 run_as_user_id。正常停止等待正在执行的任务完成，未开始的任务保留；强退留下的派生临时目录可在停止服务后清理 `data/thumbs/thumb-*`，不要清理原始 NAS 文件。

本地验收：`python -m pytest backend/tests/integration/test_thumbnails_jobs.py -q -s`，包含 20 张 2000×1000 主图上传后 10 秒内三档可访问、EXIF 方向与清除、坏图隔离、404 标记/授权/管理员重试、取消竞态，以及真正子进程执行中 kill 后启动并由本人重新登录恢复。该用例使用 dev/LocalFs，不代表真实 NAS 性能；内网需用专用测试项目重复，并检查三档尺寸、访问权限和断线后的本人会话恢复。

## WP06 · AI 打标与自由文本字段

没有新依赖。更新代码后执行全部 pytest、前端 check，再重启；启动自动应用最新 Alembic 迁移。dev 模式永远使用 FakeAiClient，不调用外部模型；prod 使用已保存的百炼兼容配置。设置页保存的配置优先于 config.yaml，生效于后续请求，在途请求继续使用原配置。

- 管理员进入“设置”，填写接口地址、API Key、识图/文本/向量模型、并发数、超时、重试和停滞分钟数。密钥留空保留旧值；写入 settings 的只有 Fernet 密文，读取只返回 api_key_set，表单提交后清空密钥输入。接口地址不接受内嵌凭据/查询参数；服务不跟随重定向。
- “测试连接”使用已保存配置，分别发一次识图、文本和向量请求。识图使用临时生成的 128×128 JPEG，文本和识图需收到最终回答，向量需通过有效性校验。失败时显示连接、HTTP、模型、输出截断或响应格式的诊断，只展示已知的上游错误码和解释。测试向量用完即丢。模型和地区地址由管理员按实际账号填写。[百炼视觉兼容接口](https://www.alibabacloud.com/help/en/model-studio/qwen-vl-compatible-with-openai) · [百炼向量兼容接口](https://www.alibabacloud.com/help/en/model-studio/embedding-interfaces-compatible-with-openai)
- 管理→标签字段固定 11 项，只能更改填写说明和顺序。PUT 提交完整版本与各字段的 `key/hint/sort_order`，实际变更后递增版本。版本冲突返回 409。旧扩展字段和旧标签仍可追溯，不参与新打标。
- 字段为 category/material/color/style/festival/audience/usage_scene/size/craft/material_name/structure。明确无节日则留空。打标运行使用填写说明快照，新运行才读取最新配置。

开始 AI 处理后，可在批次详情查看打标进度及推荐位置。位置取自上传时选定的归属企业，或企业对照表的唯一精确匹配。归属待定的批次可以继续打标、核对和初审，由终审在通过前选择已有企业。

所有登录用户都可在「工作区 → 企业对照表」维护行业、企业标准名和别名。在行业下点「新增企业」即可自动归入该行业，也可在「所属行业」中改归其他行业或新建行业。可一次录入多家企业，统一点「保存对照表」。保存会更新归档推荐，已有 NAS 文件夹保持原样。若其他人已经保存，页面会保留当前草稿并提示版本冲突。上传或终审时也可以在新标签页打开对照表，补录保存后回原页面点「刷新目录」即可选择。

所有单品先处理，全部结束后才派发套装；一次套装调用同时打标签与推荐关系。单品清单只含临时序号、名称、标签；额外元数据/停用字段不进入提示词。生产客户端不发送源文件名；已知编号、企业及别名、上传人账号、NAS配置会从候选文字/说明中去除，外发图像只取本地无EXIF且长边≤1024的JPEG。损坏或尚未恢复的送审图不能借系统身份读取NAS，也不会改用原图发送。

模板位于 backend/app/prompts/item_tagging.txt、set_tagging.txt，每次按固定字段逐项列出填写说明，要求仅输出JSON。解析保留 AI 原文。未知字段值置空并标记，不生成检索词项。多出的字段丢弃；terms 按顿号、逗号、分号、空格、斜线拆分，去空白和重复，不统一同义词。标黄只有字段 uncertain、一图 multi_object、套装 empty_relation 三种；不做词表、标签矛盾或取值检查。关系序号不在本批单品清单中的丢弃，合法关系存 batch_product_id/source=ai，relation_confirmed 保持false，需后续人工核对。

部分失败仍进“待核对”，全部失败或无主图进“AI 处理失败”。详情每秒更新完成数/失败数、位置、只读标签与关系，不含编辑。处理中或全部失败时可整批重试，进入核对后仅当前责任人可重试；新运行代际使旧在途结果失效，未开始的旧任务取消。发起人可填写原因并终止，保留临时文件并取消未执行的 AI 任务，已发请求的结果不再写入。主图视觉成功必须匹配当前完整 SHA-256，状态文字或人工标签不能替代。管理员不能借重试替换原上传人的NAS身份。

每次HTTP尝试（包括重试）记录模型、用途、毫秒耗时和token用量到应用日志及 ai_calls，不保存图片、提示词、源文件名或密钥。网络重试由客户端统一控制，默认额外3次，避免与队列层叠乘；JSON解析失败另外按同一预算重新请求。429/5xx/超时可重试，401等明确失败不盲目重试；业务调用不保存可能回显输入的厂商错误正文。每5秒检查无进展时间，超过阈值为本批次本次运行新增一条 ai_alerts，管理员在设置页查看；后续进展不会删除历史异常。

| 接口 | 权限/用途 |
|---|---|
| GET/PUT `/api/settings/ai` | 管理员读取/保存；PUT的api_key可省略或空串保留 |
| POST `/api/settings/ai/test` | 管理员，返回 `{results:[{kind,model,success,error}]}` |
| GET/PUT `/api/admin/tag-fields` | 管理员，完整版本化字段清单 |
| GET `/api/admin/ai-alerts` | 管理员停滞异常列表 |
| POST `/api/batches/{id}/retry-ai` | 处理中或 AI 失败时由责任人或管理员重跑，待核对时限责任人 |
| GET `/api/batches/{id}` | 本人/责任人/指定审核人/管理员，只读进度和商品结果 |

Fake触发词可用于主图文件名：`无法判断`/`uncertain`、`一图多品`/`multi`、`空关系`/`empty_relation`（套装）、`调用失败`/`fail`。普通名称返回确定的11字段与自由描述，多值terms可直接观察；名字只在假模型内存里用于选择场景。

默认自动化全部在 dev/MockTransport 跑，不需要百炼凭据。真实百炼验收另有两项 `bailian` 用例，必须由人在公司内网显式运行：先准备本机已获准发送的10张真实主图样本，不要指向NAS共享或映射盘；通过环境变量提供以下值，不将真实Key写入config示例、shell历史或报告：

- BAILIAN_TEST_API_KEY（推荐用Python getpass隐藏输入后置入当前进程环境）。
- BAILIAN_TEST_MODEL_VISION、BAILIAN_TEST_MODEL_TEXT、BAILIAN_TEST_MODEL_EMBED。
- 可选 BAILIAN_TEST_BASE_URL，默认百炼北京兼容地址；地区须与账号模型匹配。
- BAILIAN_TEST_IMAGES：本机10张样本目录。

```sh
python -m pytest backend/tests/bailian -m bailian -q -s --tb=short
```

缺环境变量会明确失败，不会假装通过。测试先用Pillow生成无EXIF的1024 JPEG再发，报告仅临时序号和festival/usage_scene值；不要加 `--showlocals`。人工抽看节日与使用场景是否区分，需调整的说明记入 QUESTIONS.md，再通过字段管理更新。显式测试会调用真实服务并产生实际用量；本次开发没有执行真实调用。

## WP07 · 上传人核对

从首页的「去核对」进入三栏工作区。编辑会自动保存。每个字段单独选择「确认具体值」或「确认无法判断（留空）」。套装单独确认所选成员或无关联单品。一图多品需要显式处理。页面顶部列出剩余事项。提交后重开页面可以查看本轮冻结的版本和备注。

批次接口均位于 `/api/batches/{id}` 下。写入者须为具有上传权限的当前责任人，状态须为「待核对」或「已驳回」。

| 方法与相对路径 | 行为 |
|---|---|
| GET /products | 返回商品、字段、关系、文件清单、待处理计数；提交后读取冻结版本 |
| PATCH /products/{pid} | 保存标签或描述草稿，按字段记录明确确认，处理一图多品 |
| POST /products/bulk | 对选择的商品批量改值，改动的字段回到待确认 |
| PUT /products/{pid}/relations | 保存关系，明确传 confirmed_members 或 confirmed_empty |
| POST /products/{pid}/retry-ai | 单图重新识别，保留人工改值 |
| POST /products、DELETE /products/{pid} | 追加主图、移至批次回收区；相关套装需复核 |
| POST /submit | 校验当前文件与草稿，原子保存本轮版本，进入待初审 |

`GET /api/tag-values` 提供当前有权查看批次的词项提示。正式商品库由 WP09 接入。管理员可通过 `PUT /api/admin/batches/{id}/owner` 在可编辑阶段交接责任人。追加主图的 multipart 大小上限由 `upload.append_max_mb` 控制，默认 50 MiB。更新后请按安装章节同步 Python 依赖。

## WP08 两级审核

上传人从核对页提交后，初审和终审在各自的待办队列领取批次，核对同一轮快照。每级通过前须勾完六项。驳回时填写总体意见，图片意见随该轮审核保存。责任人从首页打开已驳回批次，修改并重新提交后产生新轮次。

| 接口 | 用途 |
| --- | --- |
| `GET /api/review/queue?stage=first` 或 `final` | 对应阶段队列及等待时长 |
| `GET /api/review/{batch_id}` | 冻结版本、审批历史、领取状态和本次操作使用的 `version` |
| `POST /api/review/{batch_id}/claim`、`/release` | 领取、释放该阶段的审核 |
| `PUT /api/review/{batch_id}/pins`、`/path` | 暂存本轮意见、终审核定目录 |
| `POST /api/review/{batch_id}/pass`、`/reject` | 提交六项清单或总体驳回意见。驳回可同时提交最终钉点 |
| `GET/PUT /api/company-map`、`GET /api/catalog/tree` | 登录用户维护行业、标准名与别名并读取目录树，保存须带读取时的 `revision`。旧接口 `/api/admin/company-map` 仅供管理员兼容使用 |
| `GET /api/todos` | 当前账号各类待办数和对应批次 |

审核写请求均携带最近一次读到的 `X-Review-Version`。发生版本冲突返回 409，重新读取后再核对。已有决定的审核记录、钉点与提交快照由 SQLite 触发器保护。

终审通过后，入库任务从「入库中」开始。供入库任务读取的数据包括同轮 `snapshot_id`、文件 SHA-256、终审 `reviewer_id` 和 `execution_session_id`、核定的 `batches.final_path` 及 `review_rounds.path_change.after` 中的企业和中标状态。该路径相对于配置的正式区域根目录。设备会话失效时需要终审本人重新认证。

## WP09 正式入库

在 `server.public_base_url` 配置公司 IT 分配的固定内网域名与端口。生产模式使用管理员已配置的百炼向量模型与密钥。供应商若在同一模型名下发布新版本，可用 `ai.model_embed_version` 标记版本。项目在当前正式模型下通过完整向量校验后发布，已有正式模型时改模型须经 WP11 的索引迁移。

终审用本人 NAS 账号核定目录并通过。审核页和批次详情页显示九步进度。入库异常时，原终审重新登录后在审核页点击「继续入库」。系统依照快照、文件 SHA-256、发号记录、正式档案和已有向量继续。若 SMB 拒绝同卷 rename，需由管理员核查 NAS 布局和权限。

| 接口 | 用途 |
| --- | --- |
| `GET /api/review/{batch_id}/ingest` | 相关提交人、审核人和管理员查看步骤、文件数和向量进度 |
| `POST /api/review/{batch_id}/resume-ingest` | 原终审使用当前设备的有效 NAS 会话继续入库 |
| `GET /l/{link_id}` | 以访问者 NAS 权限解析项目、商品或文件的稳定身份，返回 JSON |

升级生产前，应停服务并使用 SQLite 一致性快照备份 `app.db`，另备份现用 `config.yaml` 与 `secret.key`。可先用隔离副本运行应用迁移到 `0016_catalog`，检查原有 ID 和 `PRAGMA foreign_key_check`。如升级后尚未开始新入库，可停服务恢复升级前的备份。已开始新入库时，应一并保留新版 SQLite 和 NAS 档案，避免回滚后丢掉已预分配的永久链接。

## WP10 项目浏览、预览和下载

登录后，从「项目」按编号、名称或企业及别名查找，可用行业、中标状态和排序筛选。项目页展示单品、套装及五个资料夹，商品页展示 11 个已确认标签、主图和关系。永久链接使用 `server.public_base_url`，登录后打开原项目、当前商品或原文件身份。作废文件保留历史状态，已物理删除的文件显示状态说明。

- `GET /api/projects`、`GET /api/projects/{id}`、`GET /api/projects/{id}/files?category=…`、`GET /api/products/{id}` 提供正式目录视图。
- `GET /api/files/{id}/preview` 支持 JPEG、PNG，经当前设备的 NAS 会话鉴权。原图可单独打开，其他格式可下载。缩略图接口为 `GET /api/thumbs/{product_id}/{size}`。
- 下载使用 `GET /api/files/{id}/download`，支持单段、开放尾端和后缀 Range；范围无效返回 416 并带文件大小。发送前从同一 NAS 读句柄流式核验完整 SHA-256。文件大时需等待核验，服务端保持固定大小缓冲。
- 批量入口 `POST /api/files/download-many` 逐项返回通过校验的下载地址或失败原因。页面按顺序触发浏览器下载，显示服务端发送结果。首次批量操作时，浏览器可能提示允许此站点自动下载多个文件。
- `GET /api/l/{link_id}` 返回既有链接解析结构。旧 `/l/{link_id}` JSON 调用保留兼容，浏览器导航进入工作台页面。
- 检测到内容变化时，页面警告后可授权查看当前 NAS 内容。唯一身份确认后的物理路径校正、内容变化或无法唯一定位的文件会进入管理员待办。

资产访问功能最初随 `0017_asset_access` 引入。升级生产前沿用 WP09 的停机与一致性快照备份流程，核验原项目、商品、文件与链接 ID 和 SQLite 外键后再恢复服务。

## WP11 商品与项目检索

搜索页默认使用快速匹配，在本地按关键词搜索，部分命中单列。可带原句切换到 AI 自然语言搜索。两种模式均支持行业、企业和中标状态筛选。完整商品编号或立项编号在本地直达，纸张规格如 A4 可作尺寸查询。

AI 搜索先把用户原话分成若干组，区分商品主体、必选属性、偏好和排除项。比如“红色背包或黑色雨伞”有两组，点击第一组的红色条件，仅放宽背包的颜色。只搜颜色或寻找主题灵感时可以跨品类。关键词与正式向量各取最多 50 件，融合为最多 60 件候选。同义词用于找候选，最后由百炼重读原话和有效编辑，按组引用已确认的资料。程序检查证据编号、来源、归属和可直接判断的冲突。套装内一个成员的属性必须由同一件可见单品证明。

核验允许空结果。资料不足的商品不占用准确结果名额。模型故障时仅展示本地能够逐项确认的结果。证据核对能确认引用来源，语义是否等价仍需用人工标注考卷评估。商品最多展示 10 件，项目最多 5 个。

本地解析和核验共用可见商品的已确认品类。比如“运动毛巾、浴巾”可以匹配“毛巾”或“浴巾”，“毛巾架”不会仅凭字面包含而通过。主色“深蓝色（品牌蓝）”可以匹配“蓝色”和“深蓝色”，搜索“浅蓝色”时仍保留色调限制。页面和搜索日志会区分模型调用未完成与返回结果未通过校验。

用户用口语称呼商品时，检索会优先取回有对应品类线索的候选。例如搜索“蓝色的杯子”，已确认品类可能写成“运动水杯、保温杯”。如果百炼已判定通过且逐项引用了有效证据，只漏报品类等价标记，系统会核对独立的查询扩展词或相互印证的品类与名称。颜色、排除项和成员归属仍须通过原有核验。单品通过后才能按正式关系带出所属套装。

- `POST /api/search` 查询，`POST /api/search/click` 记录点击。结果使用 WP10 页面和固定内网永久链接。
- 管理员在 AI 设置页查看正式、候选和可回滚索引。先构建并检查覆盖率，再切换。切换与回滚都会核对当前有效商品的模型身份、维度、文本哈希和覆盖率。
- 既有 SQLite 向量 BLOB 是数据源。常规安装包含 NumPy。若平台支持，可运行 `python -m pip install -e "./backend[vector]"` 启用 sqlite-vec，服务会优先使用已加载扩展。
- 首次正式入库使用已配置的初始向量模型。正式代次一旦建立，由索引指针决定当前查询和新项目的入库模型。升级时应使用供应商能够同时调用的确切模型 ID。自填版本用于识别代次，供应商实际接收的仍是模型 ID。
- 查询理解缓存区分脱敏原话、字段说明与版本、模型、`ai.model_text_version`、提示词及解析规则版本。末轮发现原意有误时撤销该缓存。商品候选和权限每次重查。搜索阶段只发送脱敏文本，不发送图片或原始业务文件。
- `groups` 返回分组原词。删除条件时在 `remove` 中传入 `rule:组号:条件号`。旧版按字段删除仍可用。`verification_status` 区分核验完成、部分完成、资料不确定、本地降级、无候选及无需核验。`include_candidates` 可用于考卷，`verification_candidate_codes` 表示进入核验的商品，实际通过数见 `verification_counts`。

### 百炼检索配置

检索使用 `qwen4-max` 时，工作台会关闭思考模式并通过提示词要求 JSON 对象，省略可能导致模型返回数组的 `response_format` 参数。服务端仍校验对象结构、条件和商品证据。该适配自动生效，无需修改部署配置。

原有安装默认沿用 `ai.model_text` 做查询理解和末轮核验。检索继续使用正式向量，无需重新打标签或重建向量。从 V1.1.25 升级保持现有数据库结构。部署人员可在现有配置的 `ai` 下添加 `search`，重启服务生效。

```yaml
ai:
  search:
    timeout_s: 12
    query_model: ""
    verify_model: ""
    review_model: ""
    supplement_group_vector: false
    rerank_enabled: false
    rerank_model: qwen3.7-text-rerank
    rerank_base_url: ""
    rerank_credential: primary
```

- `timeout_s` 是同一次检索共享的模型调用预算，含排队。查询理解和首次向量调用分别给后续阶段预留剩余时间的三分之一，最多 4 秒。剩余不足 1.5 秒时不再切分。慢请求可退回本地解析或关键词召回，继续核验商品。检索不自动重试，入库重试设置保持原样。
- `query_model`、`verify_model` 可分别填写当前百炼业务空间已开通的对话模型。填写 `review_model` 后，若通过项的证据校验失败且仍有时间，最多追加一次复核。`supplement_group_vector` 开启后，多组查询中有主体未直接命中时，最多追加一次查询向量。
- 未配置 `review_model` 时，如果缺少的品类等价标记仍无法确认且剩余预算充足，系统可用原核验模型批量核对一次品类关系。仅发送临时序号、用户品类词和已确认的品类，调用计入 `search_category`，可能产生额外费用。超时或无法确认时保留其他已验证结果。
- 专用排序实验需同时配置 `rerank_enabled: true` 和 `rerank_base_url`。按百炼业务空间填写形如 `https://<工作空间ID>.<地域>.maas.aliyuncs.com/compatible-api/v1` 的独立地址，客户端追加 `/reranks`。保持原 `ai.base_url` 不变。默认使用工作台百炼凭据，改用 `environment` 时从服务进程环境变量 `NASWB_RERANK_API_KEY` 读取独立凭据。
- 候选超过 24 件时，可选排序器尝试将名单缩到约 20 件，给不同组、强关键词和纯向量候选留名额。排序失败会跳过压缩。排序分数不能代替核验。可选模型和补充向量可能增加计费。启用后可在 AI 设置页测试连接，再用同一套考卷检查效果。模拟服务不会调用这些额外模型。

### 检索验收

`backend/tests/search_exam.yaml` 提供考卷样例。记录应返、可返和禁返商品，可按品类和多组条件标注。报告中的 `product_metrics` 与 `project_metrics` 分开统计。优先检查实际展示精度、禁返数、漏答率、分组覆盖、核验前保留率和 `usage_by_model`。仅首条正确且其余九条错误的完整标注题，展示精度为 10%。标注不完整的题请设置 `complete: false`。

开发考卷可通过 `python -m pytest backend/tests/integration/test_hybrid_search.py::test_search_exam_demo -s` 重现。业务方填写真实题库后，用同一个验收账号运行双模式考卷。

```bash
python scripts/run_exam.py --url http://固定内网入口:8080 --user 验收账号 --exam 真实题库.yaml --mode both
```

脚本从终端读取密码。默认 `--mode both`，也可使用 `--mode quick` 或 `--mode semantic` 单独测试。JSON 的 `modes` 按模式分别记录候选召回、Top 3、Top 10、无结果正确率、平均及 P95 耗时、AI 降级、接口错误、模型调用及 token 用量。两种模式跑同一套题，准确率统计包含请求失败的题。耗时依据成功请求测量，包含考卷额外的候选权限检查。候选召回在页面数量截断前统计，每类最多 60 个有权查看的候选。传入每百万输入及输出 token 单价后会估算费用。接口错误或快速匹配出现模型调用时，命令返回非零。

检索功能最初随 `0018_search` 引入，当前版本的数据库迁移目标为 `0031_usage_upload_details`。生产升级前沿用一致性数据库快照流程，保留原向量及正式模型指针。

## 使用看板（WP13）

从「工作区 → 使用看板」进入。日期以北京时间为准，明细默认查看所选当天，也可切换近 7 天、近 30 天，或指定起始日期，单次最多查询 90 天。管理员可在概览导出每日汇总 CSV。

- 登录员工可查看汇总和「我的上传」。管理员可在「成员明细」比较活跃天数、上传数量和容量、检索与首次入库情况，点击上传数量即可查看该成员的文件。统计排除 NAS 系统账号和配置中指定的验收账号。
- 上传文件以接收校验完成时的实际账号、时间和项目文件夹为准。同批次内同一路径和内容只计一次。详情展示项目内路径、字节数、企业、项目、批次及当前批次状态。首次入库计入原上传人，即使发布当天他没有访问系统。
- 管理员可在「敏感操作」查看权限及配置、资产变更、下载与导出、备份恢复等选定日志。重点标识代表操作影响，执行结果单独显示。授权下载不代表接收端已保存文件。点击「查看」可取得日志编号。敏感操作按审计记录查询，不套用使用统计的账号排除列表。
- 首次升级到 `0031_usage_upload_details` 时，在本地核对历史文件清单。旧上传只显示日期，无法核实批次和文件名的记录仍计入汇总。导出日志和日报的留痕从本次升级开始。
- 关闭 `ops.usage_dashboard` 会隐藏入口并暂停看板查询与日报导出，后台采集和操作日志照常记录。

## 巡检与备份恢复（WP13）

管理员可在「管理 → 运营管理」查看巡检、手动备份和核对清理清单。定时任务采用中国标准时间，默认为 02:00 巡检、03:00 备份。备份包包含恢复密钥，请限制备份目录读取和备份下载权限。

登录管理员账号后，进入「管理 → 资产恢复与索引管理」。先检测 NAS 状态和备份候选，再选择核验备份或扫描正式档案。档案恢复需要确认计划，进度、失败原因及差异随任务保存。备份在隔离目录验证，参照下文或部署手册停机切换。正式索引与缩略图可在同一页面补齐。

生产备份要求本地已有正式资产并通过核验。恢复后再执行一次档案扫描，确认当前库与 NAS 一致，再启用自动备份。可用 `recovery.backup_on_publication: true` 启用正式发布后的合并备份，以 `recovery.backup_delay_minutes` 控制等待时间。

换机后先用原 NAS 的正确共享与业务区域启动。正式部署模板与备份恢复生成的配置启用 `recovery.read_only: true`。核验数据期间可保持旧部署运行。确认切换时停止旧部署写入，再由运维启用目标实例的业务写入。SQLite 数据目录须放在目标工作台的本地磁盘。

有可用备份时，使用与原资产库同一 NAS 的目标配置。可以先列出 NAS 备份，也可以指定下载好的包。下面的 `新的隔离恢复目录` 须尚不存在，父目录须已存在。

```sh
python scripts/restore_backup.py --list-nas --config config.yaml
python scripts/restore_backup.py --nas-backup wb-backup-20261119-0300.zip \
  --config config.yaml --target 新的隔离恢复目录 --service-stopped --compare-nas
```

用本地 ZIP 恢复时，以文件路径替代 `--nas-backup` 和文件名。暂时无法解密 NAS 系统账号时，可用 `--prompt-system-password` 在终端临时输入。工具校验包内文件、原密钥、加密配置、SQLite 完整性及资产身份，然后迁移暂存库、撤销旧登录令牌，并保留原配置用于核对。备份时间较早时，查看 `nas-difference.json` 中需补齐的项目。使用隔离目录里的 `config.yaml` 启动核验，切换时保留原配置和原数据目录用于回滚。

从较早备份切换前，可在停机的隔离库继续应用经过确认的差异计划：

```sh
python scripts/rebuild_catalog.py --config 恢复目录/config.yaml \
  --compare-data 恢复目录/data --report 新的核验计划.json
python scripts/rebuild_catalog.py --config 恢复目录/config.yaml \
  --compare-data 恢复目录/data --apply-plan 新的核验计划.json \
  --service-stopped --report 新的恢复结果.json
```

没有有效备份时，可用 `scripts/rebuild_catalog.py` 从具有发布凭据的正式 NAS 档案恢复。普通 NAS 文件与审核中资料仍只保留原有归属；凭据缺失、指纹不符或身份冲突的项目进入报告。档案恢复保留现有项目、商品、文件、标签、套装关系和永久链接的稳定身份。用户角色、完整审核记录和操作日志需要依赖数据库备份。

## Windows 发布与上线验收

从干净的 Git 工作区构建原生服务 ZIP，请使用 Python 3.12、与锁文件兼容的 Node 22.12+ 及 npm 10+，运行 `scripts/build_release.ps1` 或 `python scripts/build_release.py`。默认生成正式版，指定 `--version v1.1.26-rc.1` 可构建候选版。构建前会核对前端、锁文件、后端与版本号。包内包含 Vite 产物，目标 Windows 主机无需 Node。

本版 Docker 离线包复用 v1.1.25 已校验的运行环境。先在同一提交构建 Windows 原生包，将上一版 Docker ZIP 放入 `dist/`，确保本地已有 Git 标签 `v1.1.25`，再从仓库根目录运行以下命令。脚本会校验基础包摘要、后端依赖和提交编号，并从 Windows 包提取相同的前端文件。

```sh
python scripts/build_windows_docker.py --base dist/nas-design-workbench-v1.1.25-windows-docker-update.zip --base-sha 0ebbf11952616917d35a850db786266f53b1ec56a4a93a4b3511ba8ee1925e24 --windows dist/nas-workbench-v1.1.26-windows.zip
```

部署、升级、回滚、自检和两类恢复操作详见 [Windows 部署运维手册](deploy/README.md)。自动化范围、性能和现场待验项见 [V1 候选验收报告](docs/V1-验收报告.md) 与 [50 项确认规则覆盖矩阵](docs/V1-规则覆盖矩阵.md)。

## V1.1.2 · NAS 实时文件浏览

管理员先在「NAS 存储设置」配置工作目录并完成应用重启。用户用本人账号登录后进入「全部资产 → NAS 文件浏览」。展开目录树或打开中间文件夹，按名称、类型、大小或修改时间查找。选择 JPEG 或 PNG 可查看缩小后的预览，其他格式可下载。右栏可复制显示路径。

- 默认打开 NAS 文件浏览，浏览器保存手动选择。「已入库资产」保留原项目和搜索数据。SQLite 的项目列表为空时仍能浏览 NAS。
- 浏览使用当前设备的本人 SMB 会话。工作目录之外、工作台临时区、备份区以及重解析点不可访问。目录可见性由当前 SMB 账号的枚举权限决定，详情、预览和下载再次检查目标读取权限。若要求隐藏 NAS 本身仍枚举的无权限名称，由 NAS 管理员设置共享的访问权限枚举。
- 分页每次最多显示 60 项，查询范围为当前一级。目录变化会反映在下一次查询中，可刷新并返回第一页。预览限制为 48 MiB 和 2400 万像素，超限文件仍可授权下载。
- 下载支持单个 HTTP 字节范围。有 `If-Range` 的请求回退完整下载，因为 NAS 原始文件没有已校验的内容 ETag。下载记录进入现有操作日志。
- 在 dev 模式模拟时，配置一个工作根及对应三区，在本机模拟共享预建目录，并给需要浏览的假账号增加 `nas_browser_read: true`。其正式区访问仍依照该账号的 `permissions.formal`。

真实 NAS 只读验收时，在「全部资产」分别打开 NAS 与已入库两种来源。先核对项目列表可为空，再试中文目录、子目录、JPEG/PNG 预览、非图片下载和没有权限的目录。使用另一个已授权测试账号对照读权限，并核对临时区和备份区不可见。查看现有操作日志核对下载记录。
