import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Archive,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  Eye,
  FolderOpen,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import { api, formatBytes, formatDuration, formatShortDate } from "../api";
import { flattenSubcategories, t } from "../i18n";
import type { FileItem, Language, TaxonomyConfig } from "../types";
import { FilePreviewModal } from "./FilePreviewModal";
import { ThumbPreview } from "./ThumbPreview";

interface ItemDetailDrawerProps {
  item: FileItem | null;
  taxonomy: TaxonomyConfig | null;
  lang: Language;
  blurSensitive: boolean;
  positionLabel?: string;
  onPrev?: () => void;
  onNext?: () => void;
  onClose: () => void;
  onUpdated: (item: FileItem) => void;
  onActionDone: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function ItemDetailDrawer({
  item,
  taxonomy,
  lang,
  blurSensitive,
  positionLabel,
  onPrev,
  onNext,
  onClose,
  onUpdated,
  onActionDone,
  onNotify,
}: ItemDetailDrawerProps) {
  const [categoryId, setCategoryId] = useState("");
  const [subcategoryId, setSubcategoryId] = useState("");
  const [caption, setCaption] = useState("");
  const [tagsText, setTagsText] = useState("");
  const [suggestedFilename, setSuggestedFilename] = useState("");
  const [renameEnabled, setRenameEnabled] = useState<boolean>(false);
  const [sensitive, setSensitive] = useState<boolean>(false);
  const [ruleMode, setRuleMode] = useState<"keyword" | "extension" | "folder_ext">("keyword");
  const [ruleKeyword, setRuleKeyword] = useState("");
  const [saving, setSaving] = useState(false);
  const [reclassifying, setReclassifying] = useState(false);
  const [previewModalOpen, setPreviewModalOpen] = useState(false);

  useEffect(() => {
    if (!item) return;
    setCategoryId(item.category_id);
    setSubcategoryId(item.subcategory_id);
    setCaption(item.caption || "");
    setTagsText((item.tags || []).join(", "));
    setSuggestedFilename(item.suggested_filename || "");
    const cat = taxonomy?.categories.find((c) => c.id === item.category_id);
    const flatSubs = flattenSubcategories(cat, lang);
    const sub = flatSubs.find((s) => s.id === item.subcategory_id)?.node;
    const defaultRename = Boolean(sub?.rename_enabled || cat?.rename_enabled);
    setRenameEnabled(item.rename_enabled === null ? defaultRename : item.rename_enabled);
    setSensitive(Boolean(item.sensitive));
    const stem = item.original_name.replace(/\.[^.]+$/, "");
    setRuleKeyword(stem.slice(0, 18));
  }, [item, taxonomy, lang]);

  const isFinal = item
    ? item.status === "executed" || item.status === "trashed" || item.status === "quarantined"
    : false;

  // Keyboard shortcuts while drawer is open (disabled inside inputs or when FilePreviewModal is open)
  useEffect(() => {
    if (!item || previewModalOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        if (e.key === "Escape") (e.target as HTMLElement).blur();
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowLeft" && onPrev) {
        e.preventDefault();
        onPrev();
      } else if (e.key === "ArrowRight" && onNext) {
        e.preventDefault();
        onNext();
      } else if ((e.key === "a" || e.key === "A") && !isFinal) {
        e.preventDefault();
        api
          .patchItem(item.id, { status: "approved" })
          .then((upd) => {
            onUpdated(upd);
            onNotify(lang === "zh-CN" ? "已批准" : "Approved");
            if (onNext) onNext();
          })
          .catch((err) => onNotify(err instanceof Error ? err.message : String(err), "err"));
      } else if ((e.key === "s" || e.key === "S") && !isFinal) {
        e.preventDefault();
        api
          .patchItem(item.id, { status: "skipped" })
          .then((upd) => {
            onUpdated(upd);
            onNotify(lang === "zh-CN" ? "已忽略" : "Skipped");
            if (onNext) onNext();
          })
          .catch((err) => onNotify(err instanceof Error ? err.message : String(err), "err"));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [item, previewModalOpen, isFinal, onClose, onPrev, onNext, onUpdated, onNotify, lang]);

  if (!item) return null;

  const activeCat = taxonomy?.categories.find((c) => c.id === categoryId);
  const subOptions = flattenSubcategories(activeCat, lang);

  const handleSave = async (nextStatus?: "approved" | "skipped" | "needs_review") => {
    setSaving(true);
    try {
      const tags = tagsText
        .split(/[,，;；]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const updated = await api.patchItem(item.id, {
        category_id: categoryId,
        subcategory_id: subcategoryId,
        caption,
        tags,
        suggested_filename: suggestedFilename,
        rename_enabled: renameEnabled,
        sensitive,
        ...(nextStatus && !isFinal ? { status: nextStatus } : {}),
      });
      onUpdated(updated);
      onNotify(t(lang, "savedToast"));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSaving(false);
    }
  };

  const handleReclassify = async () => {
    setReclassifying(true);
    try {
      const res = await api.reclassifyItems({
        item_ids: [item.id],
        use_ai: true,
        skip_rules: true,
      });
      if (res.items[0]) {
        onUpdated(res.items[0]);
      }
      if (!res.ai_reachable) {
        onNotify(
          lang === "zh-CN"
            ? "本地 AI 服务离线，已使用启发式回退"
            : "Local AI server offline — used fallback",
          "err"
        );
      } else {
        onNotify(lang === "zh-CN" ? "已完成 AI 重分类" : "Reclassified with local AI");
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setReclassifying(false);
    }
  };

  const handleSaveRule = async () => {
    try {
      await handleSave();
      const rule = await api.saveRuleFromItem(item.id, {
        match_by: ruleMode,
        keyword: ruleKeyword,
      });
      onNotify(`${lang === "zh-CN" ? "已保存规则" : "Rule saved"}: ${rule.name}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  return (
    <>
      <div
        className="fixed inset-0 z-40 flex justify-end bg-slate-900/30 backdrop-blur-[1px]"
        onClick={onClose}
      >
        <aside
          onClick={(e) => e.stopPropagation()}
          className="flex h-full w-full max-w-lg flex-col border-l border-slate-200 bg-white shadow-2xl"
        >
          <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
            <div className="min-w-0 flex-1 pr-2">
              <h2 className="truncate text-sm font-semibold text-slate-900">
                {item.original_name}
              </h2>
              <p className="tabular-nums mt-0.5 text-xs text-slate-500">
                {formatBytes(item.size_bytes)}
                {item.width && item.height ? ` · ${item.width}×${item.height}` : ""}
                {item.duration_sec ? ` · ${formatDuration(item.duration_sec)}` : ""}
                {item.captured_at ? ` · ${formatShortDate(item.captured_at)}` : ""}
              </p>
            </div>
            <div className="flex items-center gap-1">
              {(onPrev || onNext) && (
                <>
                  {positionLabel && (
                    <span className="tabular-nums mr-1 text-[11px] text-slate-400">
                      {positionLabel}
                    </span>
                  )}
                  <button
                    type="button"
                    disabled={!onPrev}
                    onClick={onPrev}
                    className="rounded-md border border-slate-200 p-1 text-slate-600 hover:bg-slate-100 disabled:opacity-30"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={!onNext}
                    onClick={onNext}
                    className="rounded-md border border-slate-200 p-1 text-slate-600 hover:bg-slate-100 disabled:opacity-30"
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </>
              )}
              <button
                type="button"
                onClick={onClose}
                className="ml-1 rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4 text-xs">
            <div className="space-y-2">
              <div
                onClick={() => setPreviewModalOpen(true)}
                className="relative cursor-pointer overflow-hidden rounded-xl border border-slate-200/80 transition hover:border-blue-300"
              >
                <ThumbPreview
                  item={item}
                  blurSensitive={blurSensitive}
                  lang={lang}
                  aspectClass="aspect-[16/10]"
                />
              </div>
              <button
                type="button"
                onClick={() => setPreviewModalOpen(true)}
                className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-blue-600 px-3 py-2 text-xs font-medium text-white shadow-xs transition hover:bg-blue-700"
              >
                <Eye className="h-3.5 w-3.5" />
                {t(lang, "openFullPreview")}
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="tabular-nums rounded-full bg-slate-100 px-2.5 py-1 font-medium text-slate-700">
                  {t(lang, "confidence")}: {Math.round(item.confidence * 100)}%
                </span>
                <span className="rounded-full bg-blue-50 px-2.5 py-1 font-medium text-blue-700">
                  {t(lang, "classifiedBy")}: {item.classified_by}
                  {item.model_used ? ` (${item.model_used})` : ""}
                </span>
                {typeof item.metadata?.resolution_tier === "string" && (
                  <span className="rounded-full bg-slate-100 px-2 py-1 font-mono text-[10px] font-medium text-slate-700">
                    {item.metadata.resolution_tier}
                  </span>
                )}
                {typeof item.metadata?.orientation === "string" && (
                  <span className="rounded-full bg-slate-100 px-2 py-1 text-[10px] font-medium text-slate-600">
                    {lang === "zh-CN"
                      ? ({
                          landscape: "横屏",
                          horizontal: "横屏",
                          portrait: "竖屏",
                          vertical: "竖屏",
                          square: "方形",
                          ultrawide: "超宽屏",
                        }[item.metadata.orientation] || item.metadata.orientation)
                      : item.metadata.orientation}
                  </span>
                )}
                {item.metadata?.has_alpha === true && (
                  <span className="rounded-full bg-indigo-50 px-2 py-1 text-[10px] font-semibold text-indigo-700">
                    {lang === "zh-CN" ? "透明通道" : "Alpha"}
                  </span>
                )}
                {typeof item.metadata?.dominant_color === "string" && item.metadata.dominant_color && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-1 text-[10px] text-slate-600">
                    <span
                      className="h-2.5 w-2.5 rounded-full border border-slate-300"
                      style={{ backgroundColor: item.metadata.dominant_color }}
                    />
                    {item.metadata.dominant_color}
                  </span>
                )}
                {item.sensitive && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-1 font-semibold text-amber-800">
                    <ShieldAlert className="h-3.5 w-3.5" />
                    {t(lang, "sensitiveTag")}
                    {item.sensitive_reason ? ` · ${item.sensitive_reason}` : ""}
                  </span>
                )}
                {item.proposed_subcategory && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-violet-100 px-2.5 py-1 font-medium text-violet-800">
                    <Sparkles className="h-3.5 w-3.5" />
                    {t(lang, "aiProposalBanner")}: {item.proposed_subcategory}
                  </span>
                )}
              </div>
              {item.status !== "trashed" && (
                <button
                  type="button"
                  disabled={reclassifying}
                  onClick={handleReclassify}
                  className="inline-flex items-center gap-1 rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-1 text-[11px] font-medium text-blue-700 hover:bg-blue-100 disabled:opacity-50"
                >
                  <RefreshCw className={`h-3 w-3 ${reclassifying ? "animate-spin" : ""}`} />
                  {t(lang, "reclassifyAi")}
                </button>
              )}
            </div>

            {/* Category / Subcategory override */}
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block font-medium text-slate-600">
                  {t(lang, "category")}
                </label>
                <select
                  value={categoryId}
                  onChange={(e) => {
                    const nextCatId = e.target.value;
                    setCategoryId(nextCatId);
                    const c = taxonomy?.categories.find((x) => x.id === nextCatId);
                    const nextSubs = flattenSubcategories(c, lang);
                    if (nextSubs[0]) setSubcategoryId(nextSubs[0].id);
                  }}
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                >
                  {taxonomy?.categories.map((c) => (
                    <option key={c.id} value={c.id}>
                      {lang === "zh-CN" ? c.label_zh : c.label_en}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block font-medium text-slate-600">
                  {t(lang, "subcategory")}
                </label>
                <select
                  value={subcategoryId}
                  onChange={(e) => setSubcategoryId(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                >
                  {subOptions.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {/* Reversible AI rename */}
            <div className="space-y-2 rounded-lg border border-slate-200 bg-slate-50/70 p-3">
              <label className="flex items-center gap-2 font-medium text-slate-700">
                <input
                  type="checkbox"
                  checked={renameEnabled}
                  onChange={(e) => setRenameEnabled(e.target.checked)}
                  className="rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                />
                {t(lang, "aiRename")}
              </label>
              <input
                value={suggestedFilename}
                onChange={(e) => setSuggestedFilename(e.target.value)}
                placeholder={item.original_name.replace(/\.[^.]+$/, "")}
                className="w-full rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
              />
              <label className="flex items-center gap-2 text-slate-600">
                <input
                  type="checkbox"
                  checked={sensitive}
                  onChange={(e) => setSensitive(e.target.checked)}
                  className="rounded border-slate-300 text-amber-600 focus:ring-amber-500"
                />
                {t(lang, "sensitiveDefault")}
              </label>
            </div>

            {/* Paths */}
            <div className="space-y-2 rounded-lg border border-slate-200 p-3">
              <div>
                <div className="text-[11px] font-medium text-slate-400">
                  {t(lang, "sourcePath")}
                </div>
                <div className="mt-0.5 break-all font-mono text-[11px] text-slate-700">
                  {item.current_path}
                </div>
              </div>
              <div>
                <div className="flex items-center gap-1.5 text-[11px] font-medium text-blue-500">
                  <span>{t(lang, "targetPath")}</span>
                  {item.collision && (
                    <span className="inline-flex items-center gap-0.5 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
                      <AlertTriangle className="h-3 w-3" />
                      {t(lang, "collisionBadge")}
                    </span>
                  )}
                </div>
                <div className="mt-0.5 break-all font-mono text-[11px] text-blue-900">
                  {item.destination_path || "—"}
                </div>
              </div>
              {item.sidecars.length > 0 && (
                <div>
                  <div className="text-[11px] font-medium text-slate-400">
                    {item.sidecars.length} {t(lang, "sidecarCount")}
                  </div>
                  <ul className="mt-0.5 space-y-0.5 font-mono text-[11px] text-slate-600">
                    {item.sidecars.map((sc) => (
                      <li key={sc} className="truncate">
                        • {sc.split(/[\\/]/).pop()}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>

            {/* Caption & tags */}
            <div>
              <label className="mb-1 block font-medium text-slate-600">{t(lang, "caption")}</label>
              <textarea
                rows={2}
                value={caption}
                onChange={(e) => setCaption(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="mb-1 block font-medium text-slate-600">{t(lang, "tags")}</label>
              <input
                value={tagsText}
                onChange={(e) => setTagsText(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
              />
            </div>

            {item.reasoning && (
              <div className="rounded-lg bg-slate-50 px-3 py-2 text-slate-600">
                <span className="font-medium text-slate-700">{t(lang, "reasoning")}: </span>
                {item.reasoning}
              </div>
            )}

            {item.error_message && (
              <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-700">
                {item.error_message}
              </div>
            )}

            {item.ocr_text && (
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <span className="font-medium text-slate-600">{t(lang, "ocrText")}</span>
                  <button
                    type="button"
                    onClick={() => {
                      navigator.clipboard.writeText(item.ocr_text);
                      onNotify(lang === "zh-CN" ? "已复制 OCR 文字" : "OCR copied");
                    }}
                    className="inline-flex items-center gap-1 text-[11px] text-blue-600 hover:underline"
                  >
                    <Copy className="h-3 w-3" />
                    Copy
                  </button>
                </div>
                <pre className="max-h-36 overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-200 bg-slate-50 p-2.5 font-sans text-[11px] text-slate-700">
                  {item.ocr_text}
                </pre>
              </div>
            )}

            {item.doc_snippet && (
              <div>
                <div className="mb-1 font-medium text-slate-600">{t(lang, "docSnippet")}</div>
                <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-200 bg-slate-50 p-2.5 font-mono text-[11px] text-slate-700">
                  {item.doc_snippet}
                </pre>
              </div>
            )}

            {/* Learn from correction: 1-click Save as Rule */}
            <div className="space-y-2 rounded-lg border border-indigo-100 bg-indigo-50/50 p-3">
              <div className="flex items-center gap-1.5 font-medium text-indigo-900">
                <Wand2 className="h-3.5 w-3.5 text-indigo-600" />
                {t(lang, "saveAsRule")}
              </div>
              <div className="flex flex-wrap gap-1.5">
                <select
                  value={ruleMode}
                  onChange={(e) =>
                    setRuleMode(e.target.value as "keyword" | "extension" | "folder_ext")
                  }
                  className="rounded-md border border-indigo-200 bg-white px-2 py-1 text-xs text-slate-800"
                >
                  <option value="keyword">{t(lang, "ruleByKeyword")}</option>
                  <option value="extension">
                    {t(lang, "ruleByExt")} ({item.ext || "-"})
                  </option>
                  <option value="folder_ext">{t(lang, "ruleByFolderExt")}</option>
                </select>
                {ruleMode === "keyword" && (
                  <input
                    value={ruleKeyword}
                    onChange={(e) => setRuleKeyword(e.target.value)}
                    className="min-w-0 flex-1 rounded-md border border-indigo-200 bg-white px-2 py-1 text-xs"
                  />
                )}
                <button
                  type="button"
                  onClick={handleSaveRule}
                  className="rounded-md bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-indigo-700"
                >
                  + {lang === "zh-CN" ? "创建" : "Save"}
                </button>
              </div>
            </div>
          </div>

          {/* Shortcut hint & Footer actions */}
          <div className="border-t border-slate-200 bg-slate-50 px-5 py-2.5">
            {(onPrev || onNext) && (
              <div className="mb-2 text-[10px] text-slate-400">{t(lang, "shortcutHint")}</div>
            )}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await api.revealItem(item.id);
                    } catch (err) {
                      onNotify(err instanceof Error ? err.message : String(err), "err");
                    }
                  }}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-100"
                  title={t(lang, "revealExplorer")}
                >
                  <FolderOpen className="h-3.5 w-3.5" />
                </button>
                {item.status !== "trashed" && item.status !== "quarantined" && (
                  <>
                    <button
                      type="button"
                      onClick={async () => {
                        try {
                          await api.quarantineItem(item.id);
                          onNotify(t(lang, "quarantine"));
                          onActionDone();
                          onClose();
                        } catch (err) {
                          onNotify(err instanceof Error ? err.message : String(err), "err");
                        }
                      }}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 hover:bg-amber-50 hover:text-amber-800"
                      title={t(lang, "quarantine")}
                    >
                      <Archive className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={async () => {
                        if (!window.confirm(t(lang, "confirmTrash"))) return;
                        try {
                          await api.trashItem(item.id);
                          onNotify(t(lang, "sendTrash"));
                          onActionDone();
                          onClose();
                        } catch (err) {
                          onNotify(err instanceof Error ? err.message : String(err), "err");
                        }
                      }}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-rose-600 hover:bg-rose-50"
                      title={t(lang, "sendTrash")}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </>
                )}
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => handleSave()}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-100 disabled:opacity-50"
                >
                  {t(lang, "saveChanges")}
                </button>
                {!isFinal && (
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => handleSave("approved")}
                    className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                  >
                    <Check className="h-3.5 w-3.5" />
                    {t(lang, "approve")}
                  </button>
                )}
              </div>
            </div>
          </div>
        </aside>
      </div>

      {/* Built-in Universal File Preview Modal */}
      {previewModalOpen && (
        <FilePreviewModal
          item={item}
          lang={lang}
          onClose={() => setPreviewModalOpen(false)}
          onPrev={onPrev}
          onNext={onNext}
          onNotify={onNotify}
        />
      )}
    </>
  );
}
