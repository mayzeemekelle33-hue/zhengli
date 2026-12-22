import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCheck,
  FolderTree,
  LayoutGrid,
  List,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
  Tag,
  XCircle,
} from "lucide-react";
import { api, formatBytes } from "../api";
import { ItemDetailDrawer } from "../components/ItemDetailDrawer";
import { ThumbPreview } from "../components/ThumbPreview";
import { TreeDiffView } from "../components/TreeDiffView";
import { categoryLabel, flattenSubcategories, subcategoryLabel, t } from "../i18n";
import type { FileItem, Language, TaxonomyConfig } from "../types";

interface ReviewPageProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  blurSensitive: boolean;
  approvedCount: number;
  defaultConfidenceThreshold: number;
  refreshSignal: number;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

type FilterMode =
  | "all"
  | "needs_review"
  | "approved"
  | "low_conf"
  | "fallback"
  | "sensitive"
  | "proposals";

export function ReviewPage({
  lang,
  taxonomy,
  blurSensitive,
  approvedCount,
  defaultConfidenceThreshold,
  refreshSignal,
  onGlobalRefresh,
  onNotify,
}: ReviewPageProps) {
  const [items, setItems] = useState<FileItem[]>([]);
  const [total, setTotal] = useState(0);
  const [viewMode, setViewMode] = useState<"grid" | "table" | "tree">("grid");
  const [filterMode, setFilterMode] = useState<FilterMode>("all");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [activeItemId, setActiveItemId] = useState<string | null>(null);
  const [externalActiveItem, setExternalActiveItem] = useState<FileItem | null>(null);
  const [treeTick, setTreeTick] = useState(0);
  const [loading, setLoading] = useState(false);
  const [executing, setExecuting] = useState(false);
  const [reclassifying, setReclassifying] = useState(false);
  const [bulkCat, setBulkCat] = useState("");
  const [bulkSub, setBulkSub] = useState("");
  const pageSize = 60;

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params: Record<string, string | number | boolean | undefined> = {
        q: query.trim() || undefined,
        category_id: categoryFilter || undefined,
        status:
          filterMode === "needs_review"
            ? "needs_review"
            : filterMode === "approved"
            ? "approved"
            : filterMode === "fallback"
            ? "needs_review,approved,error"
            : "needs_review,approved",
        classified_by: filterMode === "fallback" ? "fallback,pending" : undefined,
        max_confidence:
          filterMode === "low_conf" ? Math.max(0.01, defaultConfidenceThreshold - 0.001) : undefined,
        sensitive: filterMode === "sensitive" ? true : undefined,
        has_proposal: filterMode === "proposals" ? true : undefined,
        sort: filterMode === "low_conf" ? "confidence_asc" : "updated_desc",
        limit: pageSize,
        offset: page * pageSize,
      };
      const res = await api.listItems(params);
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoading(false);
    }
  }, [query, categoryFilter, filterMode, page, defaultConfidenceThreshold, onNotify]);

  useEffect(() => {
    const timer = window.setTimeout(load, 120);
    return () => window.clearTimeout(timer);
  }, [load, refreshSignal]);

  const activeIdx = activeItemId ? items.findIndex((x) => x.id === activeItemId) : -1;
  const activeItem =
    activeIdx >= 0
      ? items[activeIdx]
      : externalActiveItem && externalActiveItem.id === activeItemId
      ? externalActiveItem
      : null;

  const handleSelectTreeFile = useCallback(
    async (fileId: string) => {
      const existing = items.find((x) => x.id === fileId);
      if (existing) {
        setExternalActiveItem(null);
        setActiveItemId(fileId);
        return;
      }
      try {
        const fetched = await api.getItem(fileId);
        setExternalActiveItem(fetched);
        setActiveItemId(fetched.id);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      }
    },
    [items, onNotify]
  );

  const treeStatusParam =
    filterMode === "needs_review"
      ? "needs_review"
      : filterMode === "approved"
      ? "approved"
      : "needs_review,approved";

  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleBulkStatus = async (status: "approved" | "skipped") => {
    if (selected.size === 0) return;
    try {
      const res = await api.bulkUpdate({ item_ids: Array.from(selected), status });
      onNotify(`${res.updated} ${t(lang, "filesUnit")}`);
      setSelected(new Set());
      load();
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleBulkRename = async (enabled: boolean) => {
    if (selected.size === 0) return;
    try {
      const res = await api.bulkUpdate({
        item_ids: Array.from(selected),
        rename_enabled: enabled,
      });
      onNotify(
        `${enabled ? t(lang, "renameOn") : t(lang, "renameOff")}: ${res.updated} ${t(lang, "filesUnit")}`
      );
      load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleBulkCategory = async () => {
    if (selected.size === 0 || !bulkCat) return;
    try {
      const res = await api.bulkUpdate({
        item_ids: Array.from(selected),
        category_id: bulkCat,
        subcategory_id: bulkSub || undefined,
      });
      onNotify(`${res.updated} ${t(lang, "filesUnit")}`);
      load();
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleReclassify = async (allFallback: boolean) => {
    setReclassifying(true);
    try {
      const res = await api.reclassifyItems(
        allFallback
          ? { include_all_fallback: true, use_ai: true }
          : { item_ids: Array.from(selected), use_ai: true, skip_rules: true }
      );
      if (!res.ai_reachable) {
        onNotify(
          lang === "zh-CN"
            ? `本地 AI 离线，${res.updated} 个文件维持启发式分类`
            : `Local AI offline — ${res.updated} item(s) remain fallback`,
          "err"
        );
      } else {
        onNotify(
          lang === "zh-CN"
            ? `AI 重分类完成：已更新 ${res.updated} / ${res.total}`
            : `Reclassified ${res.updated} / ${res.total} item(s)`
        );
      }
      load();
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setReclassifying(false);
    }
  };

  const handleApproveHighConf = async () => {
    try {
      const res = await api.approveHighConf(defaultConfidenceThreshold);
      onNotify(
        lang === "zh-CN"
          ? `已一键批准 ${res.approved} 个高置信度（≥${res.threshold_pct}% 且非敏感）文件`
          : `Approved ${res.approved} non-sensitive item(s) (≥${res.threshold_pct}%)`
      );
      load();
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleExecute = async (allApproved: boolean) => {
    setExecuting(true);
    try {
      const res = await api.executeItems(
        allApproved ? { include_all_approved: true } : { item_ids: Array.from(selected) }
      );
      onNotify(
        lang === "zh-CN"
          ? `执行完成 (${res.batch_id})：成功 ${res.succeeded}，失败 ${res.failed}`
          : `Executed (${res.batch_id}): ${res.succeeded} succeeded, ${res.failed} failed`
      );
      setSelected(new Set());
      load();
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setExecuting(false);
    }
  };

  const quickPatch = async (item: FileItem, patch: Record<string, unknown>) => {
    try {
      const updated = await api.patchItem(item.id, patch);
      setItems((prev) => prev.map((x) => (x.id === item.id ? updated : x)));
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const bulkCatObj = taxonomy?.categories.find((c) => c.id === bulkCat);

  const pills: Array<{ id: FilterMode; label: string }> = [
    { id: "all", label: t(lang, "filterAll") },
    { id: "needs_review", label: t(lang, "filterNeedsReview") },
    { id: "approved", label: t(lang, "filterApproved") },
    { id: "low_conf", label: t(lang, "filterLowConf") },
    { id: "fallback", label: t(lang, "filterFallback") },
    { id: "sensitive", label: t(lang, "filterSensitive") },
    { id: "proposals", label: t(lang, "filterProposals") },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{t(lang, "reviewTitle")}</h2>
          <p className="mt-0.5 text-xs text-slate-500">{t(lang, "reviewSubtitle")}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {filterMode === "fallback" && total > 0 && (
            <button
              type="button"
              disabled={reclassifying}
              onClick={() => handleReclassify(true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-xs font-semibold text-blue-700 hover:bg-blue-100 disabled:opacity-40"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${reclassifying ? "animate-spin" : ""}`} />
              {t(lang, "upgradeFallback")}
            </button>
          )}
          <button
            type="button"
            onClick={handleApproveHighConf}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <CheckCheck className="h-3.5 w-3.5 text-blue-600" />
            {t(lang, "approveHighConf")} (≥{Math.round(defaultConfidenceThreshold * 100)}%)
          </button>
          <button
            type="button"
            disabled={executing || approvedCount === 0}
            onClick={() => handleExecute(true)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white shadow-xs hover:bg-emerald-700 disabled:opacity-40"
          >
            <Play className="h-3.5 w-3.5 fill-current" />
            {t(lang, "executeApproved")} ({approvedCount})
          </button>
        </div>
      </div>

      {/* Filters & Search */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3">
        <div className="flex flex-wrap gap-1">
          {pills.map((p) => (
            <button
              key={p.id}
              type="button"
              onClick={() => {
                setFilterMode(p.id);
                setPage(0);
              }}
              className={`rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
                filterMode === p.id
                  ? "bg-blue-600 text-white"
                  : "bg-slate-100 text-slate-600 hover:bg-slate-200"
              }`}
            >
              {p.label}
            </button>
          ))}
        </div>
        <select
          value={categoryFilter}
          onChange={(e) => {
            setCategoryFilter(e.target.value);
            setPage(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700"
        >
          <option value="">{t(lang, "allCategories")}</option>
          {taxonomy?.categories.map((c) => (
            <option key={c.id} value={c.id}>
              {lang === "zh-CN" ? c.label_zh : c.label_en}
            </option>
          ))}
        </select>
        <div className="relative min-w-[180px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
          <input
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setPage(0);
            }}
            placeholder={t(lang, "searchPlaceholder")}
            className="w-full rounded-lg border border-slate-200 py-1.5 pl-8 pr-3 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
          />
        </div>
        {/* Grid / Table / Tree Diff switch */}
        <div className="flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
          <button
            type="button"
            onClick={() => setViewMode("grid")}
            title={t(lang, "gridView")}
            className={`rounded-md p-1.5 ${
              viewMode === "grid" ? "bg-white text-blue-600 shadow-2xs" : "text-slate-500"
            }`}
          >
            <LayoutGrid className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setViewMode("table")}
            title={t(lang, "tableView")}
            className={`rounded-md p-1.5 ${
              viewMode === "table" ? "bg-white text-blue-600 shadow-2xs" : "text-slate-500"
            }`}
          >
            <List className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setViewMode("tree")}
            title={t(lang, "treeView")}
            className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium ${
              viewMode === "tree" ? "bg-white text-blue-600 shadow-2xs" : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <FolderTree className="h-3.5 w-3.5" />
            <span>{t(lang, "treeView")}</span>
          </button>
        </div>
      </div>

      {/* Bulk toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-100/70 px-3 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => setSelected(new Set(items.map((x) => x.id)))}
            className="rounded-md border border-slate-200 bg-white px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-50"
          >
            {t(lang, "selectAll")}
          </button>
          {selected.size > 0 && (
            <>
              <button
                type="button"
                onClick={() => setSelected(new Set())}
                className="rounded-md px-2 py-1 text-slate-500 hover:text-slate-800"
              >
                {t(lang, "clearSel")} ({selected.size})
              </button>
              <button
                type="button"
                onClick={() => handleBulkStatus("approved")}
                className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-2.5 py-1 font-medium text-white hover:bg-blue-700"
              >
                <CheckCheck className="h-3.5 w-3.5" />
                {t(lang, "approveSelected")}
              </button>
              <button
                type="button"
                disabled={executing}
                onClick={() => handleExecute(false)}
                className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 font-medium text-white hover:bg-emerald-700"
              >
                <Play className="h-3 w-3 fill-current" />
                {t(lang, "executeSelected")}
              </button>
              <button
                type="button"
                disabled={reclassifying}
                onClick={() => handleReclassify(false)}
                className="inline-flex items-center gap-1 rounded-md border border-blue-200 bg-blue-50 px-2.5 py-1 font-medium text-blue-700 hover:bg-blue-100 disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${reclassifying ? "animate-spin" : ""}`} />
                {t(lang, "reclassifyAi")}
              </button>
              <button
                type="button"
                onClick={() => handleBulkRename(true)}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-slate-700 hover:bg-slate-50"
                title={t(lang, "toggleAiRename")}
              >
                <Tag className="h-3 w-3 text-indigo-500" />
                {t(lang, "renameOn")}
              </button>
              <button
                type="button"
                onClick={() => handleBulkRename(false)}
                className="rounded-md border border-slate-200 bg-white px-2 py-1 text-slate-600 hover:bg-slate-50"
              >
                {t(lang, "renameOff")}
              </button>
              <button
                type="button"
                onClick={() => handleBulkStatus("skipped")}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-slate-600 hover:bg-slate-50"
              >
                <XCircle className="h-3.5 w-3.5" />
                {t(lang, "skipSelected")}
              </button>

              <div className="flex items-center gap-1 border-l border-slate-300 pl-2">
                <select
                  value={bulkCat}
                  onChange={(e) => {
                    const id = e.target.value;
                    setBulkCat(id);
                    const c = taxonomy?.categories.find((x) => x.id === id);
                    setBulkSub(c?.subcategories[0]?.id || "");
                  }}
                  className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs"
                >
                  <option value="">{t(lang, "moveToCategory")}...</option>
                  {taxonomy?.categories.map((c) => (
                    <option key={c.id} value={c.id}>
                      {lang === "zh-CN" ? c.label_zh : c.label_en}
                    </option>
                  ))}
                </select>
                {bulkCatObj && (
                  <select
                    value={bulkSub}
                    onChange={(e) => setBulkSub(e.target.value)}
                    className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs"
                  >
                    {flattenSubcategories(bulkCatObj, lang).map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.label}
                      </option>
                    ))}
                  </select>
                )}
                {bulkCat && (
                  <button
                    type="button"
                    onClick={handleBulkCategory}
                    className="rounded-md bg-slate-800 px-2 py-1 font-medium text-white hover:bg-slate-900"
                  >
                    OK
                  </button>
                )}
              </div>
            </>
          )}
        </div>
        <div className="tabular-nums text-slate-500">
          {t(lang, "showingCount")} {total.toLocaleString()} {t(lang, "filesUnit")}
        </div>
      </div>

      {/* Tree Diff / Grid / Table */}
      {viewMode === "tree" ? (
        <TreeDiffView
          lang={lang}
          taxonomy={taxonomy}
          statusFilter={treeStatusParam}
          categoryFilter={categoryFilter}
          refreshSignal={refreshSignal + treeTick}
          onSelectFile={handleSelectTreeFile}
          onChanged={() => {
            load();
            onGlobalRefresh();
          }}
          onNotify={onNotify}
        />
      ) : loading && items.length === 0 ? (
        <div className="py-16 text-center text-xs text-slate-400">Loading...</div>
      ) : items.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-200 bg-white py-16 text-center text-xs text-slate-400">
          {t(lang, "noReviewItems")}
        </div>
      ) : viewMode === "grid" ? (
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {items.map((item) => {
            const isSel = selected.has(item.id);
            const confPct = Math.round(item.confidence * 100);
            const confCls =
              item.confidence >= 0.85
                ? "bg-emerald-50 text-emerald-700"
                : item.confidence >= 0.6
                ? "bg-amber-50 text-amber-700"
                : "bg-rose-50 text-rose-700";

            return (
              <div
                key={item.id}
                onClick={() => setActiveItemId(item.id)}
                className={`group flex cursor-pointer flex-col overflow-hidden rounded-xl border bg-white transition ${
                  isSel
                    ? "border-blue-500 ring-2 ring-blue-500/20"
                    : item.status === "approved"
                    ? "border-emerald-300"
                    : "border-slate-200 hover:border-slate-300 hover:shadow-sm"
                }`}
              >
                <div className="relative">
                  <ThumbPreview item={item} blurSensitive={blurSensitive} lang={lang} />
                  <input
                    type="checkbox"
                    checked={isSel}
                    onClick={(e) => e.stopPropagation()}
                    onChange={() => toggleSelect(item.id)}
                    className="absolute left-2.5 top-2.5 h-4 w-4 rounded border-white/80 bg-white/90 text-blue-600 shadow-xs"
                  />
                  <div className="absolute right-2 top-2 flex items-center gap-1">
                    {item.sensitive && (
                      <span className="inline-flex items-center gap-0.5 rounded-full bg-amber-500 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow-xs">
                        <ShieldAlert className="h-3 w-3" />
                      </span>
                    )}
                    <span
                      className={`tabular-nums rounded-full px-2 py-0.5 text-[10px] font-semibold shadow-xs ${confCls}`}
                    >
                      {confPct}%
                    </span>
                  </div>
                </div>

                <div className="flex flex-1 flex-col p-3 text-xs">
                  <div className="truncate font-semibold text-slate-900" title={item.original_name}>
                    {item.original_name}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-1">
                    <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[11px] font-medium text-blue-700">
                      {categoryLabel(taxonomy, item.category_id, lang)} /{" "}
                      {subcategoryLabel(taxonomy, item.category_id, item.subcategory_id, lang)}
                    </span>
                    {item.proposed_subcategory && (
                      <span className="inline-flex items-center gap-0.5 rounded bg-violet-50 px-1.5 py-0.5 text-[10px] font-medium text-violet-700">
                        <Sparkles className="h-2.5 w-2.5" />
                        {item.proposed_subcategory}
                      </span>
                    )}
                    {item.collision && (
                      <span
                        className="inline-flex items-center gap-0.5 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-800"
                        title={t(lang, "collisionBadge")}
                      >
                        <AlertTriangle className="h-2.5 w-2.5" />
                        _2
                      </span>
                    )}
                  </div>
                  {item.caption && (
                    <p className="mt-1.5 line-clamp-2 text-[11px] leading-relaxed text-slate-500">
                      {item.caption}
                    </p>
                  )}
                  <div
                    className="mt-2 truncate rounded bg-slate-50 px-1.5 py-1 font-mono text-[10px] text-slate-500"
                    title={item.destination_path}
                  >
                    → {item.destination_path.split(/[\\/]/).slice(-3).join("\\")}
                  </div>

                  <div className="mt-auto flex items-center justify-between pt-2.5">
                    <span className="tabular-nums text-[10px] text-slate-400">
                      {formatBytes(item.size_bytes)} · {item.classified_by}
                    </span>
                    <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        onClick={() => quickPatch(item, { status: "skipped" })}
                        className="rounded-md px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-100"
                      >
                        {t(lang, "skip")}
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          quickPatch(item, {
                            status: item.status === "approved" ? "needs_review" : "approved",
                          })
                        }
                        className={`inline-flex items-center gap-0.5 rounded-md px-2 py-1 text-[11px] font-medium ${
                          item.status === "approved"
                            ? "bg-emerald-100 text-emerald-800"
                            : "bg-blue-600 text-white hover:bg-blue-700"
                        }`}
                      >
                        <Check className="h-3 w-3" />
                        {item.status === "approved"
                          ? lang === "zh-CN"
                            ? "已批"
                            : "OK"
                          : t(lang, "approve")}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        /* Compact high-density Table View with inline category editing */
        <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="border-b border-slate-200 bg-slate-50 text-[11px] font-semibold text-slate-500">
              <tr>
                <th className="w-8 px-3 py-2.5">
                  <input
                    type="checkbox"
                    checked={items.length > 0 && selected.size === items.length}
                    onChange={(e) =>
                      setSelected(e.target.checked ? new Set(items.map((x) => x.id)) : new Set())
                    }
                  />
                </th>
                <th className="px-2 py-2.5">{lang === "zh-CN" ? "文件" : "File"}</th>
                <th className="px-2 py-2.5">{t(lang, "category")}</th>
                <th className="w-24 px-2 py-2.5 text-right">{t(lang, "confidence")}</th>
                <th className="px-2 py-2.5">{t(lang, "targetPath")}</th>
                <th className="w-28 px-3 py-2.5 text-right">
                  {lang === "zh-CN" ? "操作" : "Action"}
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((item) => {
                const catObj = taxonomy?.categories.find((c) => c.id === item.category_id);
                const confPct = Math.round(item.confidence * 100);
                return (
                  <tr
                    key={item.id}
                    onClick={() => setActiveItemId(item.id)}
                    className={`cursor-pointer transition hover:bg-slate-50 ${
                      item.status === "approved" ? "bg-emerald-50/30" : ""
                    }`}
                  >
                    <td className="px-3 py-2" onClick={(e) => e.stopPropagation()}>
                      <input
                        type="checkbox"
                        checked={selected.has(item.id)}
                        onChange={() => toggleSelect(item.id)}
                      />
                    </td>
                    <td className="max-w-[260px] px-2 py-2">
                      <div className="flex items-center gap-2.5">
                        <div className="h-9 w-11 shrink-0 overflow-hidden rounded-md border border-slate-200">
                          <ThumbPreview
                            item={item}
                            blurSensitive={blurSensitive}
                            lang={lang}
                            aspectClass="h-full w-full"
                            compact
                          />
                        </div>
                        <div className="min-w-0">
                          <div className="flex items-center gap-1 truncate font-medium text-slate-900">
                            {item.sensitive && (
                              <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-amber-500" />
                            )}
                            <span className="truncate">{item.original_name}</span>
                          </div>
                          <div className="tabular-nums text-[10px] text-slate-400">
                            {formatBytes(item.size_bytes)}
                            {item.sidecars.length > 0 ? ` · +${item.sidecars.length}` : ""}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className="px-2 py-2" onClick={(e) => e.stopPropagation()}>
                      <div className="flex items-center gap-1">
                        <select
                          value={item.category_id}
                          onChange={(e) => {
                            const cid = e.target.value;
                            const nextC = taxonomy?.categories.find((c) => c.id === cid);
                            quickPatch(item, {
                              category_id: cid,
                              subcategory_id: nextC?.subcategories[0]?.id || "misc",
                            });
                          }}
                          className="rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px]"
                        >
                          {taxonomy?.categories.map((c) => (
                            <option key={c.id} value={c.id}>
                              {lang === "zh-CN" ? c.label_zh : c.label_en}
                            </option>
                          ))}
                        </select>
                        <select
                          value={item.subcategory_id}
                          onChange={(e) => quickPatch(item, { subcategory_id: e.target.value })}
                          className="rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px]"
                        >
                          {flattenSubcategories(catObj, lang).map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.label}
                            </option>
                          ))}
                        </select>
                      </div>
                    </td>
                    <td className="tabular-nums px-2 py-2 text-right">
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                          item.confidence >= 0.85
                            ? "bg-emerald-50 text-emerald-700"
                            : item.confidence >= 0.6
                            ? "bg-amber-50 text-amber-700"
                            : "bg-rose-50 text-rose-700"
                        }`}
                      >
                        {confPct}%
                      </span>
                      <div className="mt-0.5 text-[10px] text-slate-400">{item.classified_by}</div>
                    </td>
                    <td className="max-w-[300px] px-2 py-2 font-mono text-[10px] text-slate-600">
                      <div className="flex items-center gap-1.5 truncate" title={item.destination_path}>
                        {item.collision && (
                          <span className="inline-flex shrink-0 items-center gap-0.5 rounded bg-amber-100 px-1 py-0.5 font-sans text-[10px] font-semibold text-amber-800">
                            <AlertTriangle className="h-2.5 w-2.5" />
                            _2
                          </span>
                        )}
                        <span className="truncate">
                          {item.destination_path.split(/[\\/]/).slice(-4).join("\\")}
                        </span>
                      </div>
                    </td>
                    <td className="px-3 py-2 text-right" onClick={(e) => e.stopPropagation()}>
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => quickPatch(item, { status: "skipped" })}
                          className="rounded px-1.5 py-1 text-[11px] text-slate-500 hover:bg-slate-200/70"
                        >
                          {t(lang, "skip")}
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            quickPatch(item, {
                              status: item.status === "approved" ? "needs_review" : "approved",
                            })
                          }
                          className={`rounded px-2 py-1 text-[11px] font-medium ${
                            item.status === "approved"
                              ? "bg-emerald-100 text-emerald-800"
                              : "bg-blue-600 text-white hover:bg-blue-700"
                          }`}
                        >
                          {item.status === "approved" ? "✓" : t(lang, "approve")}
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* Pagination */}
      {viewMode !== "tree" && total > pageSize && (
        <div className="flex items-center justify-center gap-3 pt-2 text-xs">
          <button
            type="button"
            disabled={page === 0}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
            className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 disabled:opacity-40"
          >
            {t(lang, "prevPage")}
          </button>
          <span className="tabular-nums text-slate-500">
            {page + 1} / {Math.ceil(total / pageSize)}
          </span>
          <button
            type="button"
            disabled={(page + 1) * pageSize >= total}
            onClick={() => setPage((p) => p + 1)}
            className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 disabled:opacity-40"
          >
            {t(lang, "nextPage")}
          </button>
        </div>
      )}

      <ItemDetailDrawer
        item={activeItem}
        taxonomy={taxonomy}
        lang={lang}
        blurSensitive={blurSensitive}
        positionLabel={activeIdx >= 0 ? `${activeIdx + 1} / ${items.length}` : undefined}
        onPrev={activeIdx > 0 ? () => setActiveItemId(items[activeIdx - 1].id) : undefined}
        onNext={
          activeIdx >= 0 && activeIdx < items.length - 1
            ? () => setActiveItemId(items[activeIdx + 1].id)
            : undefined
        }
        onClose={() => {
          setActiveItemId(null);
          setExternalActiveItem(null);
        }}
        onUpdated={(upd) => {
          setItems((prev) => prev.map((x) => (x.id === upd.id ? upd : x)));
          setExternalActiveItem((prev) => (prev?.id === upd.id ? upd : prev));
          setTreeTick((n) => n + 1);
          onGlobalRefresh();
        }}
        onActionDone={() => {
          load();
          setTreeTick((n) => n + 1);
          onGlobalRefresh();
        }}
        onNotify={onNotify}
      />
    </div>
  );
}
