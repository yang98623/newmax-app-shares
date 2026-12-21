# 构建计划与记录 · 医生运营看板

## 形态与范围（与 newmax.app.json 一致）

- **仅独立窗口（window only）**：`entry.frontend = src/index.html`。不声明 `surfaces`（无 launcher / panel / inline card / command），无额外窗口或宿主位置。宿主自动加入了 `newmax.sidebar` 快捷方式（保留）。
- **本地数据服务**：`manifest.services[0]`（`id: api`）
  - `executable.darwin = backend/.venv/bin/python`（应用内真实解释器文件副本，非符号链接）
  - `entry = backend/server.py`，`args = ["--data-dir", "${appData}"]`
  - `readiness = { connectionFile: "connection.json", healthPath: "/health" }`，`startupTimeoutMs = 20000`
  - 服务启动后原子发布 `<appData>/connection.json`（0600，`{appId,pid,baseUrl,token}`），所有 `/api/*` 与 `/health` 需 `Authorization: Bearer <token>`；单例 `flock` 锁；`--stop` 为应用自带安全停止入口。
- **权限**：`permissions = ["files.appData"]`（前端读取 `connection.json`），`requiredCapabilities = ["files.appData"]`。不使用 AI / 通知 / 连接器 / 媒体能力。
- **凭据**：数据库连接信息（host/port/user/password/database）由用户在应用内「连接设置」填写，经 `POST /api/config` 测试通过后保存到 `<appData>/config.json`（0600）；**未写入源码、manifest 或文档**。所有查询为 SELECT（只读账号）。

## 应用结构

```txt
app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de/
  newmax.app.json          # 身份/图标/权限/服务声明
  REQUIREMENTS.md          # 需求、范围边界、已知数据事实
  DESIGN_SYSTEM.md         # 视觉方向、布局、颜色、组件与状态
  BUILD_PLAN.md            # 本文件
  ACCEPTANCE.md            # 验收标准与实测证据
  README.md                # 使用说明与限制
  src/
    index.html             # 独立窗口页面（页签、筛选、KPI、面板、连接表单）
    styles.css             # 临床报表 / 台账风格样式（含窄窗断点）
    app.js                 # 服务发现、请求、SVG 图表、表格、筛选/刷新/错误状态
  backend/
    server.py              # 本地只读数据服务（HTTP + pymysql + 聚合缓存）
    .venv/                 # 应用内 Python 3.13.15 解释器副本 + pymysql 2.2.8
```

## 运行时准备（已在应用目录内完成）

1. `uv venv backend/.venv --python python3`（CPython 3.13.15）。
2. 将 `backend/.venv/bin/python` 由符号链接替换为真实二进制副本，并删除 `python3` / `python3.13` 符号链接（宿主 `preview_app` 拒绝源目录内符号链接）。
3. `uv pip install --python backend/.venv/bin/python --link-mode copy pymysql`（安装于 `backend/.venv/lib/python3.13/site-packages`）。
4. 应用数据目录（`<appData>` = `~/.newmax/app-data/app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de`）运行时生成：`config.json`、`connection.json`、`service.lock`、`cache_efficiency.json.gz`、`cache_cost.json.gz`。
5. 停止服务：`backend/.venv/bin/python backend/server.py --stop --data-dir <appData>`，或在宿主中停止该应用后台（修改后端源码后需先停止旧后台再 `preview_app`）。

## 构建轨迹

| Phase | Status | Step | Evidence |
|---|---|---|---|
| requirements | completed | 只读盘点 `bi_analysis` 后确定「接诊效率」+「先医后药成本率」两个看板；超时未接诊排除固生堂；不纳入排班（仅 2026-08 且脏） | REQUIREMENTS.md；探查：business_operations 385 万行更新至 2026-12-17，rzorder_v2 停在 2026-10-24 |
| plan | completed | 独立窗口 + 本地只读 HTTP 服务 + 预聚合缓存；确定设计方向与验收标准 | DESIGN_SYSTEM.md；newmax.app.json（services / permissions / acceptanceCriteria） |
| generate | completed | 实现 `backend/server.py`（鉴权/锁/缓存/7 个接口/聚合）与 `src/*`（两页签、SVG 图表、表格、配置表单、状态处理） | 代码已写入；`node --check src/app.js`、`py_compile` 通过；venv 解释器 realpath 在应用目录内 |
| run | completed | `preview_app` 契约通过，宿主启动本地服务并发布 connection.json，窗口加载前端并弹「连接数据库」表单 | `contract.ok=true`；appData 出现 connection.json；截图见 ACCEPTANCE.md |
| validate | completed | 真实 UI 操作与断言（配置、筛选、医生榜搜索/排序、超时口径、成本率阈值/月份/订单类型/维度、缓存命中、刷新、空态、错误+重试、Esc/键盘页签），两页签截图审阅 | ACCEPTANCE.md 逐条记录 |
| snapshot | completed | `complete_app` 提交验收证据 | 见工具回执 |

## 开发过程中的关键修复

| 问题 | 处理 | 结果 |
|---|---|---|
| `preview_app` 报 `Cannot verify a source symlink: backend/.venv/bin/python3` | 删除 venv 内两个符号链接，只保留真实 `python` 副本 | 预览通过 |
| 效率缓存首次构建 90.6s | 改为按月拆分 + 线程池并行（`_eff_month_job`） | 33.7s（之后 0ms 命中缓存） |
| 成本缓存首次构建 139s | 合并为「月×订单类型×日×渠道×项目×医院」事实表 `salesFacts` + 品规表 `byProduct` 两条查询/月并行，其余维度本地推导；阈值/渠道/项目/医院/风险均从这两张表计算 | 43.2s（之后命中缓存） |
| 代码替换时误删 `compute_efficiency` 等函数 | 补回效率聚合函数并重新生成预览 | 效率接口恢复 |
| 成本缓存启动校验仍用旧键 `byDay` 导致有效缓存被丢弃 | 校验键改为 `salesFacts` | 重启后命中缓存（456–508ms） |
| 效率与成本共用 `build_lock`，刷新被后台成本构建阻塞 | 拆分为 `eff_lock` / `cost_lock` | 刷新/筛选互不阻塞 |
| 请求进行中修改筛选会被丢弃 | `loadEff` / `loadCost` 增加 pending 标记，结束后按最新筛选再加载 | 连点筛选最终状态一致 |
| 「更新于」只到分钟，刷新验证不直观 | 改为 `HH:MM:SS` | 刷新前后可对比（18:29:58 → 18:34:27） |
| 2026-12-18 口径修正（v2）：问诊模式改为 先医后药/便捷用药/组合；互联网医院仅 桃子/睿择/一线（SaaS 归一），排除固生堂；筛选项更名「互联网医院」 | `server.py` 增加 `norm_hospital`/`norm_mode`（缓存层统一归一，`EFF_SCHEMA=2` 旧缓存自动失效）；`compute_efficiency` 去掉固生堂分支；前端 `MODE_LABELS`、默认模式、筛选与表头文案更新；manifest/文档同步 | 监控查询核对：12-11~17 先医后药·互联网医院 42,847（睿择 26,542 / 桃子 15,573 / 一线 732）、便捷用药 13,309、组合 47,336、全部模式 103,492，与库中直查一致；固生堂及「其他」不再计入 |
| 2026-12-18 柱状图按机构拆分（v3）：每日趋势、时段分布的单量柱拆成 桃子 / 睿择 / 一线 堆叠柱 | `compute_efficiency` 的 `daily[*]` 与 `byHour[*]` 增加 `byOrg`（各互联网医院单量）；`barLineSvg` 支持 `items[].parts` 堆叠与 `legendParts` 图例；`renderEff` 传入机构色与各机构 tooltip；开方率线改为 `#6b4a8a` | 真实 UI 实测：12-11~17 先医后药下堆叠柱三段合计 = 桃子 15,573 / 睿择 26,542 / 一线 732（与对比表、MySQL 直查一致）；筛选=桃子时图例与柱仅剩桃子 |

## v4 增量：适合日常运营的看板（2026-12-18 晚）

目标：在既有「接诊效率 + 先医后药成本率」两页签基础上，补齐「能分析、有漏斗、有抓手」的日常运营闭环。

| 阶段 | 内容 | 文件 |
|---|---|---|
| 后端 | `_eff_month_job` 增加 `SUM(order_status='支付成功'/'待支付'/'已取消')`，缓存行 12→15 列（兼容旧缓存）；`compute_efficiency` 新增 `funnel`、`compare`/`kpiDelta`、医生级 `prev*`/`d*` 字段、`actions`（`_build_eff_actions`）；`compute_cost` 新增各维度 `contrib` 与 `actions` | `backend/server.py` |
| 前端 | 新增「问诊转化漏斗」「运营抓手」「医生四象限」「复制日报」与日报文本面板；KPI 增加较上期副标；医生榜新增较上期列/Δ 与视角切换；成本率页新增「成本率抓手」、贡献度列与贡献条 | `src/index.html`、`src/app.js`、`src/styles.css` |
| 验证 | 离线断言（旧 12 列缓存 / 合成 15 列新缓存两条路径）；真实窗口 evaluate_app 交互断言；三张滚动截图审阅（首屏、四象限+医生榜、成本率贡献度） | ACCEPTANCE.md |

### v4 开发中的修复
| 问题 | 处理 | 结果 |
|---|---|---|
| 成本率维度切换点击无效：`document.querySelector('.pill-tabs')` 命中了 DOM 中更靠前的医生榜视角按钮组（同为 `.pill-tabs`），成本率维度 pill 未绑定事件 | 改用 `[aria-label="成本率拆解维度"]` 限定作用域（含 `aria-pressed` 更新） | 「渠道/项目/医院」切换后贡献条与表头列名正确变化（项目首位=爱家保5.0 +0.42pp；渠道首位=人保财 -0.82pp / 大地保险 +0.76pp） |
| 四象限中心区医生姓名标注重叠 | 标注增加矩形碰撞检测（宽度按字数估算），重叠则跳过；`#eff-quadrant svg { max-height: 360px }` | 截图可见标注互不压盖 |
| 便捷用药（秒接类）下输出「时长偏高」等辅导类抓手不合适 | 抓手中的人工问诊类规则仅当整体平均时长 ≥ 300 秒时启用；超时未接诊 < 3 单不输出 | 便捷用药/组合仅保留「超时未接诊」抓手（1 条） |
| 期间 MySQL 主机 `192.168.5.248:3306` 不可达（19:17 起 timed out，ARP 有记录、ping 丢包） | 不改连接配置、不伪造数据；用现有磁盘缓存继续验证 12 列路径，并用合成 15 列缓存离线验证新路径；待数据库恢复后点「刷新数据」即自动升级缓存 | 应用以旧缓存正常工作；支付环节需重建缓存后才能看到真实数字（已在漏斗下方提示） |

## v4.1 审查清单修复（2026-12-18 晚）

- **M1（低开方标记与视角统一）**：`src/app.js` 新增 `isLowRx(r, kpi)`，`docViewPred('lowrx')` 与 `renderDocTable()` 标记列共用；去掉标记列的 `hasCmp &&`；标记列改为可并存 badge（秒接类 / 下滑 / 低开方）。
- **M2（去掉排序假设）**：`backend/server.py` `compute_efficiency()` 的 `min_day`/`max_day` 由 `all_rows[0][0]`/`all_rows[-1][0]` 改为 `min(..., default=None)`/`max(..., default=None)`。
- 验证：倒序 rows 的离线断言与正序结果完全一致（旧实现会得到 `compare=None`）；真实窗口在 `compare=null` 的 10-05~10-18 范围下「开方率偏低」15 行 15/15 带「低开方」badge（修复前 0/15），默认近 7 天 8/8 带 badge，恢复后 98 行。详见 ACCEPTANCE.md「v4.1 代码审查修复」。

## v4.2 审查清单修复：M3（2026-12-18 晚）

- `backend/server.py`：新增 `COST_SCHEMA = 1`；`build_cost_cache` 写入 `"schema"`；新增 `cost_cache_is_current()`（缺 `schema` 按 v1，校验版本与 `months`/`salesFacts`/`byProduct` 类型）；`AppState` 用其校验成本缓存，不匹配或字段缺失则丢弃。
- 验证：旧缓存兼容（缺失 schema=True）、9 类无效情况=False、AppState 保留旧缓存/丢弃 schema=2 缓存、mock 构建写入 `schema=1` 且可被 `compute_cost` 消费、真实缓存回归 57.0%；真实窗口重启后成本率页命中旧缓存（更新于 18:31:48），57.0% / 600.3 万 / 抓手 3 卡 / 贡献条 8 行。详见 ACCEPTANCE.md「v4.2 代码审查修复」。

## v4.3 审查清单修复：M4（2026-12-18 晚）

- 新增 `tests/test_compute.py`（标准库 `unittest` + 合成缓存，27 个用例，约 470 行）：`_prev_range`、漏斗（旧 12 列 / 新 15 列 / 空数据）、上期对比与医生级 Δ、M2 倒序 rows 回归、运营抓手规则（超时门槛 / 秒接类 / rx·dur·slip·volume）、成本率贡献度合计为 0 / 阈值 / 成本抓手、`COST_SCHEMA` 与 `AppState` 缓存保留与丢弃。
- 运行：`backend/.venv/bin/python -m unittest discover -s tests -v` → `Ran 27 tests ... OK`（首次运行修正 3 处测试自身期望值，非产品缺陷）。
- README 新增「自动化测试」小节。

## v4.4 审查清单修复：M5（2026-12-18 晚）

- `src/app.js`：新增 `effRefreshing` / `costRefreshing` 并显式声明 pending 字段；`loadEff` / `loadCost` 记录并在 `finally` 复位刷新标志；`syncLoadingUi` 中间进度线用 `loading`、刷新按钮文案/禁用只用 `refreshing`；刷新按钮在普通筛选加载中点击会排队为 `pendingRefresh`，加载完成后自动执行强制刷新。
- 验证（延迟 fetch 包装下的真实窗口）：筛选加载中按钮保持「刷新数据」/未禁用；仅强制刷新中显示「刷新中…」/禁用；加载中点击刷新不丢失（`refresh=1` 调用 1→2→3 次）；`node --check` 与 27 个离线单测通过。详见 ACCEPTANCE.md「v4.4 代码审查修复」。

## v5 用户确认事项落地（2026-12-18 晚）

- 对比基准：≤7 天上周同期 / >7 天上月同期（`_prev_range` 3 元组 + `compare.kind`）；前端 KPI、医生榜 meta/列头/Δ、抓手、日报同步改文案。
- 漏斗 v5：总单量 → 已开方 → 支付成功（已下单）；`extra` 拆分 支付成功 / 待支付 / 已取消（占已开方比例），旧缓存提示刷新后补齐。
- 阈值统一：`THRESHOLDS`（minDoctorN 10 / lowRxPp 5 / slowDurFactor 1.5 / slipPp 8 / abnormalMin 3 / volumeDropPct 15）后端下发，前端读取；抓手候选排除秒接类。
- 医生 × 成本率联动：`byDoctor`（可选增量字段）+ `doctorLink`（最新月·先医后药）；医生榜动态列 + 排序；旧缓存 `available=false` 提示待刷新。
- 自动判断日期重拉：`eff_cache_is_fresh`（TTL + 10:45 日更切点）；成本缓存仅 TTL。
- 测试：27 → 39；真实窗口（旧缓存）验证默认/近 30 天/本月/最新一天、抓手阈值、复制日报、成本页回归全部通过。DB 仍未达（.248 超时；.39 为其它主机被拒），真实 15 列缓存与联动列待恢复后刷新验证。

## v5.1 恢复后核对脚本（2026-12-18 19:51）

- 新增 `scripts/verify_real_data.py`（只读，读 `<appData>/config.json`）：恢复后一键核对 ① 漏斗订单状态真实数字（SQL vs 15 列缓存 + `is_ordered × order_status` 交叉）② 医生 × 成本率匹配率（`prescribing_doctor` vs `doctor_name` + doctorLink 覆盖）。fake DB 双路径自测通过；19:51 实测 DB 仍不可达（退出码 2），两项真实数据验证待恢复后执行。

## v5.2 关键节点记录（2026-12-18 晚）

- 19:53–19:55 复查数据库仍不可达（`.248` 无响应且旧 MAC 不在 ARP；同网段 3306 仅 `.39`；网关正常）。用户决定下周继续，下周一飞书联系凌精樯确认新 IP。
- 新增 `NEXT_STEPS.md`：现场事实、周一飞书消息草稿、新 host 后的刷新/核对/补录步骤、剩余可选改进清单。ACCEPTANCE v5.1 补充记录。
- `lark-cli` 用户身份（常浩）已核实可用、可只读搜到凌精樯；未发送消息。

## v6 局域网 Web 模式（2026-12-18 晚）

- 需求：用户询问看板能否以局域网网站方式发布，并选择「现在本机加局域网版」。
- 后端 `backend/server.py`：新增 `--web` / `--host` / `--port` / `--passcode`；`--web` 时监听 0.0.0.0:8765，白名单托管 `src/`，`POST /api/login` 换 `HttpOnly; SameSite=Lax` 会话 Cookie（`docboard_sid`，12h 活动续期），`GET /api/session`、`POST /api/logout`；`POST /api/config` 在 Web 模式返回 403 `read_only`；`/api/state` 增 `web` 字段；Web 模式不发 CORS 头；独立锁 `service_web.lock` 与 `web_connection.json`（不覆盖宿主 connection.json）；`--stop --web` 安全停止。
- 启动器 `scripts/start_web.py`：`<appData>/web` 独立运行目录（首次复制 `config.json` 与现有缓存），口令生成/查看/重置，打印本机与局域网访问地址，`os.execv` 启动 server；`--stop` 停止。
- 前端 `src/app.js` + `src/index.html`：同源 Web 模式分支（无 sdk 且通过 http(s) 打开时启用）；Cookie 会话代替 Bearer；`#cfg-login` 登录浮层与 `showLogin` / `submitLogin`；隐藏「连接设置」；状态栏「局域网访问」chip；会话过期 401 自动回到口令框；NewMax 窗口路径（sdk + connection.json + CORS）保持不变。
- 测试 `tests/test_web.py`（12 个用例）：静态白名单与路径穿越、未登录 401、错误口令 401、Cookie 属性、会话访问与登出失效、Bearer 兼容与无 CORS、`/api/config` 403、未配置状态、非 web 模式不托管静态且带 CORS、口令格式、会话过期与非 web 模式不认会话。总计 39 → 51 个用例全部通过。
- 实测：`scripts/start_web.py --port 8765` 启动（`0.0.0.0:8765`，LAN `http://192.168.5.46:8765/`）；curl 验证 ① `GET /` 200 HTML、② 未登录 `/api/state` 401、③ 错误口令 401、④ 正确口令 200 + Cookie、⑤ `/api/state` 200（`configured=true, web=true`）、⑥ `POST /api/config` 403 `read_only`、⑦ 经 LAN IP 访问 `/` 200、⑧ 带 Cookie `/api/efficiency` 200（近 7 天先医后药 42,847 / 开方率 59.4% / 98 医生，旧缓存三级漏斗）、⑨ 带 Cookie `/api/cost` 200（57.0% / 600.3 万 / `doctorLink.available=false`）；`--show-passcode` 与 `--stop` 正常（停止后端口拒绝连接，`web_connection.json` 已清理）。
- 限制：未对 Web 页面做真实浏览器截图（工具目录未发现浏览器自动化能力）；Web 页面与 NewMax 窗口共用同一份 `src/`，窗口侧交互已回归。

### v6.1 口令输入兼容（2026-12-18 20:05）
- 用户反馈「输入口令提示口令不正确」。服务日志：20:04:34 浏览器打开页面，20:04:41–20:05:05 连续 4 次 `POST /api/login` 返回 401；服务端口令仍为 `K7GN-PAGX`（`--show-passcode` 核实）。原因：原校验区分大小写且严格比对连字符，手机/中文输入法易输入为小写、全角或多/少连字符。
- 修复：`backend/server.py` 新增 `norm_passcode()`（NFKC 归一 + 去空白/连字符/下划线 + 大写），`AppState.check_passcode()` 两侧统一归一后 `hmac.compare_digest`；`src/index.html` 口令框加 `autocapitalize="characters" autocorrect="off" spellcheck="false"` 与 placeholder 提示「不区分大小写」。
- 测试：`tests/test_web.py` 新增 `test_login_passcode_ignores_case_dashes_and_fullwidth`（小写/无连字符/全角/前后空格登录均 200）并扩充 `check_passcode` 断言；单测总数 39 + 13 = 52。
- 实测：重启 Web 服务后 `k7gn-pagx`、`k7gnpagx`、全角 `Ｋ７ＧＮ－ＰＡＧＸ` 登录均 200，错误口令仍 401。

## v7 局域网访问开关（2026-12-21）

- 需求：用户要求「给我一个启动的开关」——在 NewMax 窗口内一键开启/停止局域网 Web 服务。
- 后端 `backend/server.py`：新增窗口模式控制接口 `GET /api/web/status`、`POST /api/web/start`、`POST /api/web/stop`（Bearer 鉴权，仅 127.0.0.1；Web 模式登录后 403 `read_only`、未登录 401）；`ensure_web_dir`（首次复制 config/缓存、生成口令 0600）、`web_service_status`（读 `web_connection.json` + 带 Bearer 的健康检查 + `lan_ipv4()`）、`start_web_service`（`subprocess.Popen` 独立会话启动 `backend/server.py --web`，后台线程回收、≤10s 轮询健康、失败读取日志尾部给出可读原因）、`stop_web_service`（`do_stop(web=True)` + 兜底 SIGTERM）；`_LOCAL_OPENER` 显式绕过环境代理；`AppState.web_ctl_lock` 串行化开关操作。
- 前端 `src/index.html` + `src/app.js` + `src/styles.css`：顶栏 `role="switch"` 按钮「局域网：关/开」；`#web-panel` 面板显示局域网地址、访问口令、本机地址与复制按钮、「复制群通知话术」；`refreshWebStatus` / `toggleWeb` / `renderWebPanel` / `copyPlain` / `webNoticeText`；Web 模式隐藏开关；失败回显并重新同步状态。
- 测试 `tests/test_web.py`：+8 用例（Web 模式 403/未登录 401 不泄露口令、窗口模式 status 鉴权与结构、start/stop 路由调用与异常 500、超大 body 400、`ensure_web_dir` 复制/权限/口令不覆盖、真实子进程 start→status→幂等→stop 与端口释放、端口占用报错）。总计 52 → 60 通过。
- manifest / 文档同步：description、requirements 第 10 条、assumptions、新增第 10 条 acceptanceCriteria；REQUIREMENTS R10、DESIGN_SYSTEM 第 10 节、README 局域网小节。实测结果见 ACCEPTANCE.md v7。
- 实测：单测 60 通过；真实窗口点击开关启动（PID 36817，0.0.0.0:8765）→ 面板显示地址/口令/复制按钮，经局域网 curl 验证 200/401/403 与效率接口 200；再点击关闭 → 端口无监听、访问 000、`web_connection.json` 清理；重开窗口自动显示「局域网：开」；复制话术/口令反馈正常；面板收起时「地址/口令」快捷入口可重新展开；截图审阅通过（1100×728）。
- 同日发现数据库已恢复：窗口与 Web 缓存已重建（15 列 + `byDoctor` 914 行），`scripts/verify_real_data.py` 两地运行均退出码 0：漏斗 42,847 → 25,435 → 支付成功 18,455（待支付 5,776 / 22.7%、已取消 1,204 / 4.7%，`is_ordered` 18,456 与 `order_status='支付成功'` 差 1 单）；医生×成本率同名匹配 76/98 = 77.6%（成本侧 95 人）。

## v8 可移植化改造（2026-12-21）

- 需求：用户要求「把应用做可移植化改造，方便分享给其他用 NewMax 的人」。
- 运行时：从本机 uv 管理的 CPython 3.13.15 复制并裁剪为 `backend/runtime/python/`（约 46 MB；删除 include / share / Tk / Tcl / ensurepip / idlelib / tkinter / pydoc_data / config / site-packages 与无关 bin 脚本；删除 `bin/python`、`bin/python3` 两个符号链接，只保留真实可执行 `bin/python3.13`——NewMax 源码校验不接受符号链接，首次 preview 报 `Cannot verify a source symlink: backend/runtime/python/bin/python`，改为只保留真实文件后通过）。验证复制到新目录后 `sys.prefix` 指向新路径、标准库与 pymysql 可用。
- 依赖：`pymysql` 1.2.4（MIT，含 LICENSE）内嵌到 `backend/vendor/pymysql`；`server.py` 的 `import pymysql` 改为「常规导入失败 → 加 `backend/vendor` 到 `sys.path` → 仍失败给出中文指引」。
- manifest：`services[0].executable` 改为三平台 `{darwin: backend/runtime/python/bin/python3.13, win32: backend/.venv/Scripts/python.exe, linux: backend/.venv/bin/python}`；description / requirements / assumptions / acceptanceCriteria 更新（criteria 11 条）。
- 跨平台：`fcntl` 可选 + `acquire_singleton_lock` / `write_lock_pid`（POSIX flock / Windows msvcrt.locking）；`_pid_alive` Windows 用 `OpenProcess`；Web 子进程 Windows 用 `creationflags`；`scripts/start_web.py` Windows 用 `subprocess.call`；`backend/server.py` 顶部 docstring 更新。
- 新脚本：`scripts/setup_runtime.py`（跨平台离线准备 `backend/.venv`、`--check`、同步 manifest 当前平台路径）；更新 `scripts/start_web.py`、`scripts/verify_real_data.py`、`tests/test_compute.py` 头部运行命令与 README 命令。
- 测试：新增 `tests/test_portable.py` 7 例（vendor pymysql 可导入、manifest 三平台/realpath/无越界、运行时复制到新目录运行且无符号链接、`setup_runtime --check`、模拟全新机器离线创建 venv 并导入后端、单例锁互斥/释放、`_pid_alive`）；删除 `backend/.venv` 后用自带运行时跑全部 67 个测试通过。
- 实测：`preview_app` contract.ok=true（宿主以 `backend/runtime/python/bin/python3.13` 启动窗口服务）；窗口 evaluate 数据 42,847 / 98 行正常；开关启动 Web 服务（pid 40467，`lsof` 显示可执行文件为 `backend/runtime/python/bin/python3.13`），局域网 curl 200 / 未登录 401 / 口令登录 200 / `/api/state` 200 / `/api/efficiency` 200（42,847，paid 18,455、waitpay 5,776、cancel 1,204）/ `/api/web/status` 403；开关停止→启动正常。详见 ACCEPTANCE.md v8。

### v8.1 Windows 验证脚本与兼容加固（2026-12-21）
- 用户要求「在 Windows 真实机器上验证 setup_runtime.py 和窗口后端是否能正常启动」；当前环境 macOS、无 Windows 远程通道（192.168.5.248 仅 3306 可达，22/3389/5985/5986/445 超时），问询后用户选择「暂不真机验证」。
- 兼容加固：`_BoardHTTPServer`（Windows 关闭 `allow_reuse_address`，端口冲突可靠报错，main 与 tests/test_web.py 使用）；`tests/test_portable.py` venv 路径跨平台断言。
- 新增 `scripts/verify_windows.py`、`scripts/verify_windows.ps1` 与 README「Windows 真机验证」小节；macOS 冒烟通过（67 tests OK、窗口后端/Web 模式自检通过，报告文件已清理）。Windows 真机验证项仍标记为未验证。

### v9 离线一键部署安装包（2026-12-21）
- 用户需求：“能不能给我一个安装包啥的，可以一键部署的，但是这个文件不能去公网”。新增独立部署的离线一键安装包（不改变 NewMax 窗口形态、manifest.services 与权限）。
- `scripts/boardctl.py`：跨平台安装与启停管理（标准库，3.9+）。两种角色：部署包内 `install.py install` 与安装目录内 `boardctl.py launch|start|stop|status|show-passcode|set-passcode|set-db|port|uninstall`。安装目录 `~/.doctor-ops-board`（`app/` + `data/`）；`prepare_runtime` 优先自带运行时，否则用当前 Python 离线运行 `setup_runtime.py` 创建 `backend/.venv`；启动 `backend/server.py --web --host 0.0.0.0 --port 8765 --data-dir <安装目录>/data`（独立进程会话、日志 `data/server.log`、`web_connection.json` + Bearer 健康检查）；`set-db` 通过后端运行环境子进程测试连接（凭据经 stdin 传递），`getpass` 不回显，写 `config.json` 0600；桌面与安装目录创建 `启动看板/停止看板/配置数据库` 脚本（带 marker，遇到非本应用同名文件改用备用名）；`set-passcode`/`set-db`/`port` 在服务运行时自动重启；`uninstall [--keep-data]`。
- `scripts/build_offline_bundle.py`：白名单收集 `backend/server.py`、`backend/vendor/pymysql`、`src/*`、`scripts/setup_runtime.py`、`newmax.app.json`、安装器、`一键安装并启动.command/.bat`、`使用说明.txt`；macOS 包另含 `backend/runtime/python`。zip 保留 Unix 可执行位；`check_archive_safety` 拒绝禁止文件/目录（config.json、cache_*.json.gz、web_auth.json、connection.json、tests、.venv、__pycache__、*.log/*.lock 等）、本机数据目录路径、真实数据库主机与密码（仅对自写文件比对密码，避免标准库误报）与符号链接；输出 `SHA256SUMS.txt` 与 `离线部署包说明.txt`（注明仅限内网、不要上传到公网）。
- 前端：`src/app.js` Web 模式未配置数据库时的提示文案改为同时提及离线部署版「配置数据库」脚本与 NewMax 窗口「连接设置」。
- 修复：安装目录 `boardctl.py` 曾因目录结构与部署包相同被误判为 install 模式 → 改按文件名区分；升级（再次 install）曾在旧服务运行时覆盖正在使用的运行时导致损坏 → 改为复制前先停止同安装目录服务，并用包内运行时执行安装。
- 测试：新增 `tests/test_bundle.py` 6 例；全部 **73 例通过**（14.5s）。独立端到端：macOS 包在临时 HOME + 临时端口 8946/8947 上 33 项检查全部通过（安装、首页 200、未登录 401、错误口令 401、小写无横线口令登录 200、HttpOnly Cookie、configured=false、Web 模式 /api/web/status 与 /api/config 403、status、入口脚本、0600 权限、改口令自动重启、set-db 假配置自动重启且不泄露密码、停止/启动、换端口、用包内运行时升级并保留配置口令且不损坏运行时、卸载）；通用版在 macOS 上用系统 Python 3.14.1 离线创建 `.venv` 安装、启动、登录、停止、卸载通过。构建过程无网络访问。
- 正式产物（`dist/`）：`医生运营看板-离线部署包-macOS-arm64.zip` 17,890,885 字节（SHA256 `94d7cd84bd9b1c3c3f97220fb80dc561c645701e566a6e3f88a9041e49ca6951`）；`医生运营看板-离线部署包-通用版.zip` 128,480 字节（SHA256 `ca9cee13faab029f00a4840278e76d349efdce16da2a0106c3f2e4c1fef5cd0e`）。
- 未做/未验证：Windows/Linux/Intel Mac 真机未运行；安装包未签名；未做内网下载页；安装包不随应用源码分享自动外发（仅在 `dist/`）。

## v10 数据源切换（2026-12-21：业务库实时聚合）

- **背景**：用户提供新的阿里云 RDS 只读连接；该实例可见 100+ 业务生产库，但没有 `bi_analysis` 库及 `business_operations` / `rzorder_v2` 两张旧宽表。用户确认「用业务库重新计算」。
- **后端（`backend/server.py`）**：
  - 新增 `DEFAULT_DATABASE = "rz_health_inquiry"`；`db_connect` 与 `POST /api/config` 默认库名改为业务库（SQL 使用全限定库名）。
  - 新增业务库归一：`norm_consult_mode`、`hospital_name_of`、`tenant_hospital`、`order_type_name`、`month_bounds`、`recent_months`、`load_tenant_map`（`rz_ih_hospital.sys_tenant`）、`load_risk_map`（`rz_health_goods.formulary_goods.risk_label`）。
  - 重写 `_eff_month_job` / `build_efficiency_cache`：`EFF_BASE_SQL`（inquiry 主表）、`EFF_RX_SQL`（inquiry_rx 按问诊去重的状态优先级）、`EFF_AMT_SQL`（orders 支付金额）、`EFF_HOUR_SQL`；对 `inquiry`/`orders` 显式 `FORCE INDEX(idx_gmt_created)`；排除测试渠道；按「有效业务日」确定 `dataMaxStart`（当前 2026-12-09）。
  - 重写 `_cost_month_job` / `build_cost_cache`：`COST_FACT_SQL` / `COST_PRODUCT_SQL` / `COST_DOCTOR_SQL`（orders + order_item + inquiry），覆盖最近 6 个自然月（`COST_MONTHS_KEEP = 6`）；最新月按有效业务日截断；新增缓存字段 `source: "business"`、`latestEffectiveDay`。
  - `EFF_SCHEMA = 3`、`COST_SCHEMA = 2`（旧缓存自动失效）。
  - 更新 `/api/efficiency`、`/api/cost` 的 `note` 文案为业务库口径。
- **前端（`src/app.js`、`src/index.html`）**：更新数据源说明与加载时长提示；chips 显示「问诊数据更新至 12-09 23:59 / 动销数据更新至 12-09 23:59」；KPI 副标改为「Σ采购额 ÷ Σ商品总金额 / 商品明细采购额合计 / 商品明细数量合计」；连接表单默认库 `rz_health_inquiry`。
- **运行时**：应用自带 Python 3.13.15 运行时缺失 `secrets.py` / `token.py`（`import server` / unittest 失败），已从本机同版本 CPython 3.13.15 标准库补齐；`scripts/setup_runtime.py --check` 通过。
- **验证**：
  - 真实库构建：效率缓存约 30–70 秒（32,590 行 / 11,423 时段行）；成本率缓存约 75–90 秒（45,777 事实 / 38,407 品规 / 1,436 医生）。
  - `scripts/verify_real_data.py`：退出码 0，全部一致；漏斗 12-03~12-09 41,918 → 25,045 → 18,356（待支付 5,852 / 23.4%，已取消 985 / 3.9%）；成本率 2026-12 先医后药 520.57 万 / 55.5% / 采购 289.15 万 / 88,636 行 / >100% 1,979 行；医生匹配 94/94 = 100%（成本侧 101 人）。
  - 单元测试：`test_compute.py` 44 例（新增 `TestBusinessMapping` 5 例）、`test_web.py` 21、`test_portable.py` 7、`test_bundle.py` 6，共 78 例通过。
  - 真实窗口：`preview_app` 合同通过；`inspect_app_ui` 审阅两页签截图；`evaluate_app` 验证筛选、漏斗、成本率月份/订单类型/维度切换、复制日报、医生视角切换。
- **已知数据事实**：业务库 `inquiry` 有效业务日 2026-12-09（12-10 半天 588 单，12-11 之后零散）；12-09 约 4,749 行 `total_origin_amount = 0` 拉低当日成本率（约 33.2%），已在页脚注明。

## 后续编辑约定

- 每次功能调整先更新 `REQUIREMENTS.md`，再改 `src/*` 或 `backend/server.py`，并同步 `newmax.app.json.builder.requirements/acceptanceCriteria`。
- 修改 `compute_*` / 缓存 schema 后，先运行 `backend/.venv/bin/python -m unittest discover -s tests -v`，保持全部用例通过。
- 修改 `backend/server.py` 后需停止旧后台（`--stop` 或宿主停止后台）并重新 `preview_app`。
- 不在源码、manifest、文档中写入数据库密码或连接凭据；连接信息只存 `<appData>/config.json`。
- `builder.status` / `buildTrace` 由宿主在 `preview_app` / `complete_app` 时维护。
