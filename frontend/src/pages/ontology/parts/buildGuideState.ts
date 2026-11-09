export interface GuideStatus { state: string; detail: string }
export interface GuidePage<T> { items: T[]; total: number }
export interface GuideObject { id: string; name: string; table?: string | null; props?: number }
export interface GuideSource { id: string; name: string; type?: string; lastTest?: { ok: boolean; time: string } | null }
export interface GuideReadiness { total: number; ready: number; items: { id: string; ready: boolean; issues: { message: string }[] }[] }
export interface GuideSync { name: string; binding: { version: number | null }; readState: string; issues: { message: string }[] }
const scope = <T>(page: GuidePage<T>) => `当前页 ${page.items.length}/${page.total} 项`;
const examples = (items: string[]) => items.slice(0, 3).join('；');

export function sourceStatus(page: GuidePage<GuideSource>): GuideStatus {
  if (!page.total) return { state: '待接入', detail: '尚无数据连接。先登记只读连接，手动测试连接并刷新库表目录。' };
  const failed = page.items.filter(row => row.lastTest?.ok === false);
  const unchecked = page.items.filter(row => !row.lastTest);
  return { state: failed.length ? '有检查失败' : '待核对', detail: `${scope(page)}；${failed.length} 项上次检查失败、${unchecked.length} 项未检查。${failed.length ? `请检查：${examples(failed.map(row => row.name))}。` : ''}历史连接测试不代表此刻可用，请在连接页核对目录。` };
}

export function objectStatus(page: GuidePage<GuideObject>): GuideStatus {
  if (!page.total) return { state: '待建模', detail: '尚无对象。优先从连接的真实库表导入对象、主键和关系，再配置读取授权。' };
  const missing = page.items.filter(row => !row.table || ['--', '—'].includes(row.table));
  return { state: missing.length ? '缺来源映射' : '待核对授权', detail: `${scope(page)}；${missing.length} 项没有来源表${missing.length ? `：${examples(missing.map(row => row.name))}` : ''}。来源表已填写也不代表属性、主键或读取授权有效；手工对象先完善来源列，再到连接库表映射和授权。` };
}

export function metricStatus(page: GuidePage<{ id: string }>, readiness?: GuideReadiness): GuideStatus {
  if (!page.total) return { state: '按需配置', detail: '尚无指标；可先用对象明细验证数据，再定义单对象口径、维度及知识。' };
  if (!readiness) return { state: '未评估执行映射', detail: `${scope(page)}；未读取执行就绪状态，定义保存不代表数据可算。` };
  const missing = readiness.items.filter(row => !row.ready);
  return { state: missing.length ? '有口径缺项' : '待真实问数', detail: `${scope(page)}；本页已评估 ${readiness.total} 项，${readiness.ready} 项执行映射检查通过。${missing.length ? examples(missing.flatMap(row => row.issues.map(issue => `${row.id}：${issue.message}`))) + '。' : ''}此处没有执行计算；请在智能助手核对真实结果。` };
}

export function syncStatus(page: GuidePage<GuideSync>): GuideStatus {
  if (!page.total) return { state: '尚无外部同步对象', detail: '所选连接没有外部同步对象。先配置对象来源与读取授权；本地 PostgreSQL 受控表请在读取授权页核对后到智能助手验证。' };
  const unbound = page.items.filter(row => row.binding.version == null);
  const blocked = page.items.filter(row => row.readState === 'blocked');
  const partial = page.items.filter(row => row.readState === 'partial');
  return { state: blocked.length || unbound.length ? '有读取阻断' : '待实际读取', detail: `${scope(page)}；缺读取绑定 ${unbound.length} 项、读取阻断 ${blocked.length} 项、部分镜像 ${partial.length} 项。${examples(page.items.flatMap(row => row.issues.map(issue => `${row.name}：${issue.message}`)))}${page.items.some(row => row.issues.length) ? '。' : ''}这里只读已保存元数据，没有探测源、推进同步或读取业务行；请在同步诊断手动检查对象读取，并核对水位。` };
}
