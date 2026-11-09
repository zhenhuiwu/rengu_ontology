# 查询技能追加实测与修复

本轮对应“去测试”：通过独立 Chrome 的真实智能助手页面发送问题、续问及刷新，检查保存后的 HTTP 回答与合成数据的预期结果。不是只读源码，也没有运行后台测试。前一轮见[查询技能接入与验收](26-11-07-query-skills-verification.md)。

## 范围与结论

- 固定 2560×1440，正常 admin 登录；每个业务 HTTP 请求显式携带本体编号，没有使用预览身份或直连数据库。
- 使用已有空间10的三条 MySQL 镜像设备和空间13的四条原生 ES 文档，复用已发布关系、指标、知识和字典；本轮未改源数据、定义或权限。
- 累计27步业务问数场景、8项会话及布局检查通过。重复试跑不重复计数，失败原记录保留。汇总：[business-assertions.json](evidence/query-skills-followup/business-assertions.json)。
- 按批次发现问题后只复验受影响流程；27步是本轮累计证据，不表示每次改动后都重跑了全部场景。最后加载修复后复验了精确时间两步、布尔条件五步及会话恢复/输入/隔离流程。
- 发现并修复了字典限定遗漏、筛选声明与SQL不一致时可能错算、恢复时输入丢失、时间提示合同矛盾；多源未声明新过滤也增加了拒绝及受控修复保护。

## 实际发现的问题

### 1. 普通问法遗漏字典条件

输入“可用的验收高分设备有哪些？给我编号和分数”，原来返回设备2/40和设备3/45。“高分”正确使用了知识中的score≥40，但遗漏“可用”字典映射的status=ready；设备3实际是standby。

修复共享的本体上下文构建：提供限定到当前已发布对象属性、受控表列的字典证据，包括编码、标签、同义词、映射目标及状态，过滤不可读、未发布或无法唯一绑定的内容。技能明确多个显式限定应取交集，知识的“无隐含过滤”不能取消用户本轮明确给出的字典限定。没有新增按问题文字识别业务名的Python分支。

同一自然问法复验返回设备2/40；继续“排除可用的，其余条件不变”返回设备3/45；“这批有多少台”返回1；结束旧筛选后问已发布“验收设备数”返回确定性指标3，无时间限制。

失败：[plain-language-before-fix.json](evidence/query-skills-followup/plain-language-before-fix.json)。修复后：[plain-language-session.json](evidence/query-skills-followup/plain-language-session.json)。

### 2. 条件重写存在错算风险

静态交叉审查确认：模型生成的SQL和结构化values不一致时，直接以values覆盖可能把OR改成AND，或者丢失IN、排除项。现先验证可证明等价的完整约束，不能证明时进入既有内部修复，不静默改写。

还修复了复合NOT的一个确定风险：`NOT(score=10 AND score=40)`不能对简化后的值集合直接反转；复合NOT不能安全规范化时停止覆盖，保留原SQL并要求内部修复。简单NOT、NOT IN、NULL否定和普通AND/OR仍保留。

最终真实页面五步复验：

| 问题 | 结果 |
|---|---|
| score<20 或 score>42 | 设备1/10、3/45 |
| score属于10、40，排除10 | 设备2/40 |
| 取消排除，保留10、40范围 | 设备1/10、2/40 |
| score≥50 且 score≤45，接受空集 | 真实空结果 |
| 对“score同时等于10且等于40”整体取反 | 三台设备全部返回 |

证据：[boolean-postfix.json](evidence/query-skills-followup/boolean-postfix.json)。新增后台回归定义未执行；普通业务问法通过不等于故意构造的SQL/context不一致负例已全部现场触发。

多源续问新增同类保护：未经delta声明而增加或修改的源过滤、finish过滤不再被静默忽略。受控修复只可在尚无成功读取时补齐服务器报告的真实字段声明，不放开已经读取后的计划锁、来源、关系或latest。该拒绝/修复边界经过源码交叉复核，未伪称负例运行验证。

### 3. 恢复会话时吞掉刚输入的文字

实际刷新空间13的S0007后，输入框先可编辑，迟到的会话恢复随后清空了刚填的下一问，发送一直不可用。跨会话清理草稿本身是必要的，问题是恢复完成前输入框已经开放。

修复 `QaComposer.vue`：复用已有loading/creating、选中会话及详情匹配状态，在边界未就绪时同步禁用输入。未将sending加入禁用条件，等待模型时仍可写下一问；发送按钮继续阻止并行重复提交。

真实复验人为延迟**真正的会话GET请求**，未伪造响应：延迟期间输入禁用；放行原请求后可输入且保留。另延迟一次真正的提问POST，在等待期间填写下一问草稿，确认不能再次发送，原回答到达后草稿仍在。模型请求、回答及指标3均真实完成。

会话内存专项 `node scripts/check-qa-session-context.mjs` 唯一执行一次并通过。它补充实际SFC绑定和延迟promise边界；与上述浏览器实操分别记录，不互相冒充。

证据：[ui-boundaries.json](evidence/query-skills-followup/ui-boundaries.json)；失败时输入为空的记录为 `reload-send-state.json`。

### 4. 精确时间查询发生无必要澄清和额外模型修复

完整新问已明确北京时间16点至17点、起点包含终点不含、时间字段和输出，却返回“本次修改还未能明确”。原失败为S0007-T004，保留于[es-resume-hydration.json](evidence/query-skills-followup/es-resume-hydration.json)，该文件整批未通过，不能按成功报告。

定位发现提示合同矛盾：一处要求replace字段全部填values，另一处又要求时间窗字段填time；执行校验正确禁止同字段同时填写。增加不含SQL、提示词或值的校验原因日志后，复验捕获“同一时间字段不能同时设置时间窗和其他比较”，两步均发生内部修复。此日志证明后续复验的具体分支，不能倒推最早T004的全部模型输出。

修复提示和续问技能：values/time二选一；时间窗已表达上下界时不重复gte/lt；日期时间必须带明确偏移，优先用户指定时区。未放宽类型、权限或时间校验。

最终S0007-T007/T008：16:00≤observed_at<17:00只返回M1-OLD；只延长结束到18:00后返回M1-NEW、M1-OLD、M2。两轮均一次模型请求完成，页面端约3.9秒和3.1秒；这是这两个合成用例的实测，不是整体性能保证。

证据：[es-precise-time-recheck.json](evidence/query-skills-followup/es-precise-time-recheck.json)、[脱敏阶段耗时](evidence/query-skills-followup/time-contract-final-timing.json)。修复前仍需内部修复的成功样例保留于 `es-time-before-prompt-fix.json`。

## 其余业务覆盖

| 场景组 | 操作与核对 | 证据 |
|---|---|---|
| 单源连续9步 | 区间＋排除→只改下界→只取消排除→只改上界→取消区间→前2→降序→取消前N→刷新后只显示id；其余条件保留 | [range](evidence/query-skills-followup/single-source-range-session.json) |
| 多源连续3步 | 基础score区间、排除项、latest ES观测和left保留；只替换排除40为99，再只改下界45；无观测设备不丢失 | [multi](evidence/query-skills-followup/multi-es-range-time.json) |
| ES空集后续问 | 温度10..20排除20→下界20得到空集→刷新后只取消排除，返回温度20的M1-NEW和M2 | [ES原问](evidence/query-skills-followup/multi-es-range-time.json)、[恢复续问](evidence/query-skills-followup/es-resume-hydration.json)第一步 |
| 恢复及隔离 | 刷新恢复S0007-T008结果和纯ES技能清单；切换本体清空旧草稿；本体13读本体10的S0027返回404 | [边界](evidence/query-skills-followup/ui-boundaries.json) |
| 布局 | 2560×1440真实页面，scrollWidth=clientWidth=2560，无页面横向溢出 | 同上及截图 |

27步计数为单源9、布尔5、自然语义4、多源3、ES5、等待期间草稿保留的指标查询1；此前重复布尔试跑和时间修复试跑不重复计数。8项界面/边界检查为恢复前禁输入、恢复后保草稿、跨本体清草稿、越界会话404、等待时可输入不可二次发送、回答后草稿保留、恢复技能清单、2K无横向溢出。

![同会话布尔筛选、真实空集与重新查询指标](evidence/query-skills-followup/ui-boundaries-2560.jpg)

## 收尾状态与部署

最终HTTP核对前后端均200；空间10仍暂停worker，工作版仍v2026.11.16；MySQL完整镜像仍3条，ES原生仍4条；空间13治理配置仍为空、revision仍6。见[final-state.json](evidence/query-skills-followup/final-state.json)。没有启停业务worker、执行动作、写入源库、补造结果或清理现有记录。

本轮不新增数据库迁移。更新需部署Python、技能Markdown及前端改动，正常重启API并更新前端；无需重建已有本体。前后端继续运行，本轮独立测试浏览器收尾退出，不影响用户桌面。

## 未验证和已知边界

- 未运行后台测试、pytest、后台导入/编译检查、全量回归、集成/迁移测试；后台测试文件仅补回归定义。只执行一项受影响前端内存专项，没有重复构建或打包、提交、推送。
- 未重新联调达梦、生产外部系统、CDC写入或大规模并发。本轮关注查询技能、ES及多源读链路，不冒充整个产品验收。
- 复杂跨字段OR/NOT的部分修改无法证明可靠继承时仍会澄清或要求重新明确；不会为了给出结果而删条件。
- 模型可能同时漏写用户条件和声明；SQL/计划一致性只能拦不一致，不能证明所有自然语言问法都理解正确。实际本体业务定义及后续题例仍须持续维护。
