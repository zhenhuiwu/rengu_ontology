/** 平台组织、模型连接与通知状态。 */
import { apiClient } from './http';
import { setTenantOptions } from './tenants';

export const settingsApi = apiClient('admin');
export interface TenantSettingsData {
  tenantId: string;
  name: string;
  shortName: string;
  industry: string;
  defaultOrg: string | null; // SysOrg.code，不用组织展示名作键。
  orgOptions: { value: string; label: string }[];
  lockVersion: number;
  updatedAt: string;
  canManage: boolean;
}
export type TenantSettingsSave = Pick<TenantSettingsData, 'name' | 'shortName' | 'lockVersion'> & { defaultOrg: string };

function refreshTenants(data: TenantSettingsData) {
  setTenantOptions(data.orgOptions.map((o) => ({
    value: o.value, label: `${data.shortName} / ${o.label}`,
    tenantId: data.tenantId, tenantName: data.name, orgName: o.label, default: o.value === data.defaultOrg,
  })));
  return data;
}
export const loadTenantSettings = async () => refreshTenants(await settingsApi.get<TenantSettingsData>('/settings/tenant'));
export const saveTenantSettings = async (body: TenantSettingsSave) => refreshTenants(await settingsApi.put<TenantSettingsData>('/settings/tenant', body));

export interface ModelSettingsData {
  usage: 'qa' | 'ontology'; label: string; provider: 'openai' | 'ollama'; model: string; fastModel?: string | null; embeddingModel?: string | null; baseUrl: string; timeoutSec: number;
  enabled: boolean; authMode: 'key' | 'none'; hasKey: boolean; source: 'environment' | 'database';
  keySource: 'environment' | 'database' | 'none'; lockVersion: number; updatedAt: string | null;
}
export interface ModelsSettingsData { items: ModelSettingsData[]; canManage: boolean }
export type ModelSettingsSave = Pick<ModelSettingsData, 'provider' | 'model' | 'fastModel' | 'embeddingModel' | 'baseUrl' | 'timeoutSec' | 'enabled' | 'authMode' | 'lockVersion'> & { apiKey?: string };
export type ModelConnectionDraft = Omit<ModelSettingsSave, 'lockVersion' | 'model'> & { model?: string };
export interface ModelConnectionResult {
  ok: boolean; provider: ModelSettingsData['provider']; baseUrl: string;
  modelOptions: { value: string; label: string }[]; selectedModelAvailable: boolean | null; fastModelAvailable?: boolean | null; embeddingModelAvailable?: boolean | null; error: string | null;
}
export const loadModelSettings = () => settingsApi.get<ModelsSettingsData>('/settings/models', { ontologyScope: false });
export const saveModelSettings = (usage: ModelSettingsData['usage'], body: ModelSettingsSave) => settingsApi.put<ModelSettingsData>(`/settings/models/${usage}`, body, { ontologyScope: false });
export const testModelConnection = (usage: ModelSettingsData['usage'], body: ModelConnectionDraft) => settingsApi.post<ModelConnectionResult>(`/settings/models/${usage}/connection`, body, { ontologyScope: false });
export const loadNotificationSettings = () => settingsApi.get<{ inbox: { enabled: boolean; sources: string[] }; externalChannelsConfigured: boolean }>('/settings/notifications', { ontologyScope: false });
