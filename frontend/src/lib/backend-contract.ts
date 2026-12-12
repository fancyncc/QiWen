import type { ConsultationNote, MessageItem, Stage, ThreadInfo, UserProfile, ProfileFact, MedicalRecord, WorkflowPresentation } from "./types";
import { publicWarnings } from "./consultation-presentation";

/** 适配自有后端的存储字段，页面继续使用现有展示模型。 */
export interface BackendThread {
  id: string;
  mode?: "fixed" | "multi";
  title: string;
  created_at: string;
}
export interface BackendNote {
  expert: string;
  content: string;
  warning?: string;
  status?: string;
  syndrome?: string;
  confidence?: number | null;
  summary?: string;
  public_warnings?: string[];
  prescription_advice?: string;
  uncertainties?: string[];
  recommended_formulas?: string[];
  modifications?: string;
}
export interface BackendStage {
  stage: string;
  label: string;
  status: string;
  note?: ConsultationNote;
  outcome?: string;
}
export interface BackendMessage {
  role: "user" | "assistant";
  content: string;
  intent_type?: string;
  flow?: WorkflowPresentation;
  notes?: BackendNote[];
  trace?: { run_id?: string; events?: BackendStage[]; elapsedMs?: number; mode?: "fixed" | "multi"; presentation?: WorkflowPresentation } | null;
}
export interface BackendProfile {
  family_history?: string;
  current_profile_version_id?: string;
  profile_version_no?: number;
  constitution_analysis?: UserProfile["constitution_analysis"];
  user_id: string;
  constitution: string;
  allergies: string;
  history: string;
  safety_revision?: number;
  facts?: ProfileFact[];
  medical_records?: MedicalRecord[];
}

export const mapThread = (value: BackendThread): ThreadInfo => ({
  thread_id: value.id, title: value.title, created_at: value.created_at,
  mode: value.mode ?? "fixed",
});
export const mapNote = (value: BackendNote): ConsultationNote => ({
  specialist: value.expert,
  reasoning: value.summary || value.content,
  ...(value.summary && /辨证/.test(value.expert) ? { result: value.content } : {}),
  ...(value.status ? { status: value.status } : {}),
  ...(value.syndrome ? { syndrome: value.syndrome } : {}),
  ...(typeof value.confidence === "number" && Number.isFinite(value.confidence) && value.confidence >= 0 && value.confidence <= 1
    ? { confidence: value.confidence } : {}),
  ...(value.prescription_advice ? { prescription_advice: value.prescription_advice } : {}),
  ...(value.uncertainties?.length ? { uncertainties: value.uncertainties } : {}),
  ...(value.recommended_formulas?.length ? { recommended_formulas: value.recommended_formulas } : {}),
  ...(value.modifications ? { modifications: value.modifications } : {}),
  ...((value.public_warnings?.length || value.warning)
    ? { safety_warnings: value.public_warnings?.length ? value.public_warnings : publicWarnings([value.warning!]) } : {}),
});
export function mapStage(value: BackendStage): Stage {
  const aliases: Record<string, string> = {
    formula: "fangji", herb: "bencao", safety: "safety_check", revise_formula: "fangji",
  };
  return {
    stage: aliases[value.stage] ?? value.stage,
    label: value.label,
    status: value.status === "done" || value.status === "failed" || value.status === "cancelled" ? value.status : "start",
    ...(value.outcome ? { outcome: value.outcome } : {}),
    ...(value.note ? { note: value.note } : {}),
  };
}
export const mapMessage = (value: BackendMessage): MessageItem => ({
  ...(value.trace?.run_id ? { runId: value.trace.run_id } : {}),
  role: value.role,
  content: value.content,
  notes: value.notes?.map(mapNote),
  stages: value.trace?.events?.map(mapStage),
  elapsedMs: value.trace?.elapsedMs,
  intent_type: value.intent_type,
  mode: value.trace?.mode,
  flow: value.flow ?? value.trace?.presentation,
});
export const mapProfile = (value: BackendProfile): UserProfile => ({
  ...(value.family_history !== undefined ? { family_history: value.family_history } : {}),
  ...(value.current_profile_version_id ? { current_profile_version_id: value.current_profile_version_id } : {}),
  ...(value.profile_version_no !== undefined ? { profile_version_no: value.profile_version_no } : {}),
  ...(value.constitution_analysis ? { constitution_analysis: value.constitution_analysis } : {}),
  patient_id: value.user_id,
  constitution: value.constitution,
  allergies: value.allergies,
  past_history: value.history ? [value.history] : [],
  ...(value.safety_revision !== undefined ? { revision: value.safety_revision } : {}),
  ...(value.facts ? { facts: value.facts } : {}),
  medical_records: value.medical_records ?? [],
});

export function errorMessage(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => {
      if (item.loc?.includes("password")) return "密码长度须为 8 至 128 位";
      if (item.loc?.includes("username")) return "用户名须为 3 至 32 位字母、数字或下划线";
      return typeof item.msg === "string" ? item.msg : fallback;
    }).join("；");
  }
  return fallback;
}
