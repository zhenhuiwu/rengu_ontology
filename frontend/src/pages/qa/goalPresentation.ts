import type { ReadTask } from '@/api/qaTasks';

export const goalPhases: Record<string,string> = {
  planning:'正在准备处理', plan_ready:'等待审批', executing:'正在执行', verifying:'独立验收中',
  waiting_resource:'等待原运行', waiting_workflow:'流程处理中', waiting_function:'计算处理中',
  waiting_confirmation:'等待业务审批', waiting_feedback:'等待人员反馈', monitoring:'持续采样验收',
  clarifying:'等待补充', achieved:'目标已达成', report_ready:'报告已交付', not_met:'目标尚未达成',
  unverifiable:'无法核验', cancelled:'已取消', cancel_requested:'正在请求取消', blocked:'需要处理',
  unknown:'结果未知，待对账', queued:'等待处理', running:'处理中', paused:'已暂停',
  budget_exhausted:'已到任务限额', failed:'处理失败', completed:'本轮已结束', waiting_input:'等待补充',
  waiting_action:'等待运行结果',waiting_data:'等待业务数据变化',waiting_time_window:'等待开始时间',
  read_rate_limited:'等待运行额度恢复', waiting_effect_observation:'等待新的业务观测',
  retrying:'模型暂未响应，稍后继续',
  observing:'核对实际状态与预计变化',effect_mismatch:'实际效果尚未核实',
};
export function goalModeLabel(mode: 'plan' | 'auto', authorization?: string) {
  return mode === 'auto' && authorization !== 'approved_plan' ? '自动模式' : '审批模式';
}
export const goalTools: Record<string,string> = {
  search_resources:'搜索可用能力',read_definition:'读取所选定义',query_objects:'查询业务对象',
  query_interface:'按对象接口读取',query_metric:'计算业务指标',invoke_function:'调用计算函数',
  submit_function:'提交异步计算',start_automation:'启动已有流程',query_relation:'核对或遍历关系',
  evaluate_rule:'评估规则条件',run_rule:'执行规则效果',execute_action:'执行业务动作',
  read_office:'核对设备与工单',search_members:'查找可办理人员',office_operation:'处理维修工单',
  read_evidence:'查阅已取得证据',read_scope:'读取原目标范围',fetch_connector:'获取外部实时信息',
  inspect_state:'核验实际状态',inspect_operation:'检查操作条件与预计变化',
};
export function goalStatus(task:ReadTask) {
  if(task.evidenceUnavailable) return '当前证据不可核验';
  if(['failed','blocked'].includes(task.state) && task.error?.code==='QA_LLM_PAYMENT_REQUIRED') return '模型服务不可用，进度已保留';
  if(['queued','running'].includes(task.state) && task.goalRuntime?.phase==='planning'){
    if(task.goalRuntime.requirementContractVersion && !task.goalRuntime.requirementsLocked) return '正在明确必需工作';
    const step=[...task.steps].reverse().find(s=>['pending','running'].includes(s.state));
    const tool=step?.params?.tool;
    return typeof tool==='string' && goalTools[tool] ? `正在${goalTools[tool]}` : '根据证据规划下一步';
  }
  const state=['blocked','failed','unknown','paused','budget_exhausted','cancelled'].includes(task.state)
    ? task.state : task.goalRuntime?.phase || task.state;
  return goalPhases[state] || '处理中';
}
