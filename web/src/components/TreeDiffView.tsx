import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  File as FileIcon,
  Folder,
  FolderOpen,
  FolderSync,
  FolderTree,
  RefreshCw,
  Search,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { api, formatBytes } from "../api";
import { categoryLabel, flattenSubcategories, subcategoryLabel, t } from "../i18n";
import type { Language, PlanTreeNode, PlanTreeResponse, TaxonomyConfig } from "../types";

interface TreeDiffViewProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  statusFilter: string;
  jobId?: string;
  volumeId?: string;
  categoryFilter?: string;
  refreshSignal: number;
  onSelectFile: (fileId: string) => void;
  onChanged: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

function collectFolderPaths(node: PlanTreeNode, maxDepth: number, depth = 0, out = new Set<string>()): Set<string> {
  if (depth <= maxDepth) {
    out.add(node.path || "__root__");
    for (const child of node.children || []) {
      collectFolderPaths(child, maxDepth, depth + 1, out);
    }
  }
  return out;
}

function collectAllPaths(node: PlanTreeNode, out = new Set<string>()): Set<string> {
  out.add(node.path || "__root__");
  for (const child of node.children || []) {
    collectAllPaths(child, out);
  }
  return out;
}

function filterTree(node: PlanTreeNode, needle: string): PlanTreeNode | null {
  if (!needle) return node;
  const q = needle.toLowerCase();
  const folderMatches =
    (node.name || "").toLowerCase().includes(q) || (node.path || "").toLowerCase().includes(q);
  if (folderMatches) return node;

  const matchedFiles = (node.files || []).filter(
    (f) =>
      f.original_name.toLowerCase().includes(q) ||
      f.source_path.toLowerCase().includes(q) ||
      f.destination_path.toLowerCase().includes(q) ||
      (f.tags || []).some((tag) => tag.toLowerCase().includes(q))
  );
  const matchedChildren = (node.children || [])
    .map((c) => filterTree(c, needle))
    .filter((c): c is PlanTreeNode => c !== null);

  if (matchedFiles.length === 0 && matchedChildren.length === 0) return null;

  const childItemIds = matchedChildren.flatMap((c) => c.item_ids);
  const fileItemIds = matchedFiles.map((f) => f.id);
  const itemIds = Array.from(new Set([...childItemIds, ...fileItemIds]));

  return {
    ...node,
    children: matchedChildren,
    files: matchedFiles,
    file_count: matchedFiles.length + matchedChildren.reduce((s, c) => s + c.file_count, 0),
    total_bytes:
      matchedFiles.reduce((s, f) => s + f.size_bytes, 0) +
      matchedChildren.reduce((s, c) => s + c.total_bytes, 0),
    collision_count:
      matchedFiles.filter((f) => f.collision).length +
      matchedChildren.reduce((s, c) => s + c.collision_count, 0),
    sensitive_count:
      matchedFiles.filter((f) => f.sensitive).length +
      matchedChildren.reduce((s, c) => s + c.sensitive_count, 0),
    item_ids: itemIds,
  };
}

function stageBadgeTone(stage: string): string {
  const s = stage.toLowerCase();
  if (s.includes("rule") || s.includes("l0")) return "bg-indigo-50 text-indigo-700 border-indigo-200/70";
  if (s.includes("ocr")) return "bg-cyan-50 text-cyan-700 border-cyan-200/70";
  if (s.includes("phash") || s.includes("sha") || s.includes("cache"))
    return "bg-sky-50 text-sky-700 border-sky-200/70";
  if (s.includes("vlm") || s.includes("llm") || s.includes("ai"))
    return "bg-blue-50 text-blue-700 border-blue-200/70";
  if (s.includes("manual")) return "bg-emerald-50 text-emerald-700 border-emerald-200/70";
  return "bg-slate-100 text-slate-600 border-slate-200";
}

export function TreeDiffView({
  lang,
  taxonomy,
  statusFilter,
  jobId,
  volumeId,
  categoryFilter,
  refreshSignal,
  onSelectFile,
  onChanged,
  onNotify,
}: TreeDiffViewProps) {
  const [data, setData] = useState<PlanTreeResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [filterText, setFilterText] = useState("");
  const [reassignPath, setReassignPath] = useState<string | null>(null);
  const [reassignCat, setReassignCat] = useState("");
  const [reassignSub, setReassignSub] = useState("");

  const loadTree = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.getPlanTree({
        status: statusFilter,
        job_id: jobId || undefined,
        volume_id: volumeId || undefined,
        category_id: categoryFilter || undefined,
      });
      setData(res);
      setExpanded((prev) => {
        if (prev.size > 0) return prev;
        return res.tree ? collectFolderPaths(res.tree, 2) : new Set();
      });
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, jobId, volumeId, categoryFilter, onNotify]);

  useEffect(() => {
    loadTree();
  }, [loadTree, refreshSignal]);

  const displayedTree = useMemo(() => {
    if (!data?.tree) return null;
    const trimmed = filterText.trim();
    return trimmed ? filterTree(data.tree, trimmed) : data.tree;
  }, [data, filterText]);

  const toggleExpand = (pathKey: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(pathKey)) next.delete(pathKey);
      else next.add(pathKey);
      return next;
    });
  };

  const runFolderAction = async (
    node: PlanTreeNode,
    action: "approve" | "skip" | "needs_review" | "reassign",
    extra?: { category_id: string; subcategory_id: string }
  ) => {
    if (!node.item_ids || node.item_ids.length === 0) return;
    const pathKey = node.path || "__root__";
    setBusyPath(pathKey);
    try {
      const res = await api.planTreeAction({
        item_ids: node.item_ids,
        action,
        ...(extra || {}),
      });
      onNotify(
        lang === "zh-CN"
          ? `目录「${node.name || "Root"}」已更新 ${res.updated} 个文件`
          : `Updated ${res.updated} file(s) in "${node.name || "Root"}"`
      );
      setReassignPath(null);
      await loadTree();
      onChanged();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setBusyPath(null);
    }
  };

  const openReassign = (node: PlanTreeNode) => {
    const pathKey = node.path || "__root__";
    if (reassignPath === pathKey) {
      setReassignPath(null);
      return;
    }
    const firstFile = node.files?.[0];
    const defaultCat = firstFile?.category_id || taxonomy?.categories[0]?.id || "";
    const catObj = taxonomy?.categories.find((c) => c.id === defaultCat);
    const flatSubs = flattenSubcategories(catObj, lang);
    const defaultSub =
      (firstFile?.subcategory_id && flatSubs.some((s) => s.id === firstFile.subcategory_id)
        ? firstFile.subcategory_id
        : flatSubs[0]?.id) || "";
    setReassignCat(defaultCat);
    setReassignSub(defaultSub);
    setReassignPath(pathKey);
  };

  const renderNode = (node: PlanTreeNode, depth: number) => {
    const pathKey = node.path || "__root__";
    const isExpanded = filterText.trim().length > 0 || expanded.has(pathKey);
    const hasChildren = (node.children?.length || 0) > 0 || (node.files?.length || 0) > 0;
    const isBusy = busyPath === pathKey;
    const isReassignOpen = reassignPath === pathKey;
    const selectedCatObj = taxonomy?.categories.find((c) => c.id === reassignCat);
    const flatSubs = flattenSubcategories(selectedCatObj, lang);

    return (
      <div key={pathKey} className={depth > 0 ? "border-l border-slate-200/80 pl-3.5" : ""}>
        <div
          onClick={() => hasChildren && toggleExpand(pathKey)}
          className={`group flex flex-wrap items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-xs transition ${
            depth === 0
              ? "bg-slate-100/80 font-semibold text-slate-900"
              : "hover:bg-slate-50 text-slate-800"
          } ${hasChildren ? "cursor-pointer" : ""}`}
        >
          <div className="flex min-w-0 flex-1 items-center gap-1.5">
            <span className="flex h-4 w-4 shrink-0 items-center justify-center text-slate-400">
              {hasChildren ? (
                isExpanded ? (
                  <ChevronDown className="h-3.5 w-3.5" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5" />
                )
              ) : (
                <span className="h-1 w-1 rounded-full bg-slate-300" />
              )}
            </span>
            {isExpanded ? (
              <FolderOpen className="h-4 w-4 shrink-0 text-blue-600" />
            ) : (
              <Folder className="h-4 w-4 shrink-0 text-amber-500" />
            )}
            <span className="truncate font-medium text-slate-900" title={node.path}>
              {node.name || data?.root || (lang === "zh-CN" ? "目标根目录" : "Target Root")}
            </span>
            <span className="tabular-nums shrink-0 rounded-full bg-slate-200/80 px-2 py-0.5 text-[10px] font-semibold text-slate-700">
              {node.file_count} {t(lang, "filesUnit")}
            </span>
            <span className="tabular-nums shrink-0 text-[10px] text-slate-500">
              {formatBytes(node.total_bytes)}
            </span>
            {node.collision_count > 0 && (
              <span
                className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800"
                title={t(lang, "collisionBadge")}
              >
                <AlertTriangle className="h-2.5 w-2.5" />
                {node.collision_count}
              </span>
            )}
            {node.sensitive_count > 0 && (
              <span className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-rose-100 px-1.5 py-0.5 text-[10px] font-semibold text-rose-700">
                <ShieldAlert className="h-2.5 w-2.5" />
                {node.sensitive_count}
              </span>
            )}
          </div>

          {/* Folder-level Actions */}
          {node.item_ids.length > 0 && (
            <div
              className="flex flex-wrap items-center gap-1"
              onClick={(e) => e.stopPropagation()}
            >
              <button
                type="button"
                disabled={isBusy}
                onClick={() => runFolderAction(node, "approve")}
                className="inline-flex items-center gap-1 rounded-md border border-emerald-200 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-700 hover:bg-emerald-100 disabled:opacity-40"
              >
                <CheckCheck className="h-3 w-3" />
                {t(lang, "approveFolder")}
              </button>
              <button
                type="button"
                disabled={isBusy}
                onClick={() => runFolderAction(node, "skip")}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-40"
              >
                <XCircle className="h-3 w-3" />
                {t(lang, "skipFolder")}
              </button>
              <button
                type="button"
                disabled={isBusy}
                onClick={() => openReassign(node)}
                className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium disabled:opacity-40 ${
                  isReassignOpen
                    ? "border-blue-600 bg-blue-600 text-white"
                    : "border-blue-200 bg-blue-50 text-blue-700 hover:bg-blue-100"
                }`}
              >
                <FolderSync className="h-3 w-3" />
                {t(lang, "reassignFolder")}
              </button>
            </div>
          )}
        </div>

        {/* Inline Reassign Popover Bar */}
        {isReassignOpen && (
          <div
            className="my-1.5 ml-6 flex flex-wrap items-center gap-2 rounded-lg border border-blue-200 bg-blue-50/70 px-3 py-2 text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <span className="font-medium text-blue-900">
              {lang === "zh-CN"
                ? `将此目录 ${node.item_ids.length} 个文件改派至：`
                : `Reassign ${node.item_ids.length} file(s) to:`}
            </span>
            <select
              value={reassignCat}
              onChange={(e) => {
                const cid = e.target.value;
                setReassignCat(cid);
                const c = taxonomy?.categories.find((x) => x.id === cid);
                const subs = flattenSubcategories(c, lang);
                setReassignSub(subs[0]?.id || "");
              }}
              className="rounded-md border border-blue-200 bg-white px-2 py-1 text-xs text-slate-800"
            >
              {taxonomy?.categories.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.code ? `${c.code} ` : ""}
                  {lang === "zh-CN" ? c.label_zh : c.label_en}
                </option>
              ))}
            </select>
            <select
              value={reassignSub}
              onChange={(e) => setReassignSub(e.target.value)}
              className="rounded-md border border-blue-200 bg-white px-2 py-1 text-xs text-slate-800"
            >
              {flatSubs.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.label}
                </option>
              ))}
            </select>
            <button
              type="button"
              disabled={!reassignCat || isBusy}
              onClick={() =>
                runFolderAction(node, "reassign", {
                  category_id: reassignCat,
                  subcategory_id: reassignSub,
                })
              }
              className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-40"
            >
              <Check className="h-3 w-3" />
              {lang === "zh-CN" ? "应用" : "Apply"}
            </button>
            <button
              type="button"
              onClick={() => setReassignPath(null)}
              className="rounded-md px-2 py-1 text-xs text-slate-500 hover:text-slate-800"
            >
              {t(lang, "cancel")}
            </button>
          </div>
        )}

        {/* Expanded Children & Files */}
        {isExpanded && (
          <div className="mt-1 space-y-1">
            {(node.children || []).map((child) => renderNode(child, depth + 1))}

            {(node.files || []).length > 0 && (
              <div className="ml-5 space-y-1 py-0.5">
                {node.files.map((file) => {
                  const srcParts = (file.source_path || "").split(/[\\/]/);
                  const srcParent = srcParts.slice(-2, -1)[0] || "";
                  const confPct = Math.round((file.confidence || 0) * 100);
                  return (
                    <div
                      key={file.id}
                      onClick={() => onSelectFile(file.id)}
                      className={`flex cursor-pointer flex-wrap items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-[11px] transition ${
                        file.status === "approved"
                          ? "border-emerald-200/80 bg-emerald-50/40 hover:bg-emerald-50"
                          : "border-slate-100 bg-white hover:border-blue-200 hover:bg-blue-50/30"
                      }`}
                    >
                      <div className="flex min-w-0 flex-1 items-center gap-2">
                        <span
                          className={`h-2 w-2 shrink-0 rounded-full ${
                            file.status === "approved"
                              ? "bg-emerald-500"
                              : file.status === "skipped"
                              ? "bg-slate-300"
                              : "bg-blue-500"
                          }`}
                          title={file.status}
                        />
                        <FileIcon className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                        <span className="truncate font-medium text-slate-900" title={file.destination_path}>
                          {file.original_name}
                        </span>
                        {srcParent && (
                          <span
                            className="hidden truncate font-mono text-[10px] text-slate-400 md:inline"
                            title={file.source_path}
                          >
                            ← {srcParent}
                          </span>
                        )}
                        {file.sensitive && (
                          <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-amber-500" />
                        )}
                        {file.collision && (
                          <span
                            className="inline-flex shrink-0 items-center gap-0.5 rounded bg-amber-100 px-1 py-0.5 text-[10px] font-semibold text-amber-800"
                            title={t(lang, "collisionBadge")}
                          >
                            <AlertTriangle className="h-2.5 w-2.5" />
                            _2
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-medium text-blue-700">
                          {categoryLabel(taxonomy, file.category_id, lang)} /{" "}
                          {subcategoryLabel(taxonomy, file.category_id, file.subcategory_id, lang)}
                        </span>
                        {(file.tags || []).slice(0, 2).map((tag) => (
                          <span
                            key={tag}
                            className="hidden rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600 sm:inline"
                          >
                            #{tag}
                          </span>
                        ))}
                        <span
                          className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${stageBadgeTone(
                            file.classified_by
                          )}`}
                        >
                          {file.classified_by}
                        </span>
                        <span
                          className={`tabular-nums rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${
                            file.confidence >= 0.85
                              ? "bg-emerald-50 text-emerald-700"
                              : file.confidence >= 0.6
                              ? "bg-amber-50 text-amber-700"
                              : "bg-rose-50 text-rose-700"
                          }`}
                        >
                          {confPct}%
                        </span>
                        <span className="tabular-nums w-16 text-right text-[10px] text-slate-400">
                          {formatBytes(file.size_bytes)}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    );
  };

  const stageEntries = Object.entries(data?.stage_counts || {}).filter(([, count]) => count > 0);

  return (
    <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      {/* Header & Summary Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <FolderTree className="h-4 w-4 text-blue-600" />
            <h3 className="text-sm font-semibold text-slate-900">{t(lang, "treeDiffTitle")}</h3>
            {data && (
              <>
                <span className="tabular-nums rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-semibold text-slate-700">
                  {data.total_files.toLocaleString()} {t(lang, "filesUnit")} ·{" "}
                  {formatBytes(data.total_bytes)}
                </span>
                {data.collision_count > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
                    <AlertTriangle className="h-3 w-3" />
                    {data.collision_count} {lang === "zh-CN" ? "同名冲突" : "collisions"}
                  </span>
                )}
                {data.sensitive_count > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-rose-100 px-2 py-0.5 text-[11px] font-semibold text-rose-700">
                    <ShieldAlert className="h-3 w-3" />
                    {data.sensitive_count} {t(lang, "sensitiveTag")}
                  </span>
                )}
              </>
            )}
          </div>
          {data?.root && (
            <div className="mt-1 truncate font-mono text-[11px] text-slate-400" title={data.root}>
              {data.root}
            </div>
          )}
          {stageEntries.length > 0 && (
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {stageEntries.map(([stage, count]) => (
                <span
                  key={stage}
                  className={`tabular-nums rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium ${stageBadgeTone(
                    stage
                  )}`}
                >
                  {stage}:{count}
                </span>
              ))}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
            <input
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder={lang === "zh-CN" ? "过滤目录或文件名..." : "Filter folders or files..."}
              className="w-44 rounded-lg border border-slate-200 py-1.5 pl-8 pr-2.5 text-xs focus:border-blue-500 focus:outline-none"
            />
          </div>
          <button
            type="button"
            onClick={() => data?.tree && setExpanded(collectAllPaths(data.tree))}
            className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
          >
            {t(lang, "expandAll")}
          </button>
          <button
            type="button"
            onClick={() =>
              data?.tree && setExpanded(new Set([data.tree.path || "__root__"]))
            }
            className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
          >
            {t(lang, "collapseAll")}
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={loadTree}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />
            {lang === "zh-CN" ? "刷新" : "Refresh"}
          </button>
        </div>
      </div>

      {/* Tree Body */}
      {loading && !data ? (
        <div className="py-12 text-center text-xs text-slate-400">Loading tree diff...</div>
      ) : !displayedTree || displayedTree.file_count === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-200 py-12 text-center text-xs text-slate-400">
          {t(lang, "noReviewItems")}
        </div>
      ) : (
        <div className="max-h-[68vh] space-y-1 overflow-y-auto pr-1">
          {renderNode(displayedTree, 0)}
        </div>
      )}
    </div>
  );
}
