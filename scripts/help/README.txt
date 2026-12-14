设计资产工作台 · 一次性帮助资料包

本包来自 v1.1.27 实操课堂和岗位手册。工作台 v1.1.28 开始支持独立资料包，应用版本号与教学资料版本号可以不同。
资料包含导览和六节实操课、完整操作手册、五份岗位手册和一张单批交接检查表。登录前就能阅读和观看，请只在授权内网使用。

首次部署
1. 在工作台所在的 Windows 主机安装或升级应用。Docker 版和原生服务版二选一，等待健康检查通过。
2. 用 Get-FileHash -Algorithm SHA256 核对资料包 ZIP 与随附校验文件。把整个 ZIP 解压到安装目录以外的本地目录。
3. 打开管理员 Windows PowerShell，进入刚解压的目录。按部署方式执行下面的一条命令。

Docker Desktop（Linux 容器）
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install-Help.ps1 -Target Docker

Windows 原生服务
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install-Help.ps1 -Target Windows

原生服务使用自定义安装路径时，在上述 Windows 命令末尾追加 -Root 'D:\NASDesignWorkbench'，路径改为该服务的实际安装根目录。

4. 不用重启。刷新工作台，在登录页和登录后的顶栏打开“帮助”。选择“操作手册”阅读或下载 PDF，选择“视频教学”直接播放对应章节。
若浏览器限制有声自动播放，点击“开启解说”或播放按钮。也可直接在工作台网址末尾加 /help/ 查看。

后续升级
只安装需要的应用升级包。Docker 使用固定卷 nas-design-workbench-help，原生服务使用安装根目录下的 help 文件夹。
请保留此卷或文件夹及原始教学资料包。不要把资料放在版本发布目录，也不要清空 Docker 卷。
同一资料包可重复执行以校验或补齐缺失文件。若已有文件不同，脚本会停止并保留原文件。遇到这种情况先核实资料来源和版本，切勿直接删除工作台数据。
