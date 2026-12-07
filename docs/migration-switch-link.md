# 实验室切换联（样品流转 / 检测结果迁移）

把样品流转（`sample_dispatch`）与检测结果（`detect_result`）的浏览器访问，
从旧部署「`VITE_API_BASE` 浏览器直连 + 反向代理」双地址可配模式，
切换为**一个同源入口**：浏览器只访问当前站点 origin 下的 `/api`，
页面由同一服务托管（生产）或由 Vite 代理（开发）。

迁移期间旧部署与新版入口是**两个独立运行实例**，各自持有 SQLite：

- 旧实例（`old`）：已有一套收样存量，迁移中仍开着旧版页面的送样/检测操作打它；
- 新入口（`new`）：切换前对旧库做过一次文件级预复制，之后与旧实例各自演进；
- 两个实例通过「实验室切换联」HTTP 协议按**原编号**对账，不共享数据库、不共享进程。

## 不变量

1. **同一原编号只有一次有效签收。** 幂等键为原送样编号
   （请求里的 `key` / `request_no`，缺省用样品编号，如 `SP-2026-0003`）。
   已受理的原请求无论重试多少次、换哪个入口地址，都返回同一张回执
   （`RCV-<样品编号>`），不生成第二条收样。
2. **只有一处能正式签发某笔收样的有效签收。** 受理顺序：
   本实例台账 → 实时查询对端切换联 → 两端都没有才由当前实例签发；
   签发后把回执 best-effort 复制给对端。
3. **一笔有效回执只能开检一次。** 开检号确定性为 `OPN-<回执号>`；
   跨实例重复开检返回同一记录。开检前聚合两端回执：
   无有效签收 → `409`；两端存在不同回执（冲突）→ `409` 并拒绝开检。
4. **回滚可见性。** 切回旧入口后，旧实例的切换联查询会实时聚合新入口台账
   （外加复制缓存），新版已生效的受理与开检仍然查得到；迁移与恢复都不能
   拿两个实例的应答分别开检。
5. **迁移前签收事实不丢。** `SP-2026-0001/0002/0004` 的样品编号、接收单位、
   历史处理时间线与回执号既在切换联台账中，也投影进 `sample_dispatch` 行
   （`回执编号` / `签收时间` / `处理历史`），旧版通用页面刷新后经
   `GET /api/sample_dispatch` 与 `/api/cross-link/by-sample-number` 仍可查。

## 数据模型（与业务库同一 SQLite 文件内的新表）

| 表 | 关键约束 | 作用 |
| --- | --- | --- |
| `migration_receipts` | `receipt_no` PK、`canonical_key` UNIQUE | 正式收样签收回执（含完整 history JSON、签发实例、来源 seed/issued/replicated） |
| `migration_openings` | `opening_no` PK、`receipt_no` UNIQUE | 凭回执的唯一开检记录 |
| `migration_sim_hold` | `canonical_key` PK | 演练用「受理后暂扣应答」武装状态 |

预复制只需复制 `WORKBENCH_DB` 指向的 sqlite 文件，台账随存量一起复制。

## HTTP 接口（前缀 `/api/migration`，OpenAPI 见 `/docs`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/switch` | 本实例身份、对端可达性（用不递归的 `/link/ping` 探测）、台账计数、演练武装状态 |
| GET | `/link/ping` | 轻量身份探测，不发起对等调用 |
| GET | `/ledger/lookup?key=` | 本实例回执/开检原始台账（供对端调用） |
| GET | `/link/business?key=` | 本实例 `sample_dispatch` / `detect_result` 实际记录（对照用） |
| GET | `/link/resolve?key=` | **核心裁决**：聚合两端，返回 `effective` / `conflict` / 各端记录 |
| GET | `/cross-check?key=` | 裁决 + 两端实际收样/检测记录对照 |
| GET | `/receipts?key=` / `/receipts/{receipt_no}` | 回执台账查询 |
| POST | `/receipts` | 按原编号提交送样并正式签收（幂等重试入口）；响应带 `issued` / `deduplicated` / `continued` |
| POST | `/link/receipts` | 接收对端复制的回执（同号幂等、同原号异号报 409） |
| POST | `/detect/start` | 凭唯一有效原回执开检（跨实例幂等，冲突/无回执返回 409） |
| GET | `/detect/openings?key=` | 开检记录查询 |
| POST | `/link/openings` | 接收对端复制的开检记录 |
| POST | `/sim/hold` · `/sim/release` · GET `/sim/state` | 演练故障注入（仅 `MIGRATION_SIM=1` 开放） |

`POST /api/migration/receipts` 请求体：

```json
{
  "key": "SP-2026-0003",
  "request_no": "SND-ORIG-SP-2026-0003",
  "sample_number": "SP-2026-0003",
  "sample_point": "SAMP-002-A",
  "sample_type": "表层土壤",
  "receive_unit": "中科院土壤研究所",
  "submitted_at": "2026-12-06 10:00:00",
  "operator": "采样员-李芳华"
}
```

## 实例环境变量

| 变量 | 示例 | 说明 |
| --- | --- | --- |
| `WORKBENCH_DB` | `/data/old.sqlite3` | 本实例 SQLite（含 modules 与切换联表） |
| `MIGRATION_INSTANCE_ID` | `old` / `new` | 实例标识，写入回执/开检的签发方 |
| `MIGRATION_INSTANCE_ROLE` | `old` / `new` / `standalone` | 角色（仅展示与演练语义） |
| `MIGRATION_BASE_URL` | `http://127.0.0.1:18011` | 本实例对外基址（状态展示） |
| `MIGRATION_PEER_URL` | `http://127.0.0.1:18012` | 对端切换联基址；不配置则为单实例模式 |
| `MIGRATION_LINK_TIMEOUT` | `2.5` | 对等查询超时（秒），对端不可达时降级为单端裁决 |
| `MIGRATION_SIM` | `1` | 开放应答暂扣演练端点 |
| `FRONTEND_DIST` | `/workspace/frontend/dist` | 同源托管的前端产物目录；目录存在时后端自动托管并做 SPA 回退 |

## 前端

- `src/api/client.ts` 不再读取 `VITE_API_BASE`，所有请求都是同源相对路径；
  旧变量即使残留在部署环境中也被忽略（见 `frontend/.env.example`）。
- 新增「实验室切换联」控制台 `src/views/MigrationLinkView.vue`，路由 `/migration`
  （左侧导航已加入口），提供：拓扑状态、按原号裁决查询、原号重复提交、
  凭回执开检、两端业务记录对照、演练暂扣控制；关键元素带 `data-testid`。
- `WorkbenchView.vue` 在「样品流转」行内提供「原号签收」、
  在「检测结果」行内提供「从回执开检」，头部提供「实验室切换联」入口。
- 开发期 `vite.config.ts` 的 `/api` 代理保留，但目标只由 Node 侧
  `VITE_PROXY_TARGET` 配置，浏览器始终同源访问 5173。

## 一键双实例演练

```bash
make drill          # 先 npm run build，再运行 scripts/migration_drill.py
# 或
python3 scripts/migration_drill.py
DRILL_OLD_PORT=18011 DRILL_NEW_PORT=18012 python3 scripts/migration_drill.py
```

演练脚本（仅标准库）自动完成：选端口 → 起 old（独立库）→ 在线备份出 new 预复制库
→ 起 new 并互链 → 跑完整场景并断言 44 项不变量，产物在
`backend/runtime/drill/`（`old.log`、`new.log`、`report.json`、两个 sqlite）。
覆盖的叙事步骤与任务描述一一对应：

1. 迁移前签收存量（SP-2026-0001/2/4）事实保留且旧接口可查；
2. 武装 old 对 SP-2026-0003 的应答暂扣 → 旧页请求客户端超时（回包丢失），
   但轮询证明旧实例已落库回执 → 新入口同原号重试只返回 `RCV-SP-2026-0003`；
3. 对称方向：新入口签发 SP-2026-0006 后，旧入口回滚查询仍见签发方为 new 的
   同一回执，旧端凭它开检、新端重复开检返回同一开检号；
4. 新入口凭 SP-2026-0003 唯一回执开检得 `OPN-RCV-SP-2026-0003`，重复开检幂等；
   模拟切回 old 后查询仍见该受理与开检复制，old 再开检返回同一开检号；
5. 切回后未受理的 SP-2026-0005 在当前有效入口 old 继续受理，
   旧端重试与新端陈旧重试均不产生第二条；
6. 直接向两库注入同原号异回执，验证两端开检均被 409 拒绝；
7. 校验新实例同一 origin 提供 `/`、`/migration` SPA 回退、`/assets/*` 与 `/api/health`。

## 生产同源部署要点

- 构建前端：`cd frontend && npm ci && npm run build`；
- 启动后端（`./backend/run.sh` 或容器），`FRONTEND_DIST` 默认指向
  `../frontend/dist`，后端在所有 API 路由之后挂载静态资源与 SPA 回退，
  因此一个端口同时服务页面与 `/api`；
- 若使用反向代理（nginx 等），只需把同一 server 的 `/` 与 `/api/` 都指到后端，
  不要再给浏览器暴露第二个后端基址；
- 双实例迁移时按上面的环境变量分别启动 old/new，并互相配置
  `MIGRATION_PEER_URL`；切换/回滚只改变浏览器与旧页面指向的入口，
  切换联负责跨端裁决，不依赖入口地址本身做幂等。
