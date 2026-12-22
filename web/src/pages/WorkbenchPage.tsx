import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Archive,
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  CopyCheck,
  Database,
  Eye,
  FolderSearch,
  FolderTree,
  HardDrive,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { api, formatBytes, formatShortDate } from "../api";
import { DiskAuditPanel } from "../components/DiskAuditPanel";
import { FilePreviewModal } from "../components/FilePreviewModal";
import { FolderPickerModal } from "../components/FolderPickerModal";
import { ItemDetailDrawer } from "../components/ItemDetailDrawer";
import { ThumbPreview } from "../components/ThumbPreview";
import { WorkbenchBranchA } from "../components/WorkbenchBranchA";
import { WorkbenchBranchB } from "../components/WorkbenchBranchB";
import { WorkbenchBranchC } from "../components/WorkbenchBranchC";
import { JOB_STATUS_LABELS, t } from "../i18n";
import type {
  AIHealth,
  AppSettings,
  DiskAuditReport,
  DiskOverviewResponse,
  DiskQuarantineResult,
  FileItem,
  Language,
  QuarantinedBatch,
  ScanJob,
  TaxonomyConfig,
  VolumeInspectResult,
  VolumeRecord,
} from "../types";

export interface WorkbenchPageProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  settings: AppSettings | null;
  jobs: ScanJob[];
  aiHealth: AIHealth | null;
  refreshSignal: number;
  initialPath?: string;
  onConsumeInitialPath?: () => void;
  onAiChecked: (h: AIHealth) => void;
  onRefresh: () => void;
  onNavigate: (tab: string, opts?: { volumeId?: string; path?: string }) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

type BranchId = "A" | "B" | "C" | "D";

const PASS1_UNLOCKED_PHASES = new Set([
  "pass1_done",
  "pass2_dedup",
  "pass2_done",
  "pass3_fast_tag",
  "pass3s_semantic",
  "pass3b_visual",
  "completed",
]);

const PASS2_UNLOCKED_PHASES = new Set([
  "pass2_done",
  "pass3_fast_tag",
  "pass3s_semantic",
  "pass3b_visual",
  "completed",
]);

const PASS3_DONE_PHASES = new Set(["completed"]);

function volumeDisplayName(v: VolumeRecord, lang: Language): string {
  if (v.label && v.label.trim()) return v.label.trim();
  if (v.last_mount_letter) {
    return lang === "zh-CN"
      ? `本地磁盘 (${v.last_mount_letter.replace(/\\$/, "")})`
      : `Local Disk (${v.last_mount_letter.replace(/\\$/, "")})`;
  }
  return v.volume_id.slice(0, 14);
}

interface PreviewState {
  item: FileItem;
  compareItem?: FileItem | null;
  list?: FileItem[];
}

export function WorkbenchPage({
  lang,
  taxonomy,
  settings,
  jobs,
  aiHealth,
  refreshSignal,
  initialPath,
  onConsumeInitialPath,
  onAiChecked,
  onRefresh,
  onNavigate,
  onNotify,
}: WorkbenchPageProps) {
  const isZh = lang === "zh-CN";
  const blurSensitive = settings?.blur_sensitive_thumbnails ?? false;

  const [branch, setBranch] = useState<BranchId>("A");
  const [branchCSeedPath, setBranchCSeedPath] = useState("");

  // Launcher & physical volumes
  const [volumes, setVolumes] = useState<VolumeRecord[]>([]);
  const [refreshingVolumes, setRefreshingVolumes] = useState(false);
  const [sourceDir, setSourceDir] = useState("");
  const [inspected, setInspected] = useState<VolumeInspectResult | null>(null);
  const [inspecting, setInspecting] = useState(false);
  const [recursive, setRecursive] = useState(true);
  const [fastFullDiskMode, setFastFullDiskMode] = useState(true);
  const [runPass3sSemantic, setRunPass3sSemantic] = useState(
    settings?.semantic_pass3s_enabled ?? true
  );
  const [useAi, setUseAi] = useState(true);
  const [showPassDetails, setShowPassDetails] = useState(false);

  const [auditing, setAuditing] = useState(false);
  const [auditReport, setAuditReport] = useState<DiskAuditReport | null>(null);
  const [startingScan, setStartingScan] = useState(false);
  const [startingStrata, setStartingStrata] = useState(false);
  const [sourcePickerOpen, setSourcePickerOpen] = useState(false);

  // Active full-disk job & overview
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [overview, setOverview] = useState<DiskOverviewResponse | null>(null);
  const [diskRefreshTick, setDiskRefreshTick] = useState(0);

  // Quarantine manager & undo banner
  const [quarantineDrawerOpen, setQuarantineDrawerOpen] = useState(false);
  const [quarantineBatches, setQuarantineBatches] = useState<QuarantinedBatch[]>([]);
  const [loadingQuarantine, setLoadingQuarantine] = useState(false);
  const [quarantining, setQuarantining] = useState(false);
  const [lastQuarantine, setLastQuarantine] = useState<DiskQuarantineResult | null>(null);
  const [busyBatchId, setBusyBatchId] = useState<string | null>(null);

  // Branch D sensitive items
  const [sensitiveItems, setSensitiveItems] = useState<FileItem[]>([]);
  const [loadingSensitive, setLoadingSensitive] = useState(false);

  // Shared ItemDetailDrawer & Universal FilePreviewModal
  const [drawerList, setDrawerList] = useState<FileItem[]>([]);
  const [drawerItemId, setDrawerItemId] = useState<string | null>(null);
  const [previewState, setPreviewState] = useState<PreviewState | null>(null);

  const inspectTimer = useRef<number | null>(null);
  const autoRecoveredRef = useRef(false);

  // Auto-recover latest active or completed full_disk job
  useEffect(() => {
    if (autoRecoveredRef.current || activeJobId || jobs.length === 0) return;
    const activeFull = jobs.find(
      (j) => j.job_mode === "full_disk" && (j.status === "running" || j.status === "paused")
    );
    const latestFull = jobs.find((j) => j.job_mode === "full_disk");
    const chosen = activeFull || latestFull || jobs[0];
    if (chosen) {
      autoRecoveredRef.current = true;
      setActiveJobId(chosen.id);
      if (!sourceDir.trim() && chosen.source_dir) {
        setSourceDir(chosen.source_dir);
      }
    }
  }, [jobs, activeJobId, sourceDir]);

  const activeJob = useMemo(() => {
    if (activeJobId) {
      return jobs.find((j) => j.id === activeJobId) || overview?.job || null;
    }
    return jobs.find((j) => j.job_mode === "full_disk") || jobs[0] || overview?.job || null;
  }, [activeJobId, jobs, overview?.job]);

  const activeVisualJob = useMemo(
    () =>
      jobs.find(
        (j) =>
          j.job_mode === "visual_grid" && (j.status === "running" || j.status === "paused")
      ) || null,
    [jobs]
  );

  const activeVideoJob = useMemo(
    () =>
      jobs.find(
        (j) =>
          j.job_mode === "video_tag" && (j.status === "running" || j.status === "paused")
      ) || null,
    [jobs]
  );

  const activeVolume = useMemo<VolumeRecord | null>(() => {
    if (inspected?.volume) return inspected.volume;
    if (activeJob?.volume_id) {
      return volumes.find((v) => v.volume_id === activeJob.volume_id) || null;
    }
    return null;
  }, [inspected, activeJob, volumes]);

  const activeRoot = useMemo(
    () => sourceDir.trim() || activeJob?.source_dir || "",
    [sourceDir, activeJob?.source_dir]
  );

  const summary = overview?.summary;

  const pass1Unlocked = useMemo(() => {
    const phase = activeJob?.phase || "";
    return (
      PASS1_UNLOCKED_PHASES.has(phase) ||
      activeJob?.status === "completed" ||
      (summary?.total_files || 0) > 0
    );
  }, [activeJob?.phase, activeJob?.status, summary?.total_files]);

  const pass2Unlocked = useMemo(() => {
    const phase = activeJob?.phase || "";
    return (
      PASS2_UNLOCKED_PHASES.has(phase) ||
      activeJob?.status === "completed" ||
      (overview?.dup_folders_count || 0) > 0 ||
      (summary?.exact_dup_groups || 0) > 0
    );
  }, [
    activeJob?.phase,
    activeJob?.status,
    overview?.dup_folders_count,
    summary?.exact_dup_groups,
  ]);

  const pass3Done = useMemo(() => {
    const phase = activeJob?.phase || "";
    return PASS3_DONE_PHASES.has(phase) || activeJob?.status === "completed";
  }, [activeJob?.phase, activeJob?.status]);

  const loadVolumes = useCallback(async (refresh = false) => {
    try {
      const list = await api.listVolumes(refresh);
      setVolumes(list);
    } catch {
      // graceful fallback
    }
  }, []);

  useEffect(() => {
    loadVolumes(true);
  }, [loadVolumes]);

  const runInspect = useCallback(async (targetPath: string) => {
    const cleaned = targetPath.trim();
    if (!cleaned) {
      setInspected(null);
      return;
    }
    setInspecting(true);
    try {
      const res = await api.inspectVolume(cleaned);
      setInspected(res);
    } catch {
      setInspected(null);
    } finally {
      setInspecting(false);
    }
  }, []);

  useEffect(() => {
    if (initialPath && initialPath.trim()) {
      const clean = initialPath.trim();
      setSourceDir(clean);
      runInspect(clean);
      onConsumeInitialPath?.();
    }
  }, [initialPath, onConsumeInitialPath, runInspect]);

  const handleRefreshVolumes = async () => {
    setRefreshingVolumes(true);
    try {
      const res = await api.refreshVolumes();
      setVolumes(res.volumes);
      if (sourceDir.trim()) runInspect(sourceDir.trim());
      onNotify(
        isZh
          ? `已刷新 ${res.volumes.length} 块硬盘${
              res.remapped_items > 0 ? `，自动重映射 ${res.remapped_items} 条记录` : ""
            }`
          : `Refreshed ${res.volumes.length} disk(s)`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setRefreshingVolumes(false);
    }
  };

  const handleSourceChange = (val: string, immediate = false) => {
    setSourceDir(val);
    if (inspectTimer.current) window.clearTimeout(inspectTimer.current);
    if (immediate) {
      runInspect(val);
    } else {
      inspectTimer.current = window.setTimeout(() => runInspect(val), 450);
    }
  };

  const loadOverview = useCallback(async () => {
    try {
      const res = await api.diskOverview({
        volume_id: activeVolume?.volume_id || undefined,
        job_id: activeJob?.job_mode === "full_disk" ? activeJob.id : undefined,
        path_prefix: activeRoot || undefined,
      });
      setOverview(res);
    } catch {
      // ignore if empty
    }
  }, [activeVolume?.volume_id, activeJob?.id, activeJob?.job_mode, activeRoot]);

  useEffect(() => {
    loadOverview();
  }, [loadOverview, refreshSignal, diskRefreshTick]);

  const loadQuarantineBatches = useCallback(async () => {
    setLoadingQuarantine(true);
    try {
      const res = await api.diskQuarantineBatches();
      setQuarantineBatches(res.batches || []);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoadingQuarantine(false);
    }
  }, [onNotify]);

  useEffect(() => {
    if (quarantineDrawerOpen) loadQuarantineBatches();
  }, [quarantineDrawerOpen, loadQuarantineBatches, diskRefreshTick]);

  const loadSensitiveItems = useCallback(async () => {
    setLoadingSensitive(true);
    try {
      const res = await api.listItems({
        sensitive: true,
        volume_id: activeVolume?.volume_id || undefined,
        limit: 60,
        sort: "size_desc",
      });
      setSensitiveItems(res.items || []);
    } catch {
      // ignore
    } finally {
      setLoadingSensitive(false);
    }
  }, [activeVolume?.volume_id]);

  useEffect(() => {
    if (branch === "D") loadSensitiveItems();
  }, [branch, loadSensitiveItems, refreshSignal, diskRefreshTick]);

  const handleQuickAudit = async () => {
    if (!sourceDir.trim()) {
      onNotify(isZh ? "请先选择硬盘或文件夹" : "Please pick a disk or folder first", "err");
      return;
    }
    setAuditing(true);
    try {
      const report = await api.auditDisk({ source_dir: sourceDir.trim(), recursive });
      setAuditReport(report);
      onNotify(
        isZh
          ? `体检完成：${report.total_files.toLocaleString()} 个文件 (${formatBytes(report.total_bytes)})`
          : `Audit complete: ${report.total_files.toLocaleString()} files`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setAuditing(false);
    }
  };

  const handleStartFullDiskScan = async () => {
    if (!sourceDir.trim()) {
      onNotify(isZh ? "请先选择要分析的硬盘或文件夹" : "Please pick a disk or folder first", "err");
      return;
    }
    setStartingScan(true);
    try {
      const job = await api.diskScan({
        source_dir: sourceDir.trim(),
        recursive,
        run_pass3a_tags: true,
        run_pass3b_ai_visual: !fastFullDiskMode,
        run_pass3s_semantic: runPass3sSemantic,
      });
      setActiveJobId(job.id);
      setBranch("A");
      setDiskRefreshTick((n) => n + 1);
      onRefresh();
      onNotify(
        isZh
          ? "整盘渐进分析已启动，Pass 1 完成后即刻解锁大文件与风险分析"
          : "Full-disk scan started"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setStartingScan(false);
    }
  };

  const handleQuarantine = async (payload: { item_ids?: string[]; dir_paths?: string[] }) => {
    if (
      (!payload.item_ids || payload.item_ids.length === 0) &&
      (!payload.dir_paths || payload.dir_paths.length === 0)
    ) {
      return;
    }
    setQuarantining(true);
    try {
      const res = await api.diskQuarantine({ ...payload, same_volume: true });
      setLastQuarantine(res);
      setDiskRefreshTick((n) => n + 1);
      onRefresh();
      if (res.errors?.length) {
        onNotify(
          isZh
            ? `已隔离 ${res.moved} 项（${formatBytes(res.reclaimed_bytes)}），有 ${res.errors.length} 个错误`
            : `Quarantined ${res.moved} item(s), ${res.errors.length} error(s)`,
          "err"
        );
      } else {
        onNotify(
          isZh
            ? `已零拷贝移入同盘安全隔离区：${res.moved} 项（${formatBytes(res.reclaimed_bytes)}），可随时撤销`
            : `Quarantined ${res.moved} item(s) — 1-click undo ready`
        );
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setQuarantining(false);
    }
  };

  const handleUndoQuarantineBatch = async (batchId: string) => {
    if (!batchId) return;
    setBusyBatchId(batchId);
    try {
      const res = await api.undoBatch(batchId);
      if (lastQuarantine?.batch_id === batchId) setLastQuarantine(null);
      setDiskRefreshTick((n) => n + 1);
      onRefresh();
      onNotify(
        isZh
          ? `已撤销隔离并还原 ${res.reverted} 项`
          : `Restored ${res.reverted} item(s)`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setBusyBatchId(null);
    }
  };

  const handleTrashQuarantineBatch = async (batchId: string) => {
    if (!window.confirm(t(lang, "v8ConfirmTrashBatch"))) return;
    setBusyBatchId(batchId);
    try {
      const res = await api.diskTrashQuarantineBatch(batchId);
      if (lastQuarantine?.batch_id === batchId) setLastQuarantine(null);
      setDiskRefreshTick((n) => n + 1);
      onRefresh();
      onNotify(
        isZh
          ? `已将 ${res.trashed} 项移入回收站（${formatBytes(res.reclaimed_bytes)}）`
          : `Moved ${res.trashed} item(s) to Recycle Bin`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setBusyBatchId(null);
    }
  };

  const openDrawerFor = (item: FileItem, list?: FileItem[]) => {
    setDrawerList(list && list.length > 0 ? list : [item]);
    setDrawerItemId(item.id);
  };

  const openPreviewFor = (item: FileItem, list?: FileItem[]) => {
    setPreviewState({ item, compareItem: null, list: list && list.length > 0 ? list : undefined });
  };

  const openCompareFor = (keepItem: FileItem, candidateItem: FileItem) => {
    setPreviewState({ item: keepItem, compareItem: candidateItem });
  };

  const drawerIdx = drawerItemId ? drawerList.findIndex((x) => x.id === drawerItemId) : -1;
  const previewIdx =
    previewState && !previewState.compareItem && previewState.list
      ? previewState.list.findIndex((x) => x.id === previewState.item.id)
      : -1;

  const passMetrics = activeJob?.pass_metrics || {};
  const totalDupReclaimable =
    (overview?.dup_folders_reclaimable_bytes || 0) +
    (summary?.exact_dup_reclaimable_bytes || 0);

  const pass1State =
    activeJob?.phase === "pass1_space" ? "running" : pass1Unlocked ? "done" : "idle";
  const pass2State =
    activeJob?.phase === "pass2_dedup" ? "running" : pass2Unlocked ? "done" : "idle";
  const pass3State =
    activeJob?.phase === "pass3_fast_tag" ||
    activeJob?.phase === "pass3s_semantic" ||
    activeJob?.phase === "pass3b_visual"
      ? "running"
      : pass3Done
      ? "done"
      : "idle";

  const branchTabs: Array<{
    id: BranchId;
    label: string;
    counter: string;
    sub: string;
    icon: typeof HardDrive;
  }> = [
    {
      id: "A",
      label: isZh ? "A · 大文件与风险" : "A · Large & Risk",
      counter: formatBytes(summary?.large_files_bytes || 0),
      sub: isZh
        ? `${(summary?.large_files_count || 0).toLocaleString()} 个`
        : `${(summary?.large_files_count || 0).toLocaleString()}`,
      icon: HardDrive,
    },
    {
      id: "B",
      label: isZh ? "B · 重复清理" : "B · Duplicates",
      counter: formatBytes(totalDupReclaimable),
      sub: isZh
        ? `${(overview?.dup_folders_count || 0) + (summary?.exact_dup_groups || 0)} 组精确`
        : `${(overview?.dup_folders_count || 0) + (summary?.exact_dup_groups || 0)} exact`,
      icon: CopyCheck,
    },
    {
      id: "C",
      label: isZh ? "C · 整理规划" : "C · Organize",
      counter: (summary?.unorganized_count || 0).toLocaleString(),
      sub: isZh ? "待整理" : "pending",
      icon: FolderTree,
    },
    {
      id: "D",
      label: isZh ? "D · 敏感与 AI 工作区" : "D · Sensitive & AI",
      counter: (summary?.sensitive_count || 0).toLocaleString(),
      sub: isZh ? "敏感标记" : "sensitive",
      icon: Bot,
    },
  ];

  return (
    <div className="flex flex-col gap-4 pb-8">
      {/* Page Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight text-slate-900">
            {isZh ? "整盘分析工作台" : "Disk Analysis Workbench"}
          </h1>
          <p className="mt-0.5 text-xs text-slate-500">
            {isZh
              ? "先看大文件与风险，再核验重复副本，最后用预设策略预览并安全整理"
              : "Inspect large files & risk, verify exact duplicates, then preview & organize safely"}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setQuarantineDrawerOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-full border border-slate-200/80 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-2xs transition hover:border-slate-300 hover:bg-slate-50"
          >
            <Archive className="h-3.5 w-3.5 text-slate-500" />
            {t(lang, "v8QuarantineManager")}
            {(summary?.quarantined_count || 0) > 0 && (
              <span className="tabular-nums rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-700">
                {summary?.quarantined_count}
              </span>
            )}
          </button>

          <button
            type="button"
            onClick={() => onNavigate("volumes")}
            className="inline-flex items-center gap-2 rounded-full border border-slate-200/80 bg-white px-3 py-1.5 text-xs shadow-2xs transition hover:border-blue-200 hover:bg-blue-50/40"
          >
            <HardDrive className="h-3.5 w-3.5 text-blue-600" />
            {activeVolume ? (
              <>
                <span
                  className={`h-2 w-2 rounded-full ${
                    activeVolume.is_online ? "bg-emerald-500" : "bg-amber-400"
                  }`}
                />
                <span className="font-medium text-slate-800">
                  {volumeDisplayName(activeVolume, lang)}
                </span>
                {activeVolume.last_mount_letter && (
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                    {activeVolume.last_mount_letter}
                  </span>
                )}
              </>
            ) : (
              <span className="text-slate-600">
                {isZh
                  ? `硬盘记忆库 (${volumes.filter((v) => v.is_online).length}/${volumes.length})`
                  : `Disks (${volumes.filter((v) => v.is_online).length}/${volumes.length})`}
              </span>
            )}
          </button>
        </div>
      </div>

      {/* Calm Unified Scan Launcher Card */}
      <section className="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-2xs">
        {volumes.length > 0 && (
          <div className="mb-3 flex flex-wrap items-center gap-1.5">
            <span className="mr-1 text-[11px] font-medium text-slate-500">
              {isZh ? "快速选盘：" : "Drives:"}
            </span>
            {volumes.map((vol) => {
              const selected = activeVolume?.volume_id === vol.volume_id;
              return (
                <button
                  key={vol.volume_id}
                  type="button"
                  onClick={() => {
                    if (vol.is_online && vol.last_mount_letter) {
                      handleSourceChange(vol.last_mount_letter, true);
                    } else {
                      onNavigate("library", { volumeId: vol.volume_id });
                    }
                  }}
                  className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
                    selected
                      ? "border-blue-600 bg-blue-50 text-blue-700"
                      : vol.is_online
                      ? "border-slate-200/80 bg-slate-50 text-slate-700 hover:border-blue-200 hover:bg-white"
                      : "border-slate-200/80 bg-slate-50/50 text-slate-400"
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      vol.is_online ? "bg-emerald-500" : "bg-amber-400"
                    }`}
                  />
                  <span className="font-mono font-semibold">
                    {vol.last_mount_letter ? vol.last_mount_letter.replace(/\\$/, "") : "HD"}
                  </span>
                  <span className="max-w-[110px] truncate">{volumeDisplayName(vol, lang)}</span>
                </button>
              );
            })}
            <button
              type="button"
              disabled={refreshingVolumes}
              onClick={handleRefreshVolumes}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200/80 bg-white px-2 py-1 text-[10.5px] text-slate-500 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3 w-3 ${refreshingVolumes ? "animate-spin" : ""}`} />
              {t(lang, "refreshVolumes")}
            </button>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[260px] flex-1">
            <FolderSearch className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
            <input
              value={sourceDir}
              onChange={(e) => handleSourceChange(e.target.value, false)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  runInspect(sourceDir);
                }
              }}
              placeholder={
                isZh
                  ? "输入或选择硬盘 / 文件夹路径（如 E:\\），启动渐进式分析"
                  : "Pick a drive (e.g. E:\\) or folder"
              }
              className="w-full rounded-xl border border-slate-200 py-2 pl-9 pr-3 text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
            />
          </div>

          <button
            type="button"
            onClick={() => setSourcePickerOpen(true)}
            className="rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-slate-100"
          >
            {t(lang, "browse")}
          </button>

          <button
            type="button"
            disabled={auditing || !sourceDir.trim()}
            onClick={handleQuickAudit}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-slate-50 disabled:opacity-45"
          >
            <HardDrive className={`h-3.5 w-3.5 ${auditing ? "animate-pulse" : ""}`} />
            {auditing ? t(lang, "diskAuditing") : isZh ? "快速体检" : "Quick Audit"}
          </button>

          <button
            type="button"
            disabled={startingScan || !sourceDir.trim()}
            onClick={handleStartFullDiskScan}
            className="inline-flex items-center gap-1.5 rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white shadow-xs transition hover:bg-blue-700 disabled:opacity-45"
          >
            <Play className="h-3.5 w-3.5 fill-current" />
            {startingScan ? t(lang, "v8StartingFullScan") : t(lang, "v8StartFullScan")}
          </button>
        </div>

        {/* Clean Scan Options Row */}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-slate-600">
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={fastFullDiskMode}
                onChange={(e) => setFastFullDiskMode(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              <span className="font-medium text-slate-800">{t(lang, "v8FastModeLabel")}</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={runPass3sSemantic}
                onChange={(e) => setRunPass3sSemantic(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              <span>{t(lang, "v9Pass3sToggle")}</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={recursive}
                onChange={(e) => setRecursive(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              <span>{isZh ? "包含子目录" : "Recursive"}</span>
            </label>
          </div>

          {!inspecting && inspected?.volume && (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] text-slate-600">
              <Database className="h-3 w-3 text-emerald-600" />
              {inspected.memory_items > 0
                ? isZh
                  ? `已记忆 ${inspected.memory_items.toLocaleString()} 项`
                  : `${inspected.memory_items.toLocaleString()} indexed`
                : isZh
                ? "新盘待建立记忆"
                : "New volume"}
            </span>
          )}
        </div>

        {/* Compact Progressive Stepper */}
        {activeJob && (
          <div className="mt-3 rounded-xl border border-slate-200/80 bg-slate-50/70 px-3 py-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  { label: isZh ? "空间普查" : "Pass 1", state: pass1State },
                  { label: isZh ? "去重校验" : "Pass 2", state: pass2State },
                  { label: isZh ? "规则快标" : "Pass 3A", state: pass3State },
                  {
                    label: isZh ? "语义索引" : "Pass 3S",
                    state:
                      activeJob.phase === "pass3s_semantic"
                        ? "running"
                        : passMetrics.pass3s_skipped
                        ? "idle"
                        : pass3Done ||
                          Number(passMetrics.pass3s_visual_indexed || 0) > 0 ||
                          Number(passMetrics.pass3s_doc_indexed || 0) > 0
                        ? "done"
                        : "idle",
                  },
                ].map((ps, idx) => (
                  <div key={ps.label} className="flex items-center gap-1.5">
                    {idx > 0 && <ChevronRight className="h-3 w-3 text-slate-300" />}
                    <span
                      className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                        ps.state === "running"
                          ? "border-blue-300 bg-blue-50 text-blue-700"
                          : ps.state === "done"
                          ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                          : "border-slate-200 bg-white text-slate-500"
                      }`}
                    >
                      {ps.state === "running" ? (
                        <RefreshCw className="h-3 w-3 animate-spin" />
                      ) : ps.state === "done" ? (
                        <Check className="h-3 w-3" />
                      ) : (
                        <Clock className="h-3 w-3 opacity-60" />
                      )}
                      {ps.label}
                    </span>
                  </div>
                ))}
              </div>

              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setShowPassDetails((v) => !v)}
                  className="inline-flex items-center gap-0.5 rounded-md px-2 py-0.5 text-[10.5px] text-slate-500 hover:bg-slate-200/60"
                >
                  {isZh ? "统计明细" : "Metrics"}
                  {showPassDetails ? (
                    <ChevronDown className="h-3 w-3" />
                  ) : (
                    <ChevronRight className="h-3 w-3" />
                  )}
                </button>
                <span className="rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[10.5px] font-medium text-slate-600">
                  {JOB_STATUS_LABELS[activeJob.status]?.[lang] || activeJob.status}
                </span>
                {activeJob.status === "running" && (
                  <button
                    type="button"
                    onClick={async () => {
                      await api.pauseJob(activeJob.id);
                      onRefresh();
                    }}
                    className="rounded-md border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-100"
                    title={t(lang, "pause")}
                  >
                    <Pause className="h-3 w-3" />
                  </button>
                )}
                {activeJob.status === "paused" && (
                  <button
                    type="button"
                    onClick={async () => {
                      await api.resumeJob(activeJob.id);
                      onRefresh();
                    }}
                    className="rounded-md bg-blue-600 p-1 text-white hover:bg-blue-700"
                    title={t(lang, "resume")}
                  >
                    <Play className="h-3 w-3 fill-current" />
                  </button>
                )}
                {(activeJob.status === "running" || activeJob.status === "paused") && (
                  <button
                    type="button"
                    onClick={async () => {
                      await api.cancelJob(activeJob.id);
                      onRefresh();
                    }}
                    className="rounded-md border border-rose-200 bg-white p-1 text-rose-600 hover:bg-rose-50"
                    title={t(lang, "cancel")}
                  >
                    <Square className="h-3 w-3" />
                  </button>
                )}
              </div>
            </div>

            {showPassDetails && (
              <div className="tabular-nums mt-2 flex flex-wrap gap-x-4 gap-y-1 border-t border-slate-200/70 pt-2 text-[10.5px] text-slate-500">
                <span>
                  Pass 1: {Number(passMetrics.pass1_files || 0).toLocaleString()} ({Number(passMetrics.pass1_sec || 0).toFixed(1)}s)
                </span>
                <span>
                  {isZh ? "跳过唯一大小哈希" : "Skipped unique"}: {Number(passMetrics.pass2_skipped_unique || 0).toLocaleString()}
                </span>
                <span>
                  {isZh ? "全哈希" : "Full hash"}: {Number(passMetrics.pass2_hashed_full || 0).toLocaleString()}
                </span>
                <span>
                  {isZh ? "重复目录组" : "Dup folders"}: {Number(passMetrics.dup_folder_groups || 0).toLocaleString()}
                </span>
                <span>
                  {isZh ? "快标" : "Fast tags"}: {Number(passMetrics.pass3a_tagged || 0).toLocaleString()}
                </span>
                <span>
                  {isZh ? "语义向量" : "Semantic"}: {Number(passMetrics.pass3s_visual_indexed || 0)}/{Number(passMetrics.pass3s_doc_indexed || 0)}
                </span>
              </div>
            )}
          </div>
        )}

        {/* Non-blocking AI Offline Notice */}
        {aiHealth && !aiHealth.reachable && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900">
            <span className="inline-flex items-center gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-600" />
              {isZh
                ? "本地 Strata 暂未启动 — 大文件分析、精确去重与预设整理均零显存可用；仅 AI 智能定制或网格细标需要启动模型。"
                : "Strata is offline — large files, dedup, and presets run with zero VRAM."}
            </span>
            {aiHealth.provider === "strata" && (
              <button
                type="button"
                disabled={startingStrata}
                onClick={async () => {
                  setStartingStrata(true);
                  try {
                    const res = await api.startStrata();
                    if (res.health) onAiChecked(res.health);
                    if (res.ok) onNotify(isZh ? "已启动本机 Strata 服务" : "Started Strata");
                    else onNotify(res.error || "Failed to start Strata", "err");
                  } catch (err) {
                    onNotify(err instanceof Error ? err.message : String(err), "err");
                  } finally {
                    setStartingStrata(false);
                  }
                }}
                className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
              >
                <Play className="h-3 w-3 fill-current" />
                {startingStrata ? t(lang, "startingStrata") : t(lang, "startStrataBtn")}
              </button>
            )}
          </div>
        )}
      </section>

      {/* Optional Quick Audit Panel */}
      {auditReport && (
        <DiskAuditPanel
          report={auditReport}
          lang={lang}
          onClose={() => setAuditReport(null)}
          onStartScan={handleStartFullDiskScan}
        />
      )}

      {/* Quarantine 1-Click Undo Banner */}
      {lastQuarantine && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-950">
          <span className="inline-flex items-center gap-2">
            <Archive className="h-4 w-4 text-amber-600" />
            {isZh
              ? `已安全隔离 ${lastQuarantine.moved} 项（${formatBytes(lastQuarantine.reclaimed_bytes)}），可随时一键还原`
              : `Quarantined ${lastQuarantine.moved} item(s) (${formatBytes(lastQuarantine.reclaimed_bytes)})`}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busyBatchId === lastQuarantine.batch_id}
              onClick={() => handleUndoQuarantineBatch(lastQuarantine.batch_id)}
              className="inline-flex items-center gap-1 rounded-lg bg-amber-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-amber-700 disabled:opacity-50"
            >
              <RotateCcw className="h-3 w-3" />
              {t(lang, "v8UndoQuarantine")}
            </button>
            <button
              type="button"
              onClick={() => setQuarantineDrawerOpen(true)}
              className="rounded-lg border border-amber-200 bg-white px-2.5 py-1 text-[11px] font-medium text-amber-900 hover:bg-amber-100"
            >
              {t(lang, "v8QuarantineManager")}
            </button>
            <button
              type="button"
              onClick={() => setLastQuarantine(null)}
              className="rounded p-1 text-amber-700 hover:bg-amber-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* Unified Calm 4-Branch Segmented Tab Bar */}
      <nav
        aria-label="Workbench Branches"
        className="grid grid-cols-2 gap-1.5 rounded-2xl border border-slate-200/80 bg-slate-100/80 p-1.5 lg:grid-cols-4"
      >
        {branchTabs.map((tb) => {
          const Icon = tb.icon;
          const active = branch === tb.id;
          return (
            <button
              key={tb.id}
              type="button"
              onClick={() => setBranch(tb.id)}
              className={`flex items-center justify-between gap-2 rounded-xl px-3.5 py-2.5 text-left transition ${
                active
                  ? "bg-white text-slate-900 shadow-xs ring-1 ring-slate-200/80"
                  : "text-slate-600 hover:bg-white/60 hover:text-slate-900"
              }`}
            >
              <div className="flex min-w-0 items-center gap-2">
                <Icon
                  className={`h-4 w-4 shrink-0 ${active ? "text-blue-600" : "text-slate-400"}`}
                />
                <div className="min-w-0">
                  <div className={`truncate text-xs font-semibold ${active ? "text-blue-600" : ""}`}>
                    {tb.label}
                  </div>
                  <div className="truncate text-[10.5px] text-slate-400">{tb.sub}</div>
                </div>
              </div>
              <span
                className={`tabular-nums shrink-0 rounded-full px-2 py-0.5 font-mono text-[11px] font-semibold ${
                  active ? "bg-blue-50 text-blue-700" : "bg-slate-200/70 text-slate-600"
                }`}
              >
                {tb.counter}
              </span>
            </button>
          );
        })}
      </nav>

      {/* Branch A */}
      {branch === "A" && (
        <WorkbenchBranchA
          lang={lang}
          activeRoot={activeRoot}
          volumeId={activeVolume?.volume_id}
          refreshSignal={refreshSignal + diskRefreshTick}
          quarantining={quarantining}
          onQuarantine={handleQuarantine}
          onSelectForBranchC={(dirPath) => {
            setBranchCSeedPath(dirPath);
            setBranch("C");
            onNotify(
              isZh
                ? `已将目录带入分支 C 整理：${dirPath}`
                : `Loaded folder into Branch C: ${dirPath}`
            );
          }}
          onPreviewFile={openPreviewFor}
          onInspectFile={openDrawerFor}
          onNotify={onNotify}
        />
      )}

      {/* Branch B */}
      {branch === "B" && (
        <WorkbenchBranchB
          lang={lang}
          activeRoot={activeRoot}
          volumeId={activeVolume?.volume_id}
          pass2Unlocked={pass2Unlocked}
          blurSensitive={blurSensitive}
          refreshSignal={refreshSignal + diskRefreshTick}
          quarantining={quarantining}
          initialPhashThreshold={settings?.phash_threshold ?? 8}
          initialSemanticThreshold={settings?.semantic_similarity_threshold ?? 0.88}
          onQuarantine={handleQuarantine}
          onPreviewFile={openPreviewFor}
          onCompare={openCompareFor}
          onInspectFile={openDrawerFor}
          onNotify={onNotify}
        />
      )}

      {/* Branch C */}
      {branch === "C" && (
        <WorkbenchBranchC
          lang={lang}
          taxonomy={taxonomy}
          settings={settings}
          activeRoot={activeRoot}
          activeJobId={activeJob?.id}
          volumeId={activeVolume?.volume_id}
          activeVolume={activeVolume}
          activeVisualJob={activeVisualJob}
          activeVideoJob={activeVideoJob}
          initialPathPrefix={branchCSeedPath}
          onConsumePathPrefix={() => setBranchCSeedPath("")}
          useAi={useAi}
          onUseAiChange={setUseAi}
          refreshSignal={refreshSignal + diskRefreshTick}
          onPreviewFile={openPreviewFor}
          onInspectFile={openDrawerFor}
          onRefresh={onRefresh}
          onAfterExecute={() => {
            setDiskRefreshTick((n) => n + 1);
            onRefresh();
            loadVolumes(false);
          }}
          onNavigate={onNavigate}
          onNotify={onNotify}
        />
      )}

      {/* Branch D: Crisp Sensitive Overview & AI Workspace Handoff */}
      {branch === "D" && (
        <div className="grid gap-4 lg:grid-cols-12">
          <section className="flex flex-col justify-between rounded-2xl border border-slate-200/80 bg-white p-5 shadow-2xs lg:col-span-5">
            <div>
              <div className="mb-3 inline-flex h-10 w-10 items-center justify-center rounded-xl bg-blue-50 text-blue-600">
                <Bot className="h-5 w-5" />
              </div>
              <h2 className="text-base font-semibold text-slate-900">
                {isZh ? "AI 智能工作区深度分析" : "AI Workspace Deep Analysis"}
              </h2>
              <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
                {isZh
                  ? "将当前硬盘/目录一键挂载至本地 Qwen4 Agent 工作区：查询目录空间分布、排查重复文件夹、汇总表格清单或对比文档内容。所有磁盘写入操作均需确认并支持一键撤销。"
                  : "Attach the active drive/folder to the Qwen4 Agent Workspace for deep analysis, spreadsheet summaries, and document comparison."}
              </p>

              {activeRoot && (
                <div className="mt-3 rounded-xl border border-slate-200/80 bg-slate-50 px-3 py-2 font-mono text-[11px] text-slate-700">
                  <span className="text-slate-400">{isZh ? "待带入路径：" : "Scope: "}</span>
                  {activeRoot}
                </div>
              )}
            </div>

            <div className="mt-5 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => onNavigate("workspace", { path: activeRoot || undefined })}
                className="inline-flex flex-1 items-center justify-center gap-2 rounded-xl bg-blue-600 px-4 py-2.5 text-xs font-semibold text-white transition hover:bg-blue-700"
              >
                <Sparkles className="h-4 w-4" />
                {t(lang, "v8OpenWorkspaceDeep")}
              </button>
              <button
                type="button"
                onClick={() => setQuarantineDrawerOpen(true)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <Archive className="h-3.5 w-3.5 text-slate-500" />
                {t(lang, "v8QuarantineManager")} ({summary?.quarantined_count || 0})
              </button>
            </div>
          </section>

          <section className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-2xs lg:col-span-7">
            <div className="mb-3 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <ShieldAlert className="h-4 w-4 text-rose-600" />
                <h3 className="text-sm font-semibold text-slate-900">
                  {isZh ? "敏感标记文件清单" : "Flagged Sensitive Files"}
                </h3>
                <span className="tabular-nums rounded-full bg-rose-50 px-2 py-0.5 text-[10.5px] font-semibold text-rose-700 ring-1 ring-rose-200/80">
                  {(summary?.sensitive_count || sensitiveItems.length).toLocaleString()}
                </span>
              </div>
              <button
                type="button"
                onClick={loadSensitiveItems}
                className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50"
              >
                {isZh ? "刷新" : "Refresh"}
              </button>
            </div>

            <div className="mb-3 rounded-xl border border-slate-200/80 bg-slate-50 px-3.5 py-2 text-[11px] text-slate-600">
              {isZh
                ? "默认允许正常预览与检索，仅在「设置」中手动开启隐私模糊或脱敏开关时才进行遮罩。"
                : "Normal preview & search are enabled by default; opt-in blur/masking toggles live in Settings."}
            </div>

            <div className="max-h-[340px] space-y-1.5 overflow-y-auto">
              {loadingSensitive && sensitiveItems.length === 0 ? (
                <div className="py-10 text-center text-xs text-slate-400">
                  {isZh ? "正在加载敏感文件列表..." : "Loading sensitive items..."}
                </div>
              ) : sensitiveItems.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-200 py-10 text-center text-xs text-slate-400">
                  {isZh ? "当前范围内未检测到标记为敏感的文件。" : "No sensitive files detected."}
                </div>
              ) : (
                sensitiveItems.map((it) => (
                  <div
                    key={it.id}
                    className="flex items-center gap-3 rounded-xl border border-slate-200/70 px-3 py-2 text-xs transition hover:bg-slate-50"
                  >
                    <button
                      type="button"
                      onClick={() => openPreviewFor(it, sensitiveItems)}
                      className="h-10 w-12 shrink-0 overflow-hidden rounded-md border border-slate-200"
                    >
                      <ThumbPreview
                        item={it}
                        blurSensitive={blurSensitive}
                        lang={lang}
                        aspectClass="h-10 w-12"
                        compact
                      />
                    </button>
                    <button
                      type="button"
                      onClick={() => openDrawerFor(it, sensitiveItems)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="truncate font-medium text-slate-900 hover:text-blue-600">
                        {it.original_name}
                      </div>
                      <div className="truncate font-mono text-[10px] text-slate-400">
                        {it.sensitive_reason || it.current_path || it.source_path}
                      </div>
                    </button>
                    <span className="tabular-nums shrink-0 font-mono text-[11px] text-slate-600">
                      {formatBytes(it.size_bytes)}
                    </span>
                    <button
                      type="button"
                      onClick={() => openPreviewFor(it, sensitiveItems)}
                      className="shrink-0 rounded-lg border border-slate-200 bg-white p-1.5 text-slate-500 hover:border-blue-200 hover:bg-blue-50 hover:text-blue-600"
                      title={isZh ? "内置预览" : "Preview"}
                    >
                      <Eye className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))
              )}
            </div>
          </section>
        </div>
      )}

      {/* Quarantine Manager Slide-Over Drawer */}
      {quarantineDrawerOpen && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/30 backdrop-blur-[1px]">
          <div className="flex h-full w-full max-w-xl flex-col bg-white shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
              <div className="flex items-center gap-2">
                <Archive className="h-4 w-4 text-slate-600" />
                <h2 className="text-sm font-semibold text-slate-900">
                  {t(lang, "v8QuarantineManager")}
                </h2>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={loadQuarantineBatches}
                  className="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
                >
                  {isZh ? "刷新" : "Refresh"}
                </button>
                <button
                  type="button"
                  onClick={() => setQuarantineDrawerOpen(false)}
                  className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto p-5">
              {loadingQuarantine && quarantineBatches.length === 0 ? (
                <div className="py-12 text-center text-xs text-slate-400">
                  {isZh ? "正在读取隔离批次..." : "Loading quarantine batches..."}
                </div>
              ) : quarantineBatches.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-200 py-12 text-center text-xs text-slate-400">
                  {t(lang, "v8QuarantineEmpty")}
                </div>
              ) : (
                quarantineBatches.map((b) => {
                  const batchId = b.id || b.batch_id || "";
                  const status = b.status || (b.rolled_back ? "rolled_back" : "active");
                  const count =
                    b.active_quarantined_count ?? b.succeeded_items ?? b.total_items ?? 0;
                  const roots = b.quarantine_roots || [];
                  const canUndo =
                    b.can_undo !== undefined
                      ? b.can_undo
                      : !b.rolled_back && status !== "trashed";
                  const canTrash = status !== "trashed" && !b.rolled_back && count > 0;
                  const busy = busyBatchId === batchId;

                  return (
                    <div
                      key={batchId}
                      className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-3.5 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="font-mono font-semibold text-slate-900">
                            {batchId.slice(0, 12)}
                          </span>
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                              status === "trashed"
                                ? "bg-rose-50 text-rose-700"
                                : b.rolled_back || status === "rolled_back"
                                ? "bg-slate-200 text-slate-600"
                                : "bg-amber-50 text-amber-700"
                            }`}
                          >
                            {status === "trashed"
                              ? isZh
                                ? "已移入回收站"
                                : "Trashed"
                              : b.rolled_back || status === "rolled_back"
                              ? t(lang, "rolledBack")
                              : isZh
                              ? "隔离中"
                              : "Quarantined"}
                          </span>
                        </div>
                        <span className="tabular-nums font-mono font-semibold text-slate-900">
                          {count} · {formatBytes(b.total_bytes || 0)}
                        </span>
                      </div>

                      <div className="mt-1 text-[10.5px] text-slate-500">
                        {formatShortDate(b.created_at)}
                      </div>

                      {roots.length > 0 && (
                        <div className="mt-2 truncate rounded bg-white px-2 py-1 font-mono text-[10px] text-slate-500">
                          {roots[0]}
                          {roots.length > 1 ? ` (+${roots.length - 1})` : ""}
                        </div>
                      )}

                      <div className="mt-3 flex justify-end gap-2">
                        {canUndo && (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handleUndoQuarantineBatch(batchId)}
                            className="inline-flex items-center gap-1 rounded-lg border border-blue-200 bg-blue-50 px-3 py-1 text-[11px] font-semibold text-blue-700 hover:bg-blue-100 disabled:opacity-50"
                          >
                            <RotateCcw className="h-3 w-3" />
                            {t(lang, "v8UndoQuarantine")}
                          </button>
                        )}
                        {canTrash && (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handleTrashQuarantineBatch(batchId)}
                            className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1 text-[11px] font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                          >
                            <Trash2 className="h-3 w-3" />
                            {t(lang, "v8TrashQuarantine")}
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      )}

      {/* Source Folder Picker */}
      <FolderPickerModal
        open={sourcePickerOpen}
        initialPath={sourceDir}
        lang={lang}
        onClose={() => setSourcePickerOpen(false)}
        onSelect={(chosen) => {
          handleSourceChange(chosen, true);
          setSourcePickerOpen(false);
        }}
      />

      {/* Item Detail Drawer */}
      <ItemDetailDrawer
        item={drawerIdx >= 0 ? drawerList[drawerIdx] : null}
        taxonomy={taxonomy}
        lang={lang}
        blurSensitive={blurSensitive}
        positionLabel={drawerIdx >= 0 ? `${drawerIdx + 1} / ${drawerList.length}` : undefined}
        onPrev={drawerIdx > 0 ? () => setDrawerItemId(drawerList[drawerIdx - 1].id) : undefined}
        onNext={
          drawerIdx >= 0 && drawerIdx < drawerList.length - 1
            ? () => setDrawerItemId(drawerList[drawerIdx + 1].id)
            : undefined
        }
        onClose={() => setDrawerItemId(null)}
        onUpdated={(upd) => {
          setDrawerList((prev) => prev.map((x) => (x.id === upd.id ? upd : x)));
          setSensitiveItems((prev) => prev.map((x) => (x.id === upd.id ? upd : x)));
          setDiskRefreshTick((n) => n + 1);
          onRefresh();
        }}
        onActionDone={() => {
          setDiskRefreshTick((n) => n + 1);
          onRefresh();
        }}
        onNotify={onNotify}
      />

      {/* Built-in Universal File Preview & Side-by-Side Compare Modal */}
      <FilePreviewModal
        item={previewState?.item || null}
        compareItem={previewState?.compareItem || null}
        lang={lang}
        onClose={() => setPreviewState(null)}
        onPrev={
          previewIdx > 0 && previewState?.list
            ? () =>
                setPreviewState({
                  item: previewState.list![previewIdx - 1],
                  compareItem: null,
                  list: previewState.list,
                })
            : undefined
        }
        onNext={
          previewIdx >= 0 && previewState?.list && previewIdx < previewState.list.length - 1
            ? () =>
                setPreviewState({
                  item: previewState.list![previewIdx + 1],
                  compareItem: null,
                  list: previewState.list,
                })
            : undefined
        }
        onNotify={onNotify}
      />
    </div>
  );
}
