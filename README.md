<!-- newmax-app:app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de-528f959c-6a7a-44db-83c6-f74f9e7033c4:start -->
# 医生运营看板

[built by newmax](https://newmax.ai)

直连业务库（rz\_health\_inquiry / rz\_health\_order）实时聚合的医生运营看板：每日接诊效率、问诊转化漏斗（含待支付/已取消）、上周同期/上月同期对比、医生四象限与医生榜（阈值统一、医生×成本率联动）、运营抓手与一键日报，以及先医后药成本率、贡献度分析与高成本品规监控；可移植运行环境（macOS 自带运行时、内嵌数据库驱动，Windows/Linux/Intel Mac 一键准备）；另附可选局域网 Web 模式（窗口顶栏「局域网」开关一键开启/停止，也可命令行启动；同网段浏览器经访问口令访问）；另提供离线一键部署安装包（scripts/build\_offline\_bundle\.py 生成到 dist/：macOS\-arm64 含自带运行时、通用版需本机 Python 3\.9\+；解压双击安装后在后台以局域网 Web 方式运行，安装与运行全程不联网、仅限内网分发，不含数据库凭据/口令/缓存）。

## 功能 / Features

- 独立窗口应用（window only），包含「接诊效率」与「先医后药成本率」两个看板页签
- 本地只读数据服务连接业务库 MySQL（rz\_health\_inquiry / rz\_health\_order 等，默认库 rz\_health\_inquiry），连接信息由用户在应用内填写并保存在应用数据目录，不写入源码
- 数据源为业务生产库实时聚合：构建缓存时只读查询 rz\_health\_inquiry\.inquiry / inquiry\_rx、rz\_health\_order\.orders / order\_item、rz\_ih\_hospital\.sys\_tenant、rz\_health\_goods\.formulary\_goods（替代原 bi\_analysis 聚合表 business\_operations / rzorder\_v2），不写库
- 接诊效率看板：日期/问诊模式/互联网医院/渠道筛选；KPI 含较上周同期/上月同期变化（≤7 天按上周同期前移 7 天、&gt;7 天按上月同期自然月对齐）；每日趋势与时段分布柱按互联网医院堆叠；互联网医院对比、超时未接诊明细、医生榜
- 问诊模式固定为「先医后药」「便捷用药」「组合」三类（问诊购药→先医后药，便捷购药/商城购药→便捷用药，组合购药→组合，其他不计入），默认「先医后药」；互联网医院仅含桃子、睿择、一线（SaaS 区分一线/桃子/睿择并划为互联网医院），问诊机构排除固生堂；筛选项定义为「互联网医院」
- 问诊转化漏斗：总单量 → 已开方 → 支付成功（已下单）；已开方后订单状态拆分含 待支付 / 已取消（占已开方比例，已下单后仍可能取消或待支付）；旧缓存明确提示并展示前三级；随筛选联动，给出占总量、环节转化率与流失单量
- 运营分析：同期对比（KPI 与医生级 Δ）、医生四象限（平均时长 × 开方率，气泡=单量）、医生榜视角（全部/较上期下滑/开方率偏低/时长偏高，阈值与后端统一）、医生 × 成本率联动列（最新月·先医后药，旧缓存提示待刷新补齐）
- 运营抓手与日报：阈值由后端 THRESHOLDS 统一提供（单量 ≥10、开方率低于整体 5pp、时长 ≥ 整体 1\.5 倍、较同期下滑 ≥8pp、超时 ≥3 单）；接诊效率与成本率抓手自动生成建议；一键生成并复制当前口径日报文本

## 源码 / Source

- [浏览应用源码 / Browse source](newmax-apps/app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de-528f959c-6a7a-44db-83c6-f74f9e7033c4/)
- [应用原始文档 / App documentation](newmax-apps/app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de-528f959c-6a7a-44db-83c6-f74f9e7033c4/README.md)
- 版本 / Version: 1\.0\.1
- NewMax runtime: ^1\.0\.0
- 权限 / Permissions: files\.appData
- [本次发布 / Release](https://github.com/yang98623/newmax-app-shares/releases/tag/app-2aa0797e-2b05-4070-85e5-0bbcd822270d)

## 安装 / Install

1. 安装并打开 / Install and open [NewMax](https://newmax.ai).
2. 本地应用 → 激活应用。 / Local apps → Activate app.
3. 粘贴下方完整口令，等待下载校验。 / Paste the full code below and wait for verification.
4. 检查来源与权限后，点击「信任并安装」。 / Review the publisher and permissions, then choose Trust and install.

```text
NEWMAX-APP:1:yang98623/newmax-app-shares/app-2aa0797e-2b05-4070-85e5-0bbcd822270d:53c433bc0ba8dc9b185017c1e16c4e882ba0d126ec75543c9cd3e39fc59ec34d
```

无需 GitHub 登录；安装后需手动打开应用。口令对应此版本，旧口令不会自动升级。
No GitHub sign-in is required. Open the app manually after installation. Each code installs a fixed snapshot.

## 使用说明 / Notes

这是依赖 NewMax 的应用源码，不是独立系统安装程序。个人数据、账号密钥与开发对话不随包分发；外部服务、连接器和依赖可能需要自行配置。
This app requires NewMax. Personal data, credentials and development chats are not included. External services, connectors and dependencies may need separate setup.

许可证请查看源码中的 LICENSE 或原始文档；此发布流程不会自动添加或修改许可。
See the source LICENSE or original documentation for licensing. Publishing does not assign or change a license.
<!-- newmax-app:app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de-528f959c-6a7a-44db-83c6-f74f9e7033c4:end -->

# newmax-app-shares
Public NewMax app shares
