# 需求文档 · 医生运营看板

## 产品意图

给互联网医院医生运营（常浩）使用的本地数据看板，直连只读业务生产库 MySQL（`rz_health_inquiry` / `rz_health_order` / `rz_ih_hospital` / `rz_health_goods`），在构建缓存时实时聚合，把每天手工拉数、核对、群里播报的两块工作固定下来：

1. **接诊效率看板** —— 基于业务库 `rz_health_inquiry.inquiry` + `inquiry_rx` + `rz_health_order.orders` 实时聚合。
2. **先医后药成本率看板** —— 基于业务库 `rz_health_order.orders` + `order_item` + `rz_health_inquiry.inquiry` 等实时聚合。

> **2026-12-21 数据源变更（v10）**：原 `bi_analysis`（`business_operations` / `rzorder_v2`）在新阿里云 RDS 上不存在；经用户确认改用业务生产库重新计算。缓存结构版本升级：`EFF_SCHEMA=3`、`COST_SCHEMA=2`，旧缓存启动时自动丢弃并按需重建。

## 形态与范围（范围边界）

- **形态：仅独立窗口（window only）**。`entry.frontend = src/index.html`；不声明任何 `surfaces`（无 launcher / panel / inline card / command），不加额外窗口或宿主位置。
- **本地数据服务**：`manifest.services` 声明一个本地 HTTP 服务（`id: api`，`backend/server.py`，由应用内 `backend/.venv/bin/python` 启动），以只读方式连接 MySQL，所有聚合在服务端完成并缓存到应用数据目录。
- **数据库连接信息**（host / port / user / password / database）由用户在应用内「连接设置」里填写，保存到应用数据目录 `config.json`；**不写入源码、不写入 manifest**。默认不使用、也不探测其他数据库。
- 不声明 AI / 通知 / 连接器 / 媒体等宿主能力。`permissions` 仅 `files.appData`（窗口页面读取服务发布的 `connection.json`）。
- **不做**：写库、薪酬核算、排班匹配（排班数据仅 2026-08 且脏，见下）、AI 文案、定时推送、用户/权限管理、飞书集成。

## 功能需求

### R9. 数据源映射（v10，2026-12-21 业务库重算）

- **连接**：只读账号连接阿里云 RDS MySQL 8.0.36；默认库 `rz_health_inquiry`（SQL 使用全限定库名，可跨 `rz_health_order` / `rz_ih_hospital` / `rz_health_goods` 查询）。连接信息仍只保存在 `<appData>/config.json`（0600），不写入源码/文档。
- **接诊效率（原 `business_operations`）**：
  - `inquiry`（问诊主表）：`gmt_created` 作为问诊开始时间/日期、`finish_date` 作为完诊时间；`rx_status=1` 作为已开方；`status IN (0,6)` 作为超时未接诊；`doctor_name`、`channel_name`、`consultation_mode`。
  - 订单状态（`inquiry_rx.order_status`）：`1/2`（支付成功/已完成）→ 支付成功（已下单）；`0` → 待支付；`-1` → 已取消。同一问诊多条处方时按 支付成功 > 待支付 > 已取消 取优先状态（两层聚合 SQL：先按 `inquiry_no` 去重，再按维度汇总）。
  - 金额：`rz_health_order.orders.total_amount`（按 `orders.inquiry_no = inquiry.inquiry_no` 关联，仅 `order_status IN (1,2)` 的支付订单），均单额 = 金额合计 ÷ 总单量。
  - 医院归一：`inquiry.agency`（1 桃子 / 3 固生堂 / 4 睿择）＋ `agency=5` 时按 `saas_hospital_tenant_id` 在 `rz_ih_hospital.sys_tenant`（short_name/name）归一到 桃子 / 睿择 / 一线；其他（测试医院等）→ 其他。接诊效率仅保留 桃子、睿择、一线（固生堂等排除）。
  - 模式归一：`consultation_mode` 1 问诊购药 / 2 带药问诊 → 先医后药；3 便捷购药 / 5 商城购药 → 便捷用药；4 组合购药 → 组合；0/其他不计入。
  - 渠道排除：`channel_name` 含「测试」的记录全部排除（测试渠道）。
  - 有效业务日：按日问诊量中位数 ×20%（至少 200 单）从月末向前取最近有效日，作为 `dataMaxStart`/`latestDay`（当前 **2026-12-09**），避免 12-17/18 零星记录使默认近 7 天为空。
- **成本率（原 `rzorder_v2`）**：
  - 仅统计 `orders.order_status IN (1,2)` 且排除测试渠道的订单；按 `orders.gmt_created` 的月/日统计。
  - 销售额 = `order_item.total_amount`（商品总金额 = `unit_price × quantity`）；采购额 = `order_item.total_origin_amount`；销量 = `order_item.quantity`；行级 >100% 异常 = `total_origin_amount > total_amount` 且 `total_amount > 0`。
  - 订单类型：1 先医后药 / 2 便捷用药 / 3 组合商品 / 10 选药问诊 / 12 新福利商城；13/14/15/17/19 等新增类型保留编号名。
  - 医院/医生：`orders.inquiry_no → inquiry` 得到 `agency + tenant`（同医院归一）与 `doctor_name`（与 `order_rx.docker_name` 100% 一致）。
  - 风险类型：`rz_health_goods.formulary_goods.risk_label`（0 非风险品 / 1 一级风险品 / 2 二级风险品，按 goods_no 取 MAX）。
  - 覆盖范围：最近 6 个自然月（当前 2026-07 ~ 2026-12），默认最新月；最新月按「有效业务日」截断（当前 2026-12-09）以保证每日/月度/品规/医生口径一致。
  - 采购价为 0 的明细行按原值计入（12-09 约 4,749 行采购价为 0，会拉低当日/当月成本率，页脚已注明）。
- **运维事实**：业务库 `inquiry` 总量 416 万+、`orders` 230 万+、`order_item` 600 万+；查询对 `inquiry`/`orders` 的 `gmt_created` 索引显式 `FORCE INDEX(idx_gmt_created)`（优化器在本库会误选全表扫描）。构建耗时：效率缓存约 30–70 秒，成本率缓存约 75–90 秒（按月并行 4 线程）。

### R0. 数据服务与连接设置
- 应用启动后在窗口内发现本地服务（读 `connection.json` 的 `baseUrl`/`token`），调用健康检查。
- 未配置数据库或连接失败时，显示连接表单：host、port、user、password、database；「测试并保存」成功后才进入看板。
- 服务端发布 `connection.json`（`{appId,pid,baseUrl,token}`，权限 600），提供 `/health`（Bearer 鉴权）、单例锁与 `--stop` 安全停止机制。
- 所有 SQL 只读（仅 SELECT）。

### R1. 接诊效率看板（默认页签）
数据源：`business_operations`（数据每日更新到 T-1；维度：`internet_hospital` 机构、`consult_mode` 问诊模式、`channel_name` 渠道、`doctor_name` 医生、`start_time`、`finish_time`、`is_prescription`、`is_ordered`、`total_amount`、`consult_status`）。
- 筛选：日期范围（预设「最新一天」「近 7 天」「近 30 天」+ 自定义 from/to）、问诊模式（**默认「先医后药」**；可选 全部模式 / 先医后药 / 便捷用药 / 组合）、互联网医院（全部互联网医院 / 桃子 / 睿择 / 一线）、渠道（全部 + 渠道列表）。
- KPI：单量、医生数、平均问诊时长（完诊−开始，秒）、开方率、下单率、均单额、超时未接诊（互联网医院口径，已排除固生堂）。
- 每日趋势（单量柱**按互联网医院堆叠**：桃子青绿 `#0e6f69` / 睿择靛蓝 `#3c6e9f` / 一线琥珀 `#b47a1f`，柱顶总高=当日合计；叠加开方率折线 `#6b4a8a`；悬停显示合计与各机构单量）。
- 互联网医院对比表：互联网医院、医生数、单量、平均时长、开方率、下单率、均单额、超时未接诊。
- 时段分布（0–23 点单量，**按互联网医院堆叠**，随日期/互联网医院/模式筛选，全渠道）。
- 医生榜：按当前筛选聚合，列：医生、互联网医院、单量、平均时长、开方率、下单率、均单额、超时；支持表头排序与医生/医院搜索；平均时长 < 120 秒的医生标注「秒接类」。
- 超时未接诊明细：按互联网医院 × 渠道 × 模式列出数量（已排除固生堂）。
- 口径提示固定显示：`accept_time` 与 `dispatch_time` 100% 相等，无法计算真实"接起时长/1 分钟接起率"；时长 = 完诊−开始。

### R1.1 接诊效率口径配置（v2，2026-12-18 修正，已在后端缓存层统一归一）

| 配置项 | 规则 |
|---|---|
| 问诊模式（筛选项） | 全部模式 / **先医后药** / **便捷用药** / **组合**；默认「先医后药」 |
| 问诊模式映射（原始 `consult_mode` → 三类） | `问诊购药` → 先医后药；`便捷购药`、`商城购药` → 便捷用药；`组合购药` → 组合；`其他` → 不计入（任何模式） |
| 互联网医院范围 | 仅保留 **桃子、睿择、一线**；其中 SaaS 记录按 **一线 / 桃子 / 睿择** 区分，并统一划为「互联网医院」 |
| 互联网医院归一 | 原值 `桃子` → 桃子；`睿择互联网医院`、`睿择互联网医院(SaaS)` → 睿择；`一线` → 一线（按名称包含匹配） |
| 问诊机构排除项 | **固生堂**：过滤原始行，不出现在筛选项、KPI、趋势、医院对比、时段分布、医生榜与超时未接诊明细中 |
| 筛选项定义 | 接诊效率页原「机构」筛选更名为「**互联网医院**」，选项为 全部互联网医院 / 桃子 / 睿择 / 一线；「机构对比」更名为「互联网医院对比」；医生榜列名同步为「互联网医院」 |
| 缓存版本 | 效率缓存 `schema=2`；旧缓存启动时自动丢弃并按新口径重建 |

> 说明：`商城购药`（桃子，约 1.1 万单/月，平均 47 秒、开方率 87%）与 `便捷购药` 指标特征一致（秒接类），按「便捷用药」归并；`其他` 仅约 66 单/月（其中 59 单为 3.0 商城测试），不纳入三类统计。成本率看板的「订单类型」为 `rzorder_v2.order_type` 自身口径，不改动。

### R2. 先医后药成本率看板
数据源：`rzorder_v2`（2026-07 ~ 2026-10-24，**已停更**，界面必须显示"动销数据最后更新至 2026-10-24"）。
- 成本率口径：加权成本率 = Σ(`purchase_price` × `sales_quantity`) ÷ Σ(`sales_amount`)。
- 筛选：月份（202607–202610，默认最新月 202610）、订单类型（**默认「先医后药」**；可选 全部 / 组合商品 / 便捷用药 / 新福利商城 / 选药问诊 / 商城魔方）、高成本阈值（50% / 60% / 70%，默认 60%）。
- KPI：销售额、采购额、加权成本率、销量、品规数、高成本（≥阈值）销售额占比、>100% 异常行数。
- 月度趋势（7–10 月成本率与销售额）、当月每日成本率趋势（10 月仅到 24 日）。
- 订单类型对比（当月各 `order_type` 的成本率与销售额，突出「先医后药」）。
- 渠道 / 项目 / 医院 / 风险类型 成本率表（销售额、加权成本率、行数、异常行）。
- 高成本品规榜（加权成本率 ≥ 阈值，按销售额降序，Top 60，含规格、风险类型、销售额、销量、加权成本率）。
- >100% 异常品规提示（品规、>100% 行销售额、加权成本率）。

### R3. 刷新与缓存
- 后端首次查询从 MySQL 聚合最近约 3 个月问诊数据与全部 4 个月动销数据，缓存到应用数据目录（gzip JSON）；15 分钟内直接命中缓存。
- 页面显示数据「更新于 HH:MM」；点「刷新数据」强制重新拉取；刷新失败保留旧缓存并提示错误。

## 已知数据事实（来自只读探查，2026-12-18）
- `business_operations`：385 万行，2025-01 → 2026-12-17，每日 10:45 左右更新。
- `rzorder_v2`：172 万行，2026-07 → 2026-10-24 20:00；`rzorder` 与之内容重复。
- `order_detail` 停在 2026-11-22；`rational_drug` 停在 2026-07-08；`fact_doctor_schedule` 仅 2026-08 且质量差（姓名带备注/错别字、41% 排班时段空排班、仅覆盖 17.2% 单量）——本期不纳入。
- 12 月 1–17 日：总单 249,320，其中「问诊购药」103,878 单（103 名医生，平均 857 秒，开方率 59.8%，下单率 43.4%）；组合/便捷/商城购药为秒接类（平均 23–47 秒），前 6 名医生占 53.5% 单量。
- 超时未接诊（12/1–17，共 818 单）集中在固生堂·大地保险·其他（417 单）与桃子·人保财·问诊购药（280 单）；按需求超时口径排除固生堂。
- 10 月动销（截止 24 日）：整体加权成本率 45.8%；先医后药 57.0%（7 月 60.6%、9 月 55.8%）；成本率 >100% 行 1,223 条（先医后药 716 条）。

## 假设
- 用户希望本机直连该 MySQL（地址可能随 DHCP 变化，因此连接信息可在应用内修改）。
- 「单量」按 `business_operations` 行数计（与表主键一致）；「问诊时长」仅对有 `finish_time` 的单计算。
- 「秒接类」仅作展示标注：平均问诊时长 < 120 秒的医生。
- 应用界面为浅色数据工具主题，本地系统字体，不依赖网络资源。

### R4. 问诊转化漏斗（v4，2026-12-18）
- 位置：接诊效率页 KPI 带之后；随日期 / 问诊模式 / 互联网医院 / 渠道筛选联动。
- 环节：总单量 → 已开方（`is_prescription='已开方'`）→ 已下单（`is_ordered='已下单'`）→ 已支付（`order_status='支付成功'`，新缓存提供）；新缓存另显示待支付 / 已取消。
- 每个环节：单量、占总量%、环节转化率（本环节 ÷ 上一环节）、流失单量。
- 兼容：旧 12 列效率缓存（无 order_status）仍可展示前三级，并标注「支付环节需刷新数据补齐」；刷新重建后缓存行追加 `[paid, waitpay, cancel]`（15 列），漏斗自动变为 4 级。

### R5. 运营分析（v4）
- **上一等长周期对比**：`compare` = 紧邻当前范围之前的等长周期（缓存覆盖时可比，否则 `null` 且页面显示「当前范围无上期可比数据」）。KPI 副标给出较上期变化（总单量%、医生数、平均时长、开方率/下单率 pp、均单额、超时未接诊）。
- **医生四象限**：横轴平均问诊时长（分）、纵轴开方率（%）、气泡大小=单量、颜色=互联网医院；虚线=当前整体均值；四象限文字标注（快·高开方 标杆 / 慢·高开方 精细型 / 快·低开方 核查话术 / 慢·低开方 重点辅导）；排除秒接类医生；仅标注重点辅导与标杆象限中单量靠前且不重叠的医生名。
- **医生榜**：新增「较上期单量」列（新医生显示「新」），平均时长 / 开方率 / 下单率列内显示较上期 Δ；新增视角切换：全部 / 较上期下滑（开方率 Δ ≤ -5pp 且单量 ≥ 10）/ 开方率偏低（≤ 整体 5pp 且单量 ≥ 10）/ 时长偏高（≥ 整体 1.5 倍且非秒接）；标记列显示 秒接类 / 下滑（≤ -10pp）/ 低开方。
- **成本率贡献度**：维度表新增「贡献度(pp)」列；`contrib = 100 × (组采购额 − 组销售额 × 整体成本率) ÷ 总销售额`（等价于 销售额占比 ×（组成本率 − 整体成本率）），正值拉高、负值拉低，各组贡献之和约为 0；贡献条展示当前维度 |contrib| 前 8 项。

### R6. 运营抓手与日报（v4）
- **接诊效率抓手**（后端 `_build_eff_actions`，仅基于当前筛选，只给建议不自动动作）：
  1. 超时未接诊 ≥ 3 单时，列出 Top1 医院×渠道（单量、占比、模式）；
  2. 人工问诊（整体平均时长 ≥ 300 秒）下：开方率低于整体 5pp 以上且单量 ≥ 10 的 Top3 医生；平均时长 ≥ 整体 1.5 倍且单量 ≥ 10 的 Top3 医生；较上期开方率下滑 ≥ 10pp 且两期单量 ≥ 10 的 Top3 医生；
  3. 总单量较上期下降 ≥ 15% 时提示排查。
- **成本率抓手**：首要拉高项（渠道/项目/医院中 contrib 最大者）、高成本品规（≥阈值，按销售额前 3）、>100% 异常品规（按影响前 3）。
- **页头「复制日报」**：生成当前页签当前筛选口径的文本（接诊效率：KPI+较上期、漏斗、互联网医院、较上期、抓手；成本率：KPI、月度趋势、渠道贡献、抓手），显示在只读文本框并尝试写入剪贴板。

### R7. 缓存兼容（v4）
- `EFF_SCHEMA` 保持 2；新增字段通过行长度判断（12 列旧缓存 / 15 列新缓存），不强制清缓存。新构建缓存包含 `hasOrderStatus: true`。
- 成本率缓存使用独立版本 `COST_SCHEMA = 1`：构建时写入 `schema`；读取时缺失 `schema` 的旧缓存按 v1 处理（不主动作废），版本不匹配或 `months`/`salesFacts`/`byProduct` 缺失时丢弃并按需重建。

### R8. 自动化测试（v4.3）
- `tests/test_compute.py` 使用标准库 `unittest` 与合成缓存离线测试 `backend/server.py` 的纯函数（不连库）：`_prev_range`、漏斗（旧 12 列 / 新 15 列 / 空数据）、上期对比与医生 Δ、倒序 rows 回归、运营抓手规则、成本率贡献度/阈值/抓手、`COST_SCHEMA` 校验与 `AppState` 缓存保留/丢弃。
- 运行：`backend/.venv/bin/python -m unittest discover -s tests -v`；修改聚合或缓存逻辑后应保持全部通过。

### v5 口径与功能变更（2026-12-18 用户确认）
- **漏斗**：总单量 → 已开方 → 支付成功（已下单）；已开方后订单状态拆分 支付成功 / 待支付 / 已取消（占已开方比例），取消/待支付均未计入支付成功；旧 12 列缓存仍展示三级并提示刷新补齐。
- **对比基准**：≤7 天按上周同期（前移 7 天）；>7 天按上月同期（自然月对齐、月末夹紧）；`compare.kind` 为 `week` / `month`，前端文案相应为「较上周同期 / 较上月同期」。
- **阈值**：`server.THRESHOLDS = {minDoctorN:10, lowRxPp:5, slowDurFactor:1.5, slipPp:8, abnormalMin:3, volumeDropPct:15}`（基于近 7 天 / 近 30 天分布确定）；`/api/efficiency` 的 `thresholds` 下发，前端视角/标记列使用同一组阈值；rx/slip 候选排除秒接类。
- **医生 × 成本率联动**：成本缓存新增可选 `byDoctor`（按月×订单类型×医生聚合）；`/api/cost` 返回 `doctorLink`（固定最新月·先医后药，`available` 表示缓存是否含该可选字段）；医生榜增加「N月成本率」列（可排序，按医生姓名匹配）；旧缓存提示待刷新补齐。
- **自动判断日期重拉**：`eff_cache_is_fresh()` 在 TTL 基础上判断是否跨过最近一次 10:45 日更切点；跨过即自动重拉（重建后 fetchedAt 晚于切点不会反复重建）；成本率缓存仅按 TTL。

### R9. 局域网 Web 模式（v6，2026-12-18，可选）
- **形态**：保持 NewMax 独立窗口（`entry.frontend`）与宿主托管的本地服务不变；另增一个命令行启动的「局域网 Web 模式」，供同网段同事用浏览器访问同一套看板。不新增 manifest.surfaces / services / 权限 / 能力声明。
- **启动**：`backend/.venv/bin/python scripts/start_web.py`（默认监听 `0.0.0.0:8765`；`--port` 改端口；`--stop` 停止；`--show-passcode` 查看口令；`--set-passcode` 重置口令；`--host` 改监听地址）。
- **运行目录**：`<appData>/web/`（独立 `service_web.lock`、`web_connection.json`、`web_auth.json`、缓存与 `config.json`）。首次启动从 NewMax 数据目录复制 `config.json` 与现有缓存（仅当目标不存在）；之后两者各自独立刷新，可同时运行、互不干扰。
- **访问控制**：访问口令（首次自动生成 8 位 `XXXX-XXXX`，保存在 `web_auth.json`，0600；比对前两侧都经 `norm_passcode` 归一——NFKC 全角转半角、去掉空白/连字符/下划线、转大写，因此不区分大小写、可省略连字符、全角也可识别）→ `POST /api/login` 换取 `HttpOnly; SameSite=Lax` 会话 Cookie（12 小时、活动续期；服务重启后需重新输入口令）；`/api/*` 与 `/health` 未登录返回 401；`GET /api/session`、`POST /api/login`、`POST /api/logout` 为公开入口。
- **静态托管**：`/`、`/index.html`、`/styles.css`、`/app.js` 白名单，仅从 `src/` 读取；其余路径 404（未登录时为 401）；不提供任意文件读取。
- **只读限制**：Web 模式下 `POST /api/config` 返回 403（`read_only`），数据库连接只能在运行服务的电脑上通过 NewMax 应用窗口修改；`/api/state` 返回 `web: true` 与不含密码的连接摘要。
- **前端**：无 `window.newmaxApp` 且页面经 http(s) 同源打开时进入 Web 模式：跳过 sdk 与 `connection.json`，用同源 Cookie 调 `/api/*`；未登录/会话失效时显示「局域网访问验证」口令框；隐藏「连接设置」；数据状态栏显示「局域网访问」chip；NewMax 窗口内行为保持不变。
- **安全边界**：仅限可信局域网（HTTP 明文、无 HTTPS）；Web 模式不发送 CORS 头（同源访问，CORS 仅保留给 NewMax 窗口）；数据库只读账号与密码只保存在服务端配置文件，不下发浏览器；登录失败有 0.5 秒延迟以放慢猜测。
- **排除**：不做公网发布、不做 HTTPS/反向代理、不做多用户账号体系、不内置于 manifest.services（由用户在终端显式启动；电脑睡眠/关机/关闭终端后服务不可用）。

### R10. 局域网访问开关（v7，2026-12-21）
- **窗口顶栏开关**：NewMax 窗口页头新增 `role="switch"` 按钮「局域网：关 / 局域网：开」（Web 模式隐藏，未配置数据库进入看板后显示）；点击直接调用本地窗口服务的控制接口（需 Bearer token，仅监听 127.0.0.1）。
- **后端控制接口（仅窗口模式）**：`GET /api/web/status` 返回 `{running, port, localUrl, lanIp, lanUrl, passcode, pid}`；`POST /api/web/start` 初始化 `<appData>/web`（首次复制 `config.json`/现有缓存、缺失时生成口令）并以独立会话子进程（`backend/server.py --web --host 0.0.0.0 --port 8765 --data-dir <appData>/web`）启动，轮询健康检查（≤10s）后返回状态；`POST /api/web/stop` 走 `do_stop(web=True)` 并等待退出（兜底 SIGTERM）。已运行时 start 幂等返回当前状态；端口被占用/启动失败返回 500 + 可读原因。访问本机服务的 HTTP 请求显式绕过环境代理（`ProxyHandler({})`）。
- **安全边界**：局域网 Web 模式（`--web`）下 `/api/web/status|start|stop` 登录后返回 403 `read_only`、未登录 401，不泄露口令；口令仅在 NewMax 窗口本地接口返回。
- **面板**：点击开关展开 `#web-panel`：运行中显示局域网地址（复制）、访问口令（复制）、本机地址（复制）与「复制群通知话术」（含地址/口令/输入说明/看板内容/仅限内部与关机不可用说明）；未运行显示说明；失败显示错误并重新同步状态。操作期间按钮禁用并显示「启动中… / 停止中…」。服务运行中且面板收起时，顶栏显示「地址/口令」快捷入口（`#btn-web-info`），点击重新展开面板。
- **生命周期**：Web 服务为独立进程会话（`start_new_session=True`），关闭 NewMax 窗口后仍运行；开关关闭、`scripts/start_web.py --stop` 或电脑重启后停止。

### R11. 可移植运行环境（v8，2026-12-21）
- **目标**：把应用做成可分享给其他 NewMax 用户的形态：源码 + 声明的权限可独立运行，不依赖作者本机的 `.venv`、绝对路径、已安装的第三方包或联网 pip。
- **内嵌驱动**：`backend/vendor/pymysql`（PyMySQL 1.2.4，MIT，含 LICENSE）；`backend/server.py` 先常规 `import pymysql`，失败时把 `backend/vendor` 加入 `sys.path` 再导入，仍失败给出中文指引（运行 `scripts/setup_runtime.py`）。
- **自带运行时（darwin / Apple Silicon）**：`backend/runtime/python/` 为裁剪后的可重定位 CPython 3.13.15（约 46 MB；去掉 pip/ensurepip、IDLE、Tk/Tcl、pydoc_data、include、config、site-packages 等；**无符号链接**，满足 NewMax 源码校验）；`manifest.services.executable` = `{darwin: "backend/runtime/python/bin/python3.13", win32: "backend/.venv/Scripts/python.exe", linux: "backend/.venv/bin/python"}`，realpath 均在应用目录内。
- **其他平台准备脚本**：`scripts/setup_runtime.py`（标准库，离线）——macOS 自带运行时可用时直接通过；否则（Windows/Linux/Intel Mac，已有 Python 3.9+）用 `venv.EnvBuilder(with_pip=False, clear=True)` 创建 `backend/.venv`、校验可运行并加载内嵌 pymysql、同步 `newmax.app.json` 当前平台可执行路径；`--check` 只检查；`DOCTORBOARD_SETUP_SKIP_BUNDLED=1` 供测试模拟全新机器。
- **跨平台代码**：`fcntl` 可选（Windows 用 `msvcrt.locking` 实现单例锁）；`_pid_alive` 在 Windows 用 `OpenProcess + GetExitCodeProcess`（避免 `os.kill(pid, 0)` 终止目标进程）；Web 子进程在 Windows 用 `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS`（POSIX 用 `start_new_session`）；`scripts/start_web.py` 在 Windows 用 `subprocess.call` 代替 `os.execv`。
- **清理与范围**：删除本机专属 `backend/.venv`（17 MB）；数据库连接 / 缓存 / 口令仍只保存在 `<appData>`，不进入源码；不改变窗口 UI、权限与 manifest.services 数量。
- **限制**：自带运行时仅 macOS arm64；Windows/Linux/Intel Mac 路径未在真实机器上执行（离线模拟 + 单测覆盖）。
- **Windows 真机验证脚本（v8.1）**：`scripts/verify_windows.py` + `scripts/verify_windows.ps1`（自动寻找 `py -3` / `python` / `python3`，依次验证 setup_runtime 创建 venv 与 `--check`、manifest `win32` 路径、全部单测、模拟宿主启动窗口后端、局域网 Web 模式，并输出 `verify_windows_report.txt`）；`_BoardHTTPServer` 在 Windows 关闭 `allow_reuse_address` 以便端口冲突可靠报错；`tests/test_portable.py` 的 venv 路径断言跨平台。2026-12-21 用户选择暂不在真实 Windows 机器上执行，真机结论仍标注为未验证。

### R12. 离线一键部署安装包（v9，2026-12-21）
- **目标**：提供“一键部署”的离线安装包，在另一台电脑上双击安装后即可以局域网 Web 方式在后台运行看板（独立于 NewMax 窗口）；安装与运行全程不联网，文件仅限内网分发、不上公网。
- **构建**：`scripts/build_offline_bundle.py`（只用本机已有文件）输出到 `dist/`：`医生运营看板-离线部署包-macOS-arm64.zip`（约 17.1 MB，含自带运行时，Apple Silicon Mac 双击即用）、`医生运营看板-离线部署包-通用版.zip`（约 0.1 MB，Windows/Linux/Intel Mac 需本机 Python 3.9+，离线创建 `backend/.venv`）、`SHA256SUMS.txt`、`离线部署包说明.txt`。
- **安装器**：`scripts/boardctl.py`（与包内 `install.py` 同一份）——`install` 先停止同安装目录的旧服务，再复制到 `~/.doctor-ops-board/app`、准备运行环境、创建桌面与安装目录的「医生运营看板 / 启动看板 / 停止看板 / 配置数据库」入口、交互引导只读 MySQL 连接（`getpass` 不回显，写 `data/config.json` 0600；可跳过稍后 `set-db`）、后台启动 `backend/server.py --web --data-dir <data>`（默认 `0.0.0.0:8765`）并打开浏览器；支持 `launch/start/stop/status/show-passcode/set-passcode/set-db/port/uninstall [--keep-data]`；升级（再次 install）保留 `data/`、配置与口令。
- **安全与隔离**：安装包不包含 `config.json`、`cache_*.json.gz`、`web_auth.json`、连接/锁/日志、`.venv`、`tests` 与开发文档；构建后 `check_archive_safety` 扫描禁止文件/目录、本机数据目录路径、真实数据库主机与密码（对照本机 `config.json`，不输出其值）与符号链接；分发包说明与包内「使用说明.txt」注明仅限公司内部分发、不要上传到公网；每台电脑安装后独立生成口令；Web 模式仍只提供 HTTP + 口令、只读查询。
- **前端文案**：Web 模式未配置数据库时的提示改为同时说明离线部署版的「配置数据库」脚本与 NewMax 窗口「连接设置」两条路径（窗口行为不变）。
- **测试**：`tests/test_bundle.py` 6 例（构建产物/校验和、通用版布局且不含运行时、macOS 包含运行时/可执行位/无符号链接、无敏感文件、安全扫描负例、真实安装生命周期：临时 HOME + 随机端口上安装 → 静态页/登录/会话 → 改口令 → `set-db --no-test` 假配置 → 停止/启动 → 换端口 → 升级 → 卸载）。全部 73 例通过。
- **限制与排除**：macOS 包只覆盖 Apple Silicon（arm64）；Windows/Linux/Intel Mac 仅以 macOS + 系统 Python 跑通通用版离线建 `.venv` 路径，未在真实 Windows/Linux/Intel Mac 上运行；安装包未签名；不做内网下载页、HTTPS 或开机自启。
