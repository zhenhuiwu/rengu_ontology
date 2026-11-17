<script setup lang="ts">
import { computed, shallowRef } from 'vue';

const { functionName = 'compute_result', disabled = false } = defineProps<{
  functionName?: string;
  disabled?: boolean;
}>();

const emit = defineEmits<{
  insert: [code: string];
}>();

const expanded = shallowRef(false);
const safeName = computed(() => {
  const cleaned = functionName.trim();
  return /^[a-z][a-z0-9_]{0,63}$/.test(cleaned) ? cleaned : 'compute_result';
});

function emitObjectReadTemplate() {
  emit(
    'insert',
    `def ${safeName.value}(object_id: str) -> dict[str, Any]:
    obj = ont.get_object("Asset", object_id)
    if obj is None:
        return {"found": False, "risk": "unknown"}
    links = ont.get_links("Asset", object_id, direction="both", limit=20)
    return {
        "found": True,
        "title": obj.get("__title__", object_id),
        "relatedCount": len(links),
    }
`,
  );
}

function emitGeometryMathTemplate() {
  emit(
    'insert',
    `import math

def ${safeName.value}(x1: float, y1: float, x2: float, y2: float) -> float:
    return round(math.hypot(x2 - x1, y2 - y1), 4)
`,
  );
}

function emitActionEditsTemplate() {
  emit(
    'insert',
    `def ${safeName.value}(target_id: str, next_status: str) -> dict[str, Any]:
    current = ont.get_object("Asset", target_id)
    if current is None:
        return ont.edit.batch(
            ont.edit.create("Asset", {"status": next_status}, target_id=target_id)
        )
    return ont.edit.batch(
        ont.edit.modify("Asset", target_id, {"status": next_status})
    )
`,
  );
}
</script>

<template>
  <div class="sdk-helper">
    <div class="sdk-bar">
      <button type="button" class="sdk-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
        {{ expanded ? '收起 ont 本体 SDK 与标准库速查' : '查看 ont 本体 SDK 与受控标准库速查' }}
      </button>
      <div class="sdk-templates">
        <a-button size="small" :disabled="disabled" @click="emitObjectReadTemplate">对象与关联模板</a-button>
        <a-button size="small" :disabled="disabled" @click="emitActionEditsTemplate">动作编辑批模板</a-button>
        <a-button size="small" :disabled="disabled" @click="emitGeometryMathTemplate">数值几何模板</a-button>
      </div>
    </div>
    <div v-if="expanded" class="sdk-guide t-12">
      <div class="sdk-col">
        <strong class="sdk-heading">内置 `ont` 本体只读查询（无需声明形参，自动继承当前行权限）</strong>
        <code class="sdk-line">ont.get_object(object_type, object_id, properties=None) -&gt; dict | None</code>
        <code class="sdk-line">ont.query_objects(object_type, filters=None, kw="", sort=None, limit=50) -&gt; list[dict]</code>
        <code class="sdk-line">ont.count_objects(object_type, filters=None, kw="") -&gt; int</code>
        <code class="sdk-line">ont.get_links(object_type, object_id, link_type=None, direction="both", limit=50) -&gt; list[dict]</code>
      </div>
      <div class="sdk-col">
        <strong class="sdk-heading">动作编辑构造 `ont.edit`（供函数驱动动作返回）与受控库</strong>
        <code class="sdk-line">ont.edit.create(obj, values, target_id=None) / ont.edit.modify(obj, id, values)</code>
        <code class="sdk-line">ont.edit.delete(obj, id) / ont.edit.link(rel, from_id, to_id) / ont.edit.unlink(...)</code>
        <code class="sdk-line">ont.edit.batch(e1, e2, ...)  # 可导入：math, statistics, re, json, datetime</code>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sdk-helper {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 8px;
}
.sdk-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}
.sdk-toggle {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--brand, #1f5fd1);
  font-size: var(--fs-12, 12px);
  cursor: pointer;
}
.sdk-toggle:hover {
  text-decoration: underline;
}
.sdk-templates {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.sdk-guide {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 20px;
  padding: 10px 12px;
  background: var(--g2);
  border: var(--border);
  border-radius: var(--radius);
}
.sdk-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.sdk-heading {
  color: var(--g10);
  margin-bottom: 2px;
}
.sdk-line {
  color: var(--g8);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
@media (max-width: 780px) {
  .sdk-guide {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
