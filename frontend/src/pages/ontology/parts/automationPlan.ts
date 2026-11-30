import type { AutomationBinding, AutomationPlan, AutomationStep, ValueType } from '@/api/automations';
import type { StatusTone } from '@/components/StatusDot.vue';

export const valueTypes: { value: ValueType; label: string }[] = [{value:'string',label:'文本'},{value:'integer',label:'整数'},{value:'number',label:'数字'},{value:'boolean',label:'布尔'},{value:'object',label:'对象'},{value:'array',label:'数组'}];
export const stepKinds: { value: AutomationStep['kind']; label: string }[] = [
  { value: 'action', label: '业务动作' }, { value: 'function', label: '本体 / AI 函数' },
  { value: 'fetch', label: '信息获取' }, { value: 'emit', label: '消息发送' },
  { value: 'branch', label: '分支网关' }, { value: 'approval', label: '人工审批' },
  { value: 'parallel', label: '并行汇合' }, { value: 'foreach', label: '集合逐项' },
  { value: 'repeat', label: '有限循环' },
];
export const initialValue = (type: string): unknown => ['integer', 'number', '整数', '数值', 'float', 'int'].includes(type) ? 0 : ['boolean', 'bool', '布尔'].includes(type) ? false : ['object', 'dict', '对象'].includes(type) ? {} : ['array', 'list', '数组', '枚举列表'].includes(type) ? [] : '';
export const literal = (value: unknown = ''): AutomationBinding => ({source:'literal', value});
export function newStep(steps: AutomationStep[]): AutomationStep {
  let n = steps.length + 1;
  while (steps.some(step => step.id === `step_${n}`)) n++;
  return { id: `step_${n}`, name: `步骤 ${n}`, kind: 'action', target:'', version:'', objectId:literal(), params:{}, next:null };
}
export function requiredPreviousSteps(plan: AutomationPlan): Map<string,Set<string>> {
  const previous = new Map(plan.steps.map(step=>[step.id,[] as string[]]));
  plan.steps.forEach((step,index)=>{
    const after = step.next==='__end__' ? null : step.next || plan.steps[index+1]?.id;
    for(const id of [after,...(step.kind==='branch' ? [step.otherwise] : [])]) if(id&&id!=='__end__'&&previous.has(id))previous.get(id)!.push(step.id);
  });
  const result=new Map<string,Set<string>>();
  for(const step of plan.steps){const parents=previous.get(step.id)!;let shared=new Set<string>(parents.length?result.get(parents[0])??[]:[]);for(const parent of parents.slice(1))shared=new Set([...shared].filter(id=>result.get(parent)?.has(id)));result.set(step.id,new Set([...shared,step.id]));}
  return result;
}
export function planErrors(plan: AutomationPlan): string[] {
  const errors: string[] = [], positions = new Map(plan.steps.map((step, index) => [step.id, index]));
  const inputs = new Set(plan.inputs.map(input => input.api));
  if (!plan.steps.length || plan.steps.length > 32) errors.push('流程需要 1 至 32 个步骤');
  if (positions.size !== plan.steps.length) errors.push('步骤编码不能重复');
  if (inputs.size !== plan.inputs.length || plan.inputs.some(input => !/^[A-Za-z][A-Za-z0-9_]{0,39}$/.test(input.api) || !input.name.trim())) errors.push('输入编码须以英文字母开头，且唯一；请填写输入名称');
  function binding(value: AutomationBinding | null | undefined, index: number, label: string, compensation = false) {
    if (!value) { errors.push(`${label}：请选择取值`); return; }
    if (value.source === 'literal') { if (value.value === undefined) errors.push(`${label}：请填写固定值`); return; }
    if (!value.path || !/^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+){0,9}$/.test(value.path)) { errors.push(`${label}：请选择明确的取值路径`); return; }
    const root = value.path.split('.')[0];
    if (value.source === 'input' && !inputs.has(root)) errors.push(`${label}：引用的流程输入不存在`);
    if (value.source === 'step' && (!positions.has(root) || positions.get(root)! > index || !compensation && positions.get(root) === index)) errors.push(`${label}：只能引用已完成步骤，补偿可引用本步骤原结果`);
  }
  plan.steps.forEach((step, index) => {
    const label = `步骤 ${index + 1}`;
    if (!step.name.trim() || !/^[A-Za-z][A-Za-z0-9_]{0,39}$/.test(step.id)) errors.push(`${label}：名称或编码无效`);
    for (const path of [step.next, step.otherwise]) if (path && path !== '__end__' && (!positions.has(path) || positions.get(path)! <= index)) errors.push(`${label}：去向须为后续步骤或结束`);
    if (['action','function'].includes(step.kind) && (!step.target || !step.version || step.version === 'current')) errors.push(`${label}：请选择可用的动作或函数`);
    if (['fetch', 'emit'].includes(step.kind)) {
      const dot = step.target ? step.target.indexOf('.') : -1;
      const sysPart = dot > 0 ? step.target!.slice(0, dot).trim() : '';
      const opPart = dot > 0 ? step.target!.slice(dot + 1).trim() : '';
      if (!sysPart || !opPart) errors.push(`${label}：请选择外部系统与${step.kind === 'fetch' ? '读取' : '投递'}操作`);
      if (step.compensation) errors.push(`${label}：${step.kind === 'fetch' ? '信息获取' : '消息发送'}步骤不支持逆序补偿`);
    }
    if (['parallel','foreach','repeat'].includes(step.kind)) {
      if (!step.calls?.length || step.kind !== 'parallel' && step.calls.length !== 1) errors.push(`${label}：请选择子流程`);
      for (const call of step.calls ?? []) {
        if (!call.target || !Number.isInteger(call.version) || call.version < 1) errors.push(`${label}：子流程绑定无效`);
        Object.entries(call.inputs).forEach(([key,value]) => binding(value,index,`${label}子流程输入 ${key}`));
      }
      if (step.kind === 'foreach') {
        if (!!step.collection === !!step.items) errors.push(`${label}：请选择数组或对象集合其中一种来源`);
        if (step.items) binding(step.items,index,`${label}逐项来源`);
      }
      if (step.kind === 'repeat' && (!Number.isInteger(step.repeatCount) || step.repeatCount! < 1 || step.repeatCount! > 1000)) errors.push(`${label}：循环次数应为1至1000`);
    }
    if (step.kind === 'action') binding(step.objectId, index, `${label}目标对象`);
    if (step.kind === 'approval') {
      const approval = step.approval;
      if (!approval?.assigneeId) errors.push(`${label}：请选择审批人`);
      if (!approval || !Number.isInteger(approval.timeoutSeconds) || approval.timeoutSeconds < 1 || approval.timeoutSeconds > 604800) {
        errors.push(`${label}：审批时限须为 1 至 604800 秒`);
      }
      if (approval?.escalateTo && approval.escalateTo === approval.assigneeId) errors.push(`${label}：转派人与审批人须不同`);
    }
    Object.entries(step.params).forEach(([key, value]) => binding(value, index, `${label}参数 ${key}`));
    if (step.kind === 'branch') {
      if (!step.condition) errors.push(`${label}：请设置分支条件`);
      else {
        binding(step.condition.left, index, `${label}条件左值`);
        if (!['isNull','notNull'].includes(step.condition.op)) binding(step.condition.right, index, `${label}条件右值`);
      }
    }
    if (step.compensation) {
      if (!step.compensation.target || !step.compensation.version) errors.push(`${label}：请选择可用的补偿动作`);
      binding(step.compensation.objectId, index, `${label}补偿对象`, true);
      Object.entries(step.compensation.params).forEach(([key, value]) => binding(value, index, `${label}补偿参数 ${key}`, true));
    }
  });
  if(!errors.length){
    const required=requiredPreviousSteps(plan);
    for(const [index,step] of plan.steps.entries()){
      const available=required.get(step.id)!;
      if(index&&available.size===1)errors.push(`步骤 ${index+1}：没有可到达连接，请连接或删除`);
      const values=[...Object.values(step.params),step.objectId,step.condition?.left,step.condition?.right,step.items,...(step.calls??[]).flatMap(call=>Object.values(call.inputs))];
      if(values.some(value=>value?.source==='step'&&!available.has(value.path?.split('.')[0]??'')))errors.push(`步骤 ${index+1}：引用的结果可能被分支跳过`);
      if(step.compensation&&[step.compensation.objectId,...Object.values(step.compensation.params)].some(value=>value.source==='step'&&!available.has(value.path?.split('.')[0]??'')))errors.push(`步骤 ${index+1}：补偿引用的结果可能被分支跳过`);
    }
  }
  return errors;
}
export const flowStates: Record<string, string> = { pending:'未开始',waiting_children:'等待子流程汇合',running:'运行中',waiting_action:'等待动作回执',waiting_function:'等待函数任务',cancel_requested:'取消待确认',waiting_confirmation:'等待人工确认',waiting_approval:'等待人工审批',blocked_unknown:'结果未知 · 待对账',blocked_effects:'等待恢复平台效果',blocked_access:'权限或定义待核查',failed:'失败',expired:'已过期',compensating:'补偿中',compensated:'已补偿',compensation_incomplete:'补偿未完成',succeeded:'成功',cancelled:'已取消',skipped:'已跳过' };

export function flowTone(state: string): StatusTone {
  if (['succeeded', 'compensated'].includes(state)) return 'normal';
  if (['failed', 'blocked_unknown', 'compensation_incomplete'].includes(state)) return 'error';
  return ['running', 'compensating'].includes(state) ? 'running' : 'warning';
}

export function showFlowValue(value: unknown): string {
  if (value == null) return '—';
  if (Array.isArray(value)) return value.map(showFlowValue).join('、');
  if (typeof value === 'object') return Object.entries(value).map(([key, item]) => `${key}：${showFlowValue(item)}`).join('；');
  return String(value);
}
