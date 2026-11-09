# Elasticsearch 原生只读查询

适用：目录标为 Elasticsearch 的单对象 query.sql。它由服务器转换为原生读取，不表示 ES 能执行任意 PostgreSQL SQL；queryPlan 的 read 禁止聚合和表达式投影。

1. 只用当前授权索引对象和真实列，先确定明细或聚合。支持范围内可用标量比较、IN、BETWEEN、LIKE/ILIKE、IS NULL/IS NOT NULL，以及 COUNT、单字段 COUNT DISTINCT、SUM/AVG/MIN/MAX、分组和排序。分组内精确 COUNT DISTINCT 不支持；按聚合值排序仅接受实现支持的单标量分组和有界窗口。
2. 保留 SQL 空值语义：NULL 不等于空串、零或 false；COUNT(列) 排 NULL，不能把 COUNT(NULL) 当 COUNT(*)。不将 IS TRUE/IS FALSE 当作已支持语法。明确保留主次排序和 NULLS FIRST/LAST，不默加排空条件。
3. 自然日/月按用户明确时区分桶；使用 DATE_TRUNC、AT TIME ZONE 和外层 CAST AS DATE，SELECT 与 GROUP BY 同一表达式。UTC 与 Asia/Shanghai 不能混换；日期标签按 date 输出，避免展示时再次移日。不用 TO_CHAR、EXTRACT 或任意格式化函数替代。
4. 列 CAST 后做 LIKE 仅允许原文本列转 TEXT 或无长度 VARCHAR；长度截断、数值转文本及其他转换须拒绝。常量 CAST 也只使用已证明无损的受支持转换，不借 CAST 改字段授权或猜值。

拒绝条件：JOIN、窗口、任意函数、无精确标量映射或多值数组参与标量运算、无法保证精确分页/聚合时，不改写成近似答案。_id 仅用于文档身份及支持的读取/计数，不拿来分组、排序或任意范围比较。复杂字段可按授权读取原值；授权网关与原生完整性检查仍须通过。
