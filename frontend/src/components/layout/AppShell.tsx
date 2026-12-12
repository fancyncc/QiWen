"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { useRouter, usePathname } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "@/lib/api";
import { useAuthStore } from "@/stores/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Separator } from "@/components/ui/separator";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { toast } from "sonner";
import {
  Plus,
  MoreVertical,
  Pencil,
  Trash2,
  LogOut,
  Leaf,
  HeartPulse,
} from "lucide-react";
import type { ProfileUpdate } from "@/lib/types";
import { MedicalRecords } from "./MedicalRecords";
import { HealthProfile } from "./HealthProfile";

/** 应用外壳：路由守卫 + 侧边栏（会话/画像）+ 主区域。 */
const subscribeHydration = () => () => {};

export function AppShell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const { token, username, logout } = useAuthStore();
  const hydrated = useSyncExternalStore(subscribeHydration, () => true, () => false);
  useEffect(() => {
    if (hydrated && !token) router.replace("/login");
  }, [hydrated, token, router]);

  if (!hydrated || !token) {
    return (
      <div className="flex h-dvh shrink-0 items-center justify-center text-muted-foreground">
        加载中...
      </div>
    );
  }

  return (
    <div className="flex h-dvh w-full shrink-0 overflow-hidden">
      <aside className="chat-sidebar hidden w-72 flex-col border-r border-sidebar-border md:flex">
        <SidebarContent
          username={username ?? ""}
          pathname={pathname}
          onLogout={() => {
            logout();
            router.replace("/login");
          }}
        />
      </aside>
      <main className="chat-surface flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">{children}</main>
    </div>
  );
}

function SidebarContent({
  username,
  pathname,
  onLogout,
}: {
  username: string;
  pathname: string;
  onLogout: () => void;
}) {
  const router = useRouter();
  const qc = useQueryClient();
  const { data: threads } = useQuery({
    queryKey: ["threads", username],
    queryFn: api.listThreads,
  });
  const { data: profile } = useQuery({
    queryKey: ["profile", username],
    queryFn: () => api.getProfile(),
    enabled: !!username,
  });

  const createMut = useMutation({
    mutationFn: () => api.createThread("新对话"),
    onSuccess: (t) => {
      qc.invalidateQueries({ queryKey: ["threads"] });
      router.push(`/chat/${t.thread_id}`);
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "创建失败"),
  });

  const renameMut = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) => api.renameThread(id, title),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["threads"] }),
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "重命名失败"),
  });

  const deleteMut = useMutation({
    mutationFn: (id: string) => api.deleteThread(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["threads"] }),
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "删除失败"),
  });

  const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [newTitle, setNewTitle] = useState("");
  const [editingAllergies, setEditingAllergies] = useState(false);
  const [allergyInput, setAllergyInput] = useState("");

  const updateProfileMut = useMutation({
    mutationFn: ({ user, data }: { user: string; data: ProfileUpdate }) =>
      api.updateProfile(user, data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["profile", username] });
      toast.success("过敏史已更新");
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "更新失败"),
  });

  return (
    <div className="flex h-full flex-col">
      {/* 顶部：Logo + 新建 */}
      <div className="flex items-center gap-2 px-4 py-5">
        <Leaf className="h-5 w-5 text-primary" aria-hidden />
        <span className="font-semibold">岐问</span>
        <Button
          size="sm"
          className="ml-auto rounded-xl shadow-sm"
          onClick={() => createMut.mutate()}
          disabled={createMut.isPending}
        >
          <Plus className="mr-1 h-4 w-4" /> 新对话
        </Button>
      </div>
      <Separator />

      {/* 会话列表 */}
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="space-y-1 p-3">
          {threads?.length === 0 && (
            <p className="px-2 py-4 text-center text-xs text-muted-foreground">暂无会话</p>
          )}
          {threads?.map((t) => {
            const active = pathname === `/chat/${t.thread_id}`;
            return (
              <div
                key={t.thread_id}
                className={`group flex items-center rounded-xl px-3 py-2.5 transition-colors ${
                  active ? "bg-sidebar-accent text-sidebar-accent-foreground" : "hover:bg-sidebar-accent/60"
                }`}
              >
                <button
                  className="flex-1 truncate text-left text-sm"
                  onClick={() => router.push(`/chat/${t.thread_id}`)}
                >
                  {t.title || "新对话"}
                </button>
                <DropdownMenu>
                  <DropdownMenuTrigger
                    className="rounded p-1 opacity-0 hover:bg-background group-hover:opacity-100"
                    aria-label="会话操作"
                  >
                    <MoreVertical className="h-3.5 w-3.5" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem
                      onClick={() => {
                        setRenaming({ id: t.thread_id, title: t.title || "新对话" });
                        setNewTitle(t.title || "新对话");
                      }}
                    >
                      <Pencil className="mr-2 h-3.5 w-3.5" /> 重命名
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      className="text-destructive"
                      onClick={() => setDeleting(t.thread_id)}
                    >
                      <Trash2 className="mr-2 h-3.5 w-3.5" /> 删除
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            );
          })}
        </div>
      </div>
      <Separator />

      {/* 画像 */}
      <div className="p-3">
        <div className="mb-2 flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
          <HeartPulse className="h-3.5 w-3.5" aria-hidden /> 长期画像
        </div>
        <dl className="space-y-1 text-sm">
          <div className="flex justify-between">
            <dt className="text-muted-foreground">体质</dt>
            <dd>{profile?.constitution || "未填写"}</dd>
          </div>
          <div className="flex items-center justify-between gap-1">
            <dt className="shrink-0 text-muted-foreground">过敏史</dt>
            <dd className="flex min-w-0 items-center gap-1 text-right">
              <span className="min-w-0 truncate">{profile?.allergies || "未填写"}</span>
              <button
                className="shrink-0 rounded p-0.5 text-muted-foreground hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => {
                  setAllergyInput(profile?.allergies ?? "");
                  setEditingAllergies(true);
                }}
                aria-label="编辑过敏史"
                title="编辑过敏史"
              >
                <Pencil className="h-3 w-3" />
              </button>
            </dd>
          </div>
        </dl>
        <MedicalRecords profile={profile} />
        <HealthProfile profile={profile} />
      </div>
      <Separator />

      {/* 用户/登出 */}
      <div className="flex items-center gap-2 p-3">
        <Avatar className="h-8 w-8">
          <AvatarFallback className="bg-primary/10 text-xs text-primary">
            {username.slice(0, 1).toUpperCase()}
          </AvatarFallback>
        </Avatar>
        <span className="flex-1 truncate text-sm">{username}</span>
        <Button variant="ghost" size="icon" onClick={onLogout} aria-label="登出" title="登出">
          <LogOut className="h-4 w-4" />
        </Button>
      </div>

      {/* 重命名对话框 */}
      <Dialog open={!!renaming} onOpenChange={(o) => !o && setRenaming(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>重命名会话</DialogTitle>
          </DialogHeader>
          <Input value={newTitle} onChange={(e) => setNewTitle(e.target.value)} placeholder="会话标题" />
          <DialogFooter>
            <Button variant="outline" onClick={() => setRenaming(null)}>
              取消
            </Button>
            <Button
              onClick={() => {
                if (renaming && newTitle.trim()) {
                  renameMut.mutate({ id: renaming.id, title: newTitle.trim() });
                  setRenaming(null);
                }
              }}
            >
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除确认 */}
      <Dialog open={!!deleting} onOpenChange={(o) => !o && setDeleting(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>删除会话？</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">删除后无法恢复，确定继续吗？</p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleting(null)}>
              取消
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                if (deleting) {
                  deleteMut.mutate(deleting);
                  if (pathname === `/chat/${deleting}`) router.push("/chat");
                  setDeleting(null);
                }
              }}
            >
              删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 编辑过敏史 */}
      <Dialog open={editingAllergies} onOpenChange={(o) => !o && setEditingAllergies(false)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>编辑过敏史</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            输入本人过敏药物或食物，用顿号分隔。明确无过敏时填写“无”；留空表示未知。保存会更正该字段的已确认资料。
          </p>
          <Input
            value={allergyInput}
            onChange={(e) => setAllergyInput(e.target.value)}
            placeholder="如：青霉素、海鲜"
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditingAllergies(false)}>
              取消
            </Button>
            <Button
              disabled={updateProfileMut.isPending}
              onClick={() => {
                const trimmed = allergyInput.trim();
                updateProfileMut.mutate(
                  { user: username, data: { allergies: trimmed, revision: profile?.revision } },
                );
                setEditingAllergies(false);
              }}
            >
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
