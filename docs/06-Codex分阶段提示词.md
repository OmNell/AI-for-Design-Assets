# 06 · 在现有项目上分阶段开发与验收

适用 v1.1.27 · 2026-12-14 · 代码基线 `5bfcb2d`

本手册供后续维护使用。WP00 至 WP14 已有实现。先选择受影响的工作包，结合现有测试给出可复现的变更目标。保留旧工作包编号，便于从[进度日志](PROGRESS.md)找到对应提交。首次搭建时的整套历史提示词可在[发行标签的原文](https://github.com/OmNell/AI-for-Design-Assets/blob/v1.1.27/docs/06-Codex分阶段提示词.md)查阅，不要重新初始化仓库。

## 使用方法

先复制通用段落，将方括号替换成具体需求。再接上相关工作包和验收段落。跨层变更应把相关模块一起核对。例如修改根目录解析，需同时检查预检、续传、正式路径、改名和巡检。

> 请基于当前工作区实现 [用户目标]，保留既有修改。先读取 docs/AGENTS.md、docs/QUESTIONS.md 及相关现行规范，核实源码版本、迁移头、入口、权限、开关和前后端数据流。用 [最小输入] 复现 [实际结果]，预期为 [验收结果]。列出影响范围后完成修改及测试。使用隔离测试目录，保护真实 NAS、密钥和生产数据。同步受影响的说明，汇报修改、验证和剩余限制。

## 一、基础环境与权限

### WP00 · NAS 现场探针

> 检查测试共享、账号 A/B、可写临时区和专用正式测试区。先验证参数和隔离边界，使用现有探针测试签名 SMB、权限差异、同共享移动和读写表现。记录时间、测试范围、失败类别及清理结果。缺少现场环境时只执行模拟测试并保留待验栏。

[现场手册](../scripts/probe/README.md) · [结果记录](../scripts/probe/RESULT.md) · [契约夹具](../backend/tests/nas/conftest.py)

### WP01 · 启动、配置和迁移

> 复核配置加载顺序、相对目录、密钥、日志、SQLite WAL、启动迁移及健康检查。做空库初始化、旧库副本升级、重复启动、异常配置与不可用数据库用例。历史密钥不可自动覆盖。新增表或字段同时更新数据字典及备份恢复校验。

[入口](../backend/app/main.py) · [配置](../backend/app/config.py) · [数据库](../backend/app/db/database.py) · [启动回归](../backend/tests/integration/test_app.py)

### WP02 · NAS 会话与文件

> 对照模拟文件系统和真实 SMB 的路径、ACL、并发、会话失效和目录边界。核对正式区、临时区和备份区，验证用户隔离、系统账号范围、只读恢复及共享地址切换。不要对真实业务目录运行写入测试。

[文件系统](../backend/app/services/nas/) · [存储配置测试](../backend/tests/integration/test_nas_settings.py) · [会话测试](../backend/tests/unit/test_nas_local_pool.py)

### WP03 · 登录、角色与功能开关

> 检查默认上传身份、管理员初始化、同名账号冲突、停用和退出。按当前角色、会话、开关及 NAS 权限判断可用操作。分别测试路由直达和 API 请求。开关管理要求已绑定 ID 和精确登录名，暂停后需验证在途任务和恢复行为。

[登录测试](../backend/tests/integration/test_auth_roles.py) · [开关测试](../backend/tests/integration/test_feature_flags.py) · [前端入口](V1.1-前端改造.md)

## 二、上传与核对

### WP04 · 命名、预检和续传

> 使用 [目录样例] 验证前后端解析一致。覆盖短横线、旧下划线、含数字段的编号、历史 H 号、企业分部、项目同名、空目录及最终路径长度。核对阻断、提醒和已确认项。验证分片重放、校验失败、断网恢复、登录自然过期、主动退出、同设备和跨设备边界。

[命名规则](01-命名规范.md) · [解析器](../backend/app/services/project_folder.py) · [上传测试](../backend/tests/integration/test_upload.py)

### WP05 · 后台任务和主图缓存

> 检查任务入队、执行、异常恢复、暂停和重复执行。核对不同尺寸缩略图、EXIF 处理、指纹绑定、缓存失效、读取鉴权和缺图重建。分别模拟进程中断、损坏原图和临时会话丢失，确认旧图不能冒充新版。

[任务服务](../backend/app/services/jobs/) · [缩略图任务回归](../backend/tests/integration/test_thumbnails_jobs.py)

### WP06 · 预描述、视觉打标和字段

> 按主图及预描述版本检查识别触发条件。确认识别返回与当前指纹、版本一致，保留 AI 原值和人工值。测试 11 个固定字段、自由描述、套装建议、失败重试、告警、脱敏和用量。模型测试需区分模拟与真实计费。

[预描述测试](../backend/tests/integration/test_pre_descriptions.py) · [AI 流程](../backend/tests/integration/test_ai_pipeline.py) · [字段字典](../backend/app/services/ai/field_catalog.py)

### WP07 · 标签核对与送审

> 验证逐项确认、明确未知、批量修改、套装无关联确认、交接及换图后的重新识别。检查保存冲突、追加主图、移除草稿、重复提交和超时后的回执。冻结版本应保持提交时的资料，不能用后续修改覆盖旧证据。

[核对回归](../backend/tests/integration/test_review.py) · [提交回执](../backend/tests/integration/test_submission_receipts.py)

## 三、审核、发布与资产使用

### WP08 · 两级审核及企业树

> 复核普通成员对行业、企业、简称的维护，测试停用、并发版本和业务只读。对审批另测领取冲突、逐件确认、路径核定、驳回重提、发起人兼任审核、同轮双人隔离和终审前终止。保留审核意见及路径调整记录。

[企业树测试](../backend/tests/integration/test_company_map.py) · [审核测试](../backend/tests/integration/test_two_stage_review.py)

### WP09 · 首次发布

> 针对 [执行阶段] 注入中断，验证身份预分配、文件与档案、关系、综合向量、发布凭据和数据库可见性的先后顺序。检查原终审恢复、重复运行、已完成项复用及部分失败不可见。独立字段索引的缺失不得误作首次综合向量成功。

[首次入库](../backend/tests/integration/test_ingest.py) · [一致性](../backend/tests/integration/test_ingest_consistency.py) · [存储规则](05-数据存储与向量关系.md)

### WP10 · 资产访问和二创

> 区分工作台正式项目与 NAS 实时目录。逐入口检查预览、下载、永久链接、范围请求、旧版身份、异常提示和访问留痕。二创另测默认关闭、授权来源、会话归属、生成前确认、方案变更、原图外发权限及导出边界。

[正式资产](../backend/tests/integration/test_catalog_access.py) · [实时浏览](../backend/tests/integration/test_nas_browser.py) · [二创](../backend/tests/integration/test_product_remix.py)

### WP11 · 检索与索引

> 使用跨品类、同色异品、品类口语、场景、包装、单品与真实套装成员构造正反例。分开核查快速模式、AI 自动判断和人工优先或必须。追踪脱敏、理解、分组、字段、综合向量、关系和本地评分。不能用单个词的特例修正通用问题。展示每个误收或漏收对象的证据和限分原因。

> 测试 90、70、50、30 边界、空档跳过、数据跨页、会话失效、权限变化及重试。展开不得再次调用模型。覆盖旧库未建字段索引、构建中断、发布增量、模型切换、失败回退和计量。使用匿名考卷，分别记录应返、可返、禁返、顺序与费用，不把余弦值当作概率。

[检索方案](04-检索方案.md) · [端到端测试](../backend/tests/integration/test_search_v21.py) · [索引回归](../backend/tests/integration/test_field_indexes.py) · [评分规则](AI检索-评分规则.md)

### WP12 · 入库后操作

> 核对草稿类型、互斥范围、源文件指纹和目标路径。分别测试纯资料补充、换图、变更标签和成员、移动、作废、恢复以及两种物理删除路径。验证预览和实际执行范围一致，保留原商品身份、历史、旧链接和恢复检查点。失败期间检查旧版本的可访问性。

[申请测试](../backend/tests/integration/test_postop_drafts.py) · [执行测试](../backend/tests/integration/test_postop_execution.py) · [范围清单](../backend/tests/unit/test_postop_manifest.py)

## 四、运维、统计与交付

### WP13 · 看板、巡检、备份与恢复

> 看板按北京时间核对上传人、实际文件、批次、容量、敏感操作及检索意图。验证个人与团队边界、旧数据缺项、排除账号、导出审计及跨日去重。巡检和恢复在隔离库核对发布证据、身份冲突、只读权限、备份有效性和回滚。临时区清理先预览，执行前重查任务和批次。

[看板](../backend/tests/integration/test_usage_dashboard.py) · [使用记录](../backend/tests/integration/test_usage_records.py) · [维护](../backend/tests/integration/test_maintenance.py) · [增量恢复](../backend/tests/integration/test_incremental_recovery.py)

### WP14 · 版本、安装和发布

> 仅在本次要求发布时迭代版本。核对远端和本地差异、变更日志、依赖锁、前后端版本、迁移头和源卷版本。用同一提交构建原生服务包与 Docker 离线包，核对摘要和镜像身份，演练旧卷复制、健康检查与回退。明确区分打包验证与 Windows 实机验证。发布后复核标签、附件与下载地址。

[部署手册](../deploy/README.md) · [版本检查](../backend/tests/unit/test_release_version.py) · [Docker 兼容测试](../backend/tests/unit/test_windows_docker_release.py)

## 验收与交接模板

> 请交付 [原问题及样本]、[实际改动及文件]、[验证命令与结果]、[未验证环境]、[是否需要迁移、开关或管理员操作]、[回退方法]。涉及接口、字段或目录时同步相应清单。历史验收数字保留原版本和日期。不要将模拟测试、手工推断、真实环境结果混写。

运行方法见[根目录](../README.md#测试与构建)。跨工作包规则见[50 项及新增规则矩阵](V1-规则覆盖矩阵.md)。仍需现场复核的内容见[验收报告](V1-验收报告.md)。
