import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Database,
  Eye,
  File as FileIcon,
  Film,
  Folder,
  FolderInput,
  FolderOpen,
  FolderTree,
  LayoutGrid,
  Lock,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import { api, formatBytes } from "../api";
import { FolderPickerModal } from "./FolderPickerModal";
import { ThumbPreview } from "./ThumbPreview";
import { KIND_LABELS, t } from "../i18n";
import type {
  AppSettings,
  ArchiveMode,
  ClassificationStrategy,
  ExecuteResult,
  FileItem,
  Language,
  PlanTreeNode,
  ScanJob,
  StrategyApplyResponse,
  StrategyPreset,
  TaxonomyConfig,
  VolumeRecord,
} from "../types";

export interface WorkbenchBranchCProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  settings: AppSettings | null;
  activeRoot: string;
  activeJobId?: string;
  volumeId?: string;
  activeVolume: VolumeRecord | null;
  activeVisualJob: ScanJob | null;
  activeVideoJob?: ScanJob | null;
  initialPathPrefix?: string;
  onConsumePathPrefix?: () => void;
  useAi: boolean;
  onUseAiChange: (v: boolean) => void;
  refreshSignal: number;
  onPreviewFile: (item: FileItem, list?: FileItem[]) => void;
  onInspectFile: (item: FileItem, list?: FileItem[]) => void;
  onRefresh: () => void;
  onAfterExecute: () => void;
  onNavigate: (tab: string, opts?: { volumeId?: string; path?: string }) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

function collectDefaultExpanded(node: PlanTreeNode | undefined, maxDepth = 2): Set<string> {
  const out = new Set<string>();
  const walk = (n: PlanTreeNode, d: number) => {
    if (d <= maxDepth) {
      out.add(n.path || "__root__");
      for (const c of n.children || []) walk(c, d + 1);
    }
  };
  if (node) walk(node, 0);
  return out;
}

function countTreeStats(node: PlanTreeNode | undefined): { folders: number; depth: number } {
  if (!node) return { folders: 0, depth: 0 };
  let folders = 0;
  let maxDepth = 0;
  const walk = (n: PlanTreeNode, d: number) => {
    if (d > 0) folders += 1;
    if (d > maxDepth) maxDepth = d;
    for (const c of n.children || []) walk(c, d + 1);
  };
  walk(node, 0);
  return { folders, depth: maxDepth };
}

function hasSavedStrategyObj(v: VolumeRecord | null | undefined): boolean {
  if (!v?.active_strategy) return false;
  const s = v.active_strategy as Partial<ClassificationStrategy>;
  return Boolean(s.title || (Array.isArray(s.rules) && s.rules.length > 0));
}

function parseCheckpointSummary(
  raw: Record<string, unknown> | null | undefined
): { synced: boolean; exported: number } {
  if (!raw || typeof raw !== "object") return { synced: false, exported: 0 };
  if ("ok" in raw || "exported_items" in raw) {
    return {
      synced: Boolean(raw.ok ?? raw.checkpoint_dir),
      exported: Number(raw.exported_items || 0),
    };
  }
  const entries = Object.values(raw).filter(
    (v): v is Record<string, unknown> => Boolean(v && typeof v === "object")
  );
  if (entries.length === 0) return { synced: false, exported: 0 };
  return {
    synced: entries.some((e) => Boolean(e.ok ?? e.checkpoint_dir)),
    exported: entries.reduce((sum, e) => sum + Number(e.exported_items || 0), 0),
  };
}

function LivePlanTreeNode({
  node,
  depth,
  lang,
  expanded,
  onToggle,
  onFileClick,
}: {
  node: PlanTreeNode;
  depth: number;
  lang: Language;
  expanded: Set<string>;
  onToggle: (key: string) => void;
  onFileClick: (fileId: string) => void;
}) {
  const key = node.path || "__root__";
  const isOpen = expanded.has(key);
  const hasKids = (node.children?.length || 0) > 0 || (node.files?.length || 0) > 0;

  return (
    <div className={depth > 0 ? "ml-2 border-l border-slate-200/80 pl-3" : ""}>
      <button
        type="button"
        onClick={() => hasKids && onToggle(key)}
        className={`flex w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-left text-xs transition ${
          depth === 0
            ? "bg-slate-100/80 font-semibold text-slate-900"
            : "text-slate-800 hover:bg-slate-100/70"
        }`}
      >
        <span className="flex h-4 w-4 shrink-0 items-center justify-center text-slate-400">
          {hasKids ? (
            isOpen ? (
              <ChevronDown className="h-3.5 w-3.5" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5" />
            )
          ) : (
            <span className="h-1 w-1 rounded-full bg-slate-300" />
          )}
        </span>
        {isOpen ? (
          <FolderOpen className="h-3.5 w-3.5 shrink-0 text-blue-600" />
        ) : (
          <Folder className="h-3.5 w-3.5 shrink-0 text-slate-400" />
        )}
        <span className="min-w-0 flex-1 truncate" title={node.path}>
          {node.name || (lang === "zh-CN" ? "目标根目录" : "Target Root")}
        </span>
        <span className="tabular-nums shrink-0 rounded-full bg-white px-1.5 py-0.5 text-[10px] font-medium text-slate-600 ring-1 ring-slate-200/70">
          {node.file_count}
        </span>
        <span className="tabular-nums hidden shrink-0 text-[10px] text-slate-400 sm:inline">
          {formatBytes(node.total_bytes)}
        </span>
      </button>

      {isOpen && (
        <div className="mt-0.5 space-y-0.5">
          {(node.children || []).map((child) => (
            <LivePlanTreeNode
              key={child.path || child.name}
              node={child}
              depth={depth + 1}
              lang={lang}
              expanded={expanded}
              onToggle={onToggle}
              onFileClick={onFileClick}
            />
          ))}
          {(node.files || []).slice(0, 40).map((f) => (
            <button
              key={f.id}
              type="button"
              onClick={() => onFileClick(f.id)}
              className="ml-5 flex w-[calc(100%-1.25rem)] items-center justify-between gap-2 rounded-md px-2 py-1 text-left text-[11px] transition hover:bg-blue-50/70"
              title={f.destination_path}
            >
              <span className="flex min-w-0 flex-1 items-center gap-1.5">
                <FileIcon className="h-3 w-3 shrink-0 text-slate-400" />
                <span className="truncate text-slate-700 hover:text-blue-700">
                  {f.original_name}
                </span>
              </span>
              <span className="inline-flex shrink-0 items-center gap-1.5">
                <span className="tabular-nums text-[10px] text-slate-400">
                  {formatBytes(f.size_bytes)}
                </span>
                <Eye className="h-3 w-3 text-slate-400" />
              </span>
            </button>
          ))}
          {(node.files?.length || 0) > 40 && (
            <div className="ml-7 py-1 text-[10px] text-slate-400">
              {lang === "zh-CN"
                ? `…其余 ${node.files.length - 40} 个文件已折叠`
                : `…${node.files.length - 40} more files`}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function formatDurationCompact(sec?: number | null): string {
  if (!sec || sec <= 0) return "";
  const total = Math.round(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function WorkbenchBranchC({
  lang,
  settings,
  activeRoot,
  activeJobId,
  volumeId,
  activeVolume,
  activeVisualJob,
  activeVideoJob = null,
  initialPathPrefix,
  onConsumePathPrefix,
  useAi,
  onUseAiChange,
  refreshSignal,
  onPreviewFile,
  onInspectFile,
  onRefresh,
  onAfterExecute,
  onNavigate,
  onNotify,
}: WorkbenchBranchCProps) {
  const isZh = lang === "zh-CN";
  const blurSensitive = settings?.blur_sensitive_thumbnails ?? false;

  // Step 1: Scope & Preset Strategy
  const [pathPrefix, setPathPrefix] = useState("");
  const [mediaKind, setMediaKind] = useState("");
  const [query, setQuery] = useState("");
  const [showSampleItems, setShowSampleItems] = useState(false);

  const [sliceItems, setSliceItems] = useState<FileItem[]>([]);
  const [sliceTotal, setSliceTotal] = useState(0);
  const [loadingSlice, setLoadingSlice] = useState(false);
  const [startingVisualTag, setStartingVisualTag] = useState(false);
  const [startingVideoTag, setStartingVideoTag] = useState(false);

  const [presets, setPresets] = useState<StrategyPreset[]>([]);
  const [selectedPresetId, setSelectedPresetId] = useState<string>("");
  const [loadingPresets, setLoadingPresets] = useState(false);

  const [strategy, setStrategy] = useState<ClassificationStrategy | null>(null);
  const [strategyItemCount, setStrategyItemCount] = useState(0);
  const [loadingStrategy, setLoadingStrategy] = useState(false);

  // Step 2: Tuning Parameters & Auto Live Preview
  const [maxDepth, setMaxDepth] = useState<number>(2);
  const [mergeThreshold, setMergeThreshold] = useState<number>(3);
  const [contentFirstNaming, setContentFirstNaming] = useState<boolean>(true);
  const [renameEnabled, setRenameEnabled] = useState<boolean>(false);
  const [archiveMode, setArchiveMode] = useState<ArchiveMode>("in_place");
  const [destRoot, setDestRoot] = useState<string>(settings?.destination_root || "");
  const [destPickerOpen, setDestPickerOpen] = useState(false);
  const [preserveMtime, setPreserveMtime] = useState<boolean>(settings?.preserve_mtime ?? true);
  const [preserveCtime, setPreserveCtime] = useState<boolean>(settings?.preserve_ctime ?? true);

  const [refineInput, setRefineInput] = useState("");
  const [refining, setRefining] = useState(false);
  const [showRulesDetail, setShowRulesDetail] = useState(false);

  const [applyPreview, setApplyPreview] = useState<StrategyApplyResponse | null>(null);
  const [applyingPreview, setApplyingPreview] = useState(false);
  const [treeExpanded, setTreeExpanded] = useState<Set<string>>(new Set());

  // Step 3: Execute & Undo
  const [executing, setExecuting] = useState(false);
  const [execResult, setExecResult] = useState<ExecuteResult | null>(null);
  const [undoing, setUndoing] = useState(false);
  const [undone, setUndone] = useState(false);

  const previewSeqRef = useRef(0);

  // Consume folder handoff from Branch A
  useEffect(() => {
    if (initialPathPrefix && initialPathPrefix.trim()) {
      setPathPrefix(initialPathPrefix.trim());
      onConsumePathPrefix?.();
    }
  }, [initialPathPrefix, onConsumePathPrefix]);

  // Sync volume preferences
  useEffect(() => {
    if (!activeVolume) return;
    const mode = activeVolume.default_archive_mode as ArchiveMode;
    if (mode === "in_place" || mode === "move_new" || mode === "copy_new" || mode === "tag_only") {
      setArchiveMode(mode);
    }
    if (typeof activeVolume.preserve_ctime === "boolean") {
      setPreserveCtime(activeVolume.preserve_ctime);
    }
  }, [activeVolume]);

  // Load 5 universal presets
  useEffect(() => {
    let alive = true;
    setLoadingPresets(true);
    api
      .listStrategyPresets(lang)
      .then((list) => {
        if (alive) setPresets(Array.isArray(list) ? list : []);
      })
      .catch(() => {
        if (alive) setPresets([]);
      })
      .finally(() => {
        if (alive) setLoadingPresets(false);
      });
    return () => {
      alive = false;
    };
  }, [lang]);

  const hasSlice = Boolean(pathPrefix.trim() || mediaKind.trim() || query.trim());

  const loadSliceItems = useCallback(async () => {
    setLoadingSlice(true);
    try {
      const prefix = pathPrefix.trim();
      if (prefix) {
        const res = await api.diskLargeFiles({
          path_prefix: prefix,
          volume_id: volumeId || undefined,
          media_kind: mediaKind || undefined,
          min_size_mb: 0,
          limit: 500,
          offset: 0,
        });
        let filtered = res.items || [];
        const q = query.trim().toLowerCase();
        if (q) {
          filtered = filtered.filter((it) => {
            const haystack = [
              it.original_name,
              it.caption,
              it.ocr_text,
              it.doc_snippet,
              ...(it.tags || []),
            ]
              .join(" ")
              .toLowerCase();
            return haystack.includes(q);
          });
        }
        setSliceItems(filtered);
        setSliceTotal(q ? filtered.length : res.total);
        return;
      }

      const params: Record<string, string | number | boolean | undefined> = {
        limit: 240,
        sort: "updated_desc",
      };
      if (activeJobId) params.job_id = activeJobId;
      else if (volumeId) params.volume_id = volumeId;
      if (mediaKind) params.media_kind = mediaKind;
      if (query.trim()) params.q = query.trim();

      const res = await api.listItems(params);
      setSliceItems(res.items || []);
      setSliceTotal(res.total || 0);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoadingSlice(false);
    }
  }, [pathPrefix, mediaKind, query, activeJobId, volumeId, onNotify]);

  useEffect(() => {
    const timer = window.setTimeout(loadSliceItems, 160);
    return () => window.clearTimeout(timer);
  }, [loadSliceItems, refreshSignal]);

  const runLivePreview = useCallback(
    async (
      strat: ClassificationStrategy,
      opts?: { previewOnly?: boolean; saveToVolume?: boolean }
    ): Promise<StrategyApplyResponse | null> => {
      const seq = ++previewSeqRef.current;
      const previewOnly = opts?.previewOnly ?? true;
      setApplyingPreview(true);
      try {
        const res = await api.applyStrategy({
          strategy: strat,
          job_id: hasSlice ? undefined : activeJobId,
          item_ids: hasSlice ? sliceItems.map((it) => it.id) : undefined,
          volume_id: volumeId,
          source_dir: pathPrefix.trim() || activeRoot || "",
          archive_mode: archiveMode,
          dest_root:
            archiveMode === "move_new" || archiveMode === "copy_new"
              ? destRoot.trim() || settings?.destination_root || ""
              : "",
          rename_enabled: renameEnabled,
          preserve_mtime: preserveMtime,
          preserve_ctime: preserveCtime,
          save_to_volume: opts?.saveToVolume ?? false,
          preview_only: previewOnly,
          max_depth: maxDepth,
          merge_scatter_threshold: mergeThreshold,
          media_content_first_naming: contentFirstNaming,
        });
        if (previewSeqRef.current === seq || !previewOnly) {
          setApplyPreview(res);
          setTreeExpanded(collectDefaultExpanded(res.plan_tree?.tree, 2));
        }
        return res;
      } catch (err) {
        if (previewSeqRef.current === seq || !previewOnly) {
          onNotify(err instanceof Error ? err.message : String(err), "err");
        }
        return null;
      } finally {
        if (previewSeqRef.current === seq || !previewOnly) {
          setApplyingPreview(false);
        }
      }
    },
    [
      hasSlice,
      activeJobId,
      sliceItems,
      volumeId,
      pathPrefix,
      activeRoot,
      archiveMode,
      destRoot,
      settings?.destination_root,
      renameEnabled,
      preserveMtime,
      preserveCtime,
      maxDepth,
      mergeThreshold,
      contentFirstNaming,
      onNotify,
    ]
  );

  // Auto live preview whenever tuning toggles change (only when a strategy is active)
  useEffect(() => {
    if (!strategy) return;
    const timer = window.setTimeout(() => {
      runLivePreview(strategy, { previewOnly: true, saveToVolume: false });
    }, 240);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    strategy,
    maxDepth,
    mergeThreshold,
    contentFirstNaming,
    renameEnabled,
    archiveMode,
    destRoot,
    preserveMtime,
    preserveCtime,
  ]);

  const handleSelectPreset = async (preset: StrategyPreset) => {
    setSelectedPresetId(preset.id);
    setMaxDepth(preset.max_depth);
    setMergeThreshold(preset.merge_scatter_threshold);
    setContentFirstNaming(preset.media_content_first_naming);
    setLoadingStrategy(true);
    try {
      const res = await api.proposeStrategy({
        job_id: hasSlice ? undefined : activeJobId,
        item_ids: hasSlice ? sliceItems.map((it) => it.id) : undefined,
        volume_id: volumeId,
        use_ai: false,
        force_new: true,
        preset_id: preset.id,
        max_depth: preset.max_depth,
        merge_scatter_threshold: preset.merge_scatter_threshold,
        media_content_first_naming: preset.media_content_first_naming,
      });
      setStrategy(res.strategy);
      setStrategyItemCount(res.item_count);
      onNotify(
        isZh
          ? `已加载预设「${preset.title_zh}」并刷新实时预演`
          : `Applied preset "${preset.title_en}"`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoadingStrategy(false);
    }
  };

  const handleProposeAiStrategy = async (forceNew: boolean) => {
    setSelectedPresetId("");
    setLoadingStrategy(true);
    try {
      const res = await api.proposeStrategy({
        job_id: hasSlice ? undefined : activeJobId,
        item_ids: hasSlice ? sliceItems.map((it) => it.id) : undefined,
        volume_id: volumeId,
        use_ai: useAi,
        force_new: forceNew,
        max_depth: maxDepth,
        merge_scatter_threshold: mergeThreshold,
        media_content_first_naming: contentFirstNaming,
      });
      setStrategy(res.strategy);
      setStrategyItemCount(res.item_count);
      if (typeof res.strategy.max_depth === "number") setMaxDepth(res.strategy.max_depth);
      if (typeof res.strategy.merge_scatter_threshold === "number") {
        setMergeThreshold(res.strategy.merge_scatter_threshold);
      }
      if (typeof res.strategy.media_content_first_naming === "boolean") {
        setContentFirstNaming(res.strategy.media_content_first_naming);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoadingStrategy(false);
    }
  };

  const handleRefine = async (instructionText?: string) => {
    const instr = (instructionText ?? refineInput).trim();
    if (!strategy || !instr) return;
    setRefining(true);
    try {
      const res = await api.refineStrategy({
        strategy: {
          ...strategy,
          max_depth: maxDepth,
          merge_scatter_threshold: mergeThreshold,
          media_content_first_naming: contentFirstNaming,
        },
        instruction: instr,
        job_id: hasSlice ? undefined : activeJobId,
        item_ids: hasSlice ? sliceItems.map((it) => it.id) : undefined,
        volume_id: volumeId,
        use_ai: useAi,
      });
      setStrategy(res.strategy);
      setStrategyItemCount(res.item_count);
      if (typeof res.strategy.max_depth === "number") setMaxDepth(res.strategy.max_depth);
      if (typeof res.strategy.merge_scatter_threshold === "number") {
        setMergeThreshold(res.strategy.merge_scatter_threshold);
      }
      if (typeof res.strategy.media_content_first_naming === "boolean") {
        setContentFirstNaming(res.strategy.media_content_first_naming);
      }
      setRefineInput("");
      onNotify(isZh ? "已根据指令微调并实时刷新预演" : "Strategy refined");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setRefining(false);
    }
  };

  const handleRunVisualGrid = async () => {
    setStartingVisualTag(true);
    try {
      const payload: {
        dir_path?: string;
        item_ids?: string[];
        media_kind?: string;
        max_items: number;
      } = { max_items: 200 };
      if (pathPrefix.trim()) payload.dir_path = pathPrefix.trim();
      else if (activeRoot) payload.dir_path = activeRoot;
      if (mediaKind) payload.media_kind = mediaKind;
      if (query.trim() && sliceItems.length > 0) {
        payload.item_ids = sliceItems.slice(0, 200).map((it) => it.id);
      }
      const job = await api.diskTagVisual(payload);
      onRefresh();
      onNotify(
        isZh
          ? `已启动 2×2 网格 AI 细标任务（${job.id.slice(0, 8)}）`
          : `Started 2×2 grid AI tagging (${job.id.slice(0, 8)})`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setStartingVisualTag(false);
    }
  };

  const handleRunVideoTag = async (mode: "fast_onnx" | "deep_vlm") => {
    setStartingVideoTag(true);
    try {
      const payload: {
        dir_path?: string;
        item_ids?: string[];
        mode: "fast_onnx" | "deep_vlm";
        max_items: number;
      } = { mode, max_items: 300 };
      if (pathPrefix.trim()) payload.dir_path = pathPrefix.trim();
      else if (activeRoot) payload.dir_path = activeRoot;
      if ((query.trim() || mediaKind === "video") && sliceItems.length > 0) {
        const vidIds = sliceItems
          .filter((it) => it.media_kind === "video")
          .slice(0, 300)
          .map((it) => it.id);
        if (vidIds.length > 0) payload.item_ids = vidIds;
      }
      const job = await api.diskTagVideos(payload);
      onRefresh();
      onNotify(
        isZh
          ? `已启动${mode === "deep_vlm" ? "深度视频精标 (35B 时间轴)" : "极速视频打标 (ONNX 多帧)"}任务（${job.id.slice(0, 8)}）`
          : `Started ${mode === "deep_vlm" ? "Deep 35B" : "Fast ONNX"} video tagging (${job.id.slice(0, 8)})`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setStartingVideoTag(false);
    }
  };

  const handleOpenPreviewById = async (fileId: string) => {
    const found = sliceItems.find((x) => x.id === fileId);
    if (found) {
      onPreviewFile(found, sliceItems);
      return;
    }
    try {
      const fetched = await api.getItem(fileId);
      onPreviewFile(fetched);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleExecute = async () => {
    if (!strategy) {
      onNotify(isZh ? "请先在第一步选择预设或生成策略" : "Choose a preset or strategy first", "err");
      return;
    }
    if (
      (archiveMode === "move_new" || archiveMode === "copy_new") &&
      !destRoot.trim() &&
      !settings?.destination_root
    ) {
      onNotify(isZh ? "请先选择目标归档文件夹" : "Please choose a destination folder", "err");
      return;
    }
    setExecuting(true);
    try {
      const applied = await runLivePreview(strategy, {
        previewOnly: false,
        saveToVolume: true,
      });
      if (!applied) return;

      const treeIds = applied.plan_tree?.tree?.item_ids;
      const targetIds = Array.isArray(treeIds)
        ? treeIds
        : sliceItems
            .filter((it) => it.status === "needs_review" || it.status === "approved")
            .map((it) => it.id);

      if (targetIds.length === 0) {
        onNotify(isZh ? "当前范围内没有可归档的文件" : "No files to archive", "err");
        return;
      }

      const res = await api.executeItems({
        item_ids: targetIds,
        include_all_approved: false,
        archive_mode: archiveMode,
        preserve_mtime: preserveMtime,
        preserve_ctime: preserveCtime,
        sync_disk_memory: true,
      });
      setExecResult(res);
      setUndone(false);
      onAfterExecute();
      onNotify(
        isZh
          ? `安全归档完成：成功 ${res.succeeded} / ${res.total} 个文件，支持一键撤销`
          : `Archived ${res.succeeded} / ${res.total} file(s)`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setExecuting(false);
    }
  };

  const handleUndo = async () => {
    if (!execResult?.batch_id) return;
    if (!window.confirm(t(lang, "confirmUndoBatch"))) return;
    setUndoing(true);
    try {
      const res = await api.undoBatch(execResult.batch_id);
      setUndone(true);
      onAfterExecute();
      onNotify(
        isZh
          ? `已撤销本次归档，还原 ${res.reverted} 个文件`
          : `Reverted ${res.reverted} file(s)`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setUndoing(false);
    }
  };

  const folderStats = useMemo(() => {
    if (applyPreview?.folder_stats) return applyPreview.folder_stats;
    const computed = countTreeStats(applyPreview?.plan_tree?.tree);
    return {
      total_folders: computed.folders,
      max_depth: computed.depth,
      merged_scatter_folders: 0,
      merged_scatter_items: 0,
    };
  }, [applyPreview]);

  const refinedTagSummary = useMemo(() => {
    const counts = new Map<string, number>();
    for (const it of sliceItems) {
      for (const raw of it.tags || []) {
        const tag = raw.trim();
        if (!tag) continue;
        counts.set(tag, (counts.get(tag) || 0) + 1);
      }
    }
    return Array.from(counts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 18);
  }, [sliceItems]);

  const sliceItemsById = useMemo(() => {
    const m = new Map<string, FileItem>();
    for (const it of sliceItems) m.set(it.id, it);
    return m;
  }, [sliceItems]);

  const quickRefineChips = isZh
    ? ["减少一层目录", "零散文件合并到大类", "视频按主题分组", "文档不重命名"]
    : [
        "Flatten by one directory level",
        "Merge scattered files into top media folders",
        "Group videos by topic",
        "Keep document filenames unchanged",
      ];

  const checkpointSummary = parseCheckpointSummary(execResult?.checkpoint_synced);
  const targetCount = applyPreview?.plan_tree?.total_files ?? strategyItemCount ?? sliceTotal;

  return (
    <div className="space-y-4">
      {/* ==================== STEP 1: SCOPE & PRESET STRATEGIES ==================== */}
      <section className="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-2xs">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="flex h-5 w-5 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
              1
            </span>
            <h2 className="text-sm font-semibold text-slate-900">
              {isZh ? "范围与预设策略" : "Scope & Preset Strategy"}
            </h2>
            <span className="tabular-nums rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
              {sliceTotal.toLocaleString()} {t(lang, "filesUnit")}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setShowSampleItems((v) => !v)}
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-600 transition hover:bg-slate-50"
            >
              {showSampleItems
                ? isZh
                  ? "收起文件明细"
                  : "Hide Files"
                : isZh
                ? `预览范围内文件 (${sliceItems.length})`
                : `View Files (${sliceItems.length})`}
            </button>
            <button
              type="button"
              disabled={startingVideoTag || Boolean(activeVideoJob)}
              onClick={() => handleRunVideoTag("fast_onnx")}
              className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1 text-[11px] font-semibold text-indigo-700 transition hover:bg-indigo-100 disabled:opacity-55"
            >
              <Film className={`h-3.5 w-3.5 ${activeVideoJob ? "animate-pulse" : ""}`} />
              {activeVideoJob
                ? `${t(lang, "v11VideoTaggingBusy")} (${activeVideoJob.processed_files}/${activeVideoJob.total_files || "?"})`
                : t(lang, "v11TagVideosFast")}
            </button>
            <button
              type="button"
              disabled={startingVideoTag || Boolean(activeVideoJob)}
              onClick={() => handleRunVideoTag("deep_vlm")}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-700 transition hover:border-indigo-200 hover:bg-indigo-50/60 hover:text-indigo-700 disabled:opacity-55"
            >
              <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
              {t(lang, "v11TagVideosDeep")}
            </button>
            <button
              type="button"
              disabled={startingVisualTag || Boolean(activeVisualJob)}
              onClick={handleRunVisualGrid}
              className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 bg-blue-50 px-3 py-1 text-[11px] font-semibold text-blue-700 transition hover:bg-blue-100 disabled:opacity-55"
            >
              <Sparkles className={`h-3.5 w-3.5 ${activeVisualJob ? "animate-spin" : ""}`} />
              {activeVisualJob
                ? isZh
                  ? `AI 细标中 (${activeVisualJob.processed_files}/${activeVisualJob.total_files || "?"})`
                  : `Tagging (${activeVisualJob.processed_files}/${activeVisualJob.total_files || "?"})`
                : isZh
                ? "2×2 网格 AI 细标"
                : "2×2 Grid AI Tagging"}
            </button>
          </div>
        </div>

        {/* Slice Filter Bar */}
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <div className="relative min-w-[220px] flex-1">
            <Folder className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
            <input
              value={pathPrefix}
              onChange={(e) => setPathPrefix(e.target.value)}
              placeholder={isZh ? "子目录过滤（可从分支 A 一键带入）" : "Subfolder filter (or send from A)"}
              className="w-full rounded-xl border border-slate-200 py-1.5 pl-8 pr-7 font-mono text-[11px] text-slate-800 focus:border-blue-500 focus:outline-none"
            />
            {pathPrefix && (
              <button
                type="button"
                onClick={() => setPathPrefix("")}
                className="absolute right-1.5 top-1.5 rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          <select
            value={mediaKind}
            onChange={(e) => setMediaKind(e.target.value)}
            className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
          >
            <option value="">{t(lang, "allKinds")}</option>
            {Object.entries(KIND_LABELS).map(([k, v]) => (
              <option key={k} value={k}>
                {v[lang]}
              </option>
            ))}
          </select>

          <div className="relative min-w-[180px]">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={isZh ? "按标签/文件名/OCR..." : "Filter tag/name/OCR..."}
              className="w-full rounded-xl border border-slate-200 py-1.5 pl-8 pr-3 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
            />
          </div>
        </div>

        {/* Collapsible Slice Items Strip */}
        {showSampleItems && (
          <div className="mb-3 max-h-[240px] overflow-y-auto rounded-xl border border-slate-200/80 bg-slate-50/40 p-2.5">
            {loadingSlice && sliceItems.length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-400">
                {isZh ? "正在加载文件..." : "Loading items..."}
              </div>
            ) : sliceItems.length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-400">
                {isZh ? "当前范围内暂无文件" : "No files in slice"}
              </div>
            ) : (
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {sliceItems.slice(0, 36).map((item) => (
                  <div
                    key={item.id}
                    className="flex items-center gap-2 rounded-lg border border-slate-200/70 bg-white p-1.5 text-xs"
                  >
                    <button
                      type="button"
                      onClick={() => onPreviewFile(item, sliceItems)}
                      className="h-9 w-11 shrink-0 overflow-hidden rounded border border-slate-200"
                    >
                      <ThumbPreview
                        item={item}
                        blurSensitive={blurSensitive}
                        lang={lang}
                        aspectClass="h-9 w-11"
                        compact
                      />
                    </button>
                    <button
                      type="button"
                      onClick={() => onInspectFile(item, sliceItems)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="truncate font-medium text-slate-800 hover:text-blue-600">
                        {item.original_name}
                      </div>
                      <div className="truncate text-[10px] text-slate-400">
                        {item.media_kind === "video" && (item.duration_sec || item.width) ? (
                          <span className="mr-1 font-mono text-indigo-600">
                            {[
                              formatDurationCompact(item.duration_sec),
                              item.width && item.height ? `${item.width}×${item.height}` : "",
                            ]
                              .filter(Boolean)
                              .join(" · ")}
                          </span>
                        ) : null}
                        {(item.tags || []).slice(0, 3).join(" · ") ||
                          item.caption ||
                          formatBytes(item.size_bytes)}
                      </div>
                    </button>
                    <button
                      type="button"
                      onClick={() => onPreviewFile(item, sliceItems)}
                      className="rounded p-1 text-slate-400 hover:bg-blue-50 hover:text-blue-600"
                      title={isZh ? "预览" : "Preview"}
                    >
                      <Eye className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* 5 Universal Preset Cards */}
        <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
          {loadingPresets && presets.length === 0 ? (
            <div className="col-span-full py-6 text-center text-xs text-slate-400">
              {isZh ? "正在加载预设整理模板..." : "Loading strategy presets..."}
            </div>
          ) : (
            presets.map((preset) => {
              const selected = selectedPresetId === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  disabled={loadingStrategy}
                  onClick={() => handleSelectPreset(preset)}
                  className={`flex flex-col justify-between rounded-xl border p-3 text-left transition ${
                    selected
                      ? "border-blue-600 bg-blue-50/70 ring-1 ring-blue-200"
                      : "border-slate-200/80 bg-slate-50/40 hover:border-blue-200 hover:bg-white"
                  }`}
                >
                  <div>
                    <div className="text-xs font-semibold text-slate-900">
                      {isZh ? preset.title_zh : preset.title_en}
                    </div>
                    <div className="mt-1 line-clamp-2 text-[11px] leading-snug text-slate-500">
                      {isZh ? preset.subtitle_zh : preset.subtitle_en}
                    </div>
                  </div>
                  <div className="mt-2.5 flex flex-wrap gap-1 text-[10px]">
                    <span className="rounded bg-white px-1.5 py-0.5 font-medium text-slate-600 ring-1 ring-slate-200/70">
                      {isZh ? `≤${preset.max_depth}层` : `≤${preset.max_depth}L`}
                    </span>
                    <span className="rounded bg-white px-1.5 py-0.5 font-medium text-slate-600 ring-1 ring-slate-200/70">
                      {preset.merge_scatter_threshold <= 1
                        ? isZh
                          ? "不合并"
                          : "No merge"
                        : isZh
                        ? `<${preset.merge_scatter_threshold}合并`
                        : `<${preset.merge_scatter_threshold}`}
                    </span>
                  </div>
                </button>
              );
            })
          )}
        </div>

        {/* AI Custom Strategy Bar */}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={useAi}
                onChange={(e) => onUseAiChange(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              <span>{isZh ? "允许调用本地 Qwen4 AI 定制" : "Use local Qwen4 AI"}</span>
            </label>
            {strategy && (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] font-medium text-slate-700">
                <FolderTree className="h-3 w-3 text-blue-600" />
                {strategy.title}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {hasSavedStrategyObj(activeVolume) && (
              <button
                type="button"
                disabled={loadingStrategy}
                onClick={() => handleProposeAiStrategy(false)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-blue-200 hover:bg-blue-50 hover:text-blue-700 disabled:opacity-50"
              >
                <Database className="h-3.5 w-3.5 text-emerald-600" />
                {isZh ? "复用硬盘记忆策略" : "Use Disk Memory"}
              </button>
            )}
            <button
              type="button"
              disabled={loadingStrategy}
              onClick={() => handleProposeAiStrategy(true)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-blue-700 disabled:opacity-50"
            >
              <Sparkles className={`h-3.5 w-3.5 ${loadingStrategy ? "animate-spin" : ""}`} />
              {loadingStrategy
                ? isZh
                  ? "规划中..."
                  : "Planning..."
                : isZh
                ? "AI 智能定制"
                : "AI Smart Custom"}
            </button>
          </div>
        </div>
      </section>

      {/* ==================== STEP 2: PARAMETER TUNING & AUTO LIVE PREVIEW ==================== */}
      <section className="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-2xs">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="flex h-5 w-5 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
              2
            </span>
            <h2 className="text-sm font-semibold text-slate-900">
              {isZh ? "微调与实时效果预览" : "Tune & Live Preview"}
            </h2>
            {applyingPreview && (
              <span className="inline-flex items-center gap-1 text-[11px] text-blue-600">
                <RefreshCw className="h-3 w-3 animate-spin" />
                {isZh ? "预演更新中..." : "Updating..."}
              </span>
            )}
          </div>
          {strategy && (
            <button
              type="button"
              disabled={applyingPreview}
              onClick={() => runLivePreview(strategy, { previewOnly: true, saveToVolume: false })}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-600 transition hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3 w-3 ${applyingPreview ? "animate-spin" : ""}`} />
              {isZh ? "刷新预览" : "Refresh Preview"}
            </button>
          )}
        </div>

        {/* Crisp Parameter Strip */}
        <div className="grid gap-3 rounded-xl border border-slate-200/80 bg-slate-50/60 p-3 lg:grid-cols-12">
          {/* Max depth */}
          <div className="lg:col-span-3">
            <div className="mb-1 text-[11px] font-medium text-slate-500">
              {isZh ? "最大目录层级" : "Max Folder Depth"}
            </div>
            <div className="inline-flex rounded-lg bg-slate-200/70 p-0.5 text-[11px]">
              {[
                { val: 1, label: isZh ? "1层" : "1L" },
                { val: 2, label: isZh ? "2层 推荐" : "2L Rec." },
                { val: 3, label: isZh ? "3层" : "3L" },
              ].map((opt) => (
                <button
                  key={opt.val}
                  type="button"
                  onClick={() => setMaxDepth(opt.val)}
                  className={`rounded-md px-2.5 py-1 font-medium transition ${
                    maxDepth === opt.val
                      ? "bg-white text-blue-600 shadow-2xs"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Scatter merge threshold */}
          <div className="lg:col-span-3">
            <div className="mb-1 text-[11px] font-medium text-slate-500">
              {isZh ? "零散合并阈值" : "Anti-Scatter Merge"}
            </div>
            <div className="inline-flex rounded-lg bg-slate-200/70 p-0.5 text-[11px]">
              {[
                { val: 3, label: isZh ? "<3个合并" : "<3 merge" },
                { val: 5, label: isZh ? "<5个合并" : "<5 merge" },
                { val: 1, label: isZh ? "关闭" : "Off" },
              ].map((opt) => (
                <button
                  key={opt.val}
                  type="button"
                  onClick={() => setMergeThreshold(opt.val)}
                  className={`rounded-md px-2.5 py-1 font-medium transition ${
                    mergeThreshold === opt.val
                      ? "bg-white text-blue-600 shadow-2xs"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Naming & Content-first */}
          <div className="flex flex-col justify-center gap-1.5 text-xs lg:col-span-3">
            <label className="inline-flex cursor-pointer items-center gap-2 text-slate-800">
              <input
                type="checkbox"
                checked={contentFirstNaming}
                onChange={(e) => setContentFirstNaming(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              <span className="font-medium">
                {isZh ? "内容标签在前 / 时间在后" : "Content Tag First, Date Last"}
              </span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-2 text-slate-600">
              <input
                type="checkbox"
                checked={renameEnabled}
                onChange={(e) => setRenameEnabled(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              <span>{isZh ? "启用智能重命名（默认关）" : "Enable Smart Rename"}</span>
            </label>
          </div>

          {/* Timestamps Lock */}
          <div className="flex flex-col justify-center gap-1.5 text-xs lg:col-span-3">
            <div className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-700">
              <Lock className="h-3 w-3" />
              {isZh ? "原始时间保留锁" : "Timestamp Lock"}
            </div>
            <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-700">
              <label className="inline-flex cursor-pointer items-center gap-1">
                <input
                  type="checkbox"
                  checked={preserveMtime}
                  onChange={(e) => setPreserveMtime(e.target.checked)}
                  className="rounded border-emerald-400 text-emerald-600"
                />
                <span>mtime</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-1">
                <input
                  type="checkbox"
                  checked={preserveCtime}
                  onChange={(e) => setPreserveCtime(e.target.checked)}
                  className="rounded border-emerald-400 text-emerald-600"
                />
                <span>ctime</span>
              </label>
            </div>
          </div>

          {/* Archive Mode Selector */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200/70 pt-2.5 lg:col-span-12">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-1 text-[11px] font-medium text-slate-500">
                {isZh ? "归档方式：" : "Mode:"}
              </span>
              {(
                [
                  { id: "in_place" as ArchiveMode, label: isZh ? "原地整理" : "In-Place", icon: FolderTree },
                  { id: "move_new" as ArchiveMode, label: isZh ? "移至新目录" : "Move to New", icon: FolderInput },
                  { id: "copy_new" as ArchiveMode, label: isZh ? "复制归档" : "Copy to New", icon: Copy },
                  { id: "tag_only" as ArchiveMode, label: isZh ? "仅打标不移动" : "Tag Only", icon: Tag },
                ] as const
              ).map((m) => {
                const Icon = m.icon;
                const active = archiveMode === m.id;
                return (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => setArchiveMode(m.id)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                      active
                        ? "border-blue-600 bg-blue-50 text-blue-700"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                    {m.label}
                  </button>
                );
              })}
            </div>

            {(archiveMode === "move_new" || archiveMode === "copy_new") && (
              <div className="flex min-w-[260px] flex-1 items-center gap-1.5">
                <input
                  value={destRoot}
                  onChange={(e) => setDestRoot(e.target.value)}
                  placeholder={settings?.destination_root || t(lang, "destPlaceholder")}
                  className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-[11px] text-slate-800 focus:border-blue-500 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => setDestPickerOpen(true)}
                  className="shrink-0 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                >
                  {t(lang, "browse")}
                </button>
              </div>
            )}
          </div>
        </div>

        {/* Natural Language Refine Bar + Quick Chips */}
        <div className="mt-3 space-y-2">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              handleRefine();
            }}
            className="flex flex-wrap gap-2"
          >
            <input
              value={refineInput}
              onChange={(e) => setRefineInput(e.target.value)}
              disabled={!strategy}
              placeholder={
                strategy
                  ? isZh
                    ? "一句话微调方案，例如：减少一层目录、文档保持原名..."
                    : "Refine strategy in one sentence..."
                  : isZh
                  ? "请先在第一步选择一个预设或点击「AI 智能定制」"
                  : "Pick a preset or generate an AI strategy first"
              }
              className="min-w-[240px] flex-1 rounded-xl border border-slate-200 px-3 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none disabled:bg-slate-50"
            />
            <button
              type="submit"
              disabled={!strategy || refining || !refineInput.trim()}
              className="inline-flex items-center gap-1.5 rounded-xl bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800 disabled:opacity-45"
            >
              <Send className="h-3.5 w-3.5" />
              {refining ? (isZh ? "微调中..." : "Refining...") : isZh ? "应用微调" : "Refine"}
            </button>
          </form>

          <div className="flex flex-wrap items-center gap-1.5">
            {quickRefineChips.map((chip) => (
              <button
                key={chip}
                type="button"
                disabled={!strategy || refining}
                onClick={() => handleRefine(chip)}
                className="rounded-full border border-slate-200/80 bg-slate-50 px-2.5 py-0.5 text-[11px] text-slate-600 transition hover:border-blue-200 hover:bg-blue-50 hover:text-blue-700 disabled:opacity-45"
              >
                + {chip}
              </button>
            ))}
          </div>
        </div>

        {/* Summary Strip */}
        {applyPreview && (
          <div className="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-blue-200/80 bg-blue-50/50 px-3.5 py-2 text-xs text-slate-800">
            <span className="tabular-nums font-medium">
              {isZh
                ? `预计 ${folderStats.total_folders} 个文件夹`
                : `${folderStats.total_folders} folders`}
            </span>
            <span className="text-slate-300">·</span>
            <span className="tabular-nums font-medium">
              {isZh
                ? `最深 ${folderStats.max_depth} 层`
                : `max depth ${folderStats.max_depth}`}
            </span>
            <span className="text-slate-300">·</span>
            <span className="tabular-nums font-medium text-emerald-700">
              {isZh
                ? `已自动合并 ${folderStats.merged_scatter_folders} 个零散目录`
                : `merged ${folderStats.merged_scatter_folders} scattered folder(s)`}
            </span>
            {folderStats.merged_scatter_items > 0 && (
              <span className="tabular-nums text-[11px] text-slate-500">
                ({folderStats.merged_scatter_items} {t(lang, "filesUnit")})
              </span>
            )}
          </div>
        )}

        {/* 2-Column Live Preview */}
        <div className="mt-3 grid gap-3 lg:grid-cols-12">
          {/* Left: Target Folder Hierarchy Tree */}
          <div className="flex flex-col rounded-xl border border-slate-200/80 bg-slate-50/40 p-3 lg:col-span-6">
            <div className="mb-2 flex items-center justify-between text-xs">
              <span className="inline-flex items-center gap-1.5 font-semibold text-slate-800">
                <FolderTree className="h-3.5 w-3.5 text-blue-600" />
                {isZh ? "目标文件夹层级树（点击文件可预览）" : "Target Folder Tree"}
              </span>
            </div>
            <div className="max-h-[340px] flex-1 overflow-y-auto pr-1">
              {applyPreview?.plan_tree?.tree ? (
                <LivePlanTreeNode
                  node={applyPreview.plan_tree.tree}
                  depth={0}
                  lang={lang}
                  expanded={treeExpanded}
                  onToggle={(k) =>
                    setTreeExpanded((prev) => {
                      const next = new Set(prev);
                      if (next.has(k)) next.delete(k);
                      else next.add(k);
                      return next;
                    })
                  }
                  onFileClick={handleOpenPreviewById}
                />
              ) : (
                <div className="py-12 text-center text-xs text-slate-400">
                  {isZh
                    ? "在第一步点击任意预设卡片或「AI 智能定制」，即刻查看防碎片目录树"
                    : "Select a preset above to preview the live folder tree"}
                </div>
              )}
            </div>
          </div>

          {/* Right: Rename Diff & Deduplicated Refined Tags */}
          <div className="flex flex-col gap-3 lg:col-span-6">
            <div className="flex flex-1 flex-col rounded-xl border border-slate-200/80 bg-slate-50/40 p-3">
              <div className="mb-2 flex items-center justify-between text-xs">
                <span className="font-semibold text-slate-800">
                  {isZh ? "重命名前后对照" : "Rename Before → After"}
                </span>
                {!renameEnabled && (
                  <button
                    type="button"
                    onClick={() => setRenameEnabled(true)}
                    className="text-[11px] font-medium text-blue-600 hover:underline"
                  >
                    {isZh ? "开启重命名预览" : "Enable Rename"}
                  </button>
                )}
              </div>

              <div className="max-h-[200px] overflow-y-auto rounded-lg border border-slate-200/70 bg-white">
                {!renameEnabled ? (
                  <div className="px-3 py-8 text-center text-xs text-slate-400">
                    {isZh
                      ? "智能重命名当前为关闭状态，100% 保持原文件名。开启后将按「内容标签_摘要_YYYYMMDD.ext」规则预览。"
                      : "Smart Rename is OFF — original filenames remain intact."}
                  </div>
                ) : !applyPreview?.rename_previews?.length ? (
                  <div className="px-3 py-8 text-center text-xs text-slate-400">
                    {isZh ? "暂无重命名预演条目" : "No rename preview rows"}
                  </div>
                ) : (
                  <table className="w-full text-left text-[11px]">
                    <tbody className="divide-y divide-slate-100">
                      {applyPreview.rename_previews.slice(0, 60).map((row) => {
                        const metaItem = sliceItemsById.get(row.id);
                        const vidSpec =
                          metaItem?.media_kind === "video"
                            ? [
                                formatDurationCompact(metaItem.duration_sec),
                                metaItem.width && metaItem.height
                                  ? `${metaItem.width}×${metaItem.height}`
                                  : "",
                              ]
                                .filter(Boolean)
                                .join(" · ")
                            : "";
                        return (
                          <tr
                            key={row.id}
                            onClick={() => handleOpenPreviewById(row.id)}
                            className="cursor-pointer hover:bg-blue-50/50"
                          >
                            <td className="max-w-[165px] px-2.5 py-1.5">
                              <div className="truncate font-mono text-slate-500">
                                {row.original_name}
                              </div>
                              {(vidSpec || metaItem?.caption) && (
                                <div className="truncate text-[10px] text-slate-400">
                                  {vidSpec ? (
                                    <span className="mr-1.5 font-mono text-indigo-600">
                                      {vidSpec}
                                    </span>
                                  ) : null}
                                  {metaItem?.caption || ""}
                                </div>
                              )}
                            </td>
                            <td className="w-5 text-center text-slate-300">
                              <ArrowRight className="inline h-3 w-3" />
                            </td>
                            <td className="max-w-[205px] px-2.5 py-1.5">
                              <div className="truncate font-mono font-medium text-blue-700">
                                {row.new_name}
                              </div>
                              {metaItem?.tags?.length ? (
                                <div className="truncate text-[10px] text-slate-400">
                                  {metaItem.tags.slice(0, 3).join(" · ")}
                                </div>
                              ) : null}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>

              {/* Deduplicated Refined Tags */}
              <div className="mt-3">
                <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                  <Tag className="h-3 w-3 text-blue-600" />
                  {isZh ? "去重后精炼标签（高频 Top 18）" : "Deduplicated Tags (Top 18)"}
                </div>
                {refinedTagSummary.length === 0 ? (
                  <div className="text-[11px] text-slate-400">
                    {isZh ? "暂无标签，可先运行 Pass 3A 或 2×2 AI 细标" : "No tags yet"}
                  </div>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    {refinedTagSummary.map(([tag, cnt]) => (
                      <span
                        key={tag}
                        className="tabular-nums inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700"
                      >
                        <span>{tag}</span>
                        <span className="text-[10px] text-slate-400">{cnt}</span>
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>

        {/* Progressive Disclosure: Routing Rules Detail */}
        {strategy && (strategy.rules?.length || 0) > 0 && (
          <div className="mt-3 rounded-xl border border-slate-200/80 bg-slate-50/40">
            <button
              type="button"
              onClick={() => setShowRulesDetail((v) => !v)}
              className="flex w-full items-center justify-between px-3.5 py-2 text-[11px] font-medium text-slate-600 hover:text-slate-900"
            >
              <span>
                {isZh
                  ? `查看底层路由规则明细（${strategy.rules.length} 条）`
                  : `Routing rules (${strategy.rules.length})`}
              </span>
              {showRulesDetail ? (
                <ChevronDown className="h-3.5 w-3.5" />
              ) : (
                <ChevronRight className="h-3.5 w-3.5" />
              )}
            </button>
            {showRulesDetail && (
              <div className="space-y-1 border-t border-slate-200/70 p-3 text-[11px]">
                {strategy.rules.map((r) => (
                  <div
                    key={r.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-white px-3 py-1.5"
                  >
                    <span className="font-medium text-slate-800">{r.name}</span>
                    <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[10px] text-blue-700">
                      {r.target_folder_template}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      {/* ==================== STEP 3: SAFE EXECUTE & 1-CLICK UNDO ==================== */}
      <section className="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-2xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="flex h-5 w-5 items-center justify-center rounded-full bg-blue-600 text-[11px] font-bold text-white">
              3
            </span>
            <div>
              <div className="text-sm font-semibold text-slate-900">
                {isZh ? "确认安全执行与一键撤销" : "Safe Execute & 1-Click Undo"}
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500">
                {strategy
                  ? isZh
                    ? `将对 ${targetCount.toLocaleString()} 个文件执行「${
                        archiveMode === "in_place"
                          ? "原地整理"
                          : archiveMode === "move_new"
                          ? "移至新目录"
                          : archiveMode === "copy_new"
                          ? "复制归档"
                          : "仅打标"
                      }」· 重命名${renameEnabled ? "开启" : "关闭"} · 时间锁${
                        preserveMtime || preserveCtime ? "已开启" : "已关闭"
                      }`
                    : `${targetCount.toLocaleString()} file(s) · mode: ${archiveMode}`
                  : isZh
                  ? "请先在第一步选择预设或生成策略"
                  : "Select a strategy in Step 1 first"}
              </div>
            </div>
          </div>

          <button
            type="button"
            disabled={executing || !strategy}
            onClick={handleExecute}
            className="inline-flex items-center gap-2 rounded-xl bg-blue-600 px-5 py-2.5 text-xs font-semibold text-white shadow-xs transition hover:bg-blue-700 disabled:opacity-45"
          >
            <ShieldCheck className="h-4 w-4" />
            {executing
              ? isZh
                ? "执行归档中..."
                : "Archiving..."
              : isZh
              ? "确认安全执行归档"
              : "Execute Safe Archive"}
          </button>
        </div>

        {/* Post-Execution Undo Banner */}
        {execResult && (
          <div
            className={`mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-xs ${
              undone
                ? "border-amber-200 bg-amber-50 text-amber-900"
                : "border-emerald-200 bg-emerald-50/70 text-emerald-950"
            }`}
          >
            <div className="flex items-center gap-2.5">
              {undone ? (
                <RotateCcw className="h-4 w-4 shrink-0 text-amber-600" />
              ) : (
                <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
              )}
              <div>
                <div className="font-semibold">
                  {undone
                    ? isZh
                      ? "本次归档已安全撤销并无损还原"
                      : "Batch safely reverted"
                    : isZh
                    ? `归档完成：成功 ${execResult.succeeded} / ${execResult.total}，时间校验 ${execResult.timestamps_preserved ?? execResult.succeeded} 项`
                    : `Done: ${execResult.succeeded} / ${execResult.total} archived`}
                </div>
                <div className="mt-0.5 font-mono text-[10.5px] opacity-75">
                  Batch {execResult.batch_id.slice(0, 12)}
                  {checkpointSummary.synced
                    ? isZh
                      ? ` · 已同步盘内记忆 ${checkpointSummary.exported} 项`
                      : ` · Synced ${checkpointSummary.exported}`
                    : ""}
                </div>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={undoing || undone || !execResult.batch_id}
                onClick={handleUndo}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-[11px] font-semibold text-rose-700 transition hover:bg-rose-50 disabled:opacity-45"
              >
                <RotateCcw className={`h-3.5 w-3.5 ${undoing ? "animate-spin" : ""}`} />
                {undone ? (isZh ? "已撤销" : "Reverted") : isZh ? "一键撤销本次归档" : "1-Click Undo"}
              </button>
              <button
                type="button"
                onClick={() => onNavigate("library", { volumeId })}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
              >
                <LayoutGrid className="h-3.5 w-3.5" />
                {isZh ? "前往资源库" : "Library"}
              </button>
            </div>
          </div>
        )}
      </section>

      <FolderPickerModal
        open={destPickerOpen}
        initialPath={destRoot || settings?.destination_root || ""}
        lang={lang}
        onClose={() => setDestPickerOpen(false)}
        onSelect={(chosen) => {
          setDestRoot(chosen);
          setDestPickerOpen(false);
        }}
      />
    </div>
  );
}
