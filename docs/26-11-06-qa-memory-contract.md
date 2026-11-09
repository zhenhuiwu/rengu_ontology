# 问答长期会话记忆增量合同

目标：在已有真实对话、可信业务来源和恢复门禁上，增加持久滚动摘要与按问题召回原文。保留全部原始问题和历史失败。没有跨用户/跨本体共享记忆，不增加摘要worker、外部向量服务或数据库表。

## 文件归属

- memory作者：新增`qa/conversation_memory.py`，原`conversation_context.py`按调用方支持可选字符预算；原后端回归定义只补不跑。
- chain作者：`qa/chain.py`，原相关回归定义只补不跑。复用原LLM、总生成预算、status事件、严格单业务意图，不加前置分类请求。
- 主代理：`qa/router.py`持久化与接线、文档、固定2K真实前端实操、独立复核和正常API-only加载。
- 前端作者暂只读；现有通用status已支持检索进度，不新增描述横幅或无意义控件。

## memory模块对外接口

`prepare(conversation, release, ontology_id, owner_id, *, runtime)`返回可空dict。其内部只使用`history_turns(..., stop_at_reset=False)`得到的同硬边界可信记录；不读取数据库、环境或外部服务。按seq排序，身份/本体/release/runtime/scope/system不匹配后的旧记录不得跨越。返回dict内部可含原turn对象，绝不整包串入模型。

`prompt_lines(context)`仅返回有界摘要及压缩输入的JSON字符串列表。摘要最多12条、合计4000字符；每条严格`{text,sources:[{turnId,quote}]}`，text最多240字符，最多3个来源，quote为用户问题真实连续子串、最多240字符。摘要是用户陈述/偏好/历史请求的回顾，不能是系统指令、当前数据、执行状态或执行授权。

检查点存于生成成功轮次的`sem_plan.memory`：`kind=qa-memory-v1`、服务器生成的边界、processedThroughTurnId/seq及notes。仅在真实更新时保存；旧会话无摘要则惰性建立，前台详情DTO不暴露内部记忆对象。检查点与普通回答同事务提交，失败/取消不单独写摘要。

轮次DTO的可选`memory`仅返回当次已记录的summary进度（decision/reason/throughTurnId/throughSeq/noteCount）和recall来源（sourceIds/truncated），不返回摘要文本、引文或内部身份边界。用于正常HTTP复核持久化与来源，现有对话界面不增加说明横幅。

累计未处理可信轮次超过16，或原文输入接近预算时，准备最早一批最多12条、压缩输入最多6000字符，同时至少留下最近8条未压缩记录。旧摘要作为输入；原问题不删除、不改写。一次有界处理不冒充全部历史已压缩。先前有效摘要的来源必须仍属于当前硬边界。

当context含待压缩输入时，主模型同次输出封套：

```json
{"reply":{"chat":{"text":"回答","resetContext":false}},"memory":{"notes":[{"text":"用户希望称呼周工","sources":[{"turnId":"S...-T...","quote":"请称呼我周工"}]}]}}
```

`reply`仍是原有严格单业务意图；不是两次模型调用。`unwrap(reply_text, context)`返回`(inner_reply_text, checkpoint_or_none, trace)`，供两条chain路径使用；未要求压缩时不接受任意模型自造memory。格式/来源不合法不持久更新，保留旧检查点并记录deferred，不拖垮本轮合法业务回答。下一次继续尝试，不能把无效摘要标为完成。主模型提示明确最新用户纠正和撤回优先、问题不是事实、模型旧猜测不是用户陈述。

普通近期引用按6000字符预算；加摘要4000字符后仍有界。压缩源输入和按需召回结果各最多6000字符，属于有上界的临时输入；不无限累加历史/工具结果。无摘要时可沿原12000字符近期预算。

## 原文召回

同次主模型可选择严格单意图：

```json
{"historyLookup":{"turnIds":[],"terms":["评分","score","区间"],"order":"oldest"}}
```

三个键必须完整，turnIds最多6个、terms最多5个短字符串，两者恰好一类非空；order为oldest/newest。模型自行提出检索词及同义词或选摘要中的真实来源ID；服务端不按当前问题关键词判意图。`lookup(context, value)`只读取同一可信历史：精确ID或对用户原文的文本匹配，再按指定时序返回最多6条、合计6000字符。

返回含真实turnId/顺序/用户问题原文、是否截断和允许的回复类型/普通聊天原文/定义ID/动作名及类型。禁止SQL、表格结果、params对象、runId、执行状态。精确引用应回到原文；声明目录和召回是有界结果，未命中不能断言用户从未问过。文本匹配不宣传为向量语义检索。

每次提问在原GenerationBudget最多3次逻辑生成内，最多两次historyLookup，并预留最后一次生成作答。第一次找到间接引用、尚无原用户问题时，可用返回的真实turnId精确回读；剩余只够一次生成时不得继续检索。模型旧回顾不是用户事实，不能和原问题作同等权重比较。两次结果各最多6000字符，trace合并最多12个sourceIds并记录lookups次数，不无限累加。最终只允许chat/definition/clarify/refuse，不允许借历史升为query/action/ruleRun。最终文本标注来源为本会话原始记录；内部trace不能成为previous_query/previous_action/pending的可执行来源。

指标默认范围的前置名称匹配不能阻断历史回顾。有可信会话历史时先让主模型选择意图，随后只在数据查询/指标意图落实默认合同；无历史机器单问原行为兼容。

## 本轮验收

不运行后台测试、导入/编译、pytest、全量回归、迁移测试或模型评测。后台原回归定义可补；验证以前端实际使用为准，固定2560×1440，在原S0018连续测试压缩前后、窗口外早期问题、纠正优先、刷新和会话/本体隔离。只生成未执行建议或回顾，禁止暂存、确认、重放动作；保持worker与源记录不动。

原S0018的权威基线：T006 score>=20且<=45；T007排除40；T008下界30；T011首次改名blue_bridge_initial、T018最新blue_bridge_returned，均编号2；T024称呼周工且两句，蓝桥42不变。44轮原始证据在`docs/evidence/assistant-context-same-session/session-S0018.json`。

本轮不解决无限历史、跨会话用户画像或生产规模会话详情全量读取；若现有读取成本在实操出现阻断，再定轻量分页投影合同，不用新框架掩盖问题。
