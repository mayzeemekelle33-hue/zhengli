import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  Columns2,
  CopyCheck,
  Eye,
  Folder,
  Image as ImageIcon,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { api, formatBytes } from "../api";
import { ThumbPreview } from "./ThumbPreview";
import { t } from "../i18n";
import type {
  DiskDuplicatesResponse,
  DuplicateVerifyResult,
  FileItem,
  Language,
  MediaKind,
  SemanticSimilarClusterItem,
  SemanticSimilarClustersResponse,
} from "../types";

export interface WorkbenchBranchBProps {
  lang: Language;
  activeRoot: string;
  volumeId?: string;
  pass2Unlocked: boolean;
  blurSensitive: boolean;
  refreshSignal: number;
  quarantining: boolean;
  initialPhashThreshold: number;
  initialSemanticThreshold: number;
  onQuarantine: (payload: { item_ids?: string[]; dir_paths?: string[] }) => void;
  onPreviewFile: (item: FileItem, list?: FileItem[]) => void;
  onCompare: (keepItem: FileItem, candidateItem: FileItem) => void;
  onInspectFile: (item: FileItem, list?: FileItem[]) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

type DupSubTab = "folders" | "exact" | "near" | "semantic";

function formatMtimeNs(ns: number | null | undefined): string {
  if (!ns || !Number.isFinite(ns) || ns <= 0) return "-";
  const ms = Math.floor(ns / 1_000_000);
  if (ms <= 0) return "-";
  try {
    return new Date(ms).toISOString().slice(0, 10);
  } catch {
    return "-";
  }
}

function semanticItemToFileItem(it: SemanticSimilarClusterItem): FileItem {
  return {
    id: it.id,
    source_path: it.source_path,
    current_path: it.current_path || it.source_path,
    original_name: it.original_name,
    ext: it.ext,
    media_kind: (it.media_kind as MediaKind) || "photo",
    is_project_dir: false,
    size_bytes: it.size_bytes,
    mtime_ns: it.mtime_ns,
    partial_hash: "",
    sha256: "",
    phash: "",
    dhash: "",
    width: it.width,
    height: it.height,
    duration_sec: null,
    captured_at: null,
    metadata: {},
    sidecars: [],
    thumb_relpath: it.thumb_relpath,
    category_id: it.category_id,
    subcategory_id: it.subcategory_id,
    proposed_subcategory: "",
    confidence: 1,
    caption: "",
    ocr_text: "",
    doc_snippet: "",
    tags: [],
    suggested_filename: "",
    rename_enabled: null,
    sensitive: it.sensitive,
    sensitive_reason: "",
    reasoning: "",
    classified_by: "semantic",
    model_used: "",
    destination_path: "",
    planned_action: "move",
    status: "needs_review",
    error_message: "",
    job_id: null,
    created_at: "",
    updated_at: "",
  };
}

export function WorkbenchBranchB({
  lang,
  activeRoot,
  volumeId,
  pass2Unlocked,
  blurSensitive,
  refreshSignal,
  quarantining,
  initialPhashThreshold,
  initialSemanticThreshold,
  onQuarantine,
  onPreviewFile,
  onCompare,
  onInspectFile,
  onNotify,
}: WorkbenchBranchBProps) {
  const isZh = lang === "zh-CN";
  const [subTab, setSubTab] = useState<DupSubTab>("folders");

  const [dupData, setDupData] = useState<DiskDuplicatesResponse | null>(null);
  const [loadingDups, setLoadingDups] = useState(false);
  const [phashThreshold, setPhashThreshold] = useState(initialPhashThreshold);
  const [minFolderFiles, setMinFolderFiles] = useState(2);
  const [minFolderMb, setMinFolderMb] = useState(1);

  const [semanticClusters, setSemanticClusters] = useState<SemanticSimilarClustersResponse | null>(null);
  const [loadingSemantic, setLoadingSemantic] = useState(false);
  const [semanticThreshold, setSemanticThreshold] = useState(initialSemanticThreshold);

  // Keep overrides
  const [folderKeepOverride, setFolderKeepOverride] = useState<Record<string, string>>({});
  const [exactKeepOverride, setExactKeepOverride] = useState<Record<string, string>>({});
  const [nearKeepOverride, setNearKeepOverride] = useState<Record<string, string>>({});
  const [semanticKeepOverride, setSemanticKeepOverride] = useState<Record<string, string>>({});

  // EXACT group: safe default = pre-check non-keep copies (track unchecked exclusions)
  const [uncheckedDupDirs, setUncheckedDupDirs] = useState<Set<string>>(new Set());
  const [uncheckedExactIds, setUncheckedExactIds] = useState<Set<string>>(new Set());

  // SUSPECTED SIMILAR group: CRITICAL SAFETY RULE — ALL items start UNCHECKED by default!
  const [checkedNearIds, setCheckedNearIds] = useState<Set<string>>(new Set());
  const [checkedSemanticIds, setCheckedSemanticIds] = useState<Set<string>>(new Set());

  // Byte-by-byte verification state per exact file group
  const [verifyingGroupId, setVerifyingGroupId] = useState<string | null>(null);
  const [verifyResults, setVerifyResults] = useState<Record<string, DuplicateVerifyResult>>({});

  const loadDuplicates = useCallback(async () => {
    setLoadingDups(true);
    try {
      const res = await api.diskDuplicates({
        volume_id: volumeId || undefined,
        path_prefix: activeRoot || undefined,
        phash_threshold: phashThreshold,
        min_folder_files: minFolderFiles,
        min_folder_mb: minFolderMb,
      });
      setDupData(res);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoadingDups(false);
    }
  }, [volumeId, activeRoot, phashThreshold, minFolderFiles, minFolderMb, onNotify]);

  const loadSemanticClusters = useCallback(async () => {
    setLoadingSemantic(true);
    try {
      const res = await api.semanticSimilarClusters({
        volume_id: volumeId || undefined,
        path_prefix: activeRoot || undefined,
        threshold: semanticThreshold,
      });
      setSemanticClusters(res);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoadingSemantic(false);
    }
  }, [volumeId, activeRoot, semanticThreshold, onNotify]);

  useEffect(() => {
    loadDuplicates();
    if (subTab === "semantic") loadSemanticClusters();
  }, [subTab, loadDuplicates, loadSemanticClusters, refreshSignal]);

  const handleVerifyExactGroup = async (groupId: string, items: FileItem[]) => {
    setVerifyingGroupId(groupId);
    try {
      const res = await api.diskVerifyDuplicates({
        item_ids: items.map((it) => it.id),
      });
      setVerifyResults((prev) => ({ ...prev, [groupId]: res }));
      if (res.verified_exact) {
        onNotify(res.summary || (isZh ? "逐字节核验通过：100% 完全一致" : "Verified 100% byte-identical"));
      } else {
        onNotify(
          res.summary || (isZh ? "发现字节差异，请勿盲目删除！" : "Byte mismatch detected!"),
          "err"
        );
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setVerifyingGroupId(null);
    }
  };

  // Selections
  const selectedDupFolderPaths = useMemo(() => {
    const out: string[] = [];
    for (const grp of dupData?.duplicate_folders || []) {
      const keepDir = folderKeepOverride[grp.group_id] || grp.keep_dir || grp.dirs[0]?.dir_path;
      for (const d of grp.dirs) {
        if (d.dir_path !== keepDir && !uncheckedDupDirs.has(d.dir_path)) {
          out.push(d.dir_path);
        }
      }
    }
    return out;
  }, [dupData?.duplicate_folders, folderKeepOverride, uncheckedDupDirs]);

  const selectedExactIds = useMemo(() => {
    const out: string[] = [];
    for (const grp of dupData?.exact_groups || []) {
      const keepId = exactKeepOverride[grp.group_id] || grp.keep_id || grp.items[0]?.id;
      for (const it of grp.items) {
        if (it.id !== keepId && !uncheckedExactIds.has(it.id)) {
          out.push(it.id);
        }
      }
    }
    return out;
  }, [dupData?.exact_groups, exactKeepOverride, uncheckedExactIds]);

  const selectedNearIds = useMemo(() => {
    const out: string[] = [];
    for (const grp of dupData?.near_groups || []) {
      const keepId = nearKeepOverride[grp.group_id] || grp.keep_id || grp.items[0]?.id;
      for (const it of grp.items) {
        if (it.id !== keepId && checkedNearIds.has(it.id)) {
          out.push(it.id);
        }
      }
    }
    return out;
  }, [dupData?.near_groups, nearKeepOverride, checkedNearIds]);

  const selectedSemanticIds = useMemo(() => {
    const out: string[] = [];
    for (const cl of semanticClusters?.clusters || []) {
      const keepId = semanticKeepOverride[cl.cluster_id] || cl.keep_id || cl.items[0]?.id;
      for (const it of cl.items) {
        if (it.id !== keepId && checkedSemanticIds.has(it.id)) {
          out.push(it.id);
        }
      }
    }
    return out;
  }, [semanticClusters?.clusters, semanticKeepOverride, checkedSemanticIds]);

  const isExactTab = subTab === "folders" || subTab === "exact";

  const handleQuarantineActive = () => {
    if (subTab === "folders") {
      onQuarantine({ dir_paths: selectedDupFolderPaths });
    } else if (subTab === "exact") {
      onQuarantine({ item_ids: selectedExactIds });
    } else if (subTab === "near") {
      onQuarantine({ item_ids: selectedNearIds });
      setCheckedNearIds(new Set());
    } else {
      onQuarantine({ item_ids: selectedSemanticIds });
      setCheckedSemanticIds(new Set());
    }
  };

  const activeCount =
    subTab === "folders"
      ? selectedDupFolderPaths.length
      : subTab === "exact"
      ? selectedExactIds.length
      : subTab === "near"
      ? selectedNearIds.length
      : selectedSemanticIds.length;

  return (
    <section className="space-y-4 rounded-2xl border border-slate-200/80 bg-white p-4 shadow-2xs">
      {/* 2-Group Visual Split Navigation */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
        <div className="flex flex-wrap items-center gap-3">
          {/* Group 1: 100% Byte-Exact */}
          <div className="flex flex-wrap items-center gap-1 rounded-xl border border-emerald-200/80 bg-emerald-50/50 p-1">
            <span className="inline-flex items-center gap-1 px-2 text-[10.5px] font-semibold text-emerald-700">
              <CheckCircle2 className="h-3.5 w-3.5" />
              {isZh ? "100% 字节完全一致" : "Byte-Exact"}
            </span>
            <button
              type="button"
              onClick={() => setSubTab("folders")}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                subTab === "folders"
                  ? "bg-white text-slate-900 shadow-2xs ring-1 ring-emerald-200"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              {isZh ? "重复文件夹" : "Folders"} ({dupData?.duplicate_folders?.length ?? 0})
            </button>
            <button
              type="button"
              onClick={() => setSubTab("exact")}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                subTab === "exact"
                  ? "bg-white text-slate-900 shadow-2xs ring-1 ring-emerald-200"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              {isZh ? "精确重复文件" : "Exact SHA-256"} ({dupData?.exact_groups?.length ?? 0})
            </button>
          </div>

          {/* Group 2: Suspected Similar (Default Unchecked) */}
          <div className="flex flex-wrap items-center gap-1 rounded-xl border border-amber-200/80 bg-amber-50/50 p-1">
            <span className="inline-flex items-center gap-1 px-2 text-[10.5px] font-semibold text-amber-700">
              <AlertTriangle className="h-3.5 w-3.5" />
              {isZh ? "疑似一样 · 默认不勾选" : "Suspected Similar"}
            </span>
            <button
              type="button"
              onClick={() => setSubTab("near")}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                subTab === "near"
                  ? "bg-white text-slate-900 shadow-2xs ring-1 ring-amber-200"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              {isZh ? "视觉近似图" : "pHash"} ({dupData?.near_groups?.length ?? 0})
            </button>
            <button
              type="button"
              onClick={() => setSubTab("semantic")}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                subTab === "semantic"
                  ? "bg-white text-slate-900 shadow-2xs ring-1 ring-amber-200"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              {isZh ? "语义相似连拍" : "SigLIP2"} ({semanticClusters?.total_clusters ?? 0})
            </button>
          </div>
        </div>

        {/* Right Controls & Primary Action */}
        <div className="flex flex-wrap items-center gap-2">
          {subTab === "folders" && (
            <>
              <select
                value={minFolderFiles}
                onChange={(e) => setMinFolderFiles(Number(e.target.value))}
                className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-700"
              >
                <option value={1}>{isZh ? "≥1 文件" : "≥1 file"}</option>
                <option value={2}>{isZh ? "≥2 文件" : "≥2 files"}</option>
                <option value={5}>{isZh ? "≥5 文件" : "≥5 files"}</option>
              </select>
              <select
                value={minFolderMb}
                onChange={(e) => setMinFolderMb(Number(e.target.value))}
                className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-700"
              >
                <option value={0}>{isZh ? "不限体积" : "Any MB"}</option>
                <option value={1}>≥1 MB</option>
                <option value={10}>≥10 MB</option>
                <option value={100}>≥100 MB</option>
              </select>
            </>
          )}
          {subTab === "near" && (
            <label className="flex items-center gap-1.5 text-[11px] text-slate-600">
              <span>
                {t(lang, "similarityThresh")}: {phashThreshold}
              </span>
              <input
                type="range"
                min={2}
                max={16}
                value={phashThreshold}
                onChange={(e) => setPhashThreshold(Number(e.target.value))}
                className="w-24 accent-blue-600"
              />
            </label>
          )}
          {subTab === "semantic" && (
            <select
              value={semanticThreshold}
              onChange={(e) => setSemanticThreshold(Number(e.target.value))}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-700"
            >
              <option value={0.84}>{isZh ? "宽松 84%" : "Loose 84%"}</option>
              <option value={0.88}>{isZh ? "标准 88%" : "Standard 88%"}</option>
              <option value={0.92}>{isZh ? "严格 92%" : "Strict 92%"}</option>
              <option value={0.95}>{isZh ? "极严 95%" : "Tight 95%"}</option>
            </select>
          )}

          <button
            type="button"
            disabled={subTab === "semantic" ? loadingSemantic : loadingDups}
            onClick={subTab === "semantic" ? loadSemanticClusters : loadDuplicates}
            className="rounded-lg border border-slate-200 bg-white p-1.5 text-slate-500 transition hover:bg-slate-50 disabled:opacity-50"
            title={isZh ? "刷新" : "Refresh"}
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${
                (subTab === "semantic" ? loadingSemantic : loadingDups) ? "animate-spin" : ""
              }`}
            />
          </button>

          <button
            type="button"
            disabled={quarantining || activeCount === 0}
            onClick={handleQuarantineActive}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold text-white transition disabled:opacity-45 ${
              isExactTab ? "bg-blue-600 hover:bg-blue-700" : "bg-amber-600 hover:bg-amber-700"
            }`}
          >
            <Archive className="h-3.5 w-3.5" />
            {isZh ? "隔离所选副本" : "Quarantine Selected"} ({activeCount})
          </button>
        </div>
      </div>

      {!pass2Unlocked && (
        <div className="rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-600">
          {t(lang, "v8LockedWaitPass2")}
        </div>
      )}

      {/* Safety Hint Banner for Suspected Similar Tabs */}
      {!isExactTab && (
        <div className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50/70 px-3.5 py-2.5 text-xs text-amber-900">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
          <div className="leading-relaxed">
            <span className="font-semibold">
              {isZh ? "安全提示：以下文件并非字节完全相同。" : "Safety Notice: Not byte-identical."}
            </span>{" "}
            {isZh
              ? "可能存在分辨率、裁剪、修图或连拍表情差异。为防误删，所有候选副本默认均不勾选；请先点击「并排对比预览」肉眼确认后再手动勾选隔离。"
              : "Items may differ in resolution, crop, or expression. All items start unchecked by default — inspect via side-by-side compare before selecting."}
          </div>
        </div>
      )}

      {/* Exact Tab 1: Merkle Duplicate Folders */}
      {subTab === "folders" && (
        <div className="space-y-3">
          {loadingDups && !dupData ? (
            <div className="py-12 text-center text-xs text-slate-400">
              {isZh ? "正在计算 Merkle 目录指纹..." : "Computing Merkle duplicate folders..."}
            </div>
          ) : (dupData?.duplicate_folders?.length || 0) === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-200 py-12 text-center text-xs text-slate-400">
              {isZh ? "当前阈值下未检测到完全相同的重复文件夹。" : "No identical duplicate folders found."}
            </div>
          ) : (
            (dupData?.duplicate_folders || []).map((grp) => {
              const keepDir = folderKeepOverride[grp.group_id] || grp.keep_dir || grp.dirs[0]?.dir_path;
              return (
                <div
                  key={grp.group_id}
                  className="rounded-xl border border-slate-200/80 bg-slate-50/40 p-3.5"
                >
                  <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <Folder className="h-4 w-4 text-blue-600" />
                      <span className="font-semibold text-slate-900">{grp.folder_name}</span>
                      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                        <CheckCircle2 className="h-3 w-3" />
                        {isZh ? "Merkle 完全一致" : "Merkle Exact"}
                      </span>
                      <span className="tabular-nums rounded-full bg-white px-2 py-0.5 text-[10.5px] text-slate-600 ring-1 ring-slate-200/80">
                        {grp.file_count} {t(lang, "filesUnit")} · {formatBytes(grp.total_bytes)}
                      </span>
                    </div>
                    <span className="tabular-nums rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] font-semibold text-slate-700">
                      {t(lang, "reclaimable")} {formatBytes(grp.reclaimable_bytes)}
                    </span>
                  </div>

                  <div className="space-y-1.5">
                    {grp.dirs.map((d) => {
                      const isKeep = d.dir_path === keepDir;
                      const isAutoRecommended = d.dir_path === grp.keep_dir;
                      const checked = !isKeep && !uncheckedDupDirs.has(d.dir_path);

                      return (
                        <div
                          key={d.dir_path}
                          className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs transition ${
                            isKeep
                              ? "border-emerald-200 bg-emerald-50/60"
                              : checked
                              ? "border-blue-200 bg-white"
                              : "border-slate-200/80 bg-white/70 opacity-75"
                          }`}
                        >
                          <div className="flex min-w-0 flex-1 items-center gap-2">
                            <input
                              type="checkbox"
                              disabled={isKeep}
                              checked={checked}
                              onChange={() =>
                                setUncheckedDupDirs((prev) => {
                                  const next = new Set(prev);
                                  if (next.has(d.dir_path)) next.delete(d.dir_path);
                                  else next.add(d.dir_path);
                                  return next;
                                })
                              }
                              className="rounded border-slate-300 text-blue-600 disabled:opacity-40"
                            />
                            <span
                              className="min-w-0 flex-1 truncate font-mono text-[11px] text-slate-800"
                              title={d.dir_path}
                            >
                              {d.dir_path}
                            </span>
                          </div>
                          <div className="flex shrink-0 items-center gap-2">
                            <span className="tabular-nums text-[10.5px] text-slate-500">
                              {formatMtimeNs(d.oldest_mtime_ns)}
                            </span>
                            {isKeep ? (
                              <span className="rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white">
                                {isAutoRecommended ? t(lang, "v8KeepRecommended") : t(lang, "v8KeepOverride")}
                              </span>
                            ) : (
                              <button
                                type="button"
                                onClick={() =>
                                  setFolderKeepOverride((prev) => ({
                                    ...prev,
                                    [grp.group_id]: d.dir_path,
                                  }))
                                }
                                className="rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-[10px] font-medium text-slate-600 transition hover:border-emerald-200 hover:bg-emerald-50 hover:text-emerald-700"
                              >
                                {t(lang, "v8SetKeep")}
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })
          )}
        </div>
      )}

      {/* Exact Tab 2: SHA-256 Exact Duplicate Files + Byte-by-Byte Secondary Verify */}
      {subTab === "exact" && (
        <div className="space-y-3">
          {loadingDups && !dupData ? (
            <div className="py-12 text-center text-xs text-slate-400">
              {isZh ? "正在加载精确重复文件组..." : "Loading exact duplicate groups..."}
            </div>
          ) : (dupData?.exact_groups?.length || 0) === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-200 py-12 text-center text-xs text-slate-400">
              {t(lang, "noExactDups")}
            </div>
          ) : (
            (dupData?.exact_groups || []).map((grp) => {
              const keepId = exactKeepOverride[grp.group_id] || grp.keep_id || grp.items[0]?.id;
              const verifyRes = verifyResults[grp.group_id];
              const isVerifying = verifyingGroupId === grp.group_id;

              return (
                <div
                  key={grp.group_id}
                  className="rounded-xl border border-slate-200/80 bg-slate-50/40 p-3.5"
                >
                  <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <CopyCheck className="h-4 w-4 text-emerald-600" />
                      <span className="font-semibold text-slate-900">
                        {grp.items.length} {isZh ? "份副本" : "copies"}
                      </span>
                      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                        <CheckCircle2 className="h-3 w-3" />
                        {isZh ? "SHA-256 完全一致" : "SHA-256 Exact"}
                      </span>
                      {verifyRes && (
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-semibold ${
                            verifyRes.verified_exact
                              ? "border-emerald-300 bg-emerald-100 text-emerald-800"
                              : "border-rose-300 bg-rose-100 text-rose-800"
                          }`}
                        >
                          {verifyRes.verified_exact ? (
                            <ShieldCheck className="h-3 w-3" />
                          ) : (
                            <AlertTriangle className="h-3 w-3" />
                          )}
                          {verifyRes.summary}
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={isVerifying}
                        onClick={() => handleVerifyExactGroup(grp.group_id, grp.items)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 transition hover:border-emerald-300 hover:bg-emerald-50 hover:text-emerald-700 disabled:opacity-50"
                      >
                        <ShieldCheck className={`h-3.5 w-3.5 ${isVerifying ? "animate-pulse" : ""}`} />
                        {isVerifying
                          ? isZh
                            ? "核验中..."
                            : "Verifying..."
                          : isZh
                          ? "逐字节二次核验"
                          : "Verify Byte-for-Byte"}
                      </button>
                      <span className="tabular-nums rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] font-semibold text-slate-700">
                        {t(lang, "reclaimable")} {formatBytes(grp.reclaimable_bytes)}
                      </span>
                    </div>
                  </div>

                  <div className="grid gap-2 md:grid-cols-2">
                    {grp.items.map((it) => {
                      const isKeep = it.id === keepId;
                      const isAutoRecommended = it.id === grp.keep_id;
                      const checked = !isKeep && !uncheckedExactIds.has(it.id);

                      return (
                        <div
                          key={it.id}
                          className={`flex items-start gap-2.5 rounded-lg border p-2.5 text-xs transition ${
                            isKeep
                              ? "border-emerald-200 bg-emerald-50/50"
                              : checked
                              ? "border-blue-200 bg-white"
                              : "border-slate-200/80 bg-white/70 opacity-75"
                          }`}
                        >
                          <input
                            type="checkbox"
                            disabled={isKeep}
                            checked={checked}
                            onChange={() =>
                              setUncheckedExactIds((prev) => {
                                const next = new Set(prev);
                                if (next.has(it.id)) next.delete(it.id);
                                else next.add(it.id);
                                return next;
                              })
                            }
                            className="mt-1 rounded border-slate-300 text-blue-600 disabled:opacity-40"
                          />
                          <button
                            type="button"
                            onClick={() => onPreviewFile(it, grp.items)}
                            className="h-12 w-14 shrink-0 overflow-hidden rounded-md border border-slate-200"
                            title={isZh ? "内置预览" : "Preview"}
                          >
                            <ThumbPreview
                              item={it}
                              blurSensitive={blurSensitive}
                              lang={lang}
                              aspectClass="h-12 w-14"
                              compact
                            />
                          </button>
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex items-center justify-between gap-1.5">
                              <button
                                type="button"
                                onClick={() => onInspectFile(it, grp.items)}
                                className="truncate text-left font-medium text-slate-900 hover:text-blue-600"
                                title={it.original_name}
                              >
                                {it.original_name}
                              </button>
                              <div className="flex shrink-0 items-center gap-1">
                                <button
                                  type="button"
                                  onClick={() => onPreviewFile(it, grp.items)}
                                  className="rounded border border-slate-200 bg-white p-1 text-slate-500 hover:border-blue-200 hover:bg-blue-50 hover:text-blue-600"
                                  title={isZh ? "预览" : "Preview"}
                                >
                                  <Eye className="h-3 w-3" />
                                </button>
                                {isKeep ? (
                                  <span className="rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white">
                                    {isAutoRecommended ? t(lang, "v8KeepRecommended") : t(lang, "v8KeepOverride")}
                                  </span>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setExactKeepOverride((prev) => ({
                                        ...prev,
                                        [grp.group_id]: it.id,
                                      }))
                                    }
                                    className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] text-slate-600 hover:border-emerald-200 hover:bg-emerald-50 hover:text-emerald-700"
                                  >
                                    {t(lang, "v8SetKeep")}
                                  </button>
                                )}
                              </div>
                            </div>
                            <div
                              className="truncate font-mono text-[10px] text-slate-400"
                              title={it.current_path || it.source_path}
                            >
                              {it.current_path || it.source_path}
                            </div>
                            <div className="tabular-nums flex items-center gap-2 text-[10.5px] text-slate-500">
                              <span className="font-mono font-semibold text-slate-700">
                                {formatBytes(it.size_bytes)}
                              </span>
                              {it.width && it.height && (
                                <span>
                                  {it.width}×{it.height}
                                </span>
                              )}
                              <span>{formatMtimeNs(it.mtime_ns)}</span>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })
          )}
        </div>
      )}

      {/* Suspected Tab 1: Near-Duplicate Images (pHash) — DEFAULT UNCHECKED */}
      {subTab === "near" && (
        <div className="space-y-3">
          {loadingDups && !dupData ? (
            <div className="py-12 text-center text-xs text-slate-400">
              {isZh ? "正在加载视觉近似图组..." : "Loading visually similar groups..."}
            </div>
          ) : (dupData?.near_groups?.length || 0) === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-200 py-12 text-center text-xs text-slate-400">
              {t(lang, "noNearDups")}
            </div>
          ) : (
            (dupData?.near_groups || []).map((grp) => {
              const keepId = nearKeepOverride[grp.group_id] || grp.keep_id || grp.items[0]?.id;
              const keepItem = grp.items.find((x) => x.id === keepId) || grp.items[0];
              const firstCandidate = grp.items.find((x) => x.id !== keepItem?.id) || grp.items[1];

              return (
                <div
                  key={grp.group_id}
                  className="rounded-xl border border-amber-200/80 bg-amber-50/20 p-3.5"
                >
                  <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <AlertTriangle className="h-4 w-4 text-amber-600" />
                      <span className="font-semibold text-slate-900">
                        {grp.items.length} {isZh ? "张近似图片" : "similar images"}
                      </span>
                      <span className="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 font-mono text-[10px] font-semibold text-amber-700">
                        {t(lang, "distanceLabel")} {grp.distance}
                      </span>
                    </div>

                    <div className="flex items-center gap-2">
                      {keepItem && firstCandidate && (
                        <button
                          type="button"
                          onClick={() => onCompare(keepItem, firstCandidate)}
                          className="inline-flex items-center gap-1 rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-1 text-[11px] font-semibold text-blue-700 transition hover:bg-blue-100"
                        >
                          <Columns2 className="h-3.5 w-3.5" />
                          {isZh ? "并排对比预览" : "Side-by-Side Compare"}
                        </button>
                      )}
                      <span className="tabular-nums text-[11px] font-medium text-slate-500">
                        {formatBytes(grp.reclaimable_bytes)}
                      </span>
                    </div>
                  </div>

                  <div className="grid gap-2 md:grid-cols-2">
                    {grp.items.map((it) => {
                      const isKeep = it.id === keepId;
                      const checked = !isKeep && checkedNearIds.has(it.id);

                      return (
                        <div
                          key={it.id}
                          className={`flex items-start gap-2.5 rounded-lg border p-2.5 text-xs transition ${
                            isKeep
                              ? "border-emerald-200 bg-emerald-50/50"
                              : checked
                              ? "border-amber-300 bg-white"
                              : "border-slate-200/80 bg-white"
                          }`}
                        >
                          <input
                            type="checkbox"
                            disabled={isKeep}
                            checked={checked}
                            onChange={() =>
                              setCheckedNearIds((prev) => {
                                const next = new Set(prev);
                                if (next.has(it.id)) next.delete(it.id);
                                else next.add(it.id);
                                return next;
                              })
                            }
                            className="mt-1 rounded border-slate-300 text-amber-600 disabled:opacity-40"
                          />
                          <button
                            type="button"
                            onClick={() => onPreviewFile(it, grp.items)}
                            className="h-12 w-14 shrink-0 overflow-hidden rounded-md border border-slate-200"
                          >
                            <ThumbPreview
                              item={it}
                              blurSensitive={blurSensitive}
                              lang={lang}
                              aspectClass="h-12 w-14"
                              compact
                            />
                          </button>
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex items-center justify-between gap-1.5">
                              <button
                                type="button"
                                onClick={() => onInspectFile(it, grp.items)}
                                className="truncate text-left font-medium text-slate-900 hover:text-blue-600"
                                title={it.original_name}
                              >
                                {it.original_name}
                              </button>
                              <div className="flex shrink-0 items-center gap-1">
                                <button
                                  type="button"
                                  onClick={() => onPreviewFile(it, grp.items)}
                                  className="rounded border border-slate-200 bg-white p-1 text-slate-500 hover:border-blue-200 hover:bg-blue-50 hover:text-blue-600"
                                  title={isZh ? "预览" : "Preview"}
                                >
                                  <Eye className="h-3 w-3" />
                                </button>
                                {!isKeep && keepItem && (
                                  <button
                                    type="button"
                                    onClick={() => onCompare(keepItem, it)}
                                    className="rounded border border-blue-200 bg-blue-50 p-1 text-blue-600 hover:bg-blue-100"
                                    title={isZh ? "与保留项并排对比" : "Compare with keep"}
                                  >
                                    <Columns2 className="h-3 w-3" />
                                  </button>
                                )}
                                {isKeep ? (
                                  <span className="rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white">
                                    {it.id === grp.keep_id ? t(lang, "v8KeepRecommended") : t(lang, "v8KeepOverride")}
                                  </span>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setNearKeepOverride((prev) => ({
                                        ...prev,
                                        [grp.group_id]: it.id,
                                      }));
                                      setCheckedNearIds((prev) => {
                                        const next = new Set(prev);
                                        next.delete(it.id);
                                        return next;
                                      });
                                    }}
                                    className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] text-slate-600 hover:border-emerald-200 hover:bg-emerald-50 hover:text-emerald-700"
                                  >
                                    {t(lang, "v8SetKeep")}
                                  </button>
                                )}
                              </div>
                            </div>
                            <div
                              className="truncate font-mono text-[10px] text-slate-400"
                              title={it.current_path || it.source_path}
                            >
                              {it.current_path || it.source_path}
                            </div>
                            <div className="tabular-nums flex items-center gap-2 text-[10.5px] text-slate-500">
                              <span className="font-mono font-semibold text-slate-700">
                                {formatBytes(it.size_bytes)}
                              </span>
                              {it.width && it.height && (
                                <span>
                                  {it.width}×{it.height}
                                </span>
                              )}
                              <span>{formatMtimeNs(it.mtime_ns)}</span>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })
          )}
        </div>
      )}

      {/* Suspected Tab 2: Semantic Similar Bursts (SigLIP2) — DEFAULT UNCHECKED */}
      {subTab === "semantic" && (
        <div className="space-y-3">
          {loadingSemantic ? (
            <div className="py-12 text-center text-xs text-slate-400">
              <RefreshCw className="mx-auto mb-2 h-5 w-5 animate-spin text-blue-500" />
              {isZh ? "正在基于 SigLIP2 视觉向量聚类连拍/同场景素材..." : "Clustering visually similar bursts..."}
            </div>
          ) : !semanticClusters || semanticClusters.clusters.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-200 py-12 text-center text-xs text-slate-400">
              {isZh
                ? "当前阈值下暂无语义相似连拍簇（可先运行 Pass 3S 语义索引或调低阈值）"
                : "No semantic burst clusters found at this threshold."}
            </div>
          ) : (
            semanticClusters.clusters.map((cl) => {
              const fileItems = cl.items.map(semanticItemToFileItem);
              const keepId = semanticKeepOverride[cl.cluster_id] || cl.keep_id || fileItems[0]?.id;
              const keepItem = fileItems.find((x) => x.id === keepId) || fileItems[0];
              const firstCandidate = fileItems.find((x) => x.id !== keepItem?.id) || fileItems[1];

              return (
                <div
                  key={cl.cluster_id}
                  className="rounded-xl border border-amber-200/80 bg-amber-50/20 p-3.5 text-xs"
                >
                  <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <AlertTriangle className="h-4 w-4 text-amber-600" />
                      <span className="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10.5px] font-semibold text-amber-800">
                        {isZh
                          ? `语义相似度 ${Math.round(cl.avg_similarity * 100)}%`
                          : `Sim ${Math.round(cl.avg_similarity * 100)}%`}
                      </span>
                      <span className="font-semibold text-slate-900">
                        {cl.count} {isZh ? "张同场景/连拍" : "shots"}
                      </span>
                    </div>

                    <div className="flex items-center gap-2">
                      {keepItem && firstCandidate && (
                        <button
                          type="button"
                          onClick={() => onCompare(keepItem, firstCandidate)}
                          className="inline-flex items-center gap-1 rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-1 text-[11px] font-semibold text-blue-700 transition hover:bg-blue-100"
                        >
                          <Columns2 className="h-3.5 w-3.5" />
                          {isZh ? "并排对比预览" : "Side-by-Side Compare"}
                        </button>
                      )}
                      <span className="tabular-nums font-mono text-[11px] text-slate-500">
                        {formatBytes(cl.reclaimable_bytes)}
                      </span>
                    </div>
                  </div>

                  <div className="grid gap-2 md:grid-cols-2">
                    {fileItems.map((it) => {
                      const isKeep = it.id === keepId;
                      const checked = !isKeep && checkedSemanticIds.has(it.id);

                      return (
                        <div
                          key={it.id}
                          className={`flex items-start gap-2.5 rounded-lg border p-2.5 transition ${
                            isKeep
                              ? "border-emerald-200 bg-emerald-50/50"
                              : checked
                              ? "border-amber-300 bg-white"
                              : "border-slate-200/80 bg-white"
                          }`}
                        >
                          <input
                            type="checkbox"
                            disabled={isKeep}
                            checked={checked}
                            onChange={() =>
                              setCheckedSemanticIds((prev) => {
                                const next = new Set(prev);
                                if (next.has(it.id)) next.delete(it.id);
                                else next.add(it.id);
                                return next;
                              })
                            }
                            className="mt-1 rounded border-slate-300 text-amber-600 disabled:opacity-40"
                          />
                          <button
                            type="button"
                            onClick={() => onPreviewFile(it, fileItems)}
                            className="flex h-12 w-14 shrink-0 items-center justify-center overflow-hidden rounded-md border border-slate-200 bg-slate-100"
                          >
                            {it.thumb_relpath ? (
                              <img
                                src={`/api/items/${it.id}/thumbnail`}
                                alt=""
                                className="h-full w-full object-cover"
                              />
                            ) : (
                              <ImageIcon className="h-4 w-4 text-slate-400" />
                            )}
                          </button>
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex items-center justify-between gap-1.5">
                              <button
                                type="button"
                                onClick={() => onPreviewFile(it, fileItems)}
                                className="truncate text-left font-medium text-slate-900 hover:text-blue-600"
                                title={it.original_name}
                              >
                                {it.original_name}
                              </button>
                              <div className="flex shrink-0 items-center gap-1">
                                <button
                                  type="button"
                                  onClick={() => onPreviewFile(it, fileItems)}
                                  className="rounded border border-slate-200 bg-white p-1 text-slate-500 hover:border-blue-200 hover:bg-blue-50 hover:text-blue-600"
                                  title={isZh ? "预览" : "Preview"}
                                >
                                  <Eye className="h-3 w-3" />
                                </button>
                                {!isKeep && keepItem && (
                                  <button
                                    type="button"
                                    onClick={() => onCompare(keepItem, it)}
                                    className="rounded border border-blue-200 bg-blue-50 p-1 text-blue-600 hover:bg-blue-100"
                                    title={isZh ? "与保留项并排对比" : "Compare with keep"}
                                  >
                                    <Columns2 className="h-3 w-3" />
                                  </button>
                                )}
                                {isKeep ? (
                                  <span className="rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white">
                                    {it.id === cl.keep_id ? t(lang, "v8KeepRecommended") : t(lang, "v8KeepOverride")}
                                  </span>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setSemanticKeepOverride((prev) => ({
                                        ...prev,
                                        [cl.cluster_id]: it.id,
                                      }));
                                      setCheckedSemanticIds((prev) => {
                                        const next = new Set(prev);
                                        next.delete(it.id);
                                        return next;
                                      });
                                    }}
                                    className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] text-slate-600 hover:border-emerald-200 hover:bg-emerald-50 hover:text-emerald-700"
                                  >
                                    {t(lang, "v8SetKeep")}
                                  </button>
                                )}
                              </div>
                            </div>
                            <div
                              className="truncate font-mono text-[10px] text-slate-400"
                              title={it.current_path || it.source_path}
                            >
                              {it.current_path || it.source_path}
                            </div>
                            <div className="tabular-nums flex items-center gap-2 text-[10.5px] text-slate-500">
                              <span className="font-mono font-semibold text-slate-700">
                                {formatBytes(it.size_bytes)}
                              </span>
                              {it.width && it.height && (
                                <span>
                                  {it.width}×{it.height}
                                </span>
                              )}
                              <span>{formatMtimeNs(it.mtime_ns)}</span>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })
          )}
        </div>
      )}
    </section>
  );
}
