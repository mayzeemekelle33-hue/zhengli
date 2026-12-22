import { useCallback, useEffect, useState } from "react";
import { Play, Plus, Radio, Square, Trash2 } from "lucide-react";
import { api, formatShortDate } from "../api";
import { FolderPickerModal } from "../components/FolderPickerModal";
import { t } from "../i18n";
import type { AppSettings, Language, WatchedFolder, WatcherStatus } from "../types";

interface WatcherPageProps {
  lang: Language;
  settings: AppSettings | null;
  watcherStatus: WatcherStatus;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function WatcherPage({
  lang,
  settings,
  watcherStatus,
  onGlobalRefresh,
  onNotify,
}: WatcherPageProps) {
  const [watches, setWatches] = useState<WatchedFolder[]>([]);
  const [sourceDir, setSourceDir] = useState("");
  const [destRoot, setDestRoot] = useState(settings?.destination_root || "");
  const [inPlace, setInPlace] = useState(false);
  const [recursive, setRecursive] = useState(true);
  const [autoMove, setAutoMove] = useState(false);
  const [threshold, setThreshold] = useState(settings?.default_confidence_threshold ?? 0.85);
  const [actionMode, setActionMode] = useState<"move" | "copy">("move");
  const [useAi, setUseAi] = useState(true);
  const [pickerTarget, setPickerTarget] = useState<"source" | "dest" | null>(null);

  const load = useCallback(async () => {
    try {
      setWatches(await api.listWatches());
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  }, [onNotify]);

  useEffect(() => {
    load();
  }, [load]);

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!sourceDir.trim()) return;
    try {
      await api.upsertWatch({
        source_dir: sourceDir.trim(),
        dest_root: inPlace ? "" : destRoot.trim(),
        in_place: inPlace,
        recursive,
        enabled: true,
        auto_move: autoMove,
        confidence_threshold: threshold,
        action_mode: actionMode,
        use_ai: useAi,
      });
      setSourceDir("");
      onNotify(t(lang, "savedToast"));
      load();
      onGlobalRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{t(lang, "watcherTitle")}</h2>
          <p className="mt-0.5 text-xs text-slate-500">{t(lang, "watcherSubtitle")}</p>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${
              watcherStatus.running
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : "border-slate-200 bg-white text-slate-600"
            }`}
          >
            <Radio className={`h-3.5 w-3.5 ${watcherStatus.running ? "animate-pulse" : ""}`} />
            {watcherStatus.running ? t(lang, "watcherOn") : t(lang, "watcherOff")}
            {watcherStatus.pending_count > 0 ? ` (${watcherStatus.pending_count})` : ""}
          </span>
          {watcherStatus.running ? (
            <button
              type="button"
              onClick={async () => {
                await api.stopWatcher();
                onGlobalRefresh();
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-white px-3.5 py-2 text-xs font-semibold text-rose-600 hover:bg-rose-50"
            >
              <Square className="h-3.5 w-3.5" />
              {t(lang, "stopWatcher")}
            </button>
          ) : (
            <button
              type="button"
              onClick={async () => {
                await api.startWatcher();
                onGlobalRefresh();
              }}
              className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-700"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              {t(lang, "startWatcher")}
            </button>
          )}
        </div>
      </div>

      <form
        onSubmit={handleAdd}
        className="space-y-4 rounded-xl border border-slate-200 bg-white p-5 text-xs"
      >
        <div className="grid gap-4 lg:grid-cols-2">
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "sourceFolder")}</label>
            <div className="flex gap-2">
              <input
                value={sourceDir}
                onChange={(e) => setSourceDir(e.target.value)}
                placeholder={t(lang, "sourcePlaceholder")}
                className="flex-1 rounded-lg border border-slate-200 px-3 py-2"
              />
              <button
                type="button"
                onClick={() => setPickerTarget("source")}
                className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-medium text-slate-700 hover:bg-slate-100"
              >
                {t(lang, "browse")}
              </button>
            </div>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "destFolder")}</label>
            <div className="flex gap-2">
              <input
                disabled={inPlace}
                value={inPlace ? sourceDir : destRoot}
                onChange={(e) => setDestRoot(e.target.value)}
                placeholder={settings?.destination_root || t(lang, "destPlaceholder")}
                className="flex-1 rounded-lg border border-slate-200 px-3 py-2 disabled:bg-slate-100"
              />
              <button
                type="button"
                disabled={inPlace}
                onClick={() => setPickerTarget("dest")}
                className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
              >
                {t(lang, "browse")}
              </button>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-5">
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={recursive} onChange={(e) => setRecursive(e.target.checked)} />
            {t(lang, "recursive")}
          </label>
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={inPlace} onChange={(e) => setInPlace(e.target.checked)} />
            {t(lang, "inPlace")}
          </label>
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} />
            {t(lang, "useAi")}
          </label>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-4 border-t border-slate-100 pt-3">
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex items-center gap-1.5 font-medium text-slate-800">
              <input
                type="checkbox"
                checked={autoMove}
                onChange={(e) => setAutoMove(e.target.checked)}
              />
              {autoMove ? t(lang, "autoMovePolicy") : t(lang, "stageOnlyPolicy")}
            </label>
            {autoMove && (
              <label className="flex items-center gap-2 text-slate-600">
                <span>{t(lang, "confThreshold")}:</span>
                <input
                  type="range"
                  min={0.5}
                  max={0.99}
                  step={0.01}
                  value={threshold}
                  onChange={(e) => setThreshold(Number(e.target.value))}
                  className="w-28 accent-blue-600"
                />
                <span className="tabular-nums font-semibold text-slate-900">
                  {Math.round(threshold * 100)}%
                </span>
              </label>
            )}
          </div>
          <div className="flex items-center gap-2">
            <select
              value={actionMode}
              onChange={(e) => setActionMode(e.target.value as "move" | "copy")}
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-2"
            >
              <option value="move">{t(lang, "actionMove")}</option>
              <option value="copy">{t(lang, "actionCopy")}</option>
            </select>
            <button
              type="submit"
              className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3.5 py-2 font-semibold text-white hover:bg-blue-700"
            >
              <Plus className="h-3.5 w-3.5" />
              {t(lang, "addWatch")}
            </button>
          </div>
        </div>
      </form>

      <div className="rounded-xl border border-slate-200 bg-white p-4 text-xs">
        {watches.length === 0 ? (
          <div className="py-12 text-center text-slate-400">{t(lang, "noWatches")}</div>
        ) : (
          <div className="divide-y divide-slate-100">
            {watches.map((wf) => (
              <div key={wf.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="checkbox"
                      checked={wf.enabled}
                      onChange={async (e) => {
                        await api.upsertWatch({ ...wf, enabled: e.target.checked });
                        load();
                        onGlobalRefresh();
                      }}
                    />
                    <span className="truncate font-mono font-semibold text-slate-900">
                      {wf.source_dir}
                    </span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                        wf.auto_move
                          ? "bg-blue-50 text-blue-700"
                          : "bg-slate-100 text-slate-600"
                      }`}
                    >
                      {wf.auto_move
                        ? `${lang === "zh-CN" ? "自动移动" : "Auto"} ≥ ${Math.round(wf.confidence_threshold * 100)}%`
                        : lang === "zh-CN"
                        ? "仅进审核队列"
                        : "Stage only"}
                    </span>
                  </div>
                  <div className="mt-1 pl-6 font-mono text-[11px] text-slate-400">
                    → {wf.in_place ? "(in-place)" : wf.dest_root || settings?.destination_root || "<source>/_Organized"}
                    {wf.last_event_at ? ` · last: ${formatShortDate(wf.last_event_at)}` : ""}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={async () => {
                      await api.upsertWatch({ ...wf, auto_move: !wf.auto_move });
                      load();
                    }}
                    className="rounded-md border border-slate-200 px-2.5 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
                  >
                    {wf.auto_move
                      ? lang === "zh-CN"
                        ? "改为仅审核"
                        : "Switch to Stage"
                      : lang === "zh-CN"
                      ? "开启自动移动"
                      : "Enable Auto-move"}
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      await api.deleteWatch(wf.id);
                      load();
                      onGlobalRefresh();
                    }}
                    className="rounded-md p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <FolderPickerModal
        open={pickerTarget !== null}
        initialPath={pickerTarget === "source" ? sourceDir : destRoot}
        lang={lang}
        onClose={() => setPickerTarget(null)}
        onSelect={(p) => {
          if (pickerTarget === "source") setSourceDir(p);
          else if (pickerTarget === "dest") setDestRoot(p);
        }}
      />
    </div>
  );
}
