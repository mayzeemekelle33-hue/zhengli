import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Download, Eye, FolderOpen, HardDrive, Image as ImageIcon, Search, Sparkles, WifiOff, X } from "lucide-react";
import { api, formatBytes } from "../api";
import { FilePreviewModal } from "../components/FilePreviewModal";
import { ItemDetailDrawer } from "../components/ItemDetailDrawer";
import { ThumbPreview } from "../components/ThumbPreview";
import { KIND_LABELS, STATUS_LABELS, categoryLabel, flattenSubcategories, subcategoryLabel, t } from "../i18n";
import type { FileItem, Language, SemanticSearchHit, TaxonomyConfig, VolumeRecord } from "../types";

interface LibraryPageProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  blurSensitive: boolean;
  refreshSignal: number;
  initialVolumeId?: string;
  onConsumeInitialVolumeId?: () => void;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function LibraryPage({
  lang,
  taxonomy,
  blurSensitive,
  refreshSignal,
  initialVolumeId,
  onConsumeInitialVolumeId,
  onGlobalRefresh,
  onNotify,
}: LibraryPageProps) {
  const [items, setItems] = useState<FileItem[]>([]);
  const [total, setTotal] = useState(0);
  const [volumes, setVolumes] = useState<VolumeRecord[]>([]);
  const [volumeId, setVolumeId] = useState("");
  const [query, setQuery] = useState("");
  const [semanticEnabled, setSemanticEnabled] = useState(true);
  const [semanticMode, setSemanticMode] = useState<"hybrid" | "visual" | "document">("hybrid");
  const [semanticDegraded, setSemanticDegraded] = useState(false);
  const [semanticActive, setSemanticActive] = useState(false);
  const [semanticMeta, setSemanticMeta] = useState<Record<string, SemanticSearchHit>>({});
  const [imageQueryPreview, setImageQueryPreview] = useState("");
  const [imageQueryLabel, setImageQueryLabel] = useState("");
  const imgInputRef = useRef<HTMLInputElement | null>(null);
  const [categoryId, setCategoryId] = useState("");
  const [subcategoryId, setSubcategoryId] = useState("");
  const [mediaKind, setMediaKind] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [orientation, setOrientation] = useState("");
  const [alphaOnly, setAlphaOnly] = useState(false);
  const [sensitiveOnly, setSensitiveOnly] = useState(false);
  const [sort, setSort] = useState("updated_desc");
  const [page, setPage] = useState(0);
  const [activeItemId, setActiveItemId] = useState<string | null>(null);
  const [previewItemId, setPreviewItemId] = useState<string | null>(null);
  const [cols, setCols] = useState(4);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const pageSize = 240;

  useEffect(() => {
    const updateCols = () => {
      const w = scrollRef.current?.clientWidth || window.innerWidth;
      if (w >= 1200) setCols(5);
      else if (w >= 920) setCols(4);
      else if (w >= 640) setCols(3);
      else if (w >= 420) setCols(2);
      else setCols(1);
    };
    updateCols();
    window.addEventListener("resize", updateCols);
    return () => window.removeEventListener("resize", updateCols);
  }, []);

  useEffect(() => {
    api
      .listVolumes(false)
      .then(setVolumes)
      .catch(() => {});
  }, [refreshSignal]);

  useEffect(() => {
    if (initialVolumeId) {
      setVolumeId(initialVolumeId);
      setPage(0);
      onConsumeInitialVolumeId?.();
    }
  }, [initialVolumeId, onConsumeInitialVolumeId]);

  const volumeMap = useMemo(() => {
    const m = new Map<string, VolumeRecord>();
    for (const v of volumes) m.set(v.volume_id, v);
    return m;
  }, [volumes]);

  const selectedVolume = volumeId ? volumeMap.get(volumeId) || null : null;

  const load = useCallback(async () => {
    if (imageQueryPreview) return;
    try {
      const trimmed = query.trim();
      if (trimmed && semanticEnabled) {
        const res = await api.semanticSearch({
          q: trimmed,
          mode: semanticMode,
          volume_id: volumeId || undefined,
          category_id: categoryId || undefined,
          media_kind: mediaKind || undefined,
          limit: pageSize,
        });
        const meta: Record<string, SemanticSearchHit> = {};
        for (const h of res.hits) meta[h.id] = h;
        setSemanticMeta(meta);
        setSemanticDegraded(res.degraded_to_keyword);
        setSemanticActive(true);
        setItems(res.hits);
        setTotal(res.total);
        return;
      }
      setSemanticActive(false);
      setSemanticDegraded(false);
      setSemanticMeta({});
      const res = await api.listItems({
        q: trimmed || undefined,
        volume_id: volumeId || undefined,
        category_id: categoryId || undefined,
        subcategory_id: subcategoryId || undefined,
        media_kind: mediaKind || undefined,
        status: statusFilter || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo ? `${dateTo}T23:59:59` : undefined,
        orientation: orientation || undefined,
        has_alpha: alphaOnly ? true : undefined,
        sensitive: sensitiveOnly ? true : undefined,
        sort,
        limit: pageSize,
        offset: page * pageSize,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  }, [
    query,
    semanticEnabled,
    semanticMode,
    imageQueryPreview,
    volumeId,
    categoryId,
    subcategoryId,
    mediaKind,
    statusFilter,
    dateFrom,
    dateTo,
    orientation,
    alphaOnly,
    sensitiveOnly,
    sort,
    page,
    onNotify,
  ]);

  const runFindSimilarByItem = async (item: FileItem) => {
    try {
      const res = await api.semanticSearchByImage({
        item_id: item.id,
        volume_id: volumeId || undefined,
        limit: 80,
      });
      if (res.error) {
        onNotify(res.error, "err");
        return;
      }
      const meta: Record<string, SemanticSearchHit> = {};
      for (const h of res.hits) meta[h.id] = h;
      setSemanticMeta(meta);
      setSemanticActive(true);
      setSemanticDegraded(res.degraded);
      setImageQueryPreview(`/api/items/${item.id}/thumbnail?v=${encodeURIComponent(item.updated_at)}`);
      setImageQueryLabel(item.original_name);
      setItems(res.hits);
      setTotal(res.total);
      setPage(0);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleImageUpload = (file: File | undefined) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async () => {
      const dataUrl = typeof reader.result === "string" ? reader.result : "";
      if (!dataUrl) return;
      try {
        const res = await api.semanticSearchByImage({
          image_b64: dataUrl,
          volume_id: volumeId || undefined,
          limit: 80,
        });
        if (res.error) {
          onNotify(res.error, "err");
          return;
        }
        const meta: Record<string, SemanticSearchHit> = {};
        for (const h of res.hits) meta[h.id] = h;
        setSemanticMeta(meta);
        setSemanticActive(true);
        setSemanticDegraded(res.degraded);
        setImageQueryPreview(dataUrl);
        setImageQueryLabel(file.name);
        setItems(res.hits);
        setTotal(res.total);
        setPage(0);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      }
    };
    reader.readAsDataURL(file);
  };

  useEffect(() => {
    const timer = window.setTimeout(load, 140);
    return () => window.clearTimeout(timer);
  }, [load, refreshSignal]);

  const rowCount = Math.ceil(items.length / cols);
  const rowVirtualizer = useVirtualizer({
    count: rowCount,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 272,
    overscan: 3,
  });

  return (
    <div className="flex h-full flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{t(lang, "libraryTitle")}</h2>
          <p className="mt-0.5 text-xs text-slate-500">{t(lang, "librarySubtitle")}</p>
        </div>
        <div className="flex items-center gap-2">
          <a
            href="/api/export?format=json"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Download className="h-3.5 w-3.5" />
            {t(lang, "exportJson")}
          </a>
          <a
            href="/api/export?format=csv"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Download className="h-3.5 w-3.5" />
            {t(lang, "exportCsv")}
          </a>
        </div>
      </div>

      {/* Search & Facets */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200/80 bg-white p-3 text-xs shadow-2xs">
        <div className="relative min-w-[240px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
          <input
            value={query}
            onChange={(e) => {
              if (imageQueryPreview) {
                setImageQueryPreview("");
                setImageQueryLabel("");
              }
              setQuery(e.target.value);
              setPage(0);
            }}
            placeholder={
              semanticEnabled
                ? lang === "zh-CN"
                  ? "支持自然语言语义搜图/搜文档段落/关键词..."
                  : "Semantic search for photos, doc chunks or keywords..."
                : t(lang, "searchPlaceholder")
            }
            className="w-full rounded-lg border border-slate-200 py-1.5 pl-8 pr-3 text-xs focus:border-blue-500 focus:outline-none"
          />
        </div>
        <label className="flex cursor-pointer items-center gap-1 rounded-lg border border-blue-200 bg-blue-50/70 px-2 py-1.5 font-medium text-blue-800">
          <input
            type="checkbox"
            checked={semanticEnabled}
            onChange={(e) => {
              setSemanticEnabled(e.target.checked);
              setPage(0);
            }}
            className="rounded border-blue-300 text-blue-600"
          />
          <Sparkles className="h-3 w-3" />
          {t(lang, "v9SemanticMode")}
        </label>
        {semanticEnabled && (
          <select
            value={semanticMode}
            onChange={(e) => {
              setSemanticMode(e.target.value as "hybrid" | "visual" | "document");
              setPage(0);
            }}
            className="rounded-lg border border-blue-200 bg-white px-2 py-1.5 text-blue-800"
          >
            <option value="hybrid">{t(lang, "v9ModeHybrid")}</option>
            <option value="visual">{t(lang, "v9ModeVisual")}</option>
            <option value="document">{t(lang, "v9ModeDoc")}</option>
          </select>
        )}
        <input
          ref={imgInputRef}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(e) => {
            handleImageUpload(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <button
          type="button"
          onClick={() => imgInputRef.current?.click()}
          className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1.5 font-medium text-indigo-700 hover:bg-indigo-100"
        >
          <ImageIcon className="h-3.5 w-3.5" />
          {t(lang, "v9ImageSearch")}
        </button>
        <select
          value={volumeId}
          onChange={(e) => {
            setVolumeId(e.target.value);
            setPage(0);
          }}
          className="max-w-[240px] rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
          title={t(lang, "allVolumes")}
        >
          <option value="">{t(lang, "allVolumes")}</option>
          {volumes.map((v) => {
            const mount = v.last_mount_letter ? v.last_mount_letter.replace(/\\$/, "") : "—";
            const name = v.label || v.volume_id.slice(0, 10);
            const state = v.is_online ? t(lang, "volOnline") : t(lang, "volOffline");
            return (
              <option key={v.volume_id} value={v.volume_id}>
                {mount} {name} ({state})
              </option>
            );
          })}
        </select>
        <select
          value={mediaKind}
          onChange={(e) => {
            setMediaKind(e.target.value);
            setPage(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
        >
          <option value="">{t(lang, "allKinds")}</option>
          {Object.entries(KIND_LABELS).map(([k, labels]) => (
            <option key={k} value={k}>
              {labels[lang]}
            </option>
          ))}
        </select>
        <select
          value={categoryId}
          onChange={(e) => {
            setCategoryId(e.target.value);
            setSubcategoryId("");
            setPage(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
        >
          <option value="">{t(lang, "allCategories")}</option>
          {taxonomy?.categories.map((c) => (
            <option key={c.id} value={c.id}>
              {lang === "zh-CN" ? c.label_zh : c.label_en}
            </option>
          ))}
        </select>
        {categoryId && (
          <select
            value={subcategoryId}
            onChange={(e) => {
              setSubcategoryId(e.target.value);
              setPage(0);
            }}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
          >
            <option value="">{t(lang, "allSubcategories")}</option>
            {flattenSubcategories(
              taxonomy?.categories.find((c) => c.id === categoryId),
              lang
            ).map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
        )}
        <select
          value={statusFilter}
          onChange={(e) => {
            setStatusFilter(e.target.value);
            setPage(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
        >
          <option value="">{t(lang, "allStatuses")}</option>
          {(["executed", "needs_review", "approved", "quarantined", "skipped", "trashed", "error"] as const).map(
            (st) => (
              <option key={st} value={st}>
                {STATUS_LABELS[st]?.[lang] || st}
              </option>
            )
          )}
        </select>
        <input
          type="date"
          value={dateFrom}
          onChange={(e) => {
            setDateFrom(e.target.value);
            setPage(0);
          }}
          title={lang === "zh-CN" ? "起始日期" : "From date"}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-600"
        />
        <input
          type="date"
          value={dateTo}
          onChange={(e) => {
            setDateTo(e.target.value);
            setPage(0);
          }}
          title={lang === "zh-CN" ? "截止日期" : "To date"}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-600"
        />
        <select
          value={sort}
          onChange={(e) => setSort(e.target.value)}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
        >
          <option value="updated_desc">{t(lang, "sortUpdated")}</option>
          <option value="date_desc">{t(lang, "sortDate")}</option>
          <option value="size_desc">{t(lang, "sortSizeDesc")}</option>
          <option value="confidence_asc">{t(lang, "sortConfAsc")}</option>
          <option value="name_asc">{t(lang, "sortNameAsc")}</option>
        </select>
        <select
          value={orientation}
          onChange={(e) => {
            setOrientation(e.target.value);
            setPage(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
        >
          <option value="">{lang === "zh-CN" ? "全部画幅" : "All orientations"}</option>
          <option value="landscape">{lang === "zh-CN" ? "横屏" : "Landscape"}</option>
          <option value="portrait">{lang === "zh-CN" ? "竖屏" : "Portrait"}</option>
          <option value="square">{lang === "zh-CN" ? "方形" : "Square"}</option>
          <option value="ultrawide">{lang === "zh-CN" ? "超宽屏" : "Ultrawide"}</option>
        </select>
        <label className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-slate-700">
          <input
            type="checkbox"
            checked={alphaOnly}
            onChange={(e) => {
              setAlphaOnly(e.target.checked);
              setPage(0);
            }}
            className="rounded border-slate-300 text-indigo-600"
          />
          {lang === "zh-CN" ? "透明底(Alpha)" : "Transparent"}
        </label>
        <label className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-slate-700">
          <input
            type="checkbox"
            checked={sensitiveOnly}
            onChange={(e) => {
              setSensitiveOnly(e.target.checked);
              setPage(0);
            }}
            className="rounded border-slate-300 text-amber-600"
          />
          {t(lang, "sensitiveTag")}
        </label>
        <span className="tabular-nums ml-auto text-slate-500">
          {t(lang, "showingCount")} {total.toLocaleString()} {t(lang, "filesUnit")}
        </span>
      </div>

      {(imageQueryPreview || semanticDegraded) && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-200 bg-indigo-50/70 px-3.5 py-2 text-xs text-indigo-900">
          {imageQueryPreview ? (
            <div className="flex items-center gap-2">
              <img src={imageQueryPreview} alt="" className="h-7 w-7 rounded object-cover ring-1 ring-indigo-200" />
              <span>
                {lang === "zh-CN" ? `正在以图搜图：「${imageQueryLabel}」` : `Searching visually similar to "${imageQueryLabel}"`}
              </span>
            </div>
          ) : (
            <span>
              {lang === "zh-CN"
                ? "本地语义模型未就绪，已自动降级为关键词/FTS5 检索（可在设置页一键安装）。"
                : "Local semantic models not ready — fell back to keyword/FTS5 search (install in Settings)."}
            </span>
          )}
          {imageQueryPreview && (
            <button
              type="button"
              onClick={() => {
                setImageQueryPreview("");
                setImageQueryLabel("");
                setSemanticActive(false);
                setSemanticMeta({});
              }}
              className="inline-flex items-center gap-1 rounded-lg bg-white px-2 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
            >
              <X className="h-3 w-3" />
              {lang === "zh-CN" ? "清除参考图" : "Clear image"}
            </button>
          )}
        </div>
      )}

      {selectedVolume && !selectedVolume.is_online && (
        <div className="flex items-center gap-2 rounded-xl border border-amber-200 bg-amber-50/80 px-3.5 py-2 text-xs text-amber-900">
          <WifiOff className="h-4 w-4 shrink-0 text-amber-600" />
          <span>
            {lang === "zh-CN"
              ? `当前正在离线浏览硬盘「${selectedVolume.label || selectedVolume.last_mount_letter}」的记忆索引。搜索与查看缩略图完全可用，需定位原文件时请重新接入硬盘。`
              : `Browsing offline catalog for disk "${selectedVolume.label || selectedVolume.last_mount_letter}". Search & thumbnails work offline; reconnect the disk to open original files.`}
          </span>
        </div>
      )}

      {/* Virtualized thumbnail grid */}
      <div
        ref={scrollRef}
        className="min-h-[420px] flex-1 overflow-y-auto rounded-xl border border-slate-200/80 bg-white p-3 shadow-2xs"
      >
        {items.length === 0 ? (
          <div className="py-20 text-center text-xs text-slate-400">
            {lang === "zh-CN" ? "没有匹配的文件" : "No matching files found"}
          </div>
        ) : (
          <div
            style={{
              height: `${rowVirtualizer.getTotalSize()}px`,
              width: "100%",
              position: "relative",
            }}
          >
            {rowVirtualizer.getVirtualItems().map((vRow) => {
              const start = vRow.index * cols;
              const rowItems = items.slice(start, start + cols);
              return (
                <div
                  key={vRow.key}
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    width: "100%",
                    transform: `translateY(${vRow.start}px)`,
                    gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`,
                  }}
                  className="grid gap-3 pb-3"
                >
                  {rowItems.map((item) => {
                    const itemVol = item.volume_id ? volumeMap.get(item.volume_id) : undefined;
                    const isOffline = Boolean(itemVol && !itemVol.is_online);
                    return (
                      <div
                        key={item.id}
                        onClick={() => setActiveItemId(item.id)}
                        className="cursor-pointer overflow-hidden rounded-xl border border-slate-200/80 bg-white transition hover:border-blue-300 hover:shadow-xs"
                      >
                        <div className="relative">
                          <ThumbPreview item={item} blurSensitive={blurSensitive} lang={lang} />
                          {isOffline && (
                            <span className="absolute left-2 top-2 inline-flex items-center gap-1 rounded-full bg-amber-600/95 px-2 py-0.5 text-[10px] font-semibold text-white shadow-xs">
                              <WifiOff className="h-2.5 w-2.5" />
                              {t(lang, "volOffline")}
                            </span>
                          )}
                        </div>
                        <div className="p-2.5 text-xs">
                          <div className="flex items-center justify-between gap-1">
                            <div className="truncate font-medium text-slate-900" title={item.original_name}>
                              {item.original_name}
                            </div>
                            <div className="flex shrink-0 items-center gap-0.5">
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setPreviewItemId(item.id);
                                }}
                                className="rounded p-1 text-slate-400 transition hover:bg-blue-50 hover:text-blue-600"
                                title={t(lang, "openFullPreview")}
                              >
                                <Eye className="h-3.5 w-3.5" />
                              </button>
                              <button
                                type="button"
                                onClick={async (e) => {
                                  e.stopPropagation();
                                  if (isOffline) {
                                    onNotify(t(lang, "offlineRevealHint"), "err");
                                    return;
                                  }
                                  try {
                                    await api.revealItem(item.id);
                                  } catch (err) {
                                    onNotify(err instanceof Error ? err.message : String(err), "err");
                                  }
                                }}
                                className={`rounded p-1 transition ${
                                  isOffline
                                    ? "text-amber-500 hover:bg-amber-50"
                                    : "text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                                }`}
                                title={isOffline ? t(lang, "offlineRevealHint") : t(lang, "revealExplorer")}
                              >
                                <FolderOpen className="h-3.5 w-3.5" />
                              </button>
                            </div>
                          </div>
                          <div className="mt-0.5 truncate text-[11px] text-blue-700">
                            {categoryLabel(taxonomy, item.category_id, lang)} /{" "}
                            {subcategoryLabel(taxonomy, item.category_id, item.subcategory_id, lang)}
                          </div>
                          <div className="mt-1 flex items-center justify-between gap-1 text-[10px] text-slate-400">
                            <span className="tabular-nums flex items-center gap-1 truncate">
                              {formatBytes(item.size_bytes)}
                              {itemVol && (
                                <span
                                  className={`inline-flex items-center gap-0.5 rounded px-1 py-0.5 font-mono text-[9px] ${
                                    isOffline
                                      ? "bg-amber-50 text-amber-700"
                                      : "bg-slate-100 text-slate-500"
                                  }`}
                                >
                                  <HardDrive className="h-2.5 w-2.5" />
                                  {itemVol.last_mount_letter?.replace(/\\$/, "") || itemVol.label}
                                </span>
                              )}
                            </span>
                            <div className="flex shrink-0 items-center gap-1">
                              {["photo", "raw", "video", "design"].includes(item.media_kind) && (
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    runFindSimilarByItem(item);
                                  }}
                                  className="rounded bg-indigo-50 px-1.5 py-0.5 text-indigo-700 hover:bg-indigo-100"
                                  title={t(lang, "v9FindSimilar")}
                                >
                                  {t(lang, "v9FindSimilar")}
                                </button>
                              )}
                              <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">
                                {STATUS_LABELS[item.status]?.[lang] || item.status}
                              </span>
                            </div>
                          </div>
                          {semanticActive && semanticMeta[item.id] && (
                            <div className="mt-1.5 space-y-1 border-t border-slate-100 pt-1.5">
                              <div className="flex flex-wrap gap-1">
                                {(semanticMeta[item.id].match_reasons || []).map((r) => (
                                  <span
                                    key={r}
                                    className={`rounded px-1 py-0.5 text-[9.5px] font-medium ${
                                      r === "visual" || r === "image_sim"
                                        ? "bg-blue-50 text-blue-700"
                                        : r === "document"
                                        ? "bg-emerald-50 text-emerald-700"
                                        : "bg-slate-100 text-slate-600"
                                    }`}
                                  >
                                    {r === "visual"
                                      ? `${lang === "zh-CN" ? "视觉" : "Vis"} ${Math.round((semanticMeta[item.id].visual_score || 0) * 100)}%`
                                      : r === "image_sim"
                                      ? `${lang === "zh-CN" ? "相似" : "Sim"} ${Math.round((semanticMeta[item.id].visual_score || 0) * 100)}%`
                                      : r === "document"
                                      ? `${lang === "zh-CN" ? "段落" : "Doc"} ${Math.round((semanticMeta[item.id].doc_score || 0) * 100)}%`
                                      : lang === "zh-CN"
                                      ? "关键词"
                                      : "KW"}
                                  </span>
                                ))}
                              </div>
                              {semanticMeta[item.id].matched_snippet && (
                                <div className="line-clamp-2 text-[10px] text-slate-500">
                                  {semanticMeta[item.id].matched_snippet}
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {total > pageSize && (
        <div className="flex items-center justify-center gap-3 text-xs">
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

      {(() => {
        const idx = activeItemId ? items.findIndex((x) => x.id === activeItemId) : -1;
        const activeItem = idx >= 0 ? items[idx] : null;
        const activeOffline = Boolean(
          activeItem?.volume_id && volumeMap.get(activeItem.volume_id)?.is_online === false
        );
        const pIdx = previewItemId ? items.findIndex((x) => x.id === previewItemId) : -1;
        const previewItem = pIdx >= 0 ? items[pIdx] : null;
        return (
          <>
            <ItemDetailDrawer
              item={activeItem}
              taxonomy={taxonomy}
              lang={lang}
              blurSensitive={blurSensitive}
              positionLabel={idx >= 0 ? `${idx + 1} / ${items.length}` : undefined}
              onPrev={idx > 0 ? () => setActiveItemId(items[idx - 1].id) : undefined}
              onNext={idx >= 0 && idx < items.length - 1 ? () => setActiveItemId(items[idx + 1].id) : undefined}
              onClose={() => setActiveItemId(null)}
              onUpdated={(upd) => {
                setItems((prev) => prev.map((x) => (x.id === upd.id ? upd : x)));
                onGlobalRefresh();
              }}
              onActionDone={() => {
                load();
                onGlobalRefresh();
              }}
              onNotify={(msg, tone) => {
                if (tone === "err" && activeOffline) {
                  onNotify(t(lang, "offlineRevealHint"), "err");
                } else {
                  onNotify(msg, tone);
                }
              }}
            />
            {previewItem && (
              <FilePreviewModal
                item={previewItem}
                lang={lang}
                onClose={() => setPreviewItemId(null)}
                onPrev={pIdx > 0 ? () => setPreviewItemId(items[pIdx - 1].id) : undefined}
                onNext={
                  pIdx >= 0 && pIdx < items.length - 1
                    ? () => setPreviewItemId(items[pIdx + 1].id)
                    : undefined
                }
                onNotify={onNotify}
              />
            )}
          </>
        );
      })()}
    </div>
  );
}
