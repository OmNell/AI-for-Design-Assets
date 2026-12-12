"""工作台可独立控制的能力，标识随版本保持稳定。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Feature:
    key: str
    label: str
    package: int
    impact: str
    default_enabled: bool = True



FEATURES: dict[str, Feature] = {
    "workbench.business_access": Feature("workbench.business_access", "普通业务入口", 1, "暂停新业务操作和普通业务读取。既有批次状态、已开始上传的受控续传、管理员诊断和控制入口保留。SQLite、迁移、密钥、配置加载、健康接口和日志写入常驻。"),
    "nas.browse": Feature("nas.browse", "实时浏览", 2, "分别控制实时目录和详情、预览及下载。权限仍通过本人 NAS 会话判断。安全路径检查和会话管理常驻。"),
    "nas.preview": Feature("nas.preview", "实时预览", 2, "分别控制实时目录和详情、预览及下载。权限仍通过本人 NAS 会话判断。安全路径检查和会话管理常驻。"),
    "nas.download": Feature("nas.download", "实时下载", 2, "分别控制实时目录和详情、预览及下载。权限仍通过本人 NAS 会话判断。安全路径检查和会话管理常驻。"),
    "nas.connection_test": Feature("nas.connection_test", "手动连接测试", 2, "分别暂停对应动作。配置候选目录查看、已有连接和待重启状态仍按现有授权和运维限制执行。"),
    "nas.config_apply": Feature("nas.config_apply", "应用存储配置", 2, "分别暂停对应动作。配置候选目录查看、已有连接和待重启状态仍按现有授权和运维限制执行。"),
    "auth.business_login": Feature("auth.business_login", "普通业务登录", 3, "前者暂停其他账号建立新会话，已登录用户继续受业务开关和正常会话限制。后者暂停角色修改和账号启停，保留只读列表。"),
    "admin.roles_edit": Feature("admin.roles_edit", "角色编辑", 3, "前者暂停其他账号建立新会话，已登录用户继续受业务开关和正常会话限制。后者暂停角色修改和账号启停，保留只读列表。"),
    "upload.new_project": Feature("upload.new_project", "新项目上传", 4, "暂停新建对应批次，历史项目同时依赖新项目上传。已经建立的批次可按原权限分片、校验、续传和终止。补充由 WP12 控制。"),
    "upload.historical_project": Feature("upload.historical_project", "无公司编号的历史项目上传", 4, "暂停新建对应批次，历史项目同时依赖新项目上传。已经建立的批次可按原权限分片、校验、续传和终止。补充由 WP12 控制。"),
    "thumbnail.batch_generate": Feature("thumbnail.batch_generate", "批次缩略图生成", 5, "暂停新生成和重试。已有缩略图仍按原权限显示，原图和待处理记录保留。队列引擎常驻，任务由各自所属功能控制。"),
    "ai.batch_tag": Feature("ai.batch_tag", "视觉打标与 AI 套装推荐", 6, "当前打标与套装推荐由同一流程产生，合为一个运行开关。重试开关控制单张和整批的人工触发，也要核对打标开关。已有识别证据保留。"),
    "ai.retry": Feature("ai.retry", "人工主动重试", 6, "当前打标与套装推荐由同一流程产生，合为一个运行开关。重试开关控制单张和整批的人工触发，也要核对打标开关。已有识别证据保留。"),
    "ai.pre_description": Feature("ai.pre_description", "主图预描述编辑和确认", 6, "分开控制描述、配置和测试。新主图缺预描述或识别证据时按原规则等待。模型连接测试单独标明会调用外部服务。"),
    "ai.config_edit": Feature("ai.config_edit", "百炼参数编辑", 6, "分开控制描述、配置和测试。新主图缺预描述或识别证据时按原规则等待。模型连接测试单独标明会调用外部服务。"),
    "ai.connection_test": Feature("ai.connection_test", "模型连接测试", 6, "分开控制描述、配置和测试。新主图缺预描述或识别证据时按原规则等待。模型连接测试单独标明会调用外部服务。"),
    "review.edit": Feature("review.edit", "编辑与确认标签", 7, "停止对应写操作，核对页已有数据按权限可查。批量编辑同时依赖单项编辑。未确认字段和关系仍按原规则拦截提交。"),
    "review.bulk_edit": Feature("review.bulk_edit", "批量修改", 7, "停止对应写操作，核对页已有数据按权限可查。批量编辑同时依赖单项编辑。未确认字段和关系仍按原规则拦截提交。"),
    "review.relations": Feature("review.relations", "人工确认套装关系", 7, "停止对应写操作，核对页已有数据按权限可查。批量编辑同时依赖单项编辑。未确认字段和关系仍按原规则拦截提交。"),
    "review.append_image": Feature("review.append_image", "追加主图", 7, "停止对应写操作，核对页已有数据按权限可查。批量编辑同时依赖单项编辑。未确认字段和关系仍按原规则拦截提交。"),
    "review.remove_image": Feature("review.remove_image", "移除主图", 7, "停止对应写操作，核对页已有数据按权限可查。批量编辑同时依赖单项编辑。未确认字段和关系仍按原规则拦截提交。"),
    "review.submit": Feature("review.submit", "提交和驳回后重提", 7, "适用普通批次及正式资产变更批次。关闭后保留待核对或已驳回状态。"),
    "audit.first": Feature("audit.first", "初审", 8, "暂停对应级的领取、通过和驳回，保留队列和既有意见。位置编辑同时依赖终审。读取、合法释放已领取批次、快照校验与角色约束继续有效。"),
    "audit.final": Feature("audit.final", "终审", 8, "暂停对应级的领取、通过和驳回，保留队列和既有意见。位置编辑同时依赖终审。读取、合法释放已领取批次、快照校验与角色约束继续有效。"),
    "audit.destination_edit": Feature("audit.destination_edit", "终审核定位置", 8, "暂停对应级的领取、通过和驳回，保留队列和既有意见。位置编辑同时依赖终审。读取、合法释放已领取批次、快照校验与角色约束继续有效。"),
    "ingest.publish": Feature("ingest.publish", "首次入库发布", 9, "首次入库发布关闭后，尚未终审通过的批次留在待终审。必须生成的新向量暂停后，批次不能提前发布。已合格的向量可按原规则复用。发号、档案、链接、校验与版本切换是同一次发布的步骤。"),
    "embedding.required": Feature("embedding.required", "必要向量生成", 9, "首次入库发布关闭后，尚未终审通过的批次留在待终审。必须生成的新向量暂停后，批次不能提前发布。已合格的向量可按原规则复用。发号、档案、链接、校验与版本切换是同一次发布的步骤。"),
    "catalog.remix": Feature("catalog.remix", "库内产品二创", 10, "控制会话、模型调用、二创结果和导出。关闭后保留历史。", False),
    "catalog.browse": Feature("catalog.browse", "正式资产浏览", 10, "浏览包括历史版本列表。预览包括正式资产缩略图。下载覆盖单文件、批量、HEAD、Range 和永久链接下载。永久链接暂停时保留原 ID 和映射，恢复后原链接仍可解析。"),
    "catalog.preview": Feature("catalog.preview", "正式资产预览", 10, "浏览包括历史版本列表。预览包括正式资产缩略图。下载覆盖单文件、批量、HEAD、Range 和永久链接下载。永久链接暂停时保留原 ID 和映射，恢复后原链接仍可解析。"),
    "catalog.download": Feature("catalog.download", "正式文件下载", 10, "浏览包括历史版本列表。预览包括正式资产缩略图。下载覆盖单文件、批量、HEAD、Range 和永久链接下载。永久链接暂停时保留原 ID 和映射，恢复后原链接仍可解析。"),
    "catalog.permanent_links": Feature("catalog.permanent_links", "永久链接入口", 10, "浏览包括历史版本列表。预览包括正式资产缩略图。下载覆盖单文件、批量、HEAD、Range 和永久链接下载。永久链接暂停时保留原 ID 和映射，恢复后原链接仍可解析。"),
    "search.quick": Feature("search.quick", "快速匹配", 11, "两种检索独立操作。关闭单一模式后页面显示该模式暂停，API 按实际模式校验。结果摘要仍按原权限规则提供，点击详情、预览和下载时分别检查对应功能。"),
    "search.semantic": Feature("search.semantic", "AI 语义检索", 11, "两种检索独立操作。关闭单一模式后页面显示该模式暂停，API 按实际模式校验。结果摘要仍按原权限规则提供，点击详情、预览和下载时分别检查对应功能。"),
    "postop.supplement": Feature("postop.supplement", "补充", 12, "暂停新建补充批次，包括输入已入库编号自动转补充。包含替换的批次同时检查替换开关。"),
    "postop.replace": Feature("postop.replace", "替换", 12, "暂停为已有资料选择替换或为主图选择原商品。纯新增及冲突另存仍可使用。"),
    "postop.rename_project": Feature("postop.rename_project", "项目改名", 12, "分别识别目标，商品改名包括随之改名的主图。通过改标签接口修改商品名也检查商品改名。变更企业或分类时同时检查移动能力。"),
    "postop.rename_product": Feature("postop.rename_product", "商品改名", 12, "分别识别目标，商品改名包括随之改名的主图。通过改标签接口修改商品名也检查商品改名。变更企业或分类时同时检查移动能力。"),
    "postop.retag": Feature("postop.retag", "改标签与描述", 12, "分别检查同一批次里的实际变更。作废与换图后的必要关系校正属于原操作的完整性步骤。"),
    "postop.update_relations": Feature("postop.update_relations", "调整套装关系", 12, "分别检查同一批次里的实际变更。作废与换图后的必要关系校正属于原操作的完整性步骤。"),
    "postop.move": Feature("postop.move", "移动", 12, "暂停目录迁移和企业、行业、中标归属的调整。恢复中的正常回原位由恢复开关控制，额外更改分类还要校验移动。"),
    "postop.void_item": Feature("postop.void_item", "作废商品或文件", 12, "按申请对象和范围匹配。各操作继续强制双审，作废套装继续按现有规则处理关系。"),
    "postop.void_project": Feature("postop.void_project", "作废整项目", 12, "按申请对象和范围匹配。各操作继续强制双审，作废套装继续按现有规则处理关系。"),
    "postop.restore": Feature("postop.restore", "恢复作废资产", 12, "按申请对象和范围匹配。各操作继续强制双审，作废套装继续按现有规则处理关系。"),
    "postop.purge": Feature("postop.purge", "物理删除", 12, "同时控制普通物理删除及作废时申请的立即物理删除。暂停后拦截新申请和终审执行，正在删除的任务在检查点暂停。"),
    "ops.inspection_schedule": Feature("ops.inspection_schedule", "自动巡检", 13, "自动与手动分别控制，单项目和批量修复使用同一开关。历史报告和异常查看继续按原角色授权。"),
    "ops.inspection_manual": Feature("ops.inspection_manual", "手动巡检", 13, "自动与手动分别控制，单项目和批量修复使用同一开关。历史报告和异常查看继续按原角色授权。"),
    "ops.findings_ack": Feature("ops.findings_ack", "确认巡检异常", 13, "自动与手动分别控制，单项目和批量修复使用同一开关。历史报告和异常查看继续按原角色授权。"),
    "ops.archive_repair": Feature("ops.archive_repair", "档案修复申请", 13, "自动与手动分别控制，单项目和批量修复使用同一开关。历史报告和异常查看继续按原角色授权。"),
    "ops.backup_schedule": Feature("ops.backup_schedule", "定时备份", 13, "按触发来源独立生效。暂停时显示最后一次成功备份及下一次计划时间。恢复使用 WP14 的能力。"),
    "ops.backup_manual": Feature("ops.backup_manual", "手动备份", 13, "按触发来源独立生效。暂停时显示最后一次成功备份及下一次计划时间。恢复使用 WP14 的能力。"),
    "ops.backup_on_publication": Feature("ops.backup_on_publication", "发布后备份", 13, "按触发来源独立生效。暂停时显示最后一次成功备份及下一次计划时间。恢复使用 WP14 的能力。"),
    "ops.backup_download": Feature("ops.backup_download", "下载备份", 13, "按触发来源独立生效。暂停时显示最后一次成功备份及下一次计划时间。恢复使用 WP14 的能力。"),
    "ops.cleanup_execute": Feature("ops.cleanup_execute", "清理临时区", 13, "分别暂停对应写操作。保留已有诊断、读取和清理预览。清理执行仍须满足原有目标限制和确认。"),
    "ops.owner_change": Feature("ops.owner_change", "调整批次责任人", 13, "分别暂停对应写操作。保留已有诊断、读取和清理预览。清理执行仍须满足原有目标限制和确认。"),
    "ops.company_map_edit": Feature("ops.company_map_edit", "企业对照表编辑", 13, "暂停所有账号新增、修改、移动和删除行业或企业的操作。仍可查看对照表和选择归属企业。"),
    "ops.tag_fields_edit": Feature("ops.tag_fields_edit", "标签字段配置", 13, "分别暂停对应写操作。保留已有诊断、读取和清理预览。清理执行仍须满足原有目标限制和确认。"),
    "ops.system_settings_edit": Feature("ops.system_settings_edit", "系统参数编辑", 13, "分别暂停对应写操作。保留已有诊断、读取和清理预览。清理执行仍须满足原有目标限制和确认。"),
    "ops.oplog_export": Feature("ops.oplog_export", "导出操作日志", 13, "日志查询和写入保留。后台重试也须检查原任务所属功能，避免绕过暂停。"),
    "ops.searchlog_export": Feature("ops.searchlog_export", "导出搜索日志", 13, "日志查询和写入保留。后台重试也须检查原任务所属功能，避免绕过暂停。"),
    "ops.usage_dashboard": Feature("ops.usage_dashboard", "使用看板", 13, "开放汇总和本人上传记录。管理员还可查看成员、全部上传和敏感操作，并导出日报。暂停后关闭看板查询与导出，保留数据采集和日志记录。"),
    "ops.job_retry": Feature("ops.job_retry", "后台任务手动重试", 13, "日志查询和写入保留。后台重试也须检查原任务所属功能，避免绕过暂停。"),
    "ops.thumbnail_rebuild": Feature("ops.thumbnail_rebuild", "正式缩略图重建", 13, "正式缩略图独立于批次缩略图。关闭重建时暂停新建、补齐和重试。索引取消及经原校验的回滚保留为恢复操作。"),
    "ops.vector_rebuild": Feature("ops.vector_rebuild", "正式和候选索引重建与补齐", 13, "正式缩略图独立于批次缩略图。关闭重建时暂停新建、补齐和重试。索引取消及经原校验的回滚保留为恢复操作。"),
    "ops.vector_switch": Feature("ops.vector_switch", "正式索引切换", 13, "正式缩略图独立于批次缩略图。关闭重建时暂停新建、补齐和重试。索引取消及经原校验的回滚保留为恢复操作。"),
    "recovery.scan": Feature("recovery.scan", "手动扫描并生成恢复计划", 14, "分别暂停对应动作。状态、历史报告、启动诊断和只读备份检测保留。应用计划仍校验指纹、发布凭据、版本和必要向量。"),
    "recovery.stage": Feature("recovery.stage", "暂存备份", 14, "分别暂停对应动作。状态、历史报告、启动诊断和只读备份检测保留。应用计划仍校验指纹、发布凭据、版本和必要向量。"),
    "recovery.apply": Feature("recovery.apply", "应用恢复计划", 14, "分别暂停对应动作。状态、历史报告、启动诊断和只读备份检测保留。应用计划仍校验指纹、发布凭据、版本和必要向量。"),
}

DEPENDENCIES = {
    "catalog.remix": ("catalog.browse", "catalog.preview"),
    "upload.historical_project": ("upload.new_project",),
    "ai.retry": ("ai.batch_tag",),
    "review.bulk_edit": ("review.edit",),
    "audit.destination_edit": ("audit.final",),
    "postop.replace": ("postop.supplement",),
}
