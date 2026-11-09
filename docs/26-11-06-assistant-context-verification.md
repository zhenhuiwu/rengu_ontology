# 智能助手会话上下文：真实页面验收

后续同日复查又发现否定/背景语义和构建修改边界缺陷。本文保留先前28轮及恢复合同的历史证据；当前语义主链以[AI意图合同](26-11-06-ai-intent-contract.md)和[后续可用性复验](26-11-06-assistant-usability-verification.md)为准，不能将旧句式覆盖等同于新合同全部通过。

日期：2026-11-06。结论：发现并修复了查询、交流、动作建议和前端恢复之间的链路缺陷；下列指定场景已有真实页面证据。不能将本记录解释为所有上下文、所有模型或全部故障矩阵均通过。

## 方法与数据边界

- 使用本机真实Vue前端、FastAPI、当前模型服务和既有合成镜像，通过正常admin登录操作；浏览器固定2560×1440。截图也为该尺寸。
- 本体10“流程可靠性合成验收”，对象ReliabilityDevice已有三行：1/ready/10、2/ready/40、3/standby/45，名称分别为fixture-device-1/2/3。只通过前端及其HTTP请求读取，没有直查平台库、源库或业务库。
- 本体9“办公巡检前端验收”用于工作空间切换；会话S0011、S0012为修复前基线，S0013查询/故障、S0014未执行动作建议、S0015长对话。原历史保留。
- 故障注入仅在本轮自有浏览器中拦截真实响应，不以伪造回答代替模型或数据库结果。没有修改业务源数据，没有暂存、确认或执行动作，没有处理UNKNOWN。
- 正常重启API加载最终实现，前端5280、API8000保持运行。未启动事件、动作或流程worker，未恢复暂停的验收空间任务。

## 发现与根因

| 实际问题 | 根因及修复 |
| --- | --- |
| 查询后说“谢谢”，再说“继续，只输出name”丢失查询 | 各通道只认末轮，而普通历史又排除SQL。统一可信历史边界，允许跨中性交流，遇新业务任务停止继承 |
| 明确只输出name，仍返回原四列 | 旧投影恢复覆盖了明确的新展示要求。将投影、筛选、排序、聚合分别识别和替换 |
| “把score改为大于5”被当成动作 | 查询比较条件与业务写操作混淆。保留可信查询来源，按明确比较词处理筛选修改 |
| 动作建议后参数类型错误，再改正时找不到原建议 | 澄清轮缺少原动作来源。保存精确来源轮次/hash，重读未执行状态、版本、目标和类型后重新dry-run；仅成功修订才替代原卡 |
| 多次业务查询后忘掉称呼偏好 | 截取最近24条原始轮次，再排除业务轮次，实际交流记忆被挤空。改为选取最多24条合格交流，并独立加入最多4条业务只读引用，总字符有界 |
| 断流后页面与服务端历史可能不同，下一问继续基于旧界面 | 增加expectedHead与会话生成锁；不确定结果时锁住提问，settled GET恢复，不自动重POST，保留新草稿 |
| 切本体时误报旧会话不存在 | 新API本体先于路由确认生效，Workbench重挂载读取旧session。初始化、URL同步、挂载恢复统一检查路由本体与API本体匹配，没有隐藏错误提示 |
| 回顾时说“之前只聊过谢谢”，忽略动作建议 | 普通历史完全排除业务轮次。增加有限只读操作引用，明确引用片段不代表完整历史、不能证明执行成功 |

## 实际页面结果

| 场景 | 观察结果 | 证据 |
| --- | --- | --- |
| 原输入复现并修复投影 | S0012修复前“继续，只输出name”仍四列；同一会话同输入修复后只返回名称 | [修复前](evidence/assistant-context-chain/projection-baseline-2-2k.png)、[修复后](evidence/assistant-context-chain/projection-fixed-2-2k.png) |
| 查询→闲聊→省略续问 | S0013：score>20且ready→谢谢→只输出name→多少个→score>5；结果依次设备2、设备2、数量1、数量2，ready保留 | [最终条件](evidence/assistant-context-chain/fixed-4-2k.png) |
| 28轮长对话 | S0015先要求“阿谷、简短”，穿插25轮真实查询/修改，再回忆、整页刷新再回忆，两次正确；逐轮输入及观察见JSON | [逐轮记录](evidence/assistant-context-chain/long-context-results.json)、[刷新后](evidence/assistant-context-chain/long-context-refreshed-2k.png) |
| 过滤/展示分别变更 | 长序列覆盖score>20/>5/>30/>39、ready/非ready/取消状态、取消评分、name升降序、只要名称、恢复列、前2条与计数。25轮预期记录数依次2,3,3,2,2,2,3,2,1,3,3,2,3,2,3,2,2,3,2,2,2,3,3,2,3；列和排序同时在页面核对 | 同上JSON与截图 |
| 会话隔离 | S0014未继承S0015的阿谷偏好；返回S0015仍为阿谷/简短。旧模型回顾措辞过度断言的问题另修只读引用 | [返回原会话](evidence/assistant-context-chain/session-return-memory-2k.png) |
| 动作建议→闲聊→类型错误→改正 | S0014：设备2的set_reliability_name，target_name由memory_context_initial改为true时明确拒绝；再改memory_context_corrected成功，目标仍2，旧卡已被替代，刷新保留。没有点击确认执行 | [目标、参数及旧卡](evidence/assistant-context-chain/action-revision-restored-2k.png) |
| 最终动作历史回顾 | 重启最终API后能准确回顾动作名及target_name的修改，并明确只是建议、未提交未执行；同版再问S0015偏好仍正确 | [动作回顾](evidence/assistant-context-chain/action-memory-review-2k.png)、[偏好](evidence/assistant-context-chain/final-preference-memory-2k.png) |
| 已提交但浏览器丢失完成响应 | 真实POST完成后阻断SSE；只发1次POST，自动GET带settled=true，恢复1条服务端回答；发送等待中另输入的新草稿保留 | [恢复及草稿](evidence/assistant-context-chain/stream-recovery-new-draft-2k.png) |
| 恢复GET也失败 | 页面保持待同步、发送禁用；Enter不新增POST，手动同步后恢复原回答和新草稿 | [锁住](evidence/assistant-context-chain/sync-failure-blocked-2k.png)、[恢复](evidence/assistant-context-chain/manual-sync-recovered-2k.png) |
| 两个真实窗口并发 | B先新增一轮，A携旧expectedHead=S0013-T010提问被QA_CONTEXT_CONFLICT拒绝，未产生A回答；A同步后显示B回答，没有自动重发 | [真实冲突](evidence/assistant-context-chain/two-window-head-conflict-2k.png) |
| 顶部本体选择器切换 | S0015/本体10→顶部选择本体9，进入本体9总览；捕获不到用本体9读取S0015的请求，没有NOT_FOUND或页面错误 | [切换](evidence/assistant-context-chain/workspace-switch-2k.png) |
| 回答未返回时切本体 | 本体10/S0013真实完成响应延迟交付，切到本体9后释放；新本体不出现旧答案，无错误。返回原会话恰好新增1条真实回答，POST仅1次 | [切走](evidence/assistant-context-chain/inflight-workspace-switch-2k.png)、[返回](evidence/assistant-context-chain/inflight-return-restored-2k.png) |
| 明确新话题 | S0013开始新问题、不沿用查询后再问“那一共有多少个”，系统要求明确统计对象/范围，没有沿用原id2查询直接报1 | [新话题边界](evidence/assistant-context-chain/new-topic-boundary-2k.png) |
| 不可靠序数指代 | “第二个的status是什么”要求明确编号；补完整对象id2后查到ready，没有猜测目标 | [澄清](evidence/assistant-context-chain/reference-guard-9-2k.png)、[补明确编号](evidence/assistant-context-chain/reference-guard-10-2k.png) |

故障与最终边界的结构化观察汇总：[browser-observations.json](evidence/assistant-context-chain/browser-observations.json)。它只保存合成输入与观察，没有Cookie、Authorization、密钥或数据源密码。

![长业务对话与刷新后偏好保持](evidence/assistant-context-chain/long-context-refreshed-2k.png)

![未执行动作建议的目标和参数在刷新后保持](evidence/assistant-context-chain/action-revision-restored-2k.png)

## 定向代码检查

- 作者运行并由主代理审阅结果：check-qa-session-context、check-qa-stream-boundary、check-agent-state、check-qa-empty-context、check-qa-inline-action，均为纯前端内存检查；最终路由修复只补跑受影响的session-context和inline-action。
- 最终前端 `npm run typecheck`退出0。没有打包。
- 后台回归定义已补充上下文来源、普通/公开expectedHead、settled顺序、澄清来源、预算等断言，**没有运行后台测试、pytest、后台导入/编译检查、全量回归、集成或迁移测试**。
- 独立交叉审查确认三个通道复用owner/本体/release/范围/口径/runtime边界；仅修订成功替代旧卡，普通引用不直接传入动作执行器。源码确认与上述页面实操分开计。

## 失败、限制与尚未验证

1. 长序列首次业务提问曾发生一次QA_LLM_FAILED/APIConnectionError，页面同步后原问题保留、没有成功轮次；人工通过页面重试该题一次后继续，没有重跑已通过25题。服务商连接稳定性及具体网络根因尚未验收，不能称已解决。
2. 公开助手配置页实际显示“暂无可用本体”，直接指定10显示“公开本体不存在”。本轮没有擅自开放本体；公开会话恢复、本体A/B/A与来源标签只有源码/纯内存检查，未做公开真实对话验收。
3. 普通交流记忆仍为最多24条合格引用，业务回顾最多4条、3000字符，合并JSON最多12000字符；不是永久记忆或无限上下文。发布/范围/权限指纹不匹配时有意停止旧来源继承。
4. 序数目标仍需明确对象编号；没有新增完整结果行实体引用解析器、无限长摘要存储、自动执行授权或严格单意图新协议。
5. 版本/范围在生成落库前会复查；runtime指纹本轮只确认下一轮历史截断，没有完成所有权限变更的事务级快照/并发撤权矩阵。跨用户、正式发布变化、范围保存并发的全部实操矩阵未覆盖。
6. 本轮实操针对操作中心智能助手。构建助手的全部十类定义多轮修改不在本次实操范围，不能借本记录标完成。
7. 历史错误回答没有删除或改写。无需迁移；前后端需同步升级并重启API，新前端才会发送expectedHead。旧调用方省略字段仍兼容，但没有客户端末轮核对保护。
