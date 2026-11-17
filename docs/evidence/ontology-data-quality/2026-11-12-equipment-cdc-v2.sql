-- DM disql 安装参考脚本：请先核对源表及专用捕获资源。
-- DDL 可隐式提交，触发器体为完整语句，不可按分号拆分。
-- DBA 执行后仍需在界面确认安装，由 API 校验资源并记录事务栅栏。
CREATE TABLE "smrw"."RGCDC_M_64091439b18d406f999f8261a7c8ff42" AS SELECT
CAST('64091439b18d406f999f8261a7c8ff42' AS VARCHAR(32)) AS "generation",
CAST('0890caceb5fefd5a6ae3a1dd5cc68c4c5e639f581ac0c85aad74fc9d40e47427' AS VARCHAR(64)) AS "config_hash"
FROM DUAL;

CREATE TABLE "smrw"."RGCDC_J_64091439b18d406f999f8261a7c8ff42" (
"event_id" BIGINT IDENTITY(1,1) PRIMARY KEY,
"generation" VARCHAR(32) DEFAULT '64091439b18d406f999f8261a7c8ff42' NOT NULL,
"operation" CHAR(1) NOT NULL,
"old_key" VARCHAR(32 CHAR), "new_key" VARCHAR(32 CHAR),
"captured_at" TIMESTAMP(6) NOT NULL,
"before_0" VARCHAR(32 CHAR),
"after_0" VARCHAR(32 CHAR),
"before_1" DOUBLE,
"after_1" DOUBLE,
"before_2" DOUBLE,
"after_2" DOUBLE,
"before_3" DOUBLE,
"after_3" DOUBLE,
"before_4" VARCHAR(32 CHAR),
"after_4" VARCHAR(32 CHAR),
"before_5" VARCHAR(100 CHAR),
"after_5" VARCHAR(100 CHAR),
"before_6" DOUBLE,
"after_6" DOUBLE,
"before_7" VARCHAR(500 CHAR),
"after_7" VARCHAR(500 CHAR),
"before_8" DOUBLE,
"after_8" DOUBLE,
"before_9" VARCHAR(500 CHAR),
"after_9" VARCHAR(500 CHAR),
"before_10" DOUBLE,
"after_10" DOUBLE);

CREATE TRIGGER "smrw"."RGCDC_T_64091439b18d406f999f8261a7c8ff42" AFTER INSERT OR UPDATE OR DELETE ON "smrw"."eqp_equipment" FOR EACH ROW
BEGIN
IF INSERTING THEN
INSERT INTO "smrw"."RGCDC_J_64091439b18d406f999f8261a7c8ff42" ("generation", "operation", "captured_at", "new_key", "after_0", "after_1", "after_2", "after_3", "after_4", "after_5", "after_6", "after_7", "after_8", "after_9", "after_10") VALUES ('64091439b18d406f999f8261a7c8ff42', 'I', SYS_EXTRACT_UTC(CURRENT_TIMESTAMP), :NEW."equip_id", :NEW."category", :NEW."depth_m", :NEW."detect_radius_km", :NEW."endurance_h", :NEW."equip_id", :NEW."equip_name", :NEW."false_alarm_rate", :NEW."payload_desc", :NEW."position_accuracy_pct", :NEW."remark", :NEW."speed_kn");
ELSIF DELETING THEN
INSERT INTO "smrw"."RGCDC_J_64091439b18d406f999f8261a7c8ff42" ("generation", "operation", "captured_at", "old_key", "before_0", "before_1", "before_2", "before_3", "before_4", "before_5", "before_6", "before_7", "before_8", "before_9", "before_10") VALUES ('64091439b18d406f999f8261a7c8ff42', 'D', SYS_EXTRACT_UTC(CURRENT_TIMESTAMP), :OLD."equip_id", :OLD."category", :OLD."depth_m", :OLD."detect_radius_km", :OLD."endurance_h", :OLD."equip_id", :OLD."equip_name", :OLD."false_alarm_rate", :OLD."payload_desc", :OLD."position_accuracy_pct", :OLD."remark", :OLD."speed_kn");
ELSE
INSERT INTO "smrw"."RGCDC_J_64091439b18d406f999f8261a7c8ff42" ("generation", "operation", "captured_at", "old_key", "new_key", "before_0", "before_1", "before_2", "before_3", "before_4", "before_5", "before_6", "before_7", "before_8", "before_9", "before_10", "after_0", "after_1", "after_2", "after_3", "after_4", "after_5", "after_6", "after_7", "after_8", "after_9", "after_10") VALUES ('64091439b18d406f999f8261a7c8ff42', 'U', SYS_EXTRACT_UTC(CURRENT_TIMESTAMP), :OLD."equip_id", :NEW."equip_id", :OLD."category", :OLD."depth_m", :OLD."detect_radius_km", :OLD."endurance_h", :OLD."equip_id", :OLD."equip_name", :OLD."false_alarm_rate", :OLD."payload_desc", :OLD."position_accuracy_pct", :OLD."remark", :OLD."speed_kn", :NEW."category", :NEW."depth_m", :NEW."detect_radius_km", :NEW."endurance_h", :NEW."equip_id", :NEW."equip_name", :NEW."false_alarm_rate", :NEW."payload_desc", :NEW."position_accuracy_pct", :NEW."remark", :NEW."speed_kn");
END IF;
END;
/

COMMIT;

-- 以下是独立事务栅栏，不属于 DDL。请在关闭自动提交的事务会话中执行。
-- NOWAIT 请求源表排他锁；存在未结束事务或缺少 LOCK 权限时失败。
-- 如取锁失败，请停止执行并处理后重试同一安装计划，不可跳过栅栏启用基线。
-- 成功取锁后 COMMIT 立即释放锁，不在持锁期间进行初始扫描。
LOCK TABLE "smrw"."eqp_equipment" IN EXCLUSIVE MODE NOWAIT;
COMMIT;
