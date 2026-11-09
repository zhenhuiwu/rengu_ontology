# DATA-03 持久多来源对象组合

入口：数据连接 → 对象所在连接 → 配置 → 读取授权（原生源为外部只读绑定）→ 补充来源。沿用既有受控绑定弹窗，直接配置来源、关联键、基数、目标属性、聚合和字段冲突策略，无需编辑 SQL 或 JSON。

## 存储与升级

本地主对象复用 `governed_binding.supplementary` JSON 列；原生镜像主对象使用0056追加的独立组合配置列，无新增表。旧单一 1:1 配置继续按原格式读取和执行；在界面原样保存仍保留旧格式。增删来源或编辑原配置后保存为 `version: 2`。升级不重置、改写或丢弃旧记录。

未部署补充绑定存储的旧环境仍需管理员按既有增量迁移流程应用 `ontology_0039_supp_binding`（文件 `backend/migrations/versions/ontology_0038_supplementary_binding.py`）及缺失前置迁移。同步镜像来源继续依赖既有镜像存储升级，不新增镜像迁移。本开发代理未执行数据库迁移；0056由主代理统一应用，详见后文。

## 配置合同

主对象使用已经发布的本地 `public` 受控主表，或已就绪的原生受控镜像，保持公开业务主键及原始内部行标识。本地模式主键须为数据库唯一且 `NOT NULL`；本地主表和普通补充表均须有标准强制工作空间 RLS。镜像模式沿用原生绑定已验证的源主键/视图唯一键和工作空间投影。最多配置八个补充来源：

- 本地归一表：同应用 PostgreSQL 的受控业务表，保留主对象行权限；跨数据连接的原始来源先通过受控同步/ETL归一到平台。
- 受控同步镜像：从当前工作空间已验证、可读取的原生镜像对象选择。仅可使用已授权、公开且类型受支持的镜像列。结构、授权或来源变化使镜像失效时，组合一起停止读取。

每个来源明确 `mainKey`、`joinKey` 和 `cardinality`。`one` 本地来源需要数据库唯一约束；`one` 镜像来源只可使用已经验证的镜像业务主键。`many` 字段必须指定 `sum/avg/min/max/count/countDistinct`，先按工作空间及关联键独立聚合，再左关联主表；多个一对多来源不会相互放大。`count` 统计非空来源值，未匹配的聚合结果为 `null`。

每个字段映射到一个已发布公开目标属性，并明确来源列、类型、聚合和冲突策略。不同补充来源不得重复声明同一目标属性。主表与补充来源的同名目标属性可选 `reject`、`preferMain`、`preferSource`、`coalesce`（主表为空时补充）。主键、系统字段及已授权动作写列不能被补充来源覆盖；源字段与目标属性类型不一致时拒绝保存。

HTTP 沿用 `GET/PUT /api/data/v1/governed-bindings/{objectCode}`。保存仍需详情返回的 `bindingVersion` 做并发检查，所有调用显式带 `X-Ontology-Id`。机器调用使用 Bearer API Key，不使用预览身份。示例中的编码仅说明结构，实际对象、属性、镜像逻辑表名由能力目录和配置详情发现。

```json
{
  "readColumns": ["business_key", "name"],
  "writeColumns": [],
  "bindingVersion": "详情返回的版本",
  "supplementary": {
    "version": 2,
    "sources": [{
      "table": "local_detail_mirror",
      "mainKey": "business_key",
      "joinKey": "parent_key",
      "cardinality": "many",
      "fields": {
        "total_amount": {"column": "amount", "aggregate": "sum", "conflict": "reject"}
      }
    }]
  }
}
```

原生镜像来源额外带 `objectType`，其 `table` 使用详情 `mirrorSources` 返回值。`GET /api/data/v1/governed-bindings/{objectCode}/supplementary-columns?table=...&objectType=...` 读取可选列。

## 统一执行与治理

配置在公共受控绑定装载处编译为一行对应一个主对象的受控投影。普通搜索、详情、筛选、分页、指标试算、问数 SQL 及保存页面继续使用原主表逻辑入口，实际读取同一组合投影。SQL 模型无须自行编写补充来源关联。

主对象行权限作用于最终主行。原生镜像的独立直接字段行范围在每个来源聚合前应用；无身份默认不提供镜像补充数据。源对象、来源字段读取/聚合权限及关联字段筛选权限也必须通过治理检查，掩码来源不得经组合读取明文。来源跨对象关系范围若不能被既有安全编译器证明则拒绝，不放宽为全量读取。预览切换会重新编译调用者范围，旧范围投影不能复用。

正式发布快照保存完整组合配置。保存页面重算校验当前配置与原发布及目标发布一致；关联、基数、聚合或冲突策略变化后，需要重新确认回答。镜像完整度及各源同步水位随统一投影传递。

动作仅能修改原主来源已授权的物理列；所有补充映射属性只读。本地主对象仍按原本地授权写入，镜像主对象的源数据库动作仍定位原 source 记录。此版本不执行跨网络实时 SQL JOIN。

## 本轮验证范围

新增无数据库连接的编译器回归定义，覆盖两个 1:N 来源独立聚合及明确的空值补充策略。按本轮约束未运行 pytest、集成或迁移测试，也未连接数据库或重启服务。已做 Python AST、新模块 ruff 和前端 `vue-tsc --noEmit`；真实页面和合成工作空间业务验收由主任务继续执行。


## 原生受控镜像作为主对象（0056）

MySQL/DM 已就绪的原生受控镜像可直接作为多来源主对象。入口为「数据连接 → 对应源表 → 配置外部只读绑定 → 配置补充来源」。继续使用已有来源卡片、关联键、基数、目标属性、聚合和冲突策略，不输入 SQL 或 JSON。CDC 启用时可编辑组合；原生读取授权的修改仍须按原流程暂停 CDC。

主对象继续使用原逻辑表名、原始源身份、业务主键及内部镜像行标识；不会建立冒充原生表的 public 表或 GovernedBinding。来源使用平台已提交的受控镜像或受控本地归一表，不建立跨网络实时 JOIN。补充来源始终指向原始受控投影，不递归借用其他对象组合出来的字段。

目标属性须先通过原有对象变更与发布流程公开声明。派生属性可以没有真实主源同名列：指定有效输出列名，或留空来源列时使用属性 API 名作为输出列名；只会进入组合读取投影，不会加入原生 readColumns。组合输出类型必须与公开属性一致。已有主列覆盖必须显式选择冲突策略；主键、系统身份以及任何现存源数据库写回授权列不可覆盖。

同一读取注册链服务 SQLGuard、对象列表/详情/过滤、指标、问数和页面重算。主镜像先应用其原始行范围，镜像补充来源在每次聚合前应用自己的行范围；来源治理的读取/聚合、关联键过滤授权也须通过。默认未设置可核验身份时内部投影拒绝行。任一镜像或配置失效时组合对象整体不可用，不回退到丢失补充语义的原始数据。受关系路径约束且无法在原始来源安全编译的范围会拒绝，不放宽权限。

所有补充映射属性均只读，包括覆盖原主列的映射。源数据库写回候选、授权保存、执行准备和生命周期结果授权均排除这些属性；原生写回继续定位原 source schema/table/key/receipt，不写入镜像投影。保存组合与新增源写授权使用同一原生绑定锁，避免并发越过只读边界。历史回执查询仍按原回执身份读取，不因组合调整丢弃已提交结果。

### 新增接口

- GET `/api/data/v1/external-read-bindings/{objectCode}/composition`：读取主源授权字段、可映射公开属性、候选镜像、已有 v2 配置与 `compositionVersion`。
- PUT 同路径：提交 `compositionVersion` 和 `supplementary`（v2 配置，或 null 清除）。并发版本不符返回冲突。
- 来源字段选择继续使用 `/api/data/v1/governed-bindings/{objectCode}/supplementary-columns`，兼容本地和原生镜像主对象。

全部业务请求仍须显式带 X-Ontology-Id；机器调用仍须使用 Bearer API Key。

### 0056 增量迁移与版本

文件：`backend/migrations/versions/data_0056_mirror_composition.py`。
revision：`data_0056_mirror_composition`；前序：`functions_0055_invocation`。

仅给现有 external_read_binding 追加 nullable supplementary JSON 和 composition_version bigint NOT NULL DEFAULT 1；两个 ORM 字段均延迟加载。已有记录默认无组合、配置版本1。组合使用 Core UPDATE + 独立版本 CAS，只变 JSON 和 composition_version；updated_at 保留原值，native lock_version、原读取字段、镜像签名、CDC 捕获/消费代次完全保持原值。不得使用普通 ORM dirty-save 代替独立更新，否则会触发原生版本锁。

由部署人员针对唯一目标平台库应用此增量迁移后重启 API/既有 worker。此开发过程未直连平台或源数据库执行查询脚本；主代理已统一审查并应用0056。迁移禁止自动 downgrade 丢弃配置，按已应用文件中的 RuntimeError 保护执行；回退应用代码前须人工确认配置备份与兼容方案，不能自动 drop 新列。

正式发布快照记录主源身份元组、原生授权版本、组合配置及组合版本。保存页面重算即使仍引用同一个正式发布版本，也核对当前组合；来源、版本或配置变化都要求重新确认，旧回答不能静默借用新关联语义。

### 验证与边界

留有 `backend/tests/test_mirror_master_composition.py`：原生身份保留、非物理目标输出、双来源范围、聚合、独立 CAS 不抬原生版本及源写候选过滤。仅提供回归定义，未执行测试。已执行 AST、Ruff 和前端 vue-tsc 静态检查；真实 scope8 OfficeDevice + OfficeDeviceView 的 UI 验收由主代理恢复服务后进行。

开发静态检查时曾误用未加 no-sync 的 uv run，造成本地 SQLAlchemy 包部分删除；已立即报告主代理。主代理已从本机缓存离线恢复单包 SQLAlchemy 2.0.55，并确认 ORM/asyncio/PG/MySQL、asyncpg、pydantic、fastapi、alembic 导入通过。后续不使用依赖同步完成检查。此项属于本地开发环境事故，不是迁移或业务数据变更。
