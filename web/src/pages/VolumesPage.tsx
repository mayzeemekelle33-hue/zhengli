import { useCallback, useEffect, useState } from "react";
import {
  ArrowRight,
  Check,
  Clock,
  Database,
  Edit3,
  FolderSearch,
  HardDrive,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  WifiOff,
  X,
} from "lucide-react";
import { api, formatBytes, formatShortDate } from "../api";
import { t } from "../i18n";
import type { ArchiveMode, ClassificationStrategy, Language, VolumeRecord } from "../types";

export interface VolumesPageProps {
  lang: Language;
  refreshSignal: number;
  onBrowseVolume: (volumeId: string) => void;
  onOpenWorkbench: (mountPath: string) => void;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

function getStrategyMeta(vol: VolumeRecord): { title: string; summary: string; source: string } | null {
  const s = vol.active_strategy as Partial<ClassificationStrategy> | undefined;
  if (!s || (!s.title && (!Array.isArray(s.rules) || s.rules.length === 0))) {
    return null;
  }
  return {
    title: s.title || "Saved Strategy",
    summary: s.summary || s.rationale || "",
    source: s.source || "memory",
  };
}

function archiveModeLabel(mode: string, lang: Language): string {
  switch (mode) {
    case "move_new":
      return lang === "zh-CN" ? "移至新文件夹" : "Move to Folder";
    case "copy_new":
      return lang === "zh-CN" ? "复制至新文件夹" : "Copy to Folder";
    case "tag_only":
      return lang === "zh-CN" ? "仅标注不移动" : "Tag Only";
    default:
      return lang === "zh-CN" ? "原地按策略整理" : "In-Place";
  }
}

export function VolumesPage({
  lang,
  refreshSignal,
  onBrowseVolume,
  onOpenWorkbench,
  onGlobalRefresh,
  onNotify,
}: VolumesPageProps) {
  const [volumes, setVolumes] = useState<VolumeRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [remapBanner, setRemapBanner] = useState<string>("");
  const [syncingId, setSyncingId] = useState<string | null>(null);

  // Inline preferences editor state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editLabel, setEditLabel] = useState("");
  const [editArchiveMode, setEditArchiveMode] = useState<ArchiveMode>("in_place");
  const [editRenameEnabled, setEditRenameEnabled] = useState(false);
  const [editPreserveCtime, setEditPreserveCtime] = useState(true);
  const [savingId, setSavingId] = useState<string | null>(null);

  const load = useCallback(
    async (doRefresh = false) => {
      setLoading(true);
      try {
        const list = await api.listVolumes(doRefresh);
        setVolumes(list);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      } finally {
        setLoading(false);
      }
    },
    [onNotify]
  );

  useEffect(() => {
    load(true);
  }, [load, refreshSignal]);

  const handleRefreshMounted = async () => {
    setRefreshing(true);
    setRemapBanner("");
    try {
      const res = await api.refreshVolumes();
      setVolumes(res.volumes);
      onGlobalRefresh();
      if (res.remapped_items > 0 || res.imported_checkpoints > 0) {
        const notice =
          lang === "zh-CN"
            ? `已自动对齐换盘符路径 ${res.remapped_items.toLocaleString()} 条，同步导入 ${res.imported_checkpoints} 个硬盘 .zhengli-disk 记忆包！`
            : `Auto-remapped ${res.remapped_items.toLocaleString()} drive-letter path(s) and imported ${res.imported_checkpoints} .zhengli-disk checkpoint(s)!`;
        setRemapBanner(notice);
        onNotify(notice);
      } else {
        onNotify(
          lang === "zh-CN"
            ? `已刷新 ${res.volumes.length} 块硬盘状态`
            : `Refreshed ${res.volumes.length} physical disk(s)`
        );
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setRefreshing(false);
    }
  };

  const handleSync = async (vol: VolumeRecord) => {
    setSyncingId(vol.volume_id);
    try {
      const res = await api.syncVolume(vol.volume_id, "both");
      if (res.ok === false) {
        const expErr = (res.exported as Record<string, unknown> | undefined)?.error;
        const impErr = (res.imported as Record<string, unknown> | undefined)?.error;
        const errMsg =
          String(res.error || expErr || impErr || "").trim() ||
          (lang === "zh-CN" ? "同步 .zhengli-disk 失败" : "Failed to sync .zhengli-disk");
        onNotify(errMsg, "err");
        return;
      }
      const exportedObj = (res.exported || res.export) as Record<string, unknown> | undefined;
      const importedObj = (res.imported || res.import) as Record<string, unknown> | undefined;
      const exported = Number(res.exported_items ?? exportedObj?.exported_items ?? 0);
      const imported = Number(res.imported_items ?? importedObj?.imported_items ?? 0);
      const updated = Number(res.updated_items ?? importedObj?.updated_items ?? 0);
      onNotify(
        lang === "zh-CN"
          ? `双向同步完成：导出 ${exported} 条，导入/更新 ${imported + updated} 条`
          : `2-way sync complete: exported ${exported}, imported/updated ${imported + updated}`
      );
      await load(false);
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSyncingId(null);
    }
  };

  const openEditor = (vol: VolumeRecord) => {
    setEditingId(vol.volume_id);
    setEditLabel(vol.label || "");
    const m = vol.default_archive_mode as ArchiveMode;
    setEditArchiveMode(
      m === "in_place" || m === "move_new" || m === "copy_new" || m === "tag_only" ? m : "in_place"
    );
    setEditRenameEnabled(Boolean(vol.default_rename_enabled));
    setEditPreserveCtime(vol.preserve_ctime ?? true);
  };

  const saveEditor = async (volumeId: string) => {
    setSavingId(volumeId);
    try {
      const updated = await api.patchVolume(volumeId, {
        label: editLabel.trim(),
        default_archive_mode: editArchiveMode,
        default_rename_enabled: editRenameEnabled,
        preserve_ctime: editPreserveCtime,
      });
      setVolumes((prev) => prev.map((v) => (v.volume_id === volumeId ? updated : v)));
      setEditingId(null);
      onNotify(t(lang, "savedToast"));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSavingId(null);
    }
  };

  const onlineCount = volumes.filter((v) => v.is_online).length;
  const offlineCount = volumes.length - onlineCount;
  const totalIndexed = volumes.reduce((acc, v) => acc + (v.files_indexed || 0), 0);

  return (
    <div className="space-y-5 pb-8">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight text-slate-900">
            {t(lang, "volumesTitle")}
          </h1>
          <p className="mt-0.5 text-xs text-slate-500">{t(lang, "volumesSubtitle")}</p>
        </div>
        <button
          type="button"
          disabled={refreshing}
          onClick={handleRefreshMounted}
          className="inline-flex items-center gap-2 rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white shadow-xs transition hover:bg-blue-700 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
          {refreshing ? t(lang, "refreshingVolumes") : t(lang, "refreshVolumes")}
        </button>
      </div>

      {/* Remap / Checkpoint Imported Notice */}
      {remapBanner && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs font-medium text-emerald-900">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-600" />
            <span>{remapBanner}</span>
          </div>
          <button
            type="button"
            onClick={() => setRemapBanner("")}
            className="rounded p-1 text-emerald-700 hover:bg-emerald-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* KPI Strip */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs font-medium text-slate-500">
            {lang === "zh-CN" ? "已记住物理硬盘" : "Remembered Disks"}
          </div>
          <div className="tabular-nums mt-1 text-2xl font-bold text-slate-900">
            {volumes.length}
          </div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs font-medium text-slate-500">
            {lang === "zh-CN" ? "当前在线挂载" : "Online Mounted"}
          </div>
          <div className="tabular-nums mt-1 text-2xl font-bold text-emerald-600">
            {onlineCount}
          </div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs font-medium text-slate-500">
            {lang === "zh-CN" ? "离线可查硬盘" : "Offline (Searchable)"}
          </div>
          <div className="tabular-nums mt-1 text-2xl font-bold text-amber-600">
            {offlineCount}
          </div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs font-medium text-slate-500">
            {lang === "zh-CN" ? "跨盘记忆文件总数" : "Total Remembered Files"}
          </div>
          <div className="tabular-nums mt-1 text-2xl font-bold text-blue-600">
            {totalIndexed.toLocaleString()}
          </div>
        </div>
      </div>

      {/* Volume Cards */}
      {loading && volumes.length === 0 ? (
        <div className="rounded-2xl border border-slate-200 bg-white py-16 text-center text-xs text-slate-400">
          {lang === "zh-CN" ? "正在读取物理硬盘记忆库..." : "Loading physical disk memory..."}
        </div>
      ) : volumes.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-slate-300 bg-white py-16 text-center text-xs text-slate-500">
          <HardDrive className="mx-auto mb-3 h-8 w-8 text-slate-300" />
          <p>
            {lang === "zh-CN"
              ? "尚未记录任何物理硬盘。点击右上角「刷新已接入硬盘」或前往「整理工作台」扫描第一块硬盘。"
              : "No remembered disks yet. Click Refresh Mounted Disks or scan a folder in Workbench."}
          </p>
        </div>
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          {volumes.map((vol) => {
            const usedBytes = Math.max(0, (vol.total_bytes || 0) - (vol.free_bytes || 0));
            const usedPct =
              vol.total_bytes > 0 ? Math.min(100, Math.round((usedBytes / vol.total_bytes) * 100)) : 0;
            const strat = getStrategyMeta(vol);
            const isEditing = editingId === vol.volume_id;
            const shortSerial =
              vol.serial_number || (vol.volume_guid ? vol.volume_guid.slice(0, 18) : vol.volume_id);

            return (
              <article
                key={vol.volume_id}
                className={`flex flex-col justify-between rounded-2xl border bg-white p-5 shadow-2xs transition ${
                  vol.is_online ? "border-slate-200" : "border-amber-200/80 bg-slate-50/40"
                }`}
              >
                <div>
                  {/* Card Top Header */}
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-3">
                      <div
                        className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl font-mono text-sm font-bold shadow-2xs ${
                          vol.is_online
                            ? "bg-blue-600 text-white"
                            : "bg-slate-200 text-slate-600"
                        }`}
                      >
                        {vol.last_mount_letter ? vol.last_mount_letter.replace(/\\$/, "") : "HD"}
                      </div>
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <h2 className="truncate text-sm font-bold text-slate-900">
                            {vol.label ||
                              (lang === "zh-CN"
                                ? `未命名磁盘 (${vol.last_mount_letter || vol.volume_id.slice(0, 8)})`
                                : `Untitled Disk (${vol.last_mount_letter || vol.volume_id.slice(0, 8)})`)}
                          </h2>
                          <span
                            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                              vol.is_online
                                ? "bg-emerald-100 text-emerald-700"
                                : "bg-amber-100 text-amber-800"
                            }`}
                          >
                            {vol.is_online ? (
                              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                            ) : (
                              <WifiOff className="h-2.5 w-2.5" />
                            )}
                            {vol.is_online ? t(lang, "volOnline") : t(lang, "volOffline")}
                          </span>
                        </div>
                        <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-400">
                          <span>{vol.last_mount_letter || "—"}</span>
                          <span>·</span>
                          <span>{vol.fs_type || "NTFS"}</span>
                          <span>·</span>
                          <span title={vol.volume_guid || vol.volume_id}>ID: {shortSerial}</span>
                        </div>
                      </div>
                    </div>

                    <div className="text-right">
                      <div className="tabular-nums text-sm font-bold text-slate-900">
                        {(vol.files_indexed || 0).toLocaleString()}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {lang === "zh-CN" ? "已记忆文件" : "indexed files"}
                      </div>
                    </div>
                  </div>

                  {/* Capacity Bar */}
                  {vol.total_bytes > 0 && (
                    <div className="mt-4">
                      <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100">
                        <div
                          className={`h-full rounded-full ${
                            usedPct > 90
                              ? "bg-rose-500"
                              : vol.is_online
                              ? "bg-blue-600"
                              : "bg-slate-400"
                          }`}
                          style={{ width: `${usedPct}%` }}
                        />
                      </div>
                      <div className="tabular-nums mt-1.5 flex items-center justify-between text-[11px] text-slate-500">
                        <span>
                          {lang === "zh-CN" ? "已用" : "Used"} {formatBytes(usedBytes)} ({usedPct}%)
                        </span>
                        <span>
                          {lang === "zh-CN" ? "剩余" : "Free"} {formatBytes(vol.free_bytes)} /{" "}
                          {formatBytes(vol.total_bytes)}
                        </span>
                      </div>
                    </div>
                  )}

                  {/* Metadata & Checkpoint Sync Info */}
                  <div className="mt-3.5 grid gap-2 rounded-xl border border-slate-100 bg-slate-50/70 p-3 text-[11px] text-slate-600 sm:grid-cols-2">
                    <div className="flex items-center gap-1.5">
                      <Clock className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span className="truncate">
                        {lang === "zh-CN" ? "上次同步：" : "Last synced: "}
                        <strong className="font-medium text-slate-800">
                          {vol.checkpoint_synced_at
                            ? formatShortDate(vol.checkpoint_synced_at)
                            : lang === "zh-CN"
                            ? "尚未同步"
                            : "Never"}
                        </strong>
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Database className="h-3.5 w-3.5 shrink-0 text-indigo-500" />
                      <span className="truncate font-mono" title={vol.checkpoint_path}>
                        {vol.checkpoint_path || ".zhengli-disk"}
                      </span>
                    </div>
                    <div className="sm:col-span-2 flex flex-wrap items-center gap-2 pt-0.5 text-[10px]">
                      <span className="rounded bg-white px-2 py-0.5 font-medium text-slate-700 shadow-2xs">
                        {lang === "zh-CN" ? "默认去向：" : "Default: "}
                        {archiveModeLabel(vol.default_archive_mode, lang)}
                      </span>
                      <span className="rounded bg-white px-2 py-0.5 font-medium text-slate-700 shadow-2xs">
                        {lang === "zh-CN" ? "默认重命名：" : "Rename: "}
                        {vol.default_rename_enabled
                          ? lang === "zh-CN"
                            ? "开启"
                            : "ON"
                          : lang === "zh-CN"
                          ? "关闭"
                          : "OFF"}
                      </span>
                      <span className="rounded bg-emerald-50 px-2 py-0.5 font-medium text-emerald-700">
                        {vol.preserve_ctime
                          ? lang === "zh-CN"
                            ? "✓ 跨盘保留 ctime"
                            : "✓ Preserve ctime"
                          : lang === "zh-CN"
                          ? "仅保留 mtime"
                          : "mtime only"}
                      </span>
                    </div>
                  </div>

                  {/* Saved Disk Strategy Preview */}
                  {strat && (
                    <div className="mt-3 rounded-xl border border-indigo-100 bg-indigo-50/40 p-3 text-xs">
                      <div className="flex items-center gap-1.5 font-semibold text-indigo-950">
                        <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
                        <span>
                          {lang === "zh-CN" ? "本盘记忆策略：" : "Remembered Strategy: "}
                          {strat.title}
                        </span>
                      </div>
                      {strat.summary && (
                        <p className="mt-1 line-clamp-2 text-[11px] text-slate-600">{strat.summary}</p>
                      )}
                    </div>
                  )}

                  {/* Inline Preferences Editor */}
                  {isEditing && (
                    <div className="mt-3 space-y-2.5 rounded-xl border border-blue-200 bg-blue-50/40 p-3 text-xs">
                      <div className="font-semibold text-blue-950">{t(lang, "volEditPrefs")}</div>
                      <div className="grid gap-2 sm:grid-cols-2">
                        <div>
                          <label className="mb-1 block text-[11px] text-slate-600">
                            {lang === "zh-CN" ? "自定义卷标别名" : "Disk Label"}
                          </label>
                          <input
                            value={editLabel}
                            onChange={(e) => setEditLabel(e.target.value)}
                            className="w-full rounded-lg border border-blue-200 bg-white px-2.5 py-1.5 text-xs focus:border-blue-500 focus:outline-none"
                          />
                        </div>
                        <div>
                          <label className="mb-1 block text-[11px] text-slate-600">
                            {lang === "zh-CN" ? "默认归档模式" : "Default Archive Mode"}
                          </label>
                          <select
                            value={editArchiveMode}
                            onChange={(e) => setEditArchiveMode(e.target.value as ArchiveMode)}
                            className="w-full rounded-lg border border-blue-200 bg-white px-2.5 py-1.5 text-xs"
                          >
                            <option value="in_place">{t(lang, "wbModeInPlace")}</option>
                            <option value="move_new">{t(lang, "wbModeMoveNew")}</option>
                            <option value="copy_new">{t(lang, "wbModeCopyNew")}</option>
                            <option value="tag_only">{t(lang, "wbModeTagOnly")}</option>
                          </select>
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-700">
                        <label className="flex cursor-pointer items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={editRenameEnabled}
                            onChange={(e) => setEditRenameEnabled(e.target.checked)}
                            className="rounded border-slate-300 text-blue-600"
                          />
                          {lang === "zh-CN" ? "默认开启智能重命名" : "Enable smart rename by default"}
                        </label>
                        <label className="flex cursor-pointer items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={editPreserveCtime}
                            onChange={(e) => setEditPreserveCtime(e.target.checked)}
                            className="rounded border-slate-300 text-emerald-600"
                          />
                          {lang === "zh-CN" ? "跨盘保留创建时间 (ctime)" : "Preserve creation time (ctime)"}
                        </label>
                      </div>
                      <div className="flex justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => setEditingId(null)}
                          className="rounded-lg border border-slate-200 bg-white px-3 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50"
                        >
                          {t(lang, "cancel")}
                        </button>
                        <button
                          type="button"
                          disabled={savingId === vol.volume_id}
                          onClick={() => saveEditor(vol.volume_id)}
                          className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                        >
                          <Check className="h-3 w-3" />
                          {t(lang, "saveChanges")}
                        </button>
                      </div>
                    </div>
                  )}
                </div>

                {/* Per-Disk Actions */}
                <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3.5 text-xs">
                  <button
                    type="button"
                    disabled={!vol.is_online || syncingId === vol.volume_id}
                    onClick={() => handleSync(vol)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1.5 font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-45"
                    title={
                      vol.is_online
                        ? t(lang, "volSyncBoth")
                        : lang === "zh-CN"
                        ? "硬盘离线，接入后可双向同步"
                        : "Disk offline — reconnect to sync"
                    }
                  >
                    <RefreshCw
                      className={`h-3.5 w-3.5 ${syncingId === vol.volume_id ? "animate-spin" : ""}`}
                    />
                    {t(lang, "volSyncBoth")}
                  </button>

                  <button
                    type="button"
                    onClick={() => onBrowseVolume(vol.volume_id)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <FolderSearch className="h-3.5 w-3.5 text-blue-600" />
                    {t(lang, "volBrowseFiles")}
                  </button>

                  <button
                    type="button"
                    disabled={!vol.is_online || !vol.last_mount_letter}
                    onClick={() => vol.last_mount_letter && onOpenWorkbench(vol.last_mount_letter)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 font-semibold text-white hover:bg-blue-700 disabled:opacity-45"
                  >
                    {t(lang, "volContinueWorkbench")}
                    <ArrowRight className="h-3.5 w-3.5" />
                  </button>

                  <button
                    type="button"
                    onClick={() => (isEditing ? setEditingId(null) : openEditor(vol))}
                    className="ml-auto inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-slate-600 hover:bg-slate-50"
                    title={t(lang, "volEditPrefs")}
                  >
                    <Edit3 className="h-3.5 w-3.5" />
                    {t(lang, "volEditPrefs")}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
