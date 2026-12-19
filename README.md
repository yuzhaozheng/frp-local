# FRP 隧道台（frp-manager）

> 运行在 Windows 本机的 FRP 内网穿透观测、配置管理与开机自启动工具。浏览器访问 `http://127.0.0.1:18765/`，使用访问密钥登录。

## 一、项目简介

FRP 隧道台是一个轻量的本地 Web 管理面板：它扫描并纳管本机正在运行的 `frpc.exe` 进程，把每条内网穿透隧道的「本机服务 → 公网入口」链路状态展示出来，并提供增删改查、启停/重启、日志查看、开机自启动等操作；面板本身带访问密钥登录保护。

它**不替代 frp，也不改动 frps**：

- 流量仍由 `frpc.exe` ↔ `frps` 转发，面板只负责管理和观测。
- 不需要修改服务器上的 `frps.toml`，也不需要在服务器安装任何 agent。
- 核心只依赖 Python 3.8+ 标准库；SSH 服务器观测为可选功能，需要 `paramiko`。
- 新增 TCP/UDP 隧道的公网端口需要自行在云服务器安全组/防火墙放行；HTTP 隧道复用 vhost 端口。

它解决五个问题：

1. **观测**：本机有多少条内网穿透、哪些 frpc 在运行、本机目标服务和公网入口是否连通。
2. **CRUD**：在网页里新增、编辑、删除隧道，启停或重启对应 frpc 进程。
3. **本机项目管理**：登记隧道本机端指向的程序或服务（启动命令、工作目录、可选端口、是否依赖 Docker），由面板启动 / 停止 / 重启、查看日志和按自启开关自动拉起。
4. **自启动**：登录 Windows 后自动在后台启动面板，并拉起开启了「自启」的隧道和本机项目；依赖 Docker 的项目会先拉起 Docker Desktop 并等待引擎就绪，再启动项目；异常退出会按退避间隔自动重启。
5. **服务器观测与测通（可选）**：通过 SSH 查看远端 `frps.service` 状态、内存、监听端口、连接数和 `journalctl` 日志，必要时重启 frps；查看服务器上 Docker 容器列表（状态、镜像、端口映射、Compose 项目）及单个容器日志；配置完成后可一键「测通」，逐项校验 frpc 程序、控制端口、SSH、frps 服务与监听端口，并比对服务器 `frps.toml` 与本机的 Token / TLS / 端口配置是否一致。

它**不做什么**：不转发流量、不修改服务器 frps 配置、不做多用户/角色权限。面板提供单密钥登录，但如果要暴露到公网，仍建议再加 HTTPS 反向代理和 IP 白名单。

## 二、整体结构

```text
浏览器（http://127.0.0.1:18765）
        │  HTTP / JSON + 会话 Cookie（登录后）
        ▼
frp_manager.py + frp_panel/  （根目录薄入口 + 核心包，监听 127.0.0.1:18765）
   ├── data/access_key.json     访问密钥的 PBKDF2 哈希 + 随机盐（不存明文）
   ├── data/config.json         面板设置 + 隧道定义
   ├── data/configs/<id>.toml   为每条隧道生成的 frpc 配置
   ├── data/logs/<id>.log       每条隧道的 frpc 日志
   ├── data/projects.json       本机项目定义（启动命令 / 工作目录 / 端口 / Docker 依赖）
   ├── data/project_pids.json   面板启动的项目进程 PID（重启后接管用）
   ├── data/logs/projects/<id>.log  项目程序标准输出 / 错误输出
   ├── data/manager.log         面板自身日志
   │
   ├── 本机 frpc.exe × N  ──TLS──►  frps（你的服务器）  ──►  公网入口
   │        │
   │        └──► 本机服务（localIP:localPort）
   │
   └── SSH 22（可选，paramiko）──►  systemctl / ps / ss / journalctl
```

## 三、访问密钥与登录

- **访问密钥**：面板启动后默认进入登录页，输入访问密钥后获得会话 Cookie（`frp_session`，`HttpOnly`、`SameSite=Lax`，有效期 7 天，面板重启后需重新登录）。
- **密钥存储**：只在 `data/access_key.json` 保存 PBKDF2-HMAC-SHA256（200,000 次迭代）哈希与随机盐，不保存明文；接口不返回密钥或哈希。
- **首次初始化**：
  - 如果 `data/access_key.json` 不存在，优先使用环境变量 `FRP_MANAGER_ACCESS_KEY`；否则自动生成随机密钥，写入 `data/access_key_initial.txt`，同时在 `data/manager.log` 记录一次。登录后可在「设置 → 访问密钥」修改，修改后初始密钥文件会被删除。
  - 也可以用 `python frp_manager.py` 的 `--access-key` 参数在首次启动时指定（见「命令行参数」）。
- **修改密钥**：登录后在「设置 → 访问密钥」输入新密钥（至少 6 位）并点「更新访问密钥」；更新后其他已登录设备需用新密钥重新登录，当前会话保持有效。
- **防暴力尝试**：同一来源 5 分钟内连续输错 8 次后，登录接口返回 `429` 并短暂锁定。
- **防跨站请求**：所有写操作校验 `Origin` 与 `Host` 同源；响应附带 `X-Content-Type-Options`、`X-Frame-Options: DENY`、`Referrer-Policy` 与 `Content-Security-Policy`。
- **忘记密钥**：退出面板，删除 `data/access_key.json`（或先备份），重新启动面板；新的初始密钥会写入 `data/access_key_initial.txt` 和 `data/manager.log`。

> 本仓库不包含任何真实密钥、token、服务器 IP 或本机路径；`data/` 已加入 `.gitignore`。

## 四、快速开始

### 环境要求

- Windows 10/11，Python 3.8 及以上（需带 `python` 或 `py` 启动器）。
- 本机已安装 frp 客户端（`frpc.exe`）及至少一份 `frpc*.toml` 配置。
- 可选：`paramiko`（SSH 服务器观测）、`gcc`（仅 Linux 下跑自动化测试需要）。

### 启动方式

所有启动与维护脚本统一放在 `scripts/`；Python 入口仍为根目录的 `frp_manager.py`。

| 文件 | 作用 | 说明 |
| --- | --- | --- |
| `scripts/启动面板.bat` | 前台启动（推荐首次使用） | 自动查找 Python：先 `python`，再 `py -3`，再 `%LOCALAPPDATA%\Programs\Python\Python3*`、`%ProgramFiles%\Python3*`、`C:\Python3*`；自动打开浏览器；**黑窗口要保持打开**，关闭窗口或 Ctrl+C 即退出面板（已启动的 frpc 不会被强制结束）；找不到 Python 会提示并暂停 |
| `scripts/启动面板(隐藏).vbs` | 后台无窗口启动 | 用 `pythonw.exe` 或 `pyw.exe` 启动；找不到时弹出提示框 |
| `scripts/打开面板.url` | 仅打开面板页面 | **不会启动服务**；面板未运行时打开会看到 `ERR_CONNECTION_REFUSED` |
| `scripts/install_deps.bat` | 安装可选依赖 `paramiko` | 安装后重启面板，才能使用 SSH 服务器观测 |

启动成功的标志：控制台出现 `FRP 隧道台 已启动：http://127.0.0.1:18765/`，并且项目下生成 `data/` 目录（含 `data/manager.log`）。

> Windows 的 `.bat`、`.url` 使用 CRLF 换行（批处理标签在 LF 换行下可能无法跳转）；`.vbs` 必须使用 UTF-16LE（带 BOM）+ CRLF 保存，否则 WScript 在中文系统上会按 GBK 解析 UTF-8 文本并报「语句未结束」。

### 首次启动配置

1. 首次启动如果 `data/config.json` 不存在，会扫描 `frp_dir`（默认 `%USERPROFILE%\frp_0.61.0_windows_amd64`）下所有 `*.toml`，跳过 `frps.toml`，读取 `serverAddr / serverPort / auth / transport.tls / [[proxies]]` 写入 `data/config.json`；导入的隧道默认 `auto_start = true`。
2. 如果 frp 不在默认目录，或服务器地址/端口/token 与导入结果不同：登录后在「设置」中修改 **frp 运行目录**、**frpc 程序名或路径**、**frps 服务器地址 / bindPort / 公网访问地址 / HTTP vhost 端口 / 认证 Token / TLS**，保存即可。也可以用环境变量 `FRP_MANAGER_FRP_DIR` 指定目录。
3. 已有 `data/config.json` 时直接加载，不会重复导入，也不会修改原有 `frpc*.toml`。
4. 在「设置 → 服务器 SSH 观测」填写 SSH 主机、端口、用户名、密码（或私钥路径）后，服务器面板才会显示 frps 状态与日志。

> 重置面板数据：退出面板，备份后删除 `data/config.json`（或整个 `data/`），下次启动会重新导入；面板里新增的隧道记录会一起清空。

## 五、功能说明

### 1. 观测

- **本机 frpc 进程发现**：Windows 上用 PowerShell `Get-CimInstance Win32_Process -Filter "Name='frpc.exe'"` 读取 `ProcessId` 与 `CommandLine`，解析 `-c 配置.toml`，读取配置里的代理名，与面板隧道逐条匹配；PowerShell 失败时退回 `wmic`。
- **顶栏指标**：「进程 x/y」= 运行中的 frpc 数 / 已纳管隧道总数；「本机服务 x/y」= 本机目标端口可连通数；「公网入口 x/y」= 公网入口探测可达数（UDP 不计入分母）。
- **未纳管进程**：无法对应到任何隧道的 `frpc.exe` 会在列表底部提示「检测到 N 个未纳管的 frpc 进程」，并列出 PID 与配置路径。
- **单条隧道观测**：
  - 进程：PID、是否运行、是否「已接管旧进程」；
  - 本机服务：TCP 连接 `localIP:localPort`（超时 0.6 秒）；
  - 公网入口：TCP 直接连接 `public_host:remotePort`（超时 1 秒）；HTTP 连接 `public_host:vhost 端口` 并携带 `Host: 自定义域名` 发 `GET /`（超时 1.6 秒），显示状态码和耗时；UDP 显示「无法主动探测」；
  - 日志：读取末尾 80 行，识别 `start proxy success` / `login to server success` / `login to server failed` 等；只有最近 60 秒内的错误才标记为「日志异常」，更早的错误视为历史错误已恢复，避免面板重启等一次性连接失败长期挂着异常标签。
- **自动刷新**：本机状态每 5 秒；服务器状态每 15 秒（后端缓存 12 秒）。未登录时不会轮询。
- **日志弹窗**：每 2.5 秒刷新，可选最近 100/200/500 行；接管旧进程时读取旧配置 `log.to` 指向的日志，重启后读取 `data/logs/<id>.log`。

### 2. CRUD

- **新增**：右上角「新增隧道」。支持 TCP / UDP / HTTP；可填本机地址与端口、服务器入口端口（TCP/UDP）、访问域名 / Host 重写 / 路径前缀（HTTP）、备注、是否自启、创建后是否立即启动。
- **编辑**：行内铅笔图标；保存后重写 `data/config.json` 和 `data/configs/<id>.toml`。运行中的隧道默认勾选「保存后立即重启」，停止的隧道可勾选「保存后立即启动」。
- **删除**：行内垃圾桶图标；先停止对应 frpc 进程，再删除隧道记录和生成的 TOML 文件（日志文件保留在 `data/logs/`）。
- **启停/重启**：行内按钮与顶部「全部启动 / 全部重启 / 全部停止」。
- **校验规则**：
  - 隧道名唯一，只允许字母、数字、点、下划线、短横线，最长 64 位；
  - 端口 1–65535；本机地址只填 IPv4 或主机名，不带端口；
  - TCP/UDP 的服务器入口端口不能重复，也不能占用 frps 的 `server_port` / `vhost_http_port`；
  - HTTP 必须至少填一个域名（可填服务器 IP），不能带 `http://`、端口或路径；两条 HTTP 隧道共用同一域名时，必须设置不同的路径前缀；
  - 不校验云安全组：新增 TCP/UDP 公网端口需要自行放行。

### 3. 开机自启动

面板提供两个层级，互相独立：

1. **面板自启动**：顶栏「开机自启」按钮或「设置 → 管理面板」。开启后在当前用户启动文件夹写入 `FRP-Tunnel-Manager.vbs`，用 `pythonw.exe` 启动 `frp_manager.py --autostart --no-browser --port 18765`。
2. **单条隧道自启**：行内「自启」开关，决定面板启动时是否自动拉起该隧道。

机制：

- 登录 Windows 后，启动脚本在后台启动面板（无窗口）。
- `--autostart` 模式下守护线程先等待约 4 秒（让旧脚本可能拉起的 frpc 先出现，避免重复启动），然后每 2.5 秒检查一次：开启自启且未运行的隧道会被拉起；连续失败按 3s / 10s / 30s / 60s / 120s 退避。
- 用户手动点「停止」的隧道会被标记为抑制，不会自动拉起，直到手动启动或重启面板。
- 关闭面板自启动会删除启动文件夹里的 `FRP-Tunnel-Manager.vbs`。
- 这是「用户登录后自启动」，不需要管理员权限。若需要**无人登录也随系统启动**，需要改成 Windows 服务或配置自动登录。

### 4. 服务器 frps 观测（SSH，可选）

- 前置：本机安装 `paramiko`（`scripts/install_deps.bat`），在「设置 → 服务器 SSH 观测」填一次 SSH 密码（或私钥路径）。
- 密码使用 Windows DPAPI 加密后保存为 `ssh_password_enc`，接口只返回 `ssh_password_set`，不回显明文；面板日志不记录凭据。
- 展示内容：`systemctl show frps`（ActiveState、SubState、MainPID、启动时间、内存）、`ps`（运行时长、CPU）、`ss -lntp`（frps 监听端口）、`ss -tnp`（连接数）。
- 日志：`journalctl -u frps --no-pager -n N -o short-iso`，支持按关键词/隧道名筛选。
- 操作：重启 frps（`systemctl restart frps`，需二次确认；重启期间所有隧道会短暂断开并自动重连）。
- **Docker 容器观测**：主栏下方「服务器服务」面板（与「隧道链路」同列，右侧栏仍为「交换服务器」和「运行环境」）通过同一条 SSH 连接执行 `docker ps -a --no-trunc --format '{{json .}}'`，列出服务器上由 Docker 启动的服务：容器名、镜像、状态（`Up 2 hours` / `Exited ...`）、端口映射（自动合并 IPv4/IPv6 重复项）、Compose 项目 / 服务名；以自适应卡片网格排列，运行中的排在前面，标题显示「运行中 x / 共 y」。支持点击容器「日志」按钮查看 `docker logs --tail N`（100/200/500 行）。Docker 未安装、当前 SSH 用户无权限（不在 docker 组）或 daemon 未运行时，面板会给出对应提示而不是报错。仅观测，不提供启停 / 重启容器操作。

### 5. 链路测通

两个入口：交换服务器面板的「测通」按钮（使用已保存的设置），以及「设置」弹窗底部的「测通」按钮（**直接使用表单中当前填写的值测试**，无需先保存，也不会写入配置）。

后端 `POST /api/server/test` 逐项检测并返回结构化结果（通过 / 注意 / 未通过 / 跳过）：

1. **本机 frpc 程序**：`frp 运行目录` + `frpc 程序名或路径` 是否存在，找不到时回退 `PATH`。
2. **frps 控制端口**：从本机 TCP 直连 `server_addr:server_port`，报告耗时或失败原因（超时 / 连接被拒绝）。
3. **HTTP vhost 端口**：当 `vhost_http_port` 与 `server_port` 不同时单独测试。
4. **SSH 与服务器内部检查**（需 `paramiko` 与 SSH 凭据，否则标记「跳过」）：
   - SSH 登录；
   - `systemctl is-active <frps_service>` 服务状态；
   - `ss -lnt` 监听端口是否包含 frps 端口与 vhost 端口；
   - 读取服务器 `frps_config`（默认 `/opt/frp/frps.toml`），与本机设置比对 **Token**（`auth.token`）、**TLS**（`transport.tls.force`）、**端口**（`bindPort` / `vhostHTTPPort`）。Token 只在内存中比对，不会出现在返回值或日志里。
5. **隧道链路概况**：列出各隧道的进程、本机服务、公网入口探测结果，仅作参考，不计入服务器测通是否通过。

测通结果在弹窗内以清单展示：每项包含状态、详情与修复提示；顶部汇总通过 / 注意 / 未通过 / 跳过数量；服务器面板测通可点「重新测通」。

### 6. 本机项目管理

- 入口：左侧主栏「**本机项目**」面板（「隧道链路」与「服务器服务」之间），右上角有 Docker 状态、**启动 Docker** 与「新增项目」。
- 每条项目字段：`name`、`work_dir`（工作目录）、`command`（启动命令，单行，最长 500 字）、`port`（可选，本机端口）、`requires_docker`（是否依赖 Docker）、`auto_start`、`note`。
  - 名称和端口均不可与已有项目重复；命令和工作目录不能为空。
  - `port` 留空表示不检测端口；填写后由面板探测 `127.0.0.1:port` 是否可连通，用于判断就绪状态，并自动显示本机端口相同的隧道为「→ 隧道名」。
- 外部启动自动接管：
  - 如果项目端口已有进程监听，面板会读取监听进程的命令行，并与项目配置的启动命令、脚本路径和可执行程序进行匹配。
  - 匹配成功时视为项目已经运行，状态显示「运行中」并标记「已接管」；可直接停止、重启，重启后由面板重新启动并记录标准输出日志。
  - 匹配失败才显示「外部占用」，面板不会误杀不相关进程。
- Docker 前置条件：
  - 勾选「依赖 Docker」的项目在启动、重启和自启前，先检查本机 Docker 引擎；未就绪时自动启动 Docker Desktop 并等待 `docker info` 成功（最长约 150 秒），确认就绪后才执行项目启动命令。
  - 面板启动时先处理非 Docker 项目，再处理 Docker 依赖项目；多个 Docker 依赖项目会复用已经就绪的 Docker，不会重复启动。
  - 面板头部显示 Docker 状态，未运行时可直接点「启动 Docker」；Docker 未就绪时依赖项目显示「等待 Docker / Docker 不可用」，启动失败会进入自启退避重试。
  - 自动探测 `docker` 命令及常见安装目录（包括 `D:\Docker` 和 `Program Files\Docker`）；也可用环境变量 `FRP_MANAGER_DOCKER_CLI`、`FRP_MANAGER_DOCKER_DESKTOP` 指定 CLI 与 Docker Desktop 路径。
  - Windows 下可自动拉起 Docker Desktop；Linux/macOS 下只检测 Docker 引擎，不会自动启动 Docker Desktop。
- 启动：在当前用户权限下通过系统 shell 隐藏窗口执行（Windows 为 `cmd.exe /c`，Linux 为 `/bin/sh -c`），工作目录为 `work_dir`；标准输出和错误输出追加写入 `data/logs/projects/<id>.log`，启动后等待 0.8 秒，若进程立即退出会返回退出码和日志末尾几行。
- 状态：
  - **运行中**：面板托管的 PID 存活，或外部启动的进程已被成功识别接管，且端口（若配置）可连通；
  - **启动中**：PID 存活但端口尚未监听；
  - **外部占用**：端口被监听，但进程命令行与项目配置不匹配（不自动启动、不重复启动，也不能由面板停止）；
  - **等待 Docker / Docker 不可用**：项目声明依赖 Docker，但当前 Docker 引擎未就绪；
  - **已停止**：以上都不满足。
- 停止：Windows 用 `taskkill /PID <pid> /T /F` 结束进程树；Linux 杀整个进程组；手动停止后本次面板运行期间不会被自启逻辑拉起。
- 重启：先停止再启动。编辑运行中的项目并勾选「保存后立即重启」也会重启。
- 面板重启：不主动结束项目进程；重开后通过 `data/project_pids.json` 接管的 PID 存活状态继续识别，手动启动的项目会通过端口和命令行自动识别接管。删除项目会停止面板托管或已接管的进程，日志保留。
- 自启：开启后由守护线程按 3 / 10 / 30 / 60 / 120 秒退避重试自动拉起；端口已被外部程序占用时跳过。
- 日志弹窗：每 2.5 秒刷新，可选最近 100 / 200 / 500 行。
- 注意：请填写前台长期运行的命令（如 `python app.py`、`.\run.bat`）；`start xxx` 这类立即返回 shell 的写法进程 PID 会立刻消失，通常只能靠端口探测判断，若子进程命令行无法与配置匹配则显示「外部占用」。

## 六、核心流程

### 登录与会话

1. 页面加载后请求 `GET /api/auth/status`：未登录显示登录页，已登录进入控制台。
2. `POST /api/auth/login` 提交 `{"key": "..."}`；成功后后端创建随机会话令牌，返回 `Set-Cookie: frp_session=...; HttpOnly; SameSite=Lax; Max-Age=604800`。
3. 之后所有 `/api/*`（除 `/api/auth/status`、`/api/auth/login`、`/api/auth/logout`）都校验 Cookie；未登录或会话过期返回 `401 {"code":"unauthorized"}`，前端自动回到登录页。
4. `POST /api/auth/logout` 撤销当前会话并清除 Cookie。
5. 会话保存在内存中：面板重启后所有设备都需要重新输入访问密钥。

### 启动一条隧道

1. 前端 `POST /api/tunnels/<id>/start`。
2. 后端先检查进程是否已存在（按配置路径或代理名匹配）；已存在则直接返回「已在运行」。
3. 用 `data/config.json` 的全局设置 + 隧道字段渲染 `data/configs/<id>.toml`（含 `serverAddr`、`serverPort`、`auth`、`transport.tls`、`log.to`、`[[proxies]]`）。
4. 用 `frpc.exe -c <配置>` 以 `CREATE_NO_WINDOW` 脱离启动，工作目录为 `frp_dir`，日志写入 `data/logs/<id>.log`。
5. 等待约 0.9 秒检查是否立即退出；若退出，返回退出码和日志最后几行。
6. 前端刷新状态并展示 PID、探测结果和日志状态。

### 停止 / 重启 / 删除

- 停止：`taskkill /PID <pid> /T /F`（Linux 下为 SIGTERM/SIGKILL），轮询确认进程消失，并标记抑制自动拉起。
- 重启：停止后立即按当前配置重新启动；旧进程若是从旧配置启动的，会切换为面板生成的配置。
- 删除：先停止，再删除记录和 `data/configs/<id>.toml`。

### 旧进程接管

如果本机已有从旧配置/旧脚本启动的 frpc 在运行，面板通过命令行里的 `-c` 配置路径找到配置，再按 `[[proxies]]` 代理名匹配到隧道，标记为「已接管旧进程」，不会重复启动；查看日志时读取旧配置的 `log.to`。点击「重启」后会结束旧进程并用面板生成的配置启动。

## 七、HTTP 接口一览

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/auth/status` | 公开 | 返回 `{authenticated: true/false, app, version}` |
| POST | `/api/auth/login` | 公开 | `{"key": "访问密钥"}`，成功设置会话 Cookie |
| POST | `/api/auth/logout` | 公开 | 撤销当前会话并清除 Cookie |
| POST | `/api/auth/key` | 需要 | `{"new_key": "..."}`，更新访问密钥并撤销其他会话 |
| GET | `/api/state` | 需要 | 全部状态：设置（脱敏）、隧道及探测结果、汇总、未纳管进程、自启动状态、路径 |
| GET | `/api/tunnels` | 需要 | 仅隧道状态列表 |
| POST | `/api/tunnels` | 需要 | 新增隧道（`start_now` 可选） |
| PUT | `/api/tunnels/<id>` | 需要 | 编辑隧道（`restart` 可选，运行中立即重启） |
| DELETE | `/api/tunnels/<id>` | 需要 | 删除隧道（先停止进程） |
| POST | `/api/tunnels/<id>/start` | 需要 | 启动 |
| POST | `/api/tunnels/<id>/stop` | 需要 | 停止（抑制自启自动拉起） |
| POST | `/api/tunnels/<id>/restart` | 需要 | 重启 |
| POST | `/api/tunnels/<id>/autostart` | 需要 | `{"enabled": true/false}` 设置单条隧道自启 |
| GET | `/api/tunnels/<id>/log?lines=200` | 需要 | 读取隧道日志末尾 N 行 |
| POST | `/api/bulk` | 需要 | `{"action": "start"｜"stop"｜"restart"}` |
| GET / POST | `/api/projects` | 需要 | 项目列表（含状态）/ 新增项目（`start_now` 可选） |
| PUT / DELETE | `/api/projects/<id>` | 需要 | 编辑项目（`restart` 可选）/ 删除项目（先停止面板启动的进程） |
| POST | `/api/projects/<id>/start` | 需要 | 启动项目 |
| POST | `/api/projects/<id>/stop` | 需要 | 停止项目（之后抑制自启自动拉起） |
| POST | `/api/projects/<id>/restart` | 需要 | 重启项目 |
| POST | `/api/projects/<id>/autostart` | 需要 | `{"enabled": true/false}` 设置项目自启 |
| GET | `/api/projects/<id>/log?lines=200` | 需要 | 读取项目日志末尾 N 行 |
| GET / PUT | `/api/settings` | 需要 | 读取（脱敏）/ 更新全局设置 |
| GET / POST | `/api/autostart` | 需要 | 查询 / 开关面板开机自启（`{"enabled": true/false}`） |
| GET | `/api/docker/status?force=1` | 需要 | 本机 Docker CLI 与引擎状态（`available` / `ready` / `desktop_path` 等） |
| POST | `/api/docker/start` | 需要 | 启动本机 Docker Desktop 并等待引擎就绪 |
| GET | `/api/server/status?force=1` | 需要 | 服务器 frps 状态（SSH） |
| GET | `/api/server/logs?lines=200&q=关键词` | 需要 | 服务器 journalctl 日志 |
| GET | `/api/server/docker/logs?name=容器名&lines=200` | 需要 | 服务器 Docker 容器日志（`docker logs --tail N`） |
| POST | `/api/server/test` | 需要 | 链路测通（可在请求体中携带未保存的表单设置，如 `server_addr`、`server_port`、`auth_token`、`ssh_*` 等） |
| POST | `/api/server/restart` | 需要 | 重启服务器 frps（需二次确认） |

写操作（POST / PUT / DELETE）若携带 `Origin` 头，必须与 `Host` 同源，否则返回 `403 bad_origin`。

## 八、项目结构

```text
frp-manager/
├─ frp_manager.py            # 薄入口：命令行启动 + 兼容导出
├─ frp_panel/                # 核心 Python 包
│  ├─ __init__.py            # 统一导出
│  ├─ __main__.py            # 支持 python -m frp_panel
│  ├─ constants.py           # 版本、路径、超时与访问控制常量
│  ├─ utils.py               # 日志、DPAPI、进程、TCP 与原子写
│  ├─ toml_codec.py          # TOML 容错解析与字符串转义
│  ├─ models.py              # 设置、隧道与项目模型及校验
│  ├─ auth.py                # 访问密钥、会话与登录限速
│  ├─ docker_env.py          # 本机 Docker Desktop 前置启动
│  ├─ manager.py             # 核心管理器：配置、隧道、守护与状态
│  ├─ projects.py            # 本机项目生命周期管理
│  ├─ server_ops.py          # SSH 观测、frps 操作、链路测通
│  ├─ http_server.py         # 内置 HTTP 服务与 JSON API
│  └─ cli.py                 # 命令行入口
├─ web/
│  ├─ index.html             # 登录页 + 单页控制台
│  ├─ style.css              # 界面样式
│  └─ app.js                 # 前端逻辑
├─ scripts/                  # Windows 启动与维护脚本
│  ├─ 启动面板.bat            # 前台启动（自动查找 Python，自动打开浏览器）
│  ├─ 启动面板(隐藏).vbs      # 后台无窗口启动（pythonw / pyw）
│  ├─ 重启面板.bat            # 重启面板（本机辅助，不入库）
│  ├─ 打开面板.url            # 仅打开 http://127.0.0.1:18765/
│  ├─ install_deps.bat       # 安装 paramiko（可选）
│  ├─ 检测本机服务.bat         # 检查本机服务端口与 Docker 容器
│  ├─ push_github.bat        # GitHub 推送辅助（本机，不入库）
│  └─ push_github.ps1        # GitHub 推送辅助（本机，不入库）
├─ tests/
│  ├─ test_manager.py        # 25 个单元 / API 集成测试
│  └─ fake_frpc.c            # 测试用假 frpc（Linux 下用 gcc 编译）
├─ data/                     # 运行时数据（已加入 .gitignore，不提交）
│  ├─ access_key.json         # 访问密钥 PBKDF2 哈希 + 盐（不存明文）
│  ├─ access_key_initial.txt  # 仅自动生成密钥时存在，修改密钥后删除
│  ├─ config.json             # 面板设置 + 隧道定义
│  ├─ projects.json           # 本机项目定义（命令 / 目录 / 端口 / Docker 依赖）
│  ├─ project_pids.json       # 面板启动的项目 PID（重启后接管）
│  ├─ configs/<id>.toml       # 面板生成的 frpc 配置
│  ├─ logs/<id>.log           # 每条隧道的 frpc 日志
│  ├─ logs/projects/<id>.log  # 本机项目程序输出
│  └─ manager.log             # 面板自身日志
├─ requirements.txt           # paramiko>=3.4
├─ .gitignore
├─ .gitattributes
└─ README.md
```

## 九、命令行参数与环境变量

```text
python frp_manager.py [--port 18765] [--host 127.0.0.1] [--frp-dir <frpc.exe 所在目录>]
                      [--data-dir <数据目录>] [--access-key <首次初始化访问密钥>]
                      [--no-browser] [--autostart] [--version]

# 也可以直接运行包入口
python -m frp_panel [同上参数]
```

- 面板端口默认 18765，可在「设置 → 管理面板」修改，重启面板后生效。
- 单实例：端口已被占用时，再次启动只会打开浏览器，不重复启动。
- 环境变量：
  - `FRP_MANAGER_DATA_DIR`：覆盖数据目录（默认 `./data`）；
  - `FRP_MANAGER_FRP_DIR`：覆盖 frp 运行目录；
  - `FRP_MANAGER_ACCESS_KEY`：首次生成 `access_key.json` 时使用的访问密钥；
  - `FRP_MANAGER_STARTUP_DIR`：覆盖自启动脚本目录（测试用）。
- `--access-key` 仅在 `data/access_key.json` 不存在时生效；不会覆盖已有密钥。

## 十、安全建议

- 面板提供单密钥登录，但**不是多用户系统**；访问密钥一旦泄露，对方即可控制面板。请使用足够复杂的密钥并定期更换。
- 如需把面板通过 frp 暴露到公网，建议：使用 HTTPS 反向代理、限制来源 IP，或在云安全组做白名单；不要长期用明文 HTTP 直接暴露在公网。
- 本机项目的启动命令以当前 Windows 用户权限通过系统 shell 执行（面板登录后即可配置 / 运行任意命令），请妥善保管访问密钥；不要把含密码或 token 的命令写入 `data/projects.json` 或日志。
- `data/config.json` 含 frps `auth.token`，与 frpc 的 TOML 同级敏感，不要提交、外发或上传。
- SSH 密码在 Windows 上经 DPAPI 加密，仅当前 Windows 用户可解密；接口不会回显明文；`data/manager.log` 不记录 token、密码或访问密钥明文（仅首次自动生成的初始密钥会记录一次，修改密钥后请删除该日志中的历史记录或直接更换密钥）。
- `.gitignore` 已忽略 `data/`、`__pycache__/`、`*.pyc`、`*.tmp`。

## 十一、常见问题

**浏览器显示 `ERR_CONNECTION_REFUSED` / 无法访问此网站？**
面板后端没有运行。`scripts/打开面板.url` 只负责打开页面，不启动服务。先双击 `scripts/启动面板.bat`（或 `scripts/启动面板(隐藏).vbs`），保持黑窗口不关，再刷新 `http://127.0.0.1:18765/`。如果 `data/` 目录不存在，说明面板从未成功启动。

**双击 `scripts/启动面板.bat` 闪退或提示未找到 Python？**
脚本会自动依次尝试 `python`、`py -3`、`%LOCALAPPDATA%\Programs\Python\Python3*`、`%ProgramFiles%\Python3*`、`C:\Python3*`；找不到时会暂停并提示。也可以在 PowerShell 中执行 `cd <项目目录>; python frp_manager.py` 查看报错。

**忘记访问密钥怎么办？**
退出面板，删除 `data/access_key.json`，重新启动；新的随机密钥会写入 `data/access_key_initial.txt` 和 `data/manager.log`。或者启动前设置环境变量 `FRP_MANAGER_ACCESS_KEY` 指定新密钥（仅在 `access_key.json` 不存在时生效）。

**登录提示「访问密钥错误次数过多」？**
同一来源 5 分钟内输错 8 次会临时锁定；等待提示的秒数后再试，或重启面板立即解除。

**隧道行一直显示「日志异常」？**
面板只把最近 60 秒内的连接错误当作当前异常（例如 `connect to local service ... refused`）；更早的错误即使日志里还在，也会在 60 秒后自动视为历史错误恢复。若 60 秒后仍显示异常，说明 frpc 仍在持续报错，可点日志查看具体原因。

**公网探测显示超时 / HTTP 超时，但进程在运行？**
HTTP 探测超时 1.6 秒、TCP 探测超时 1 秒。上游服务响应慢时会被标成超时，不代表隧道断开；可看日志是否有 `start proxy success`，或直接打开公网链接验证。

**启动时报「找不到 frpc 可执行文件」？**
到「设置 → frp 运行目录 / frpc 程序名或路径」确认路径；首次导入的目录默认是 `%USERPROFILE%\frp_0.61.0_windows_amd64`。

**启动报「frpc 启动后立即退出」？**
弹窗会带日志最后几行。常见原因：`remotePort`/域名被其他 frpc 占用、token 或 TLS 与服务器不一致、frpc 路径错误。

**无法观测服务器（`no_paramiko` / `no_credentials`）？**
先双击 `scripts/install_deps.bat` 安装 `paramiko` 并重启面板；再到「设置 → 服务器 SSH 观测」填 SSH 密码，保存后点服务器面板的刷新按钮。

**测通显示 Token 不一致 / TLS 未通过？**
说明服务器 `frps.toml` 与本机「设置 → frpc 连接与认证」中的配置不同。按测通给出的提示把本机 `认证 Token`、`启用 TLS` 或 `frps bindPort` 改成与服务器一致后重新测通；如果测通用的是设置弹窗里尚未保存的值，记得点「保存设置」并重启运行中的隧道。

**测通里 SSH 一项显示「跳过」？**
未安装 `paramiko` 或未填写 SSH 地址 / 用户名 / 密码（密钥）时会跳过服务器内部检查，此时仍会测试本机 frpc 与控制端口。安装 `paramiko` 并填写「设置 → 服务器 SSH 观测」后可校验 Token / TLS 一致性。

**测通提示「服务器未监听端口」但 frps 运行中？**
核对「设置 → frps bindPort / HTTP vhost 端口」与服务器 `frps.toml` 的 `bindPort` / `vhostHTTPPort`；如果 frps 使用了其他 systemd 服务名，把「设置 → systemd 服务名」改成对应名称。

**删除隧道会删日志吗？**
不会。删除会停止进程并删除 `data/config.json` 中的记录和 `data/configs/<id>.toml`，`data/logs/<id>.log` 保留。

**面板关闭后 frpc 会停吗？**
不会。frpc 是脱离启动的独立进程；重新打开面板会重新识别并接管。

## 十二、测试

```bash
python -m unittest discover -s tests -v
```

共 25 个测试，在 Linux 沙箱中用 `gcc` 编译 `tests/fake_frpc.c` 作为假 frpc，覆盖：TOML 容错解析、既有配置导入、设置脱敏、CRUD 校验、进程启停/重启、日志分析、旧进程接管、未纳管进程检测、开机自启 VBS、设置更新（token 保持、密码加密解密）、访问密钥存储与登录限速、无凭据服务器状态、链路测通（临时覆盖设置、端口探测、模拟 SSH 下的服务/监听端口/Token/TLS/端口配置校验）、Docker 观测（`docker ps` 输出解析 / 端口整理 / Compose 标签 / 未安装与无权限提示 / 容器日志接口）、本机项目（校验与持久化、真实子进程启动 / 端口探测 / 重启 / 跨面板 PID 接管 / 停止、外部启动进程命令行识别接管、立即退出与日志尾部提示、外部端口占用、守护线程自启与抑制、Docker 前置条件与启动顺序、HTTP API），以及带登录/登出/改密钥/跨站校验的 HTTP API 全流程。
