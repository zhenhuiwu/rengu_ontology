import { onBeforeUnmount, onMounted } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import { consumeAssistantPrefill, type AssistantTarget, type AssistantCurrentDefinition } from '@/api/assistant';

export const assistantFieldLabels: Record<string,string> = {
  name:'名称',api:'API 编码',group:'分组',domain:'业务域',desc:'说明',pk:'主键',properties:'属性列表',
  title:'显示标题',timeoutS:'超时（秒）',code:'函数代码',from:'起点对象',to:'终点对象',card:'关系基数',
  fromProp:'起点属性',toProp:'终点属性',via:'中间对象',reverse:'反向名称',nullable:'允许为空',targetKind:'目标对象',
  unit:'单位',formula:'计算公式',timeField:'时间字段',kind:'类型',object:'绑定对象',attr:'来源属性',levels:'层级',
  type:'数据类型',definition:'业务定义',calc:'计算说明',synonyms:'同义词',period:'更新周期',owner:'负责人',
  source:'来源',sourceRef:'来源说明',objKind:'对象类型',dedupKey:'去重字段',dedupWindow:'去重窗口',retention:'保留时长',
  triggerKind:'触发方式',eventType:'触发事件',condition:'命中条件',actionType:'执行动作',executionMode:'执行方式',
  required:'必填',note:'备注',level:'级别',inputDescriptions:'参数说明',outputDescription:'返回值说明',sampleIn:'示例输入',sampleOut:'示例输出',
};

export function useAssistantCurrentDefinition(target: AssistantTarget | (() => AssistantTarget), id: () => string, blocked: () => boolean) {
  const read = (event: Event) => {
    (event as CustomEvent<{ value?: AssistantCurrentDefinition }>).detail.value = { target: typeof target === 'function' ? target() : target, targetId: id(), blocked: blocked() };
  };
  onMounted(() => window.addEventListener('assistant-current-definition', read));
  onBeforeUnmount(() => window.removeEventListener('assistant-current-definition', read));
}

export function useAssistantDraft(targets: AssistantTarget[], blocked: () => boolean, apply: (draft: Record<string, unknown>, target: AssistantTarget) => void) {
  function receive(notify = false) {
    if (blocked()) { if (notify) message.info('请先完成或关闭当前编辑，再采用助手建议'); return; }
    for (const target of targets) {
      const value = consumeAssistantPrefill(target, currentApiContext().ontologyId ?? '');
      if (value) { apply(value.draft, target); break; }
    }
  }
  function onPrefill(event: Event) {
    if (targets.includes((event as CustomEvent).detail?.target)) receive(true);
  }
  onMounted(() => { window.addEventListener('assistant-prefill', onPrefill); receive(); });
  onBeforeUnmount(() => window.removeEventListener('assistant-prefill', onPrefill));
}
