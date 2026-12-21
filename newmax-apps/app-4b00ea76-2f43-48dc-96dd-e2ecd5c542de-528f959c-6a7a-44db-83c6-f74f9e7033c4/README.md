# 医生运营看板

> **2026-12-21 数据源变更（v10）**：原 `bi_analysis` 聚合表不再可用，已切换为直连业务生产库（`rz_health_inquiry` / `rz_health_order` / `rz_ih_hospital` / `rz_health_goods`）只读实时聚合；缓存 schema 升级为 `EFF_SCHEMA=3`、`COST_SCHEMA=2`（旧缓存自动丢弃并重建）。业务库当前数据有效业务日为 **2026-12-09**。详见下方「数据与口径」。

NewMax 本地应用（独立窗口），直连只读业务生产库 MySQL（`rz_health_inquiry` / `rz_health_order` 等）在构建缓存时实时聚合，用于互联网医院医生运营的日常看数：

- **接诊效率**：按日期范围 / 问诊模式 / 互联网医院 / 渠道筛选；总单量、医生数、平均问诊时长、开方率、下单率、均单额、超时未接诊（均带较上期变化）；**问诊转化漏斗**（总单量 → 已开方 → 已下单 → 已支付）；每日趋势与时段分布的单量柱按互联网医院（桃子/睿择/一线）堆叠拆分；互联网医院对比表、超时未接诊明细；**运营抓手**（自动列出超时集中、低开方率/长时长/较上期下滑医生 + 建议动作）；**医生四象限**；**医生榜**（较上期 Δ、视角切换、秒接类标注）；页头「复制日报」。
- **先医后药成本率**：月份 / 订单类型 / 高成本阈值筛选；加权成本率 = Σ采购额 ÷ Σ商品总金额；**成本率抓手**；月度趋势、当月每日成本率、订单类型对比、渠道 / 项目 / 医院 / 风险类型的**贡献度(pp)拆解与贡献条**、高成本品规榜、>100% 异常品规；页头「复制日报」生成播报文本。

## 运营口径补充（v4 / v5）

- **漏斗（v10 业务库口径）**：总单量 → 已开方（`inquiry.rx_status=1`）→ **支付成功（已下单）**（`inquiry_rx.order_status ∈ {1,2}`，即支付成功/已完成）；已开方后订单状态拆分为 支付成功 / 待支付（`order_status=0`）/ 已取消（`order_status=-1`），同一问诊有多条处方时按 支付成功 > 待支付 > 已取消 取优先状态；已下单后仍可能取消或待支付，均未计入支付成功。
- **对比基准（v5）**：范围 ≤ 7 天按 **上周同期**（前移 7 天，如近 7 天对比前 7 天、最新一天对比上周同一天）；> 7 天按 **上月同期**（自然月对齐、月末夹紧，如近 30 天/本月对比上月相同日区间）；缓存未覆盖时显示「当前范围无同期可比数据」。
- **贡献度(pp)** = 组销售额占比 ×（组成本率 − 整体成本率）；正值表示拉高整体成本率，负值表示拉低；同一维度所有组贡献之和约为 0。
- **运营抓手阈值（v5）**：由后端 `THRESHOLDS` 统一下发（`/api/efficiency` 的 `thresholds`）：单量 ≥ 10、开方率低于整体 5pp、平均时长 ≥ 整体 1.5 倍、较同期下滑 ≥ 8pp（本期与上期单量均 ≥ 10）、超时未接诊 ≥ 3 单、总单量较同期下降 ≥ 15%。医生辅导类规则仅在人工问诊（整体平均时长 ≥ 5 分钟）时启用。
- **医生 × 成本率联动（v10）**：医生榜并列显示「N月成本率」（固定取成本缓存最新月 · 先医后药，按问诊处方医生 `inquiry.doctor_name`（与 `order_rx.docker_name` 一致）与医生姓名匹配，含销售小字，可排序）；旧缓存（无 `byDoctor`）显示「医生成本率待刷新数据补齐」，重建缓存后自动出现。
- **缓存自动判断日期（v5）**：效率缓存 TTL 3 小时，且若上次拉取早于最近一次每日 10:45 切点，打开应用/请求时自动重拉；成本率缓存按 TTL 3 小时（业务库实时数据，手动「刷新数据」可强制重拉）。

## 局域网 Web 模式（可选，2026-12-18；2026-12-21 新增窗口开关）

除 NewMax 窗口外，还可在这台 Mac 上另起一个只供同一局域网访问的网站，同事用浏览器或手机打开即可；NewMax 窗口与局域网网站可同时使用、互不影响。

**在应用窗口里一键开关（v7，推荐）**：NewMax 窗口页头有「局域网：关 / 局域网：开」开关按钮，点击即启动/停止局域网服务（约 1–2 秒），并展开面板显示**局域网地址**、**访问口令**，以及「复制地址 / 复制口令 / 复制本机地址 / 复制群通知话术」按钮。Web 服务为独立进程：关闭 NewMax 窗口后仍会继续运行，直到关闭开关、命令行 `--stop` 或电脑重启；Web 模式下开关自动隐藏，局域网页面不能控制开关。

命令行方式（与开关等效；通过开关启动后 `--stop` 仍可停止）：

```bash
# 在应用根目录执行（macOS 用应用自带运行时；Windows/Linux 先执行 scripts/setup_runtime.py 后改用 backend/.venv 中的 python）
backend/runtime/python/bin/python3.13 scripts/start_web.py                  # 默认监听 0.0.0.0:8765
backend/runtime/python/bin/python3.13 scripts/start_web.py --show-passcode  # 查看访问口令
backend/runtime/python/bin/python3.13 scripts/start_web.py --stop           # 停止局域网服务
```

- 启动后终端会打印本机地址、局域网地址（如 `http://192.168.5.46:8765/`）与访问口令；首次运行自动生成 8 位口令并保存于 `<appData>/web/web_auth.json`（0600）；可用 `--set-passcode XXXX-XXXX` 重置（需重启服务）。口令不区分大小写，输入时可省略连字符/空格，全角字符也能识别。
- 同事首次打开会看到「局域网访问验证」，输入口令后 12 小时内免重复输入（服务重启后需重新输入）；网页端隐藏「连接设置」，数据库连接只能在运行服务的电脑上通过 NewMax 窗口修改。
- 独立运行目录 `<appData>/web/`：首次启动会把 NewMax 数据目录中的 `config.json`（只读数据库连接）与现有缓存复制过去，之后各自独立刷新、互不干扰；Web 模式的「刷新数据」只更新 Web 目录的缓存。
- 需要这台电脑保持开机并保持运行服务的终端；本机局域网 IP 由 DHCP 分配可能变化，建议在路由器做 MAC–IP 绑定，否则同事收藏的地址会失效；macOS 防火墙首次可能询问「是否允许 Python 接受传入连接」，需要允许。
- **仅限可信局域网**：HTTP 明文、未启用 HTTPS，访问口令等同唯一门禁，不要映射到公网或对不可信网络开放；数据库账号与密码只保存在服务端 `config.json`，不会发送到浏览器。
- 停止服务：终端按 Ctrl+C，或另开终端执行 `scripts/start_web.py --stop`。

## 分享与可移植运行环境（v8，2026-12-21）

应用已做成可移植形态：对方拿到应用源码（例如通过 NewMax 分享本地应用，仅携带源码与声明的权限）后，**不需要 pip install、不需要联网装依赖**即可运行后端。

- **后端依赖已内嵌**：`backend/server.py` 只用 Python 标准库 + 应用内的纯 Python MySQL 驱动 `backend/vendor/pymysql`（PyMySQL 1.2.4，MIT，约 188 KB）。常规 `import pymysql` 失败时自动从 `backend/vendor` 加载。
- **macOS（Apple Silicon）开箱即用**：应用内自带可重定位的 Python 3.13 运行时 `backend/runtime/python/`（约 46 MB，已裁剪 pip / Tk / IDLE / 测试包，**无符号链接**）；`manifest.services.executable.darwin` 指向 `backend/runtime/python/bin/python3.13`。
- **Windows / Linux / Intel Mac**：装有 Python 3.9+ 的机器在应用根目录执行一次（任意 `python` / `python3`，离线）：
  ```bash
  python scripts/setup_runtime.py          # 在 backend/.venv 创建当前平台的运行环境并校验
  python scripts/setup_runtime.py --check  # 只检查，不创建
  ```
  脚本不执行 pip 安装，只创建 `backend/.venv`（`manifest.services.executable` 的 `win32` 指向 `backend/.venv/Scripts/python.exe`、`linux` 指向 `backend/.venv/bin/python`），并把 `newmax.app.json` 当前平台的可执行路径对齐（Intel Mac 会从自带运行时切换到 `backend/.venv/bin/python`）；完成后重新打开应用。
- **不随分享携带的内容**：数据库连接（`<appData>/config.json`）、本地缓存（`cache_*.json.gz`）、局域网访问口令（`<appData>/web/web_auth.json`）以及本机 `.venv` 都不在源码内，也不会随分享外传；接收方首次打开在「连接设置」里填自己的只读 MySQL 连接（电脑需能访问公司内网/业务数据库），保存后首次拉数约 1–2 分钟（效率约 30–70 秒、成本约 75–90 秒）并生成本机缓存。
- **自检**：交付/分享前可运行 `python scripts/setup_runtime.py --check` 与离线单测（见下）；`tests/test_portable.py` 覆盖内嵌 pymysql、运行时复制到新目录后可运行、无符号链接、manifest 平台映射、单例锁，以及模拟全新机器离线创建 `backend/.venv`。
- **限制**：自带运行时只覆盖 macOS Apple Silicon（arm64）；Intel Mac / Windows / Linux 依赖接收方机器上的 Python 3.9+ 运行 `scripts/setup_runtime.py`（这些路径已做离线模拟与单测，未在真实 Windows 机器上执行）。

### Windows 真机验证（2026-12-21 新增脚本）

在装有 Python 3.9+ 的 Windows 电脑上把应用目录放到任意位置后，在应用根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\verify_windows.ps1
# 或： python scripts\verify_windows.py
```

脚本依次验证：`scripts/setup_runtime.py` 离线创建 `backend\.venv\Scripts\python.exe` 并通过 `--check` → `manifest.services.executable.win32` 对齐 → 用新建 venv 跑全部离线单元测试 → 用新建 venv 模拟宿主启动窗口后端（`connection.json`、`/health`、`/api/state`、`/api/web/status`、无 token 401、`/api/shutdown`）→ 启动局域网 Web 模式（随机端口：首页 200、未登录 401、口令登录 200 + Cookie、`/api/state`、`/api/web/start` 403、`/api/shutdown`）。全部通过时退出码 0，完整输出同时写入应用根目录 `verify_windows_report.txt`（把报告内容发回即可；不要把 `<appData>` 或该报告打进分享包）。

### 离线一键部署安装包（v9，2026-12-21，仅限内网分发）

面向“把看板装到另一台电脑 / 内网机器上”的离线安装包（独立局域网 Web 版，不依赖 NewMax 窗口即可运行）：

- 生成（应用根目录，全程不联网）：

```bash
backend/runtime/python/bin/python3.13 scripts/build_offline_bundle.py
```

  产物在 `dist/`：
  - `医生运营看板-离线部署包-macOS-arm64.zip`（约 17.1 MB，含自带 Python 运行时；Apple Silicon Mac 双击即用）；
  - `医生运营看板-离线部署包-通用版.zip`（约 0.1 MB，不含运行时；Windows / Linux / Intel Mac 需本机已有 Python 3.9+，安装时离线创建 `backend/.venv`）；
  - `SHA256SUMS.txt`、`离线部署包说明.txt`。
- 使用：目标电脑解压 → 双击「一键安装并启动」（`.command` / `.bat`）→ 按提示填写只读 MySQL 连接（可跳过，稍后用安装目录里的「配置数据库」脚本）→ 后台启动看板并自动打开浏览器。安装目录默认 `~/.doctor-ops-board/`（`app/` + `data/`，数据目录含 `config.json`、`web_auth.json` 与缓存）；桌面与安装目录会创建「医生运营看板 / 启动看板 / 停止看板 / 配置数据库」入口。
- 管理命令（安装目录 `boardctl.py`）：`launch | start | stop | status | show-passcode | set-passcode --random | set-db | port 8770 | uninstall [--keep-data]`。
- 安装包**不包含**数据库连接、访问口令、业务缓存、本机 `.venv`、测试与开发文档；构建时 `check_archive_safety` 扫描并拒绝上述内容、本机数据目录路径、真实数据库主机/密码（对照本机 `config.json`，不输出其值）与符号链接；每台电脑安装后各自生成口令。
- **仅限内网分发**：通过 U 盘、公司内网共享盘或局域网拷贝；不要上传到公网（含网盘、公开仓库、外部聊天工具）。安装、运行全程不访问公网；独立部署版仅提供同局域网 HTTP + 口令访问，不要把端口映射到公网。
- 升级：解压新版包再次双击「一键安装并启动」即可（先停旧服务再覆盖文件，保留 `data/`）；卸载用 `boardctl.py uninstall`（会删除安装目录与数据）。
- 限制：安装包未签名（macOS 首次需右键 → 打开；Windows SmartScreen 需「更多信息 → 仍要运行」）；Windows / Linux / Intel Mac 未真机运行（通用版离线创建 `.venv` 路径已在 macOS + 系统 Python 上实测）；未做内网下载页，安装包需通过共享盘/U 盘或局域网文件共享传递。

## 首次使用

1. 打开应用，在「连接数据库」表单填写只读 MySQL 信息（主机、端口、只读账号、密码，库名默认 `rz_health_inquiry`）→ 点「测试并保存」。连接信息只保存在本机应用数据目录 `config.json`（0600），不写入源码。
2. 首次加载会从业务库聚合最近约 3 个月问诊数据与最近 6 个自然月成本率数据，约需 1–2 分钟（效率缓存约 30–70 秒、成本缓存约 75–90 秒）；之后命中本地缓存（TTL 3 小时），页头可点「刷新数据」强制重拉。
3. 数据库地址随 DHCP 变化时，点页头「连接设置」修改即可。

## 数据与口径

- 数据源（v10，2026-12-21 起）：业务生产库只读实时聚合 —— 接诊效率：`rz_health_inquiry.inquiry`（问诊）+ `inquiry_rx`（处方订单状态）+ `rz_health_order.orders`（支付成功金额）；成本率：`rz_health_order.orders` + `order_item`（商品明细）+ `rz_health_inquiry.inquiry`（互联网医院与处方医生）；医院租户映射：`rz_ih_hospital.sys_tenant`；风险类型：`rz_health_goods.formulary_goods.risk_label`。排除名称含「测试」的渠道。
- 当前业务库数据覆盖：问诊有效业务日到 **2026-12-09**（`inquiry` 最新有效业务日；12-17/18 仅有零散记录不计入默认近 7 天），成本率最新月 2026-12 截至 **2026-12-09**；月度趋势覆盖最近 6 个自然月（2026-07 ~ 2026-12）。
- 问诊模式（v10 映射）：**先医后药**（`consultation_mode` 1 问诊购药 / 2 带药问诊，人工问诊，默认）、**便捷用药**（3 便捷购药 + 5 商城购药，秒接类）、**组合**（4 组合购药，秒接类）；`0`/其他不计入。原始 `consultation_mode` 的归并在后端缓存层完成，筛选、KPI、医生榜、超时明细口径一致。
- 互联网医院（原「机构」筛选）：仅 **桃子、睿择、一线**。`inquiry.agency`：1=桃子、4=睿择、3=固生堂（排除）；`agency=5` 按 `saas_hospital_tenant_id` 在 `sys_tenant` 归一（桃子 / 睿择 / 一线；其他/测试医院排除）。
- 平均问诊时长 = `finish_date` − `gmt_created`（仅对有完诊日期的单计算）；原 `accept_time`/`dispatch_time` 字段在新库不存在，接起时长仍不可算。
- 平均问诊时长 < 120 秒的医生在榜单中标注「秒接类」。
- 成本率 = Σ`order_item.total_origin_amount`（采购额）÷ Σ`order_item.total_amount`（商品总金额，等于 `unit_price × quantity`），仅统计 `orders.order_status ∈ {1,2}`（支付成功/已完成）的订单；采购价为 0 的明细行按原值计入（可能拉低当日/当月成本率）；>100% 异常按行级采购额 > 商品金额统计。

## 自动化测试

离线单元测试位于 `tests/test_compute.py`（仅标准库 `unittest` + 合成缓存；不连 MySQL、不依赖 NewMax 运行时；通过 `sys.path` 引入 `backend/server.py`）：

```bash
backend/runtime/python/bin/python3.13 -m unittest discover -s tests -v
```

覆盖范围（78 个用例：`test_compute.py` 44 个 + `test_web.py` 21 个 + `test_portable.py` 7 个 + `test_bundle.py` 6 个；其中含业务库口径归一测试 `TestBusinessMapping`）：`_prev_range` 上周同期 / 上月同期 / 月末夹紧 / 跨年 / 非法输入；漏斗（旧 12 列三级 / 新 15 列支付成功（已下单）+ 待支付 / 已取消拆分 / 空数据）；同期对比（周/月两种基准、覆盖与不覆盖、医生级 Δ、新医生）与倒序 rows 回归；运营抓手（超时 ≥3 单门槛、秒接类不输出医生辅导项、人工问诊下 rx/dur/slip/volume 四类、阈值下发）；成本率贡献度合计为 0、阈值切换、成本抓手；医生 × 成本率联动（旧缓存不可用 / 新缓存固定最新月先医后药）；`COST_SCHEMA` 兼容与 `AppState` 缓存校验；`eff_cache_is_fresh` 自动判断日期重拉；`test_web.py` 覆盖局域网 Web 模式（静态白名单与路径穿越、口令登录与 Cookie 属性、会话与登出、Web 模式禁止改连接 403、无 CORS、非 Web 模式行为不变；只绑定 127.0.0.1 临时端口，不连库）；`test_bundle.py` 覆盖离线部署包构建与校验和、包内容安全扫描（无凭据/缓存/口令/本机路径、无符号链接，含负例）、以及在临时 HOME 与随机端口上的真实安装生命周期（安装 → 静态页/登录/会话 → 改口令 → `set-db --no-test` 假配置 → 停止/启动 → 换端口 → 升级 → 卸载；macOS arm64 用包内运行时，其他平台用系统 Python 离线创建 `.venv`）。修改聚合、缓存或部署逻辑后请先跑一遍。

## 数据源切换后的核对（v10，2026-12-21 业务库重算）

> 2026-12-21：原 `bi_analysis`（`business_operations` / `rzorder_v2`）在新 RDS 上不存在，数据源切换为业务生产库只读实时聚合；窗口缓存已重建，`scripts/verify_real_data.py` 退出码 0（全部一致 OK）。真实数字见 `ACCEPTANCE.md` v10。

1. 在应用窗口点两次「刷新数据」（或首次打开自动构建）：**接诊效率页**（重建效率缓存，含支付成功/待支付/已取消）→ **「先医后药成本率」页**（重建包含最近 6 个自然月 `byDoctor` 的成本缓存，医生榜出现「N月成本率」列）。
2. 运行只读核对脚本（连接信息从 `<appData>/config.json` 读取，脚本不含凭据、不写库）：
   ```bash
   backend/runtime/python/bin/python3.13 scripts/verify_real_data.py
   # 可选：--from 2026-12-03 --to 2026-12-09 / --data-dir <appData>
   ```
   输出：① 接诊效率漏斗真实数字（业务库 SQL 直查 vs 本地效率缓存逐项 OK/MISMATCH，含按互联网医院与占已开方拆分）；② 成本率（最新月 · 先医后药）销售额/采购额/成本率/行数/>100% 异常行（SQL 直查 vs 成本缓存）；③ 医生 × 成本率匹配率（问诊侧近 7 天 vs 成本侧最新月，两侧未匹配名单）。退出码：0 全部一致；1 待刷新/不一致；2 数据库不可达。若只刷新了局域网 Web 版的缓存（`<appData>/web/`），核对时加 `--data-dir <appData>/web`（或两端都刷新后分别核对）。
3. 在真实窗口确认：漏斗显示「总单量 → 已开方 → 支付成功（已下单）」及订单状态行；医生榜出现「N月成本率」列且 meta 不再提示待补齐；页头 chips 显示问诊/动销数据更新至 12-09。

## 本地服务

- `backend/server.py`（`manifest.services` id=api）由应用内 `backend/runtime/python/bin/python3.13` 启动（macOS；Windows/Linux 为 `scripts/setup_runtime.py` 生成的 `backend/.venv`），读取 `--data-dir <appData>`，在 `<appData>/connection.json` 发布 `{appId,pid,baseUrl,token}`（0600），所有 `/api/*` 与 `/health` 需 Bearer token。
- 停止服务：`backend/runtime/python/bin/python3.13 backend/server.py --stop --data-dir <appData>`，或在 NewMax 中停止该应用后台。关闭应用窗口不会停止服务，下次打开会复用健康进程。
- 局域网 Web 模式由 `scripts/start_web.py` 单独启动（等价于 `backend/server.py --web --port 8765 --data-dir <appData>/web`），使用独立的 `service_web.lock` 与 `web_connection.json`，与宿主托管的本地服务互不冲突；也可用 `backend/server.py --stop --web --data-dir <appData>/web` 停止。

## 已知限制

- 局域网 Web 模式仅限可信局域网（HTTP 明文、无 HTTPS），需要这台电脑开机并保持服务运行；未在真实浏览器中对网页版做截图验证（页面与 NewMax 窗口共用同一份 `src/` 代码，接口与登录链路已用 curl 与单测验证）。
- 若当前缓存是旧版（schema 不匹配），启动时会自动丢弃并按新口径重建；点页头「刷新数据」也可强制重建。
- 接起时长 / 1 分钟接起率无源字段，未实现（新业务库无 `accept_time`/`dispatch_time`）。
- 业务库当前数据：`inquiry` 有效业务日到 **2026-12-09**（12-10 仅有半天、之后仅零星记录）；成本率最新月 2026-12 截至 2026-12-09（12-09 有约 4,749 行明细采购价为 0，按原值计入使当日成本率偏低、约拉低当月约 5pp）；月度趋势仅覆盖最近 6 个自然月（2026-07 ~ 2026-12）。
- 排班表未纳入（业务库无对应排班宽表）。
- 首次构建缓存需要等待约 1–2 分钟（效率约 30–70 秒、成本率约 75–90 秒，最近 6 个自然月按月并行聚合）；`manifest.services.executable` 已声明 darwin（自带运行时，仅 Apple Silicon）/ win32 / linux（需对方先运行 `scripts/setup_runtime.py` 生成 `backend/.venv`）；Windows/Linux/Intel Mac 未在真实机器上验证（仅离线模拟 + 单测）。
- 仅只读查询，不写库。
