"""Validate a grounded action sequence with Unified Planning and existing ontology contracts."""

import asyncio
import json
from fractions import Fraction
from time import monotonic

from app.common.condition_values import number
from app.core.clock import now
from app.core.errors import AppError
from app.modules.semantics import contracts, engine


class Unverifiable(ValueError):
    pass


def issue(message, *, step=None, code="PLAN_UNVERIFIABLE"):
    return {"stepId": step, "code": code, "message": message}


def identity(scope, field):
    return scope["objectType"], str(scope["objectId"]), field


def check_dependencies(steps, models):
    ancestors, previous = {}, []
    for step in steps:
        ancestors[step["id"]] = set(step["dependsOn"])
        for dependency in step["dependsOn"]:
            ancestors[step["id"]].update(ancestors[dependency])
        model = models.get(step["id"])
        if model is None:
            continue
        reads = {identity(scope, field) for scope in model["readSet"] for field in scope["fields"]}
        writes = {identity(scope, field) for scope in model["writeSet"] for field in scope["fields"]}
        for before, old_reads, old_writes in previous:
            if ((writes & (old_reads | old_writes)) or (reads & old_writes)) and before not in ancestors[
                step["id"]
            ]:
                return issue(
                    "与先前步骤存在读写依赖，请明确依赖后重新规划",
                    step=step["id"],
                    code="PLAN_DEPENDENCY_MISSING",
                )
        previous.append((step["id"], reads, writes))
    return None


class StateModel:
    """Compile known typed fields to finite symbolic state, retaining explicit null flags."""

    def __init__(self, observations):
        from unified_planning.environment import Environment
        from unified_planning.model import Fluent, Problem

        self.env = Environment()
        self.em = self.env.expression_manager
        self.problem = Problem("ontology_goal", environment=self.env)
        self.fields, self.kinds, self.texts, self.exists, self.initial_values = {}, {}, {}, {}, {}
        self.text_values = {}
        self.known = {}
        self.null_known = {}
        for observation in observations:
            subject = observation["objectType"], observation["objectId"]
            if observation.get("hypotheticalCreation") and subject in self.exists:
                raise Unverifiable("临时对象身份与已有状态发生冲突")
            if subject not in self.exists:
                exists = Fluent(f"exists_{len(self.exists)}", self.env.type_manager.BoolType(), environment=self.env)
                self.exists[subject] = exists
                self.problem.add_fluent(exists)
                self.problem.set_initial_value(exists, not observation.get("hypotheticalCreation", False))
            for row in observation["rows"]:
                for field, kind in observation["fieldTypes"].items():
                    if field not in row:
                        raise Unverifiable("方案缺少真实字段值")
                    key = (observation["objectType"], observation["objectId"], field)
                    if key in self.fields:
                        if self.initial_values[key] != row[field] or type(self.initial_values[key]) is not type(row[field]):
                            raise Unverifiable("同一对象的多次读取状态不一致，请重新验证")
                        continue
                    if len(self.fields) >= 256:
                        raise Unverifiable("本次方案超过256个状态字段，请拆分目标")
                    kind = (
                        "number"
                        if kind in ("int", "integer", "decimal", "number", "float", "double")
                        else "boolean"
                        if kind in ("bool", "boolean")
                        else "string"
                        if kind in ("string", "enum", "text")
                        else None
                    )
                    if kind is None:
                        raise Unverifiable("该属性类型尚未映射为规划状态")
                    self.kinds[key] = kind
                    self.initial_values[key] = row[field]
                    types = self.env.type_manager
                    typename = (
                        types.RealType()
                        if kind == "number"
                        else types.BoolType()
                        if kind == "boolean"
                        else types.IntType()
                    )
                    fluent = Fluent(f"field_{len(self.fields)}", typename, environment=self.env)
                    null = Fluent(f"null_{len(self.fields)}", types.BoolType(), environment=self.env)
                    known = Fluent(f"known_{len(self.fields)}", types.BoolType(), environment=self.env)
                    null_known = Fluent(f"null_known_{len(self.fields)}", types.BoolType(), environment=self.env)
                    self.known[key] = known
                    self.null_known[key] = null_known
                    self.fields[key] = fluent, null
                    self.problem.add_fluent(fluent)
                    self.problem.add_fluent(null)
                    self.problem.add_fluent(known)
                    self.problem.add_fluent(null_known)
                    self.problem.set_initial_value(known, field not in observation.get("unknownFields", []))
                    self.problem.set_initial_value(null_known, field not in observation.get("unknownFields", []) or field in observation.get("nonNullFields", []))
                    value = row[field]
                    self.problem.set_initial_value(null, value is None and field not in observation.get("nonNullFields", []))
                    default = 0 if kind == "number" else False if kind == "boolean" else ""
                    self.problem.set_initial_value(
                        fluent, self.constant(key, default if value is None else value, observed=True)
                    )

    def constant(self, key, value, *, observed=False):
        kind = self.kinds[key]
        if kind == "number":
            return self.em.Real(Fraction(str(number(value, decimal_text=observed))))
        if kind == "boolean":
            if type(value) is not bool:
                raise Unverifiable("布尔状态与条件值类型不一致")
            return self.em.Bool(value)
        if not isinstance(value, str):
            raise Unverifiable("文本状态与条件值类型不一致")
        values = self.texts.setdefault(key, self.text_values)
        if value not in values:
            values[value] = len(values)
        return self.em.Int(values[value])

    def condition(self, node, subject):
        value, defined = self.predicate(node, subject)
        return self.em.And(value, defined)

    def logical(self, kind, children):
        true_values = [self.em.And(value, known) for value, known in children]
        false_values = [self.em.And(self.em.Not(value), known) for value, known in children]
        true_value = self.em.And(true_values) if kind == "all" else self.em.Or(true_values)
        false_value = self.em.Or(false_values) if kind == "all" else self.em.And(false_values)
        return true_value, self.em.Or(true_value, false_value)

    def filter_predicate(self, node, subject):
        if node["kind"] == "literal":
            return self.predicate(node, subject)
        if node["kind"] in ("all", "any"):
            children = [self.filter_predicate(child, subject) for child in node["children"]]
            return self.logical(node["kind"], children)
        value, _ = self.predicate(node, subject)
        key = identity(subject, node["field"])
        if node.get("op") in ("in", "notIn") and None in node.get("value", []):
            raise Unverifiable("含空值的成员筛选需要明确的空值条件")
        if node.get("op", "eq") not in ("isNull", "notNull") and node.get("value") is not None:
            value = self.em.And(self.em.Not(self.fields[key][1]), value)
        null_test = node.get("op") in ("isNull", "notNull") or node.get("op", "eq") in ("eq", "ne") and node.get("value") is None
        return value, self.null_known[key] if null_test else self.known[key]

    def predicate(self, node, subject):
        value, defined = self._predicate(node, subject)
        if node["kind"] == "field":
            null_test = node.get("op") in ("isNull", "notNull") or node.get("op", "eq") in ("eq", "ne") and node.get("value") is None
            flags = self.null_known if null_test else self.known
            defined = self.em.And(defined, flags[identity(subject, node["field"])])
        return value, defined

    def _predicate(self, node, subject):
        kind = node["kind"]
        if kind == "literal":
            return self.em.Bool(node["value"]), self.em.Bool(True)
        if kind == "grounded":
            value, defined = self.predicate(node["expression"], node["subject"])
            exists = self.exists.get((node["subject"]["objectType"], str(node["subject"]["objectId"])))
            return value, self.em.And(defined, exists) if exists is not None else self.em.Bool(False)
        if kind == "collection":
            values, matched, known = [], [], []
            for (object_type, object_id), exists in self.exists.items():
                if object_type != node["objectType"] or node.get("objectIds") and object_id not in node["objectIds"]:
                    continue
                subject = {"objectType": object_type, "objectId": object_id}
                base_value, base_known = self.filter_predicate(node["base"], subject)
                match_value, match_known = self.filter_predicate(node["match"], subject)
                base = self.em.And(exists, base_value, base_known)
                match = self.em.And(base, match_value, match_known)
                known.append(self.em.And(self.em.Implies(exists, base_known), self.em.Implies(base, match_known)))
                values.append(base)
                matched.append(match)
            from app.modules.semantics.finite_sets import compare_count
            value, defined = compare_count(self.em, values, matched, node)
            return value, self.em.And(defined, self.em.And(known))
        if kind == "relation":
            if not {"rootField", "targetField", "objectType"} <= node.keys():
                raise Unverifiable("关系前提需要在完整目标方案中取得有限对象范围后推演")
            root = identity(subject, node["rootField"])
            if root not in self.fields:
                raise Unverifiable("关系推演缺少起点关联键")
            root_field, root_null = self.fields[root]
            members, matched, known = [], [], [self.known[root]]
            for (code, object_id), exists in self.exists.items():
                if code != node["objectType"]:
                    continue
                target = (code, object_id, node["targetField"])
                if target not in self.fields or self.kinds[root] != self.kinds[target]:
                    raise Unverifiable("关系推演缺少同类型目标关联键")
                target_field, target_null = self.fields[target]
                equal = self.em.Iff(root_field, target_field) if self.kinds[root] == "boolean" else self.em.Equals(root_field, target_field)
                member = self.em.And(exists, self.known[root], self.known[target], self.em.Not(root_null), self.em.Not(target_null), equal)
                members.append(member)
                match_value, match_known = self.predicate(node["match"], {"objectType": code, "objectId": object_id})
                matched.append(self.em.And(member, match_value, match_known))
                known.append(self.em.And(self.em.Implies(exists, self.known[target]), self.em.Implies(member, match_known)))
            from app.modules.semantics.finite_sets import compare_count
            if node["measure"] == "exists":
                value = self.em.Or(matched)
                expected = node["expected"] if node["op"] == "eq" else not node["expected"]
                return value if expected else self.em.Not(value), self.em.And(known)
            value, defined = compare_count(self.em, members, matched, node)
            return value, self.em.And(defined, self.em.And(known))
        if kind in ("all", "any"):
            children = [self.predicate(child, subject) for child in node["children"]]
            return self.logical(kind, children)
        if kind == "not":
            value, defined = self.predicate(node["children"][0], subject)
            return self.em.Not(value), defined
        if kind != "field":
            raise Unverifiable("此条件需要实际计算或外部证据，无法进行静态状态推演")
        key = identity(subject, node["field"])
        if key not in self.fields:
            raise Unverifiable("缺少前提或目标所需的字段证据")
        fluent, null = self.fields[key]

        def equal(value):
            return (
                self.em.Iff(fluent, value) if self.kinds[key] == "boolean" else self.em.Equals(fluent, value)
            )

        op, value = node.get("op", "eq"), node.get("value")
        if op in ("gt", "gte", "lt", "lte", "between") and self.kinds[key] != "number":
            raise Unverifiable("大小比较只适用于已声明的数值字段")
        if op == "isNull" or op == "eq" and value is None:
            return null, self.em.Bool(True)
        if op == "notNull" or op == "ne" and value is None:
            return self.em.Not(null), self.em.Bool(True)
        if op in ("in", "notIn"):
            choices = [
                null if item is None else self.em.And(self.em.Not(null), equal(self.constant(key, item)))
                for item in value
            ]
            selected = self.em.Or(choices)
            return (selected if op == "in" else self.em.Not(selected)), self.em.Bool(True)
        expected = (
            [self.constant(key, item) for item in value] if op == "between" else self.constant(key, value)
        )
        comparison = {
            "eq": lambda: equal(expected),
            "ne": lambda: self.em.Not(equal(expected)),
            "gt": lambda: self.em.GT(fluent, expected),
            "gte": lambda: self.em.GE(fluent, expected),
            "lt": lambda: self.em.LT(fluent, expected),
            "lte": lambda: self.em.LE(fluent, expected),
            "between": lambda: self.em.And(self.em.GE(fluent, expected[0]), self.em.LE(fluent, expected[1])),
        }[op]()
        if op == "ne":
            return self.em.Or(null, comparison), self.em.Bool(True)
        if op == "eq":
            return self.em.And(self.em.Not(null), comparison), self.em.Bool(True)
        return comparison, self.em.Not(null)

    def assign(self, action, effect, condition=True):
        key = identity(effect, effect["field"])
        if key not in self.fields:
            raise Unverifiable("效果字段没有实际状态证据")
        fluent, null = self.fields[key]
        if effect.get("unknown"):
            action.add_effect(self.known[key], False, condition)
            action.add_effect(self.null_known[key], bool(effect.get("nonNull")), condition)
            if effect.get("nonNull"):
                action.add_effect(null, False, condition)
            return
        action.add_effect(self.known[key], True, condition)
        action.add_effect(self.null_known[key], True, condition)
        action.add_effect(null, effect["value"] is None, condition)
        if effect["value"] is not None:
            action.add_effect(fluent, self.constant(key, effect["value"]), condition)

    def create(self, action, creation):
        action.add_precondition(self.em.Not(self.exists[(creation["objectType"], creation["objectId"])]))
        action.add_effect(self.exists[(creation["objectType"], creation["objectId"])], True)
        for field, value in creation["values"].items():
            self.assign(action, {**creation, "field": field, "value": value,
                "unknown": field in creation.get("unknownFields", []), "nonNull": field in creation.get("nonNullFields", [])})


def validate_grounded(steps, models, observations, goal, *, scenarios=True):
    """No application service, database, model, or external operation is called here."""
    from unified_planning.engines import SequentialPlanValidator, UPSequentialSimulator
    from unified_planning.engines.results import ValidationResultStatus
    from unified_planning.model import InstantaneousAction
    from unified_planning.plans import ActionInstance, SequentialPlan
    from unified_planning.exceptions import UPException
    from app.modules.qa.goal_tools import READ_TOOLS

    if scenarios and (goal.get("holdSeconds") or any(model.get("simulation") for model in models.values())):
        from app.modules.semantics.scenario_validation import validate_scenarios
        return validate_scenarios(steps, models, observations, goal, validate_grounded)

    models = dict(models)
    for step in steps:
        if step["id"] not in models and step.get("tool") in READ_TOOLS - {"submit_function"}:
            models[step["id"]] = {
                "readSet": [],
                "writeSet": [],
                "preconditions": [],
                "effects": [],
                "lifecycle": [],
                "unmodelled": [],
                "coverage": "read_only",
            }

    conflict = check_dependencies(steps, models)
    if conflict:
        return {"status": "invalid", "issues": [conflict], "steps": []}
    try:
        creations = [c for model in models.values() for c in model.get("possibleCreations", model.get("creations", []))]
        virtual = [{"objectType": c["objectType"], "objectId": c["objectId"], "rows": [c["values"]],
                    "fieldTypes": c["fieldTypes"], "unknownFields": c.get("unknownFields", []),
                    "nonNullFields": c.get("nonNullFields", []), "hypotheticalCreation": True} for c in creations]
        state = StateModel([*observations, *virtual])
        actions, output, defined_steps = [], [], []
        for step in steps:
            model = models.get(step["id"])
            if model is None:
                raise Unverifiable("方案含有需要等待真实运行的步骤，当前只能验证已建模的字段动作")
            if model.get("invalid"):
                return {"status": "invalid", "issues": [{**row, "stepId": step["id"]} for row in model["invalid"]], "steps": output}
            if model.get("coverage") == "receipt_only":
                raise Unverifiable("该动作仅有运行回执，缺少可用于状态推演的声明效果")
            if model["unmodelled"]:
                return {
                    "status": "unverifiable",
                    "issues": [issue(item["reason"], step=step["id"]) for item in model["unmodelled"]],
                    "steps": output,
                }
            action = InstantaneousAction(step["id"], _env=state.env)
            for creation in model.get("creations", []):
                state.create(action, creation)
            defined = []
            for precondition in model["preconditions"]:
                action.add_precondition(state.condition(precondition["expression"], precondition))
                defined.append(state.predicate(precondition["expression"], precondition)[1])
            for lifecycle in model["lifecycle"]:
                key = identity(lifecycle, lifecycle["field"])
                target = next(e["value"] for e in model["effects"] if identity(e, e["field"]) == key)
                alternatives = [
                    state.condition(
                        {"kind": "field", "field": lifecycle["field"], "value": target}, lifecycle
                    )
                ]
                for transition in lifecycle["transitions"]:
                    branch = state.condition(
                        {"kind": "field", "field": lifecycle["field"], "value": transition["from"]}, lifecycle
                    )
                    if transition.get("guard"):
                        guard_defined = state.predicate(transition["guard"], lifecycle)[1]
                        defined.append(state.em.Implies(branch, guard_defined))
                        branch = state.em.And(branch, state.condition(transition["guard"], lifecycle))
                    alternatives.append(branch)
                    for effect in transition["effects"]:
                        state.assign(action, effect, branch)
                action.add_precondition(state.em.Or(alternatives))
            created = {(c["objectType"], c["objectId"]) for c in model.get("creations", [])}
            for effect in model["effects"]:
                if (effect["objectType"], effect["objectId"]) not in created:
                    state.assign(action, effect)
            state.problem.add_action(action)
            actions.append(ActionInstance(action))
            defined_steps.append(state.em.And(defined))
            output.append({"id": step["id"], "status": "modelled", "changes": model["effects"]})
        state.problem.add_goal(state.condition(goal["expression"], goal))
        plan = SequentialPlan(actions, environment=state.env)
        with SequentialPlanValidator() as validator:
            validated = validator.validate(state.problem, plan)
        if validated.status != ValidationResultStatus.VALID:
            with UPSequentialSimulator(state.problem) as simulator:
                current = simulator.get_initial_state()
                from unified_planning.model.walkers import StateEvaluator

                evaluator = StateEvaluator(state.problem)
                for instance, defined in zip(actions, defined_steps, strict=True):
                    if not evaluator.evaluate(defined, current).bool_constant_value():
                        return {
                            "status": "unverifiable",
                            "issues": [issue("该步骤前提包含无法比较的空值", step=instance.action.name)],
                            "steps": output,
                        }
                    current = simulator.apply(current, instance)
                    if current is None:
                        break
                if (
                    current is not None
                    and not evaluator.evaluate(
                        state.predicate(goal["expression"], goal)[1], current
                    ).bool_constant_value()
                ):
                    return {
                        "status": "unverifiable",
                        "issues": [issue("最终目标缺少可比较的实际字段值")],
                        "steps": output,
                    }
            action = getattr(validated, "inapplicable_action", None)
            return {
                "status": "invalid",
                "issues": [
                    issue(
                        "步骤前提或最终目标在该状态序列下不满足",
                        step=action.action.name if action else None,
                        code=str(getattr(validated, "reason", "PLAN_INVALID")),
                    )
                ],
                "steps": output,
                "predictedGoal": False,
            }
        with UPSequentialSimulator(state.problem) as simulator:
            current = simulator.get_initial_state()
            for item, model, instance in zip(output, (models[s["id"]] for s in steps), actions, strict=True):
                next_state = simulator.apply(current, instance)
                changes, seen = [], set()
                for scope in model["writeSet"]:
                    for field in scope["fields"]:
                        if field == "$exists":
                            continue
                        key = identity(scope, field)
                        if key in seen:
                            continue
                        seen.add(key)
                        fluent, null = state.fields[key]
                        before = current.get_value(fluent())
                        after = next_state.get_value(fluent())

                        def decode(value, snapshot, key=key, null=null):
                            if not snapshot.get_value(state.exists[key[:2]]()).bool_constant_value():
                                return None
                            if not snapshot.get_value(state.known[key]()).bool_constant_value():
                                return {"status": "unknown"}
                            if snapshot.get_value(null()).bool_constant_value():
                                return None
                            raw = value.constant_value()
                            if state.kinds[key] == "string":
                                return next(
                                    text for text, encoded in state.texts[key].items() if encoded == raw
                                )
                            return str(raw) if isinstance(raw, Fraction) else raw

                        changes.append(
                            {
                                **scope,
                                "field": field,
                                "before": decode(before, current),
                                "after": decode(after, next_state),
                            }
                        )
                item.update(status="blocked" if model.get("coverage") == "scenario_blocked" else "valid", changes=changes)
                if model.get("coverage") == "idempotent_replay":
                    item.update(status="replayed", replayOf=model.get("replayOf"))
                if model.get("creations"):
                    item["createdObjects"] = [{"objectType": c["objectType"], "planningId": c["objectId"], "hypothetical": True}
                                              for c in model["creations"]]
                current = next_state
        return {"status": "valid", "issues": [], "steps": output, "predictedGoal": True}
    except (ValueError, TypeError, KeyError, StopIteration) as error:
        return {"status": "unverifiable", "issues": [issue(str(error))], "steps": []}
    except UPException as error:
        return {"status": "unsupported", "issues": [issue(str(error))], "steps": []}


async def validate(session, user, task, proposal, *, reserve_read=None):
    from app.common.context import ViewContext
    from app.modules.action.checker import definition as action_definition
    from app.modules.qa import goal_reads, goal_runtime
    from app.modules.qa.goal_contracts import Acceptance, Plan
    from app.modules.qa.goal_tools import ActionCall, resource
    from app.modules.qa.goal_acceptance import fresh
    from app.modules.qa.readonly import shared_local_reads
    from app.modules.semantics.action_transition import extract_action
    from app.modules.semantics import office_transition

    proposal = Plan.model_validate(proposal).model_dump(mode="json", by_alias=True)
    config = task.context["goalRuntime"]
    base = {
        "engine": "unified-planning",
        "observedAt": now().isoformat(),
        "hypothetical": True,
        "goalRevision": task.goal_revision,
        "eventRevision": config.get("eventRevision", 0),
    }
    models, requests, metadata_versions, contract_versions, collection_observations = {}, {}, {}, [], []
    argument_preview = {}
    hold_seconds = 0

    def need(subject, names):
        key = subject["objectType"], str(subject["objectId"])
        requests.setdefault(key, set()).update(names)

    async def population(object_type, fields):
        from app.modules.qa import resource_catalog
        metadata = await resource_catalog.definition(session, user, "objects", object_type)
        if metadata.get("rowAccess") != "all":
            raise Unverifiable("完整集合推演需要当前身份具有该对象类型的完整可读范围")
        if reserve_read:
            await reserve_read()
        observed = await goal_reads.objects(session, user, {"objectType": object_type,
            "fields": sorted({metadata["primaryKey"], *fields}), "size": 65})
        if observed.get("nextPage") or len(observed["rows"]) > 64 or not fresh(observed,
            Acceptance(kind="object", object_type=object_type, object_id="range", field=metadata["primaryKey"]), now()):
            raise Unverifiable("关系推演需要完整、新鲜且不超过64个对象的明确目标范围")
        for row in observed["rows"]:
            collection_observations.append({**observed, "rows": [row], "objectId": str(row[observed["primaryKey"]])})
        return observed

    async def ground_tree(tree, subject, read_set=None):
        from app.modules.qa import resource_catalog
        from app.modules.semantics.finite_sets import filter_tree
        if tree["kind"] in ("all", "any", "not"):
            return {**tree, "children": [await ground_tree(c, subject, read_set) for c in tree["children"]]}
        if tree["kind"] == "metric":
            raise Unverifiable("指标的完整计算语义尚未映射为字段模型，需要实际计算证据")
        if tree["kind"] != "relation":
            return tree
        relation = await resource_catalog.definition(session, user, "relations", tree["relation"])
        if subject["objectType"] not in (relation["from"], relation["to"]):
            raise Unverifiable("关系条件与当前对象类型不相连")
        if tree.get("resourceVersion") and tree["resourceVersion"] != relation["resourceVersion"]:
            raise Unverifiable("关系定义已变化，请重新核对条件版本")
        forward = relation["from"] == subject["objectType"]
        target = relation["to"] if forward else relation["from"]
        left, right = (relation["fromProp"], relation["toProp"]) if forward else (relation["toProp"], relation["fromProp"])
        need(subject, {left})
        observed = await population(target, {right, *tree.get("match", {})})
        if read_set is not None:
            read_set.append({**subject, "fields": [left]})
            ids = [str(row[observed["primaryKey"]]) for row in observed["rows"]]
            ids += [c["objectId"] for model in models.values() for c in model.get("creations", []) if c["objectType"] == target]
            read_set.extend({"objectType": target, "objectId": object_id, "fields": [right, "$exists", *tree.get("match", {})]} for object_id in ids)
        return {"kind": "relation", "objectType": target, "rootField": left, "targetField": right,
                "match": filter_tree(tree.get("match", {})), "measure": tree["measure"], "op": tree["op"], "expected": tree["value"]}

    async def goal_condition(node):
        nonlocal hold_seconds
        kind = node["kind"]
        if kind == "sustained":
            hold_seconds = max(hold_seconds, node["durationSeconds"])
            return await goal_condition(node["children"][0])
        if kind in ("all", "any"):
            def contains_window(child):
                return child["kind"] == "sustained" or any(contains_window(c) for c in child.get("children", []))
            if kind == "any" and any(contains_window(c) for c in node["children"]):
                raise Unverifiable("择一的持续时间目标需要分别推演各个时间方案")
            children = [await goal_condition(c) for c in node["children"]]
            return {"kind": kind, "children": children}
        if kind == "collection":
            from app.modules.semantics.finite_sets import filter_tree
            from app.modules.semantics.service import validate_properties
            query = node.get("query", {})
            if set(query) - {"filters", "objectIds"}:
                raise Unverifiable("集合推演需要明确的对象编号或属性筛选范围")
            base_tree, match_tree = filter_tree(query.get("filters", {})), filter_tree(node.get("match", {}))
            from app.modules.qa import resource_catalog
            metadata = await resource_catalog.definition(session, user, "objects", node["objectType"])
            properties = {p["api"]: p for p in metadata["properties"]}
            for tree in (base_tree, match_tree):
                if tree["kind"] != "literal":
                    validate_properties(tree, properties)
            fields = {metadata["primaryKey"], *query.get("filters", {}), *node.get("match", {})}
            if reserve_read:
                await reserve_read()
            observed = await goal_reads.objects(session, user, {"objectType": node["objectType"],
                "objectIds": query.get("objectIds", []), "fields": sorted(fields), "size": 65})
            if observed.get("nextPage") or len(observed["rows"]) > 64 or not fresh(observed,
                Acceptance(kind="object", object_type=node["objectType"], object_id="range", field=metadata["primaryKey"],
                           freshness_seconds=node["freshnessSeconds"]), now()):
                raise Unverifiable("集合推演需要完整、新鲜且不超过64个对象的明确范围")
            for row in observed["rows"]:
                collection_observations.append({**observed, "rows": [row], "objectId": str(row[observed["primaryKey"]])})
            return {"kind": "collection", "objectType": node["objectType"], "objectIds": query.get("objectIds", []),
                    "base": base_tree, "match": match_tree, "measure": node["measure"], "op": node["op"], "expected": node.get("expected")}
        if kind == "office_ticket":
            return office_transition.acceptance(node)["expression"]
        if kind == "condition":
            from app.modules.semantics import service

            definition = await service.snapshot(session, user, node["conditionId"], node["conditionVersion"])
            contract_versions.append(
                {"kind": "conditions", "id": node["conditionId"], "version": node["conditionVersion"]}
            )
            tree = await contracts.resolve(
                session, node["conditionId"], node["conditionVersion"], definition["objectType"], user=user
            )
            subject = {"objectType": definition["objectType"], "objectId": node["objectId"]}
            if node.get("expected") is False:
                tree = {"kind": "not", "children": [tree]}
            if node.get("op") == "ne":
                tree = {"kind": "not", "children": [tree]}
        elif kind == "object":
            subject = {"objectType": node["objectType"], "objectId": node["objectId"]}
            tree = {
                "kind": "field",
                "field": node["field"],
                "op": node.get("op", "eq"),
                "value": node.get("expected"),
            }
        elif kind == "connector":
            raise Unverifiable("外部连接器实时状态需在执行后通过只读连接器实测核验，当前静态模型无法预演")
        elif kind == "function":
            raise Unverifiable("纯计算函数实时验收需在执行后实测核验，当前静态模型无法预演")
        elif kind == "trigger":
            raise Unverifiable("持续监测触发器状态需在保存后实时核验，当前静态模型无法预演")
        else:
            raise Unverifiable("目标需要实际指标、集合、持续观测或人员反馈，当前模型无法静态证明")
        need(subject, engine.fields(tree))
        tree = await ground_tree(tree, subject)
        return {"kind": "grounded", "subject": subject, "expression": tree}

    previous_budget = session.info.get("plan_preview_budget")
    session.info["plan_preview_budget"] = {"calls": 0, "deadline": monotonic() + 10}
    try:
        async with shared_local_reads(session):
            from app.modules.semantics import function_preview
            resolved_steps, predicted_results = [], {}
            for step in proposal["steps"]:
                arguments = await function_preview.arguments(session, task, step["arguments"], predicted_results)
                resolved_steps.append({**step, "arguments": arguments})
                if step["tool"] == "invoke_function":
                    from app.modules.qa.goal_tools import ResourceCall
                    call = ResourceCall.model_validate(arguments)
                    await resource(session, user, "functions", call.id, call.version)
                    source = {"function": call.id, "version": call.version,
                              "inputs": {key: {"value": item} for key, item in call.input.items()}}
                    if isinstance(step.get("arguments"), dict) and "evidence" in step["arguments"]:
                        source["evidence"] = step["arguments"]["evidence"]
                    value = await function_preview.source_value(session, user, source, {}, contract_versions)
                    predicted_results[step["id"]] = {"output": value, "ok": True, "functionId": call.id, "version": call.version}
            proposal["steps"] = resolved_steps
            argument_preview = {step["id"]: step["arguments"] for step in resolved_steps}
            if len(json.dumps(argument_preview, ensure_ascii=False, default=str).encode("utf-8")) > 256000:
                argument_preview = {}
                raise Unverifiable("参数预演超过256KB，请先分阶段取得计算证据")

            def office_assets(node):
                found = set(node.get("assetIds", [])) if node["kind"] == "office_ticket" else set()
                for child in node.get("children", []):
                    found.update(office_assets(child))
                return found

            for step in resolved_steps:
                if step["tool"] == "office_operation":
                    await goal_runtime.authorize_write(
                        session, user, task, step["tool"], step["arguments"], preview=True
                    )
            office = await office_transition.build(
                session,
                user,
                task,
                resolved_steps,
                asset_ids=office_assets(proposal["acceptance"]),
                reserve_read=reserve_read,
            )
            if office["issues"]:
                return {**base, "status": "invalid", "issues": office["issues"], "steps": []}
            models.update(office["models"])
            goal = await goal_condition(proposal["acceptance"])
            operation_steps = {}
            for step in proposal["steps"]:
                arguments = await goal_runtime.resolve_arguments(session, task, step["arguments"])
                if step["tool"] == "start_automation":
                    from app.modules.semantics.workflow_time import load_envelope

                    try:
                        envelope = await load_envelope(session, user, arguments)
                    except AppError as error:
                        if error.status_code in (401, 403):
                            raise
                        envelope = {"bounded": False, "reason": error.message, "risks": []}
                    except (ValueError, TypeError, KeyError) as error:
                        envelope = {"bounded": False, "reason": str(error) or "流程耗时无法确定", "risks": []}
                    if envelope.get("bounded"):
                        reason = "流程内部写入未逐项展开为字段效果，完成时间来自已发布耗时合同"
                    else:
                        reason = envelope.get("reason") or "流程耗时无法确定"
                    risks = [{"reason": item} for item in envelope.get("risks") or []]
                    workflow = {
                        "readSet": [], "writeSet": [], "effects": [], "creations": [],
                        "preconditions": [], "lifecycle": [], "coverage": "workflow_time",
                        "unmodelled": [{"reason": reason}, *risks],
                    }
                    if envelope.get("bounded"):
                        workflow["simulation"] = {
                            "minDurationSeconds": envelope["minDurationSeconds"],
                            "maxDurationSeconds": envelope["maxDurationSeconds"],
                        }
                    models[step["id"]] = workflow
                    continue
                if step["tool"] != "execute_action":
                    continue
                await goal_runtime.authorize_write(session, user, task, step["tool"], arguments, preview=True)
                call = ActionCall.model_validate(arguments)
                metadata_versions[call.id] = (
                    await resource(session, user, "actions", call.id, call.version)
                )["resourceVersion"]
                key = goal_runtime.operation_key(task, step["tool"], arguments)
                prior = await goal_runtime.completed_operation(session, task, key)
                if key in operation_steps or prior is not None:
                    models[step["id"]] = {
                        "readSet": [], "writeSet": [], "effects": [], "creations": [], "preconditions": [], "lifecycle": [],
                        "coverage": "idempotent_replay", "replayOf": operation_steps.get(key, prior.kind if prior else None),
                        "unmodelled": [] if prior is None or prior.result.get("status") == "succeeded" else [{"reason": "同键原运行没有成功终态，需要核对原回执"}],
                    }
                    continue
                operation_steps[key] = step["id"]
                action = await action_definition(session, call.id, ViewContext(), "published", None)
                model = await extract_action(session, user, action, call, planning=True, step_id=step["id"], reserve_read=reserve_read)
                call = call.model_copy(update={"params": model["resolvedParams"]})
                contract_versions.extend(model["functionVersions"])
                contract_versions.append({"kind": "actions", "id": call.id, "version": call.version})
                contract_versions.extend(
                    {"kind": "conditions", "id": p["id"], "version": p["version"]}
                    for p in model["preconditions"]
                )
                contract_versions.extend(
                    {"kind": "lifecycles", "id": p["objectType"], "version": p["version"]}
                    for p in model["lifecycle"]
                )
                from app.modules.action.checker import literal_enum_choices, param_valid

                parameters = {p["api"]: p for p in action.get("params", [])}
                if set(call.params) - parameters.keys():
                    return {
                        **base,
                        "status": "invalid",
                        "issues": [
                            issue("动作含有未声明参数", step=step["id"], code="PLAN_ARGUMENTS_INVALID")
                        ],
                        "steps": [],
                    }
                for name, parameter in parameters.items():
                    if name not in call.params:
                        if parameter.get("required"):
                            return {
                                **base,
                                "status": "invalid",
                                "issues": [
                                    issue("动作缺少必填参数", step=step["id"], code="PLAN_ARGUMENTS_INVALID")
                                ],
                                "steps": [],
                            }
                        continue
                    if not param_valid(parameter["type"], call.params[name]):
                        return {
                            **base,
                            "status": "invalid",
                            "issues": [
                                issue(
                                    "动作参数类型不符合发布合同",
                                    step=step["id"],
                                    code="PLAN_ARGUMENTS_INVALID",
                                )
                            ],
                            "steps": [],
                        }
                    rule = parameter.get("rule")
                    if rule not in (None, "", "—"):
                        choices = (
                            literal_enum_choices(rule) if parameter["type"] in ("枚举", "枚举列表") else None
                        )
                        values = call.params[name] if parameter["type"] == "枚举列表" else [call.params[name]]
                        if choices is not None and any(value not in choices for value in values):
                            return {
                                **base,
                                "status": "invalid",
                                "issues": [
                                    issue(
                                        "动作参数不在已发布枚举范围内",
                                        step=step["id"],
                                        code="PLAN_ARGUMENTS_INVALID",
                                    )
                                ],
                                "steps": [],
                            }
                        if choices is None:
                            model["unmodelled"].append({"reason": "参数附加校验须由实际提交检查器核验"})
                models[step["id"]] = model
                for scope in model["readSet"]:
                    need(scope, scope["fields"])
                for scope in model["writeSet"]:
                    creation = next((c for c in model.get("creations", []) if c["objectType"] == scope["objectType"] and c["objectId"] == scope["objectId"]), None)
                    if creation is not None and not creation.get("templateId"):
                        continue
                    scope_id = creation["templateId"] if creation else scope["objectId"]
                    if not any(
                        s["objectType"] == scope["objectType"] and scope_id in s["objectIds"]
                        for s in config["scope"]
                    ):
                        return {
                            **base,
                            "status": "invalid",
                            "issues": [
                                issue(
                                    "动作效果超出目标已选择的对象范围",
                                    step=step["id"],
                                    code="GOAL_WRITE_SCOPE",
                                )
                            ],
                            "steps": [],
                        }
            for model in models.values():
                for precondition in model["preconditions"]:
                    precondition["expression"] = await ground_tree(precondition["expression"], precondition, model["readSet"])
                for lifecycle in model["lifecycle"]:
                    for transition in lifecycle["transitions"]:
                        if transition.get("guard"):
                            transition["guard"] = await ground_tree(transition["guard"], lifecycle, model["readSet"])
                for creation in model.get("creations", []):
                    model["writeSet"].append({"objectType": creation["objectType"], "objectId": creation["objectId"],
                                              "fields": ["$exists", *creation["values"]]})
            observations = [*office["observations"], *collection_observations]
            for (object_type, object_id), names in requests.items():
                if len(requests) > 64 or len(names) > 64:
                    raise Unverifiable("方案状态读取超过64个对象或单对象64字段")
                if reserve_read:
                    await reserve_read()
                observed = await goal_reads.objects(
                    session,
                    user,
                    {"objectType": object_type, "objectIds": [object_id], "fields": sorted(names), "size": 1},
                )
                spec = Acceptance(
                    kind="object", object_type=object_type, object_id=object_id, field=next(iter(names))
                )
                if len(observed["rows"]) != 1 or not fresh(observed, spec, now()):
                    raise Unverifiable("缺少完整、新鲜、唯一的对象状态证据")
                observations.append({**observed, "objectId": object_id})
            for code, version in metadata_versions.items():
                if (await resource(session, user, "actions", code))["resourceVersion"] != version:
                    raise Unverifiable("读取期间动作定义发生变化，请重新验证")
        if len({(o["objectType"], o["objectId"]) for o in observations}) > 64:
            raise Unverifiable("方案的完整状态范围超过64个对象")
        evidence = [
            {
                key: value
                for key, value in observation.items()
                if key
                in ("objectType", "objectId", "rows", "fieldTypes", "sources", "complete", "observedAt")
            }
            for observation in observations
        ]
        if len(json.dumps(evidence, ensure_ascii=False, default=str).encode("utf-8")) > 256000:
            raise Unverifiable("状态证据超过256KB，请减少本次方案的字段或对象范围")
        goal_spec = {
            "kind": "goal",
            "expression": goal,
            "holdSeconds": hold_seconds,
            "planningStart": base["observedAt"],
            "deadline": config.get("deadline"),
        }
        is_fast_instantaneous = (
            not hold_seconds
            and not any(m.get("simulation") for m in models.values())
            and len(proposal["steps"]) <= 12
            and len(observations) <= 32
        )
        if is_fast_instantaneous:
            # Fast in-process symbolic state verifier (<5ms; avoids Windows spawn IPC cold-start)
            base["engine"] = "fast-symbolic-inproc"
            result = validate_grounded(proposal["steps"], models, observations, goal_spec)
        else:
            from app.modules.semantics.bounded_process import run_bounded

            result = await run_bounded(
                validate_grounded, (proposal["steps"], models, observations, goal_spec), 15
            )
        if len(json.dumps({"result": result, "argumentPreview": argument_preview}, ensure_ascii=False, default=str).encode("utf-8")) > 512000:
            raise Unverifiable("情景结果超过512KB，请缩小本次推演范围")
        return {
            **base,
            **result,
            "definitionVersions": metadata_versions,
            "contracts": contract_versions,
            "evidence": evidence,
            "argumentPreview": argument_preview,
        }
    except (Unverifiable, ValueError, AppError) as error:
        if isinstance(error, AppError) and (error.status_code in (401, 403) or error.code in (
            "QA_TASK_BUDGET_EXHAUSTED", "QA_TASK_LEASE_LOST", "QA_GOAL_RATE_LIMITED", "QA_GOAL_WINDOW_TOO_LARGE",
        )):
            raise
        return {**base, "status": "unverifiable", "issues": [issue(getattr(error, "message", str(error)))], "steps": [], "argumentPreview": argument_preview}
    except TimeoutError:
        return {
            **base,
            "status": "timeout",
            "issues": [issue("方案验证超过15秒，请缩小对象和步骤范围")],
            "steps": [],
        }
    finally:
        if previous_budget is None:
            session.info.pop("plan_preview_budget", None)
        else:
            session.info["plan_preview_budget"] = previous_budget
