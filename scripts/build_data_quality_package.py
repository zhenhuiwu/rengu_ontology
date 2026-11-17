"""Build an incremental definition package; does not access any runtime database."""

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.modules.delivery.contracts import digest  # noqa: E402
from app.modules.delivery.service import validate_manifest  # noqa: E402
from app.modules.dynamic.rule_editor import compile_conditions  # noqa: E402
from app.modules.functions.runtime import run  # noqa: E402


def build():
    nodes = {}

    def add(target, code, draft, dependencies=()):
        key = f"{target}/{code}"
        nodes[key] = {
            "target": target,
            "id": code,
            "version": "v1",
            "draft": draft,
            "dependsOn": list(dependencies),
            "requirements": [],
        }

    # Existing IDs were observed in the authorized 1030 definition inventory.
    for code, name in [("PltPlatform", "平台实例"), ("EqpEquipment", "装备类型")]:
        add("object", code, {"name": name, "api": code})

    functions = [
        (
            "dq_is_missing_text",
            "文本空值判定",
            "value: str | None",
            "bool",
            "return value == None",
            {"value": None},
            True,
            "仅判断null，不把空字符串或空白误算为空值。",
        ),
        (
            "dq_is_empty_text",
            "空字符串判定",
            "value: str | None",
            "bool",
            'return value == ""',
            {"value": ""},
            True,
            "仅判断空字符串；null单独由空值规则判断。",
        ),
        (
            "dq_percentage_valid",
            "百分比取值校验",
            "value: float | None",
            "bool",
            "return value != None and 0 <= value <= 100",
            {"value": 101},
            False,
            "校验数值是否非空且在0至100范围内；不将字符串自动转换为数值。",
        ),
        (
            "dq_nonnegative",
            "非负数值校验",
            "value: float | None",
            "bool",
            "return value != None and value >= 0",
            {"value": -1},
            False,
            "校验计数或度量值是否非空且非负，不推断任何业务健康状态。",
        ),
        (
            "dq_within_range",
            "通用数值区间校验",
            "value: float | None, minimum: float, maximum: float",
            "bool",
            "return value != None and minimum <= maximum and minimum <= value <= maximum",
            {"value": 12, "minimum": 0, "maximum": 10},
            False,
            "按调用方明确提供的上下界校验；上下界颠倒或缺值返回false。",
        ),
        (
            "dq_count_balance",
            "记录分类数量一致性",
            "total: int, valid: int, invalid: int",
            "bool",
            "return total >= 0 and valid >= 0 and invalid >= 0 and valid + invalid == total",
            {"total": 10, "valid": 8, "invalid": 2},
            True,
            "检查有效、无效记录数是否非负且与总记录数相等；不将分类统计猜测为真实数据。",
        ),
        (
            "dq_completeness",
            "有效记录完整率",
            "total: int, valid: int",
            "float | None",
            "if total <= 0 or valid < 0 or valid > total:\n        return None\n"
            "    return valid * 100.0 / total",
            {"total": 200, "valid": 190},
            95,
            "根据明确输入的总数与有效数计算百分比；无记录或计数不合法返回null，不以零冒充。",
        ),
    ]
    for name, title, args, result, body, sample, expected, desc in functions:
        code = f"def {name}({args}) -> {result}:\n    {body}\n"
        assert run(code, name, sample, 5, strict_types=True) == expected
        node_id = {"dq_is_missing_text": "DQ-IS-MISSING-TEXT", "dq_is_empty_text": "DQ-IS-EMPTY-TEXT"}.get(
            name, name
        )
        add(
            "function",
            node_id,
            {
                "name": name,
                "title": "数据质量：" + title,
                "desc": desc,
                "timeoutS": 5,
                "runtimeMode": "local",
                "code": code,
                "sampleIn": sample,
                "sampleOut": expected,
                "outputDescription": desc,
            },
        )

    metrics = [
        ("dq_platform_rows", "平台记录数", "COUNT(PltPlatform)", "", "PltPlatform"),
        ("dq_equipment_rows", "装备字典记录数", "COUNT(EqpEquipment)", "", "EqpEquipment"),
        (
            "dq_platform_equipment_null",
            "平台缺失装备编码数",
            "COUNT(PltPlatform)",
            "PltPlatform.equip_id IS NULL",
            "PltPlatform",
        ),
        (
            "dq_platform_equipment_empty",
            "平台空字符串装备编码数",
            "COUNT(PltPlatform)",
            "PltPlatform.equip_id = ''",
            "PltPlatform",
        ),
        (
            "dq_equipment_code_null",
            "装备字典缺失编码数",
            "COUNT(EqpEquipment)",
            "EqpEquipment.equip_id IS NULL",
            "EqpEquipment",
        ),
        (
            "dq_equipment_code_empty",
            "装备字典空字符串编码数",
            "COUNT(EqpEquipment)",
            "EqpEquipment.equip_id = ''",
            "EqpEquipment",
        ),
        (
            "dq_platform_key_null",
            "平台缺失主键数",
            "COUNT(PltPlatform)",
            "PltPlatform.platform_id IS NULL",
            "PltPlatform",
        ),
    ]
    for code, title, formula, condition, obj in metrics:
        add(
            "metric",
            code,
            {
                "name": "数据质量：" + title,
                "api": code,
                "group": "数据质量",
                "owner": "admin",
                "unit": "条",
                "formula": formula,
                "defaultFilter": condition,
                "desc": "按当前授权可读对象统计。null与空字符串分别统计；"
                "不等同引用悬空、实时健康或业务故障。",
                "timeField": "",
                "dims": [],
            },
            [f"object/{obj}"],
        )

    rules = [
        ("dq_platform_equipment_missing", "平台装备编码缺失", "PltPlatform", "equip_id", "None", "空值"),
        (
            "dq_platform_equipment_blank",
            "平台装备编码为空字符串",
            "PltPlatform",
            "equip_id",
            "''",
            "空字符串",
        ),
        ("dq_platform_key_missing", "平台主键缺失", "PltPlatform", "platform_id", "None", "空值"),
        ("dq_platform_key_blank", "平台主键为空字符串", "PltPlatform", "platform_id", "''", "空字符串"),
        ("dq_equipment_key_missing", "装备字典编码缺失", "EqpEquipment", "equip_id", "None", "空值"),
        ("dq_equipment_key_blank", "装备字典编码为空字符串", "EqpEquipment", "equip_id", "''", "空字符串"),
    ]
    for code, title, obj, field, literal, label in rules:
        helper = "DQ-IS-MISSING-TEXT" if literal == "None" else "DQ-IS-EMPTY-TEXT"
        left = f"rule_fn('{helper}', 'v1', {obj}.{field})"
        add(
            "rule",
            code,
            {
                "name": "数据质量：" + title,
                "objKind": obj,
                "level": "中",
                "desc": f"核对可见对象字段{field}是否为{label}，命中时生成数据质量告警，不修改源记录。",
                "condition": f"{left} == True",
                "conds": [{"field": f"{obj}.{field}", "op": "=", "value": "true", "expression": left}],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "1 小时",
                "trigger": {
                    "kind": "定时",
                    "enabled": True,
                    "cron": "0 9 * * *",
                    "timezone": "Asia/Shanghai",
                    "catchupMinutes": 0,
                    "text": "每日09:00进行数据质量检查；也可人工确认立即运行",
                },
                "autoStage": {
                    "enabled": False,
                    "actionTypeId": "",
                    "mapping": [],
                    "confirmer": None,
                    "executionMode": "confirm",
                },
            },
            [f"object/{obj}", f"function/{helper}"],
        )
        draft = nodes[f"rule/{code}"]["draft"]
        assert ast.dump(
            ast.parse(compile_conditions(draft["conds"], draft["logic"]), mode="eval")
        ) == ast.dump(ast.parse(draft["condition"], mode="eval"))

    manifest = {
        "format": "rengu.definition-package.v1",
        "name": "1030数据质量能力增量包",
        "roots": [key for key in nodes if not key.startswith("object/")],
        "nodes": nodes,
    }
    manifest["digest"] = digest(manifest)
    validate_manifest(manifest)
    output = ROOT / "docs" / "1030-data-quality-package.json"
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    rules_only = {
        **manifest,
        "name": "1030数据质量规则补全包",
        "roots": [key for key in nodes if key.startswith("rule/")],
        "nodes": {
            key: value
            for key, value in nodes.items()
            if value["target"] in {"object", "rule"}
            or key in {"function/DQ-IS-MISSING-TEXT", "function/DQ-IS-EMPTY-TEXT"}
        },
    }
    rules_only.pop("digest")
    rules_only["digest"] = digest(rules_only)
    validate_manifest(rules_only)
    (ROOT / "docs" / "1030-data-quality-rules-package.json").write_text(
        json.dumps(rules_only, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"Validated package: {len(nodes)} nodes; 7 functions, 7 metrics, 6 rules, 2 existing objects to reuse"
    )


if __name__ == "__main__":
    build()
