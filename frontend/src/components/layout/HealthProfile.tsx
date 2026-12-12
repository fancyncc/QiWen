"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { UserProfile } from "@/lib/types";
import { Button } from "@/components/ui/button";
const assessmentLabels: Record<string, string> = { provisional: "初步分析", supported: "有依据的分析", insufficient: "依据不足" };

export function HealthProfile({ profile }: { profile?: UserProfile }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [history, setHistory] = useState("");
  const [family, setFamily] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [versions, setVersions] = useState<Awaited<ReturnType<typeof api.getProfileVersions>> | null>(null);
  async function save() {
    if (!profile || busy) return;
    setBusy(true); setError("");
    try {
      await api.updateProfile(profile.patient_id, { history, family_history: family, revision: profile.revision });
      await queryClient.invalidateQueries({ queryKey: ["profile"] });
      setEditing(false); setVersions(null);
    } catch (e) { setError(e instanceof Error ? e.message : "保存失败，请重试"); }
    finally { setBusy(false); }
  }
  async function loadVersions() {
    if (!profile) return;
    setError("");
    try { setVersions(await api.getProfileVersions(profile.patient_id)); }
    catch { setError("暂时无法读取画像版本"); }
  }
  return <details className="mt-3 rounded border p-2 text-xs">
    <summary className="cursor-pointer">用户信息{profile?.profile_version_no ? ` · 版本 ${profile.profile_version_no}` : ""}</summary>
    <div className="mt-2 space-y-2">
      <p className="whitespace-pre-wrap break-words">疾病史：{profile?.past_history.join("；") || "未填写"}</p>
      <p className="whitespace-pre-wrap break-words">家族史：{profile?.family_history || "未填写"}</p>
      {!!profile?.constitution_analysis?.length && <div><p>中医体质分析（与手填资料分别保存）</p>
        {profile.constitution_analysis.map((item, i) => <p key={i}>{item.label} · {assessmentLabels[item.assessment_status] || "待核实"}</p>)}
      </div>}
      <Button size="sm" variant="outline" disabled={!profile || busy} onClick={() => {
        setHistory(profile?.past_history.join("；") || ""); setFamily(profile?.family_history || ""); setEditing(true); setError("");
      }}>编辑疾病史与家族史</Button>
      {editing && <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <label className="block">疾病史<textarea aria-label="疾病史" className="mt-1 w-full rounded border bg-background p-2" maxLength={1000} value={history} onChange={e => setHistory(e.target.value)} /></label>
        <label className="block">家族史<textarea aria-label="家族史" className="mt-1 w-full rounded border bg-background p-2" maxLength={1000} value={family} onChange={e => setFamily(e.target.value)} /></label>
        <Button size="sm" disabled={busy} type="submit">{busy ? "保存中…" : "保存新版本"}</Button>
        <Button size="sm" variant="ghost" disabled={busy} type="button" onClick={() => setEditing(false)}>取消</Button>
      </form>}
      <Button size="sm" variant="ghost" disabled={!profile} onClick={() => { void loadVersions(); }}>查看画像版本</Button>
      {versions && <div className="max-h-48 space-y-2 overflow-y-auto" aria-label="画像历史版本">
        {versions.map(v => <details key={v.profile_version_id}><summary>版本 {v.version_no} · {new Date(v.created_at).toLocaleString()}</summary>
          <p className="whitespace-pre-wrap break-words">疾病史：{v.reported_profile.history || "未填写"}</p>
          <p className="whitespace-pre-wrap break-words">过敏原：{v.reported_profile.allergies || "未填写"}</p>
          <p className="whitespace-pre-wrap break-words">家族史：{v.reported_profile.family_history || "未填写"}</p>
        </details>)}
      </div>}
      {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
