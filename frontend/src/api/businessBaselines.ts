import { apiClient, currentApiContext } from './http';
import { qaRequestOptions } from './qa';
import type { BranchReleaseReview } from './static';

const api = apiClient('qa');
const path = '/tuning/eval/baselines';
export type CheckKind = 'objectSet' | 'metric' | 'qaQuestion' | 'writebackCdc' | 'timeout' | 'sagaCompensation' | 'crossSource';
export type Outcome = 'passed' | 'failed' | 'missing';
export type BaselineCase = { id: string; name: string; kind: CheckKind; maxLatencyMs?: number } & Record<string, unknown>;
export interface Baseline {
  code: string; name: string; version: number; definitionDigest: string; cases: BaselineCase[]; createdAt: string;
}
export interface CaseResult {
  id: string; name: string; kind: CheckKind; status: Outcome; reason: string;
  elapsedMs?: number | null; elapsedBasis?: string | null; actual: unknown; expected: unknown;
}
export interface BaselineRun {
  id: string; code: string; version: number; releaseVersion: string | null; createdAt: string;
  status: Outcome; definitionDigest: string; cases: CaseResult[];
}
export interface EvidenceChoice { id: string; status: string; at: string | null }
export type AcceptanceReview = {lockVersion:number} | BranchReleaseReview;
export interface BusinessGateConfig { code:string; version:number; name:string; token:string }
export interface BusinessGate { enabled:boolean; config:BusinessGateConfig|null; passed:boolean; message:string;
  runId?:string; issues?:{id:string;name:string;reason:string}[] }
export const setBusinessGate=(previous:string|null,baseline:{code:string;version:number}|null)=>
  api.put('/tuning/eval/business-release-gate',{previous,baseline},qaRequestOptions());
export function baselineEvidenceLink(kind:CheckKind, id:string) {
  const context=currentApiContext();
  const query={ontology:context.ontologyId,ver:context.ver,previewAs:context.previewAs};
  if(kind==='qaQuestion')return {path:'/build/ontology/qa-tuning',query:{...query,tab:'eval',run:id}};
  if(kind==='sagaCompensation')return {path:'/use/ops/automations',query:{...query,scope:'all',run:id}};
  return {path:'/use/ops/actions',query:{...query,tab:'records',act:id}};
}
const entry = (code: string) => path + '/' + encodeURIComponent(code);
const casePath = (code: string, id: string) => entry(code) + '/cases/' + encodeURIComponent(id);
export function listCaseEvidence(code: string, version: number, id: string, page: number, size: number, review?:AcceptanceReview) {
  const opts = qaRequestOptions();
  return api.get<{items: EvidenceChoice[]; total: number; page: number}>(casePath(code,id) + '/evidence',
    {...opts, query: {...opts.query, version, page, size, ...(review && 'branchId' in review ? {branch:review.branchId,reviewDigest:review.reviewDigest}:{})}});
}
export function replayCaseQuestion(code: string, version: number, id: string, key: string, releaseReview?:AcceptanceReview) {
  const opts = qaRequestOptions();
  return api.post<EvidenceChoice>(casePath(code,id) + '/evaluate', {releaseReview}, {
    ...opts, query: {...opts.query, version}, headers: {...opts.headers, 'Idempotency-Key': key},
  });
}
export const baselines = () => api.get<{items: Baseline[]}>(path, qaRequestOptions());
export const baselineVersion = (code: string, version: number) => {
  const opts = qaRequestOptions();
  return api.get<Baseline>(entry(code), { ...opts, query: {...opts.query, version} });
};
export const saveBaseline = (code: string, name: string, expectedVersion: number, cases: BaselineCase[]) =>
  api.post<Baseline>(path, {code, name, expectedVersion, cases}, qaRequestOptions());
export const baselineHistory = (code: string, version: number, page=1) => {
  const opts = qaRequestOptions();
  return api.get<{items: BaselineRun[];hasMore:boolean}>(entry(code)+'/runs', {...opts,query:{...opts.query,version,page}});
};
export const baselineReceipt = (code: string, id: string) =>
  api.get<BaselineRun>(entry(code) + '/runs/' + encodeURIComponent(id), qaRequestOptions());
export const runBaseline = (code: string, version: number, evidence: Record<string, {runId: string}>, key: string, releaseReview?:AcceptanceReview) => {
  const opts = qaRequestOptions();
  return api.post<BaselineRun>(entry(code) + '/runs', {version, evidence, releaseReview}, {
    ...opts, headers: {...opts.headers, 'Idempotency-Key': key},
  });
};
