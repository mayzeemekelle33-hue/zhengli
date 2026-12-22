import { useEffect, useRef, useState } from "react";
import { Bot, Eye, FileText, FolderOpen, Image as ImageIcon, Loader2, Search, Sparkles, X } from "lucide-react";
import { api, formatBytes, thumbUrl } from "../api";
import { t } from "../i18n";
import type { FileItem, Language, SemanticSearchHit } from "../types";
import { FilePreviewModal } from "./FilePreviewModal";

export interface QuickSearchModalProps {
  open: boolean;
  lang: Language;
  onClose: () => void;
  onOpenInWorkspace: (dirPath: string) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

type SearchMode = "hybrid" | "visual" | "document";

function parentDirOf(fullPath: string): string {
  const idx = Math.max(fullPath.lastIndexOf("\\"), fullPath.lastIndexOf("/"));
  return idx > 2 ? fullPath.slice(0, idx) : fullPath;
}

function matchBadgeLabel(reason: string, hit: SemanticSearchHit, lang: Language): { text: string; cls: string } {
  if (reason === "image_sim") {
    const pct = hit.visual_score !== null ? ` ${Math.round(hit.visual_score * 100)}%` : "";
    return {
      text: `${lang === "zh-CN" ? "以图相似" : "Image Match"}${pct}`,
      cls: "bg-indigo-50 text-indigo-700 border-indigo-200",
    };
  }
  if (reason === "visual") {
    const pct = hit.visual_score !== null ? ` ${Math.round(hit.visual_score * 100)}%` : "";
    return {
      text: `${lang === "zh-CN" ? "视觉语义" : "Visual"}${pct}`,
      cls: "bg-blue-50 text-blue-700 border-blue-200",
    };
  }
  if (reason === "document") {
    const pct = hit.doc_score !== null ? ` ${Math.round(hit.doc_score * 100)}%` : "";
    return {
      text: `${lang === "zh-CN" ? "文档段落" : "Doc Chunk"}${pct}`,
      cls: "bg-emerald-50 text-emerald-700 border-emerald-200",
    };
  }
  return {
    text: lang === "zh-CN" ? "关键词" : "Keyword",
    cls: "bg-slate-100 text-slate-600 border-slate-200",
  };
}

export function QuickSearchModal({
  open,
  lang,
  onClose,
  onOpenInWorkspace,
  onNotify,
}: QuickSearchModalProps) {
  const isZh = lang === "zh-CN";
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("hybrid");
  const [loading, setLoading] = useState(false);
  const [degraded, setDegraded] = useState(false);
  const [hits, setHits] = useState<SemanticSearchHit[]>([]);
  const [imagePreview, setImagePreview] = useState<string>("");
  const [imageName, setImageName] = useState<string>("");
  const [previewItem, setPreviewItem] = useState<FileItem | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (open) {
      window.setTimeout(() => inputRef.current?.focus(), 40);
    }
  }, [open]);

  useEffect(() => {
    if (!open || previewItem) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, previewItem, onClose]);

  useEffect(() => {
    if (!open || imagePreview) return;
    const trimmed = query.trim();
    if (!trimmed) {
      setHits([]);
      setDegraded(false);
      return;
    }
    const timer = window.setTimeout(async () => {
      setLoading(true);
      try {
        const res = await api.semanticSearch({ q: trimmed, mode, limit: 24 });
        setHits(res.hits);
        setDegraded(res.degraded_to_keyword);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      } finally {
        setLoading(false);
      }
    }, 180);
    return () => window.clearTimeout(timer);
  }, [open, query, mode, imagePreview, onNotify]);

  const handleImagePicked = (file: File | undefined) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async () => {
      const dataUrl = typeof reader.result === "string" ? reader.result : "";
      if (!dataUrl) return;
      setImagePreview(dataUrl);
      setImageName(file.name);
      setLoading(true);
      try {
        const res = await api.semanticSearchByImage({ image_b64: dataUrl, limit: 24 });
        setHits(res.hits);
        setDegraded(res.degraded);
        if (res.error) onNotify(res.error, "err");
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      } finally {
        setLoading(false);
      }
    };
    reader.readAsDataURL(file);
  };

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-slate-900/45 px-4 pt-16 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        className="flex max-h-[80vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header / Search Box */}
        <div className="border-b border-slate-100 p-3.5">
          <div className="flex items-center gap-2.5">
            {loading ? (
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-blue-600" />
            ) : (
              <Search className="h-4 w-4 shrink-0 text-slate-400" />
            )}
            <input
              ref={inputRef}
              value={query}
              onChange={(e) => {
                setImagePreview("");
                setImageName("");
                setQuery(e.target.value);
              }}
              placeholder={
                isZh
                  ? "用自然语言搜全盘（如：蓝色海边日落照片 / 房屋租赁合同押金条款）..."
                  : "Search across all disks (e.g. ocean sunset photo / lease deposit clause)..."
              }
              className="flex-1 bg-transparent text-sm text-slate-900 outline-none placeholder:text-slate-400"
            />
            <input
              ref={fileRef}
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(e) => {
                handleImagePicked(e.target.files?.[0]);
                e.target.value = "";
              }}
            />
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
            >
              <ImageIcon className="h-3.5 w-3.5 text-indigo-600" />
              {t(lang, "v9ImageSearch")}
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
              aria-label="Close"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5">
              {(
                [
                  { id: "hybrid" as SearchMode, label: t(lang, "v9ModeHybrid") },
                  { id: "visual" as SearchMode, label: t(lang, "v9ModeVisual") },
                  { id: "document" as SearchMode, label: t(lang, "v9ModeDoc") },
                ]
              ).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => {
                    setImagePreview("");
                    setImageName("");
                    setMode(m.id);
                  }}
                  className={`rounded-md px-2.5 py-1 font-medium transition ${
                    mode === m.id && !imagePreview
                      ? "bg-white text-blue-700 shadow-2xs"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {m.label}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-2">
              {imagePreview && (
                <span className="inline-flex items-center gap-1.5 rounded-full border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-indigo-700">
                  <img src={imagePreview} alt="" className="h-4 w-4 rounded object-cover" />
                  <span className="max-w-[140px] truncate">{imageName || (isZh ? "参考图" : "Query image")}</span>
                  <button
                    type="button"
                    onClick={() => {
                      setImagePreview("");
                      setImageName("");
                      setHits([]);
                    }}
                    className="hover:text-indigo-950"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              )}
              {degraded && (
                <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[10.5px] font-medium text-amber-800">
                  {isZh ? "语义模型未就绪，已降级关键词检索" : "Semantic models unavailable, keyword fallback"}
                </span>
              )}
              <span className="text-[10.5px] text-slate-400">Esc</span>
            </div>
          </div>
        </div>

        {/* Results */}
        <div className="flex-1 overflow-y-auto p-3">
          {!query.trim() && !imagePreview ? (
            <div className="flex flex-col items-center justify-center gap-2 py-12 text-center text-xs text-slate-400">
              <Sparkles className="h-7 w-7 text-blue-400" />
              <div>
                {isZh
                  ? "SigLIP2 多语种视觉语义 + BGE-small-zh 文档段落 + FTS5 混合检索"
                  : "SigLIP2 multilingual vision + BGE-small-zh doc chunks + FTS5 hybrid search"}
              </div>
              <div className="text-[11px]">
                {isZh ? "支持输入自然语言描述，或点击右上角「以图搜图」" : "Type a natural language query or pick a reference image above"}
              </div>
            </div>
          ) : hits.length === 0 && !loading ? (
            <div className="py-12 text-center text-xs text-slate-400">
              {isZh ? "没有找到匹配的素材或文档（可尝试切换模式或先在设置页执行 Pass 3S 语义索引）" : "No matching files found"}
            </div>
          ) : (
            <div className="space-y-2">
              {hits.map((hit) => {
                const tUrl = thumbUrl(hit);
                const fullPath = hit.current_path || hit.source_path;
                return (
                  <div
                    key={hit.id}
                    className="flex items-start gap-3 rounded-xl border border-slate-200/80 bg-white p-2.5 transition hover:border-blue-300 hover:bg-blue-50/20"
                  >
                    <div className="flex h-14 w-14 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-slate-100">
                      {tUrl ? (
                        <img src={tUrl} alt="" className="h-full w-full object-cover" />
                      ) : hit.media_kind === "document" ? (
                        <FileText className="h-6 w-6 text-emerald-600" />
                      ) : (
                        <ImageIcon className="h-6 w-6 text-slate-400" />
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="max-w-[280px] truncate text-xs font-semibold text-slate-900">
                          {hit.original_name}
                        </span>
                        <span className="tabular-nums text-[10.5px] text-slate-400">
                          {formatBytes(hit.size_bytes)}
                        </span>
                        {(hit.match_reasons || []).map((r) => {
                          const b = matchBadgeLabel(r, hit, lang);
                          return (
                            <span
                              key={r}
                              className={`rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${b.cls}`}
                            >
                              {b.text}
                            </span>
                          );
                        })}
                      </div>
                      <div className="mt-0.5 truncate font-mono text-[10.5px] text-slate-400" title={fullPath}>
                        {fullPath}
                      </div>
                      {hit.matched_snippet && (
                        <div className="mt-1 line-clamp-2 rounded bg-slate-50 px-2 py-1 text-[11px] text-slate-600">
                          {hit.matched_snippet}
                        </div>
                      )}
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        type="button"
                        onClick={() => setPreviewItem(hit)}
                        title={t(lang, "openFullPreview")}
                        className="rounded-lg border border-slate-200 bg-white p-1.5 text-slate-600 hover:border-blue-300 hover:bg-blue-50 hover:text-blue-600"
                      >
                        <Eye className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          try {
                            await api.revealItem(hit.id);
                          } catch (err) {
                            onNotify(err instanceof Error ? err.message : String(err), "err");
                          }
                        }}
                        title={isZh ? "在资源管理器中定位" : "Reveal in Explorer"}
                        className="rounded-lg border border-slate-200 bg-white p-1.5 text-slate-600 hover:bg-slate-100"
                      >
                        <FolderOpen className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          onOpenInWorkspace(parentDirOf(fullPath));
                          onClose();
                        }}
                        title={isZh ? "带入 AI 智能工作区" : "Open folder in AI Workspace"}
                        className="rounded-lg border border-blue-200 bg-blue-50 p-1.5 text-blue-700 hover:bg-blue-100"
                      >
                        <Bot className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {previewItem && (
        <FilePreviewModal
          item={previewItem}
          lang={lang}
          onClose={() => setPreviewItem(null)}
          onNotify={onNotify}
        />
      )}
    </div>
  );
}
