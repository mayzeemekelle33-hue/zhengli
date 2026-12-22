import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  FileText,
  FolderOpen,
  HardDrive,
  Loader2,
  Music,
  RotateCw,
  ShieldAlert,
  Table2,
  X,
} from "lucide-react";
import {
  api,
  formatBytes,
  formatDuration,
  formatShortDate,
  mediaUrl,
  previewUrl,
} from "../api";
import { t } from "../i18n";
import type { DuplicateVerifyResult, FileContentPreview, FileItem, Language } from "../types";

export interface FilePreviewModalProps {
  item: FileItem | null;
  compareItem?: FileItem | null;
  lang: Language;
  onClose: () => void;
  onPrev?: () => void;
  onNext?: () => void;
  onNotify?: (msg: string, tone?: "ok" | "err") => void;
}

const ZOOM_LEVELS = [0.5, 1, 1.5, 2] as const;

const WEB_NATIVE_IMAGE_EXTS = new Set([
  ".jpg",
  ".jpeg",
  ".png",
  ".webp",
  ".gif",
  ".bmp",
  ".svg",
  ".ico",
]);

function mtimeMsOf(item: FileItem): number | null {
  if (Number.isFinite(item.mtime_ns) && item.mtime_ns > 0) {
    return Math.round(item.mtime_ns / 1_000_000);
  }
  const parsed = Date.parse(item.updated_at);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatTimeDelta(msA: number | null, msB: number | null, lang: Language): string {
  if (msA === null || msB === null) return "—";
  const diffSec = Math.round(Math.abs(msA - msB) / 1000);
  if (diffSec < 2) return t(lang, "previewNoDiff");
  if (diffSec < 60) return lang === "zh-CN" ? `相差 ${diffSec} 秒` : `${diffSec}s apart`;
  const mins = Math.round(diffSec / 60);
  if (mins < 60) return lang === "zh-CN" ? `相差 ${mins} 分钟` : `${mins}m apart`;
  const hours = Math.round(mins / 60);
  if (hours < 48) return lang === "zh-CN" ? `相差 ${hours} 小时` : `${hours}h apart`;
  const days = Math.round(hours / 24);
  return lang === "zh-CN" ? `相差 ${days} 天` : `${days}d apart`;
}

function formatSizeDelta(a: number, b: number, lang: Language): string {
  if (a === b) return t(lang, "previewNoDiff");
  const diff = b - a;
  const sign = diff > 0 ? "+" : "-";
  return `${sign}${formatBytes(Math.abs(diff))} (${lang === "zh-CN" ? "右比左" : "R vs L"})`;
}

function formatResDelta(a: FileItem, b: FileItem, lang: Language): string {
  const hasA = Boolean(a.width && a.height);
  const hasB = Boolean(b.width && b.height);
  if (!hasA && !hasB) return "—";
  if (hasA && hasB && a.width === b.width && a.height === b.height) {
    return `${a.width}×${a.height} · ${t(lang, "previewNoDiff")}`;
  }
  const ra = hasA ? `${a.width}×${a.height}` : "—";
  const rb = hasB ? `${b.width}×${b.height}` : "—";
  return `${ra} ↔ ${rb}`;
}

interface PreviewPaneProps {
  item: FileItem;
  lang: Language;
  compact?: boolean;
  onNotify?: (msg: string, tone?: "ok" | "err") => void;
  label?: string;
}

function PreviewPane({ item, lang, compact = false, onNotify, label }: PreviewPaneProps) {
  const isZh = lang === "zh-CN";
  const [preview, setPreview] = useState<FileContentPreview | null>(null);
  const [loading, setLoading] = useState(true);
  const [sheetLoading, setSheetLoading] = useState(false);
  const [errMsg, setErrMsg] = useState("");
  const [zoom, setZoom] = useState<number>(1);
  const [rotation, setRotation] = useState<number>(0);
  const [pdfMode, setPdfMode] = useState<"native" | "text">("native");
  const [imgFallbackToPreview, setImgFallbackToPreview] = useState(false);

  const loadPreview = useCallback(
    async (sheet?: string) => {
      if (sheet) setSheetLoading(true);
      else setLoading(true);
      setErrMsg("");
      try {
        const res = await api.getFileContentPreview(item.id, sheet);
        setPreview(res);
      } catch (err) {
        setErrMsg(err instanceof Error ? err.message : String(err));
      } finally {
        setLoading(false);
        setSheetLoading(false);
      }
    },
    [item.id]
  );

  useEffect(() => {
    setZoom(1);
    setRotation(0);
    setPdfMode("native");
    setImgFallbackToPreview(false);
    setPreview(null);
    loadPreview();
  }, [loadPreview]);

  const handleReveal = async () => {
    try {
      await api.revealItem(item.id);
    } catch (err) {
      onNotify?.(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const ext = (preview?.ext || item.ext || "").toLowerCase();
  const displayWidth = preview?.width ?? item.width;
  const displayHeight = preview?.height ?? item.height;
  const displayDuration = preview?.duration_sec ?? item.duration_sec;

  const imgSrc = useMemo(() => {
    if (!preview) return previewUrl(item);
    if (imgFallbackToPreview) {
      return preview.preview_url || previewUrl(item);
    }
    if (WEB_NATIVE_IMAGE_EXTS.has(ext) && preview.media_url) {
      return preview.media_url;
    }
    return preview.preview_url || preview.media_url || previewUrl(item);
  }, [preview, imgFallbackToPreview, ext, item]);

  const textLines = useMemo(() => {
    if (!preview?.content) return [];
    return preview.content.split(/\r?\n/);
  }, [preview?.content]);

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-slate-50">
      {label && (
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200/80 bg-white px-4 py-2 text-xs">
          <div className="flex min-w-0 items-center gap-2">
            <span className="shrink-0 rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-600">
              {label}
            </span>
            <span className="truncate font-semibold text-slate-900" title={item.original_name}>
              {item.original_name}
            </span>
            {item.sensitive && (
              <span
                className="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-700"
                title={item.sensitive_reason || t(lang, "sensitiveTag")}
              >
                <ShieldAlert className="h-3 w-3" />
                {t(lang, "sensitiveTag")}
              </span>
            )}
          </div>
          <div className="tabular-nums flex shrink-0 items-center gap-2 text-[11px] text-slate-500">
            <span>{formatBytes(item.size_bytes)}</span>
            {displayWidth && displayHeight ? (
              <span>
                {displayWidth}×{displayHeight}
              </span>
            ) : null}
            <button
              type="button"
              onClick={handleReveal}
              className="rounded-md border border-slate-200 bg-white p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
              title={t(lang, "revealExplorer")}
            >
              <FolderOpen className="h-3 w-3" />
            </button>
          </div>
        </div>
      )}

      {loading ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-2 text-xs text-slate-500">
          <Loader2 className="h-5 w-5 animate-spin text-blue-600" />
          <span>{t(lang, "previewLoading")}</span>
        </div>
      ) : errMsg ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-full bg-rose-50 text-rose-600">
            <AlertTriangle className="h-5 w-5" />
          </div>
          <div className="max-w-md space-y-1">
            <div className="text-sm font-semibold text-slate-900">
              {t(lang, "previewUnavailable")}
            </div>
            <p className="text-xs text-slate-500">{errMsg}</p>
          </div>
          <button
            type="button"
            onClick={handleReveal}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            <FolderOpen className="h-3.5 w-3.5" />
            {t(lang, "revealExplorer")}
          </button>
        </div>
      ) : !preview || !preview.exists || preview.kind === "unavailable" ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
          <div className="flex h-12 w-12 items-center justify-center rounded-full bg-amber-50 text-amber-600">
            <HardDrive className="h-6 w-6" />
          </div>
          <div className="max-w-md space-y-1">
            <div className="text-sm font-semibold text-slate-900">
              {t(lang, "previewUnavailable")}
            </div>
            <p className="text-xs text-slate-500">
              {preview?.message ||
                (isZh
                  ? "该文件所在的磁盘可能已断开，或原文件已被移动/删除。"
                  : "The disk containing this file may be offline, or the file has been moved.")}
            </p>
            <div className="break-all pt-1 font-mono text-[11px] text-slate-400">
              {item.current_path || item.source_path}
            </div>
          </div>
        </div>
      ) : preview.kind === "image" ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 bg-white px-4 py-2 text-xs">
            <div className="flex items-center gap-1">
              {ZOOM_LEVELS.map((z) => (
                <button
                  key={z}
                  type="button"
                  onClick={() => setZoom(z)}
                  className={`tabular-nums rounded-md px-2 py-1 text-[11px] font-medium transition ${
                    zoom === z
                      ? "bg-blue-600 text-white"
                      : "bg-slate-100 text-slate-600 hover:bg-slate-200 hover:text-slate-900"
                  }`}
                >
                  {Math.round(z * 100)}%
                </button>
              ))}
              <button
                type="button"
                onClick={() => setRotation((r) => (r + 90) % 360)}
                className="ml-1 inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
              >
                <RotateCw className="h-3 w-3" />
                {t(lang, "previewRotate")}
              </button>
            </div>
            <div className="tabular-nums flex items-center gap-2 text-[11px] text-slate-500">
              {displayWidth && displayHeight && (
                <span>
                  {displayWidth} × {displayHeight} px
                </span>
              )}
              {rotation > 0 && <span>{rotation}°</span>}
            </div>
          </div>
          <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-slate-100/70 p-6">
            <img
              src={imgSrc}
              alt={item.original_name}
              onError={() => {
                if (!imgFallbackToPreview) setImgFallbackToPreview(true);
              }}
              style={{
                width: zoom === 1 ? undefined : `${Math.round(zoom * 100)}%`,
                maxWidth: zoom === 1 ? "100%" : "none",
                maxHeight: zoom === 1 ? "100%" : "none",
                transform: rotation ? `rotate(${rotation}deg)` : undefined,
              }}
              className="rounded-lg object-contain shadow-sm transition-transform duration-150"
            />
          </div>
        </div>
      ) : preview.kind === "video" ? (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-auto p-5">
          {!preview.playable_native && (
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900">
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
                <span>{t(lang, "previewVideoFallback")}</span>
              </div>
              <button
                type="button"
                onClick={handleReveal}
                className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-medium text-amber-900 hover:bg-amber-100"
              >
                <FolderOpen className="h-3.5 w-3.5" />
                {t(lang, "revealExplorer")}
              </button>
            </div>
          )}
          <div className="flex min-h-0 flex-1 items-center justify-center overflow-hidden rounded-xl border border-slate-200/80 bg-slate-950">
            <video
              key={item.id}
              src={preview.media_url || mediaUrl(item.id)}
              poster={preview.poster_url || undefined}
              controls
              playsInline
              preload="metadata"
              className="max-h-full max-w-full"
            />
          </div>
          <div className="tabular-nums flex flex-wrap items-center justify-center gap-3 text-[11px] text-slate-500">
            {displayWidth && displayHeight && (
              <span>
                {displayWidth} × {displayHeight}
              </span>
            )}
            {displayDuration !== null && displayDuration !== undefined && displayDuration > 0 && (
              <span>{formatDuration(displayDuration)}</span>
            )}
            <span>{formatBytes(item.size_bytes)}</span>
          </div>
        </div>
      ) : preview.kind === "audio" ? (
        <div className="flex flex-1 items-center justify-center p-6">
          <div className="w-full max-w-lg rounded-2xl border border-slate-200/80 bg-white p-6 shadow-xs">
            <div className="flex items-center gap-4">
              <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-blue-50 text-blue-600">
                <Music className="h-7 w-7" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-semibold text-slate-900">
                  {item.original_name}
                </div>
                <div className="tabular-nums mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                  <span>{ext.replace(".", "").toUpperCase() || "AUDIO"}</span>
                  <span>·</span>
                  <span>{formatBytes(item.size_bytes)}</span>
                  {displayDuration !== null && displayDuration !== undefined && displayDuration > 0 && (
                    <>
                      <span>·</span>
                      <span>{formatDuration(displayDuration)}</span>
                    </>
                  )}
                </div>
              </div>
            </div>
            <div className="mt-5">
              <audio
                key={item.id}
                src={preview.media_url || mediaUrl(item.id)}
                controls
                className="w-full"
              />
            </div>
          </div>
        </div>
      ) : preview.kind === "docx" ? (
        <div className="min-h-0 flex-1 overflow-auto p-6">
          <article className="mx-auto max-w-3xl space-y-4 rounded-xl border border-slate-200/80 bg-white px-8 py-7 shadow-xs">
            {(preview.blocks || []).length === 0 ? (
              <p className="py-12 text-center text-xs text-slate-400">
                {isZh ? "文档暂无可预览的文本或表格内容。" : "No previewable text or tables found."}
              </p>
            ) : (
              (preview.blocks || []).map((block, idx) => {
                if (block.type === "heading") {
                  if (block.level === "h1") {
                    return (
                      <h1
                        key={idx}
                        className="border-b border-slate-100 pb-2 text-xl font-bold tracking-tight text-slate-900"
                      >
                        {block.text}
                      </h1>
                    );
                  }
                  if (block.level === "h2") {
                    return (
                      <h2 key={idx} className="pt-2 text-base font-semibold text-slate-900">
                        {block.text}
                      </h2>
                    );
                  }
                  return (
                    <h3 key={idx} className="pt-1 text-sm font-semibold text-slate-800">
                      {block.text}
                    </h3>
                  );
                }
                if (block.type === "table") {
                  const rows = block.rows || [];
                  return (
                    <div key={idx} className="overflow-x-auto rounded-lg border border-slate-200">
                      <table className="w-full border-collapse text-left text-xs">
                        <tbody>
                          {rows.map((r, rIdx) => (
                            <tr
                              key={rIdx}
                              className={
                                rIdx === 0
                                  ? "bg-slate-50 font-semibold text-slate-800"
                                  : rIdx % 2 === 1
                                  ? "bg-white text-slate-700"
                                  : "bg-slate-50/40 text-slate-700"
                              }
                            >
                              {r.map((cell, cIdx) => (
                                <td
                                  key={cIdx}
                                  className="border border-slate-200/80 px-3 py-2 align-top"
                                >
                                  {cell}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  );
                }
                return (
                  <p key={idx} className="whitespace-pre-wrap text-[13px] leading-relaxed text-slate-700">
                    {block.text}
                  </p>
                );
              })
            )}
            {preview.truncated && (
              <div className="rounded-lg bg-slate-50 px-3 py-2 text-center text-[11px] text-slate-500">
                {t(lang, "previewTruncated")}
              </div>
            )}
          </article>
        </div>
      ) : preview.kind === "pdf" ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200/80 bg-white px-4 py-2 text-xs">
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5">
              <button
                type="button"
                onClick={() => setPdfMode("native")}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                  pdfMode === "native"
                    ? "bg-white text-blue-600 shadow-2xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {t(lang, "previewPdfNative")}
              </button>
              <button
                type="button"
                onClick={() => setPdfMode("text")}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                  pdfMode === "text"
                    ? "bg-white text-blue-600 shadow-2xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {t(lang, "previewPdfText")}
              </button>
            </div>
            <div className="tabular-nums flex items-center gap-2 text-[11px] text-slate-500">
              {preview.page_count !== undefined && (
                <span>
                  {preview.page_count} {t(lang, "previewPagesUnit")}
                </span>
              )}
              {pdfMode === "text" && preview.text_preview && (
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard.writeText(preview.text_preview || "");
                    onNotify?.(t(lang, "previewCopied"));
                  }}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50"
                >
                  <Copy className="h-3 w-3" />
                  Copy
                </button>
              )}
            </div>
          </div>
          {pdfMode === "native" ? (
            <div className="min-h-0 flex-1 bg-slate-100 p-3">
              <iframe
                src={preview.media_url || mediaUrl(item.id)}
                title={item.original_name}
                className="h-full w-full rounded-lg border border-slate-200/80 bg-white"
              />
            </div>
          ) : (
            <div className="min-h-0 flex-1 overflow-auto p-6">
              <pre className="mx-auto max-w-3xl whitespace-pre-wrap rounded-xl border border-slate-200/80 bg-white p-6 font-sans text-[13px] leading-relaxed text-slate-700 shadow-xs">
                {preview.text_preview?.trim()
                  ? preview.text_preview
                  : isZh
                  ? "未提取到文本层（可能是扫描版 PDF，请切换至原生 PDF 视图查看）。"
                  : "No embedded text layer found (possibly scanned PDF — switch to Native PDF View)."}
              </pre>
            </div>
          )}
        </div>
      ) : preview.kind === "spreadsheet" ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 bg-white px-4 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <Table2 className="h-3.5 w-3.5 text-slate-400" />
              {(preview.sheets || []).map((sheetName) => {
                const active = sheetName === preview.active_sheet;
                return (
                  <button
                    key={sheetName}
                    type="button"
                    disabled={sheetLoading}
                    onClick={() => loadPreview(sheetName)}
                    className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition ${
                      active
                        ? "border-blue-600 bg-blue-600 text-white"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-slate-100"
                    }`}
                  >
                    {sheetName}
                  </button>
                );
              })}
              {sheetLoading && <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-600" />}
            </div>
            <div className="tabular-nums text-[11px] text-slate-500">
              {preview.total_rows ?? (preview.rows || []).length} {t(lang, "previewRowsUnit")}
              {preview.truncated ? ` · ${t(lang, "previewTruncated")}` : ""}
            </div>
          </div>
          <div className="min-h-0 flex-1 overflow-auto bg-white">
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 z-10 bg-slate-50 shadow-[0_1px_0_0_rgba(226,232,240,1)]">
                <tr>
                  <th className="tabular-nums w-10 border-r border-slate-200/80 px-2 py-2 text-center text-[10px] font-medium text-slate-400">
                    #
                  </th>
                  {(preview.columns || []).map((col, idx) => (
                    <th
                      key={idx}
                      className="whitespace-nowrap border-r border-slate-200/80 px-3 py-2 font-semibold text-slate-700"
                    >
                      {col}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(preview.rows || []).map((row, rIdx) => (
                  <tr key={rIdx} className="hover:bg-slate-50/70">
                    <td className="tabular-nums border-r border-slate-100 bg-slate-50/50 px-2 py-1.5 text-center text-[10px] text-slate-400">
                      {rIdx + 1}
                    </td>
                    {row.map((cell, cIdx) => (
                      <td
                        key={cIdx}
                        className="tabular-nums whitespace-nowrap border-r border-slate-100 px-3 py-1.5 text-slate-700"
                      >
                        {cell === null || cell === undefined ? "" : String(cell)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : preview.kind === "pptx" ? (
        <div className="min-h-0 flex-1 overflow-auto p-6">
          <div className="mx-auto max-w-3xl space-y-4">
            <div className="tabular-nums text-[11px] font-medium text-slate-500">
              {preview.total_slides ?? (preview.slides || []).length} {t(lang, "previewSlidesUnit")}
            </div>
            {(preview.slides || []).map((slide) => (
              <section
                key={slide.index}
                className="rounded-xl border border-slate-200/80 bg-white p-5 shadow-2xs"
              >
                <div className="flex items-start gap-3">
                  <span className="tabular-nums inline-flex h-6 min-w-6 shrink-0 items-center justify-center rounded-md bg-blue-50 px-1.5 text-[11px] font-semibold text-blue-600">
                    {slide.index}
                  </span>
                  <div className="min-w-0 flex-1 space-y-2">
                    <h3 className="text-sm font-semibold text-slate-900">
                      {slide.title || (isZh ? `第 ${slide.index} 页` : `Slide ${slide.index}`)}
                    </h3>
                    {slide.texts && slide.texts.length > 0 && (
                      <ul className="space-y-1 text-[13px] leading-relaxed text-slate-700">
                        {slide.texts.map((line, lIdx) => (
                          <li key={lIdx} className="flex items-start gap-2">
                            <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-slate-300" />
                            <span>{line}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {slide.notes && (
                      <div className="mt-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-[11px] text-slate-500">
                        <span className="font-medium text-slate-600">
                          {t(lang, "previewSpeakerNotes")}:{" "}
                        </span>
                        {slide.notes}
                      </div>
                    )}
                  </div>
                </div>
              </section>
            ))}
          </div>
        </div>
      ) : preview.kind === "text" ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200/80 bg-white px-4 py-2 text-xs">
            <div className="flex items-center gap-2">
              <FileText className="h-3.5 w-3.5 text-slate-400" />
              <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase text-slate-600">
                {preview.format || ext.replace(".", "") || "TXT"}
              </span>
              <span className="tabular-nums text-[11px] text-slate-500">
                {preview.total_lines ?? textLines.length} {t(lang, "previewLinesUnit")}
              </span>
              {preview.truncated && (
                <span className="text-[11px] text-amber-700">
                  · {t(lang, "previewTruncated")}
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={() => {
                navigator.clipboard.writeText(preview.content || "");
                onNotify?.(t(lang, "previewCopied"));
              }}
              className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50"
            >
              <Copy className="h-3 w-3" />
              Copy
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-auto p-4">
            <div className="overflow-x-auto rounded-xl border border-slate-200/80 bg-white p-4 shadow-2xs">
              <table className="w-full border-collapse font-mono text-[12px] leading-relaxed">
                <tbody>
                  {textLines.map((line, idx) => (
                    <tr key={idx}>
                      <td className="tabular-nums w-10 select-none pr-4 text-right align-top text-[11px] text-slate-300">
                        {idx + 1}
                      </td>
                      <td className="whitespace-pre text-slate-800">{line || " "}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-auto p-6">
          <div className={`w-full ${compact ? "max-w-md" : "max-w-xl"} rounded-2xl border border-slate-200/80 bg-white p-6 shadow-xs`}>
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-slate-100 text-slate-600">
                  <Archive className="h-6 w-6" />
                </div>
                <div className="min-w-0">
                  <div className="truncate text-sm font-semibold text-slate-900">
                    {item.original_name}
                  </div>
                  <div className="tabular-nums mt-0.5 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] uppercase">
                      {ext.replace(".", "") || "FILE"}
                    </span>
                    <span>{formatBytes(preview.size_bytes ?? item.size_bytes)}</span>
                    {item.last_used_iso && <span>{formatShortDate(item.last_used_iso)}</span>}
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={handleReveal}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
              >
                <FolderOpen className="h-3.5 w-3.5" />
                {t(lang, "revealExplorer")}
              </button>
            </div>
            <div className="mt-3 break-all rounded-lg bg-slate-50 px-3 py-2 font-mono text-[11px] text-slate-500">
              {item.current_path || item.source_path}
            </div>
            {preview.entries && preview.entries.length > 0 && (
              <div className="mt-4">
                <div className="mb-1.5 flex items-center justify-between text-[11px] font-medium text-slate-600">
                  <span>{t(lang, "previewArchiveEntries")}</span>
                  <span className="tabular-nums text-slate-400">{preview.entries.length}</span>
                </div>
                <div className="max-h-60 overflow-auto rounded-lg border border-slate-200/80 bg-slate-50/70 p-2 font-mono text-[11px] text-slate-700">
                  {preview.entries.map((entry, idx) => (
                    <div key={idx} className="truncate rounded px-2 py-1 hover:bg-white">
                      {typeof entry === "string" ? entry : entry.name}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function FilePreviewModal({
  item,
  compareItem = null,
  lang,
  onClose,
  onPrev,
  onNext,
  onNotify,
}: FilePreviewModalProps) {
  const isComparing = Boolean(item && compareItem && item.id !== compareItem.id);
  const [verifying, setVerifying] = useState(false);
  const [verifyRes, setVerifyRes] = useState<DuplicateVerifyResult | null>(null);

  useEffect(() => {
    if (!item) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        if (e.key === "Escape") (e.target as HTMLElement).blur();
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (!isComparing && e.key === "ArrowLeft" && onPrev) {
        e.preventDefault();
        onPrev();
      } else if (!isComparing && e.key === "ArrowRight" && onNext) {
        e.preventDefault();
        onNext();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [item, isComparing, onClose, onPrev, onNext]);

  useEffect(() => {
    if (!item || !compareItem || item.id === compareItem.id) {
      setVerifyRes(null);
      setVerifying(false);
      return;
    }
    if (item.size_bytes !== compareItem.size_bytes) {
      setVerifyRes({
        verified_exact: false,
        checked_count: 2,
        size_bytes: item.size_bytes,
        sha256: "",
        mismatched_paths: [compareItem.current_path || compareItem.source_path],
        missing_paths: [],
        summary: "",
      });
      setVerifying(false);
      return;
    }
    if (item.sha256 && compareItem.sha256) {
      const matched = item.sha256.toLowerCase() === compareItem.sha256.toLowerCase();
      setVerifyRes({
        verified_exact: matched,
        checked_count: 2,
        size_bytes: item.size_bytes,
        sha256: matched ? item.sha256 : "",
        mismatched_paths: matched ? [] : [compareItem.current_path || compareItem.source_path],
        missing_paths: [],
        summary: "",
      });
      setVerifying(false);
      return;
    }

    let cancelled = false;
    setVerifying(true);
    setVerifyRes(null);
    api
      .diskVerifyDuplicates({ item_ids: [item.id, compareItem.id] })
      .then((res) => {
        if (!cancelled) setVerifyRes(res);
      })
      .catch(() => {
        if (!cancelled) setVerifyRes(null);
      })
      .finally(() => {
        if (!cancelled) setVerifying(false);
      });
    return () => {
      cancelled = true;
    };
  }, [item, compareItem]);

  if (!item) return null;

  const msA = mtimeMsOf(item);
  const msB = compareItem ? mtimeMsOf(compareItem) : null;
  const exactBytes = Boolean(verifyRes?.verified_exact);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/55 p-3 sm:p-5 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex h-[90vh] w-full max-w-[1440px] flex-col overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-2xl"
      >
        {/* Top Modal Header */}
        <header className="flex shrink-0 items-center justify-between gap-3 border-b border-slate-200/80 bg-white px-5 py-3">
          <div className="flex min-w-0 flex-1 items-center gap-2.5">
            <h2 className="truncate text-sm font-semibold text-slate-900">
              {isComparing ? t(lang, "previewCompareTitle") : item.original_name}
            </h2>
            {!isComparing && item.sensitive && (
              <span
                className="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-700"
                title={item.sensitive_reason || t(lang, "sensitiveTag")}
              >
                <ShieldAlert className="h-3 w-3" />
                {t(lang, "sensitiveTag")}
              </span>
            )}
            {!isComparing && (
              <span className="tabular-nums hidden shrink-0 text-xs text-slate-500 sm:inline">
                {formatBytes(item.size_bytes)}
                {item.width && item.height ? ` · ${item.width}×${item.height}` : ""}
                {item.duration_sec ? ` · ${formatDuration(item.duration_sec)}` : ""}
                {item.last_used_iso ? ` · ${formatShortDate(item.last_used_iso)}` : ""}
              </span>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {!isComparing && (
              <>
                {(onPrev || onNext) && (
                  <div className="mr-1 flex items-center gap-1">
                    <button
                      type="button"
                      disabled={!onPrev}
                      onClick={onPrev}
                      className="rounded-lg border border-slate-200 bg-white p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-30"
                      title={lang === "zh-CN" ? "上一个 (←)" : "Previous (←)"}
                    >
                      <ChevronLeft className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      disabled={!onNext}
                      onClick={onNext}
                      className="rounded-lg border border-slate-200 bg-white p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-30"
                      title={lang === "zh-CN" ? "下一个 (→)" : "Next (→)"}
                    >
                      <ChevronRight className="h-4 w-4" />
                    </button>
                  </div>
                )}
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await api.revealItem(item.id);
                    } catch (err) {
                      onNotify?.(err instanceof Error ? err.message : String(err), "err");
                    }
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
                >
                  <FolderOpen className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">{t(lang, "revealExplorer")}</span>
                </button>
              </>
            )}
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
              aria-label={t(lang, "close")}
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </header>

        {/* Side-by-Side Comparison Summary Strip */}
        {isComparing && compareItem && (
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 bg-slate-50 px-5 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              {verifying ? (
                <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-1 font-medium text-slate-600">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-600" />
                  {t(lang, "previewVerifyingBytes")}
                </span>
              ) : exactBytes ? (
                <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 font-semibold text-emerald-700">
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  {t(lang, "previewExactBytesBadge")}
                </span>
              ) : (
                <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-200 bg-amber-50 px-2.5 py-1 font-semibold text-amber-800">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  {t(lang, "previewSuspectedDiffBadge")}
                </span>
              )}
              {verifyRes?.sha256 && exactBytes && (
                <span className="font-mono text-[10.5px] text-slate-400">
                  SHA-256: {verifyRes.sha256.slice(0, 16)}…
                </span>
              )}
            </div>
            <div className="tabular-nums flex flex-wrap items-center gap-4 text-[11px] text-slate-600">
              <span>
                <span className="text-slate-400">{t(lang, "previewSizeDelta")}: </span>
                <strong className="font-medium text-slate-800">
                  {formatSizeDelta(item.size_bytes, compareItem.size_bytes, lang)}
                </strong>
              </span>
              <span>
                <span className="text-slate-400">{t(lang, "previewResDelta")}: </span>
                <strong className="font-medium text-slate-800">
                  {formatResDelta(item, compareItem, lang)}
                </strong>
              </span>
              <span>
                <span className="text-slate-400">{t(lang, "previewMtimeDelta")}: </span>
                <strong className="font-medium text-slate-800">
                  {formatTimeDelta(msA, msB, lang)}
                </strong>
              </span>
            </div>
          </div>
        )}

        {/* Body */}
        {isComparing && compareItem ? (
          <div className="grid min-h-0 flex-1 grid-cols-1 divide-y divide-slate-200/80 lg:grid-cols-2 lg:divide-x lg:divide-y-0">
            <PreviewPane item={item} lang={lang} compact label="A" onNotify={onNotify} />
            <PreviewPane item={compareItem} lang={lang} compact label="B" onNotify={onNotify} />
          </div>
        ) : (
          <PreviewPane item={item} lang={lang} onNotify={onNotify} />
        )}
      </div>
    </div>
  );
}
