import { useCallback, useEffect, useState } from "react";
import { Archive, CheckCircle2, FolderOpen, Trash2 } from "lucide-react";
import { api, formatBytes } from "../api";
import { ThumbPreview } from "../components/ThumbPreview";
import { t } from "../i18n";
import type { DuplicateGroup, DuplicateReport, Language } from "../types";

interface DuplicatesPageProps {
  lang: Language;
  blurSensitive: boolean;
  defaultThreshold: number;
  refreshSignal: number;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function DuplicatesPage({
  lang,
  blurSensitive,
  defaultThreshold,
  refreshSignal,
  onGlobalRefresh,
  onNotify,
}: DuplicatesPageProps) {
  const [tab, setTab] = useState<"exact" | "near">("exact");
  const [threshold, setThreshold] = useState(defaultThreshold);
  const [report, setReport] = useState<DuplicateReport | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.duplicates(threshold);
      setReport(data);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoading(false);
    }
  }, [threshold, onNotify]);

  useEffect(() => {
    load();
  }, [load, refreshSignal]);

  const groups: DuplicateGroup[] =
    tab === "exact" ? report?.exact_groups || [] : report?.near_groups || [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{t(lang, "dupTitle")}</h2>
          <p className="mt-0.5 text-xs text-slate-500">{t(lang, "dupSubtitle")}</p>
        </div>
        {report && (
          <div className="flex flex-wrap items-center gap-2">
            <div className="tabular-nums rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs">
              <span className="text-slate-500">{t(lang, "reclaimable")}: </span>
              <span className="font-semibold text-rose-600">
                {formatBytes(report.reclaimable_bytes)}
              </span>
            </div>
            {report.exact_count > 0 && (
              <button
                type="button"
                onClick={async () => {
                  if (!window.confirm(t(lang, "confirmQuarantineAll"))) return;
                  try {
                    const res = await api.quarantineAllExact();
                    onNotify(
                      lang === "zh-CN"
                        ? `已整批隔离 ${res.succeeded} 个冗余副本 (${res.batch_id})，可在“历史与撤销”中一键还原`
                        : `Quarantined ${res.succeeded} extra copy/copies (${res.batch_id}) — undoable in History`
                    );
                    load();
                    onGlobalRefresh();
                  } catch (err) {
                    onNotify(err instanceof Error ? err.message : String(err), "err");
                  }
                }}
                className="inline-flex items-center gap-1.5 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-900 hover:bg-amber-100"
              >
                <Archive className="h-3.5 w-3.5" />
                {t(lang, "quarantineAllExact")}
              </button>
            )}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-3 text-xs">
        <div className="flex gap-1.5">
          <button
            type="button"
            onClick={() => setTab("exact")}
            className={`rounded-lg px-3 py-1.5 font-medium ${
              tab === "exact"
                ? "bg-blue-600 text-white"
                : "bg-slate-100 text-slate-600 hover:bg-slate-200"
            }`}
          >
            {t(lang, "exactDups")} ({report?.exact_count ?? 0})
          </button>
          <button
            type="button"
            onClick={() => setTab("near")}
            className={`rounded-lg px-3 py-1.5 font-medium ${
              tab === "near"
                ? "bg-blue-600 text-white"
                : "bg-slate-100 text-slate-600 hover:bg-slate-200"
            }`}
          >
            {t(lang, "nearDups")} ({report?.near_count ?? 0})
          </button>
        </div>

        {tab === "near" && (
          <label className="flex items-center gap-2 text-slate-600">
            <span>{t(lang, "similarityThresh")}:</span>
            <input
              type="range"
              min={0}
              max={18}
              value={threshold}
              onChange={(e) => setThreshold(Number(e.target.value))}
              className="w-28 accent-blue-600"
            />
            <span className="tabular-nums w-6 font-semibold text-slate-900">{threshold}</span>
          </label>
        )}
      </div>

      {loading && !report ? (
        <div className="py-16 text-center text-xs text-slate-400">Loading...</div>
      ) : groups.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-200 bg-white py-16 text-center text-xs text-slate-400">
          {tab === "exact" ? t(lang, "noExactDups") : t(lang, "noNearDups")}
        </div>
      ) : (
        <div className="space-y-4">
          {groups.map((grp) => (
            <div
              key={grp.group_id}
              className="rounded-xl border border-slate-200 bg-white p-4 text-xs"
            >
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="rounded-full bg-slate-100 px-2.5 py-0.5 font-semibold text-slate-700">
                    {grp.items.length} {t(lang, "filesUnit")}
                  </span>
                  {grp.kind === "exact" ? (
                    <span className="font-mono text-[11px] text-slate-400">
                      SHA-256: {grp.sha256.slice(0, 16)}…
                    </span>
                  ) : (
                    <span className="tabular-nums rounded-full bg-violet-50 px-2 py-0.5 text-[11px] font-medium text-violet-700">
                      pHash {t(lang, "distanceLabel")}: {grp.distance}
                    </span>
                  )}
                  <span className="tabular-nums text-[11px] text-rose-600">
                    +{formatBytes(grp.reclaimable_bytes)}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={async () => {
                    await api.dismissDuplicates(
                      grp.items.map((x) => x.id),
                      grp.kind
                    );
                    onNotify(lang === "zh-CN" ? "已忽略该重复组" : "Group dismissed");
                    load();
                  }}
                  className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-100"
                >
                  {t(lang, "keepBoth")}
                </button>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {grp.items.map((it) => {
                  const isKeep = it.id === grp.keep_id;
                  return (
                    <div
                      key={it.id}
                      className={`flex flex-col overflow-hidden rounded-xl border ${
                        isKeep ? "border-emerald-300 bg-emerald-50/20" : "border-slate-200"
                      }`}
                    >
                      <div className="relative">
                        <ThumbPreview item={it} blurSensitive={blurSensitive} lang={lang} />
                        {isKeep && (
                          <span className="absolute left-2 top-2 inline-flex items-center gap-1 rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white shadow-xs">
                            <CheckCircle2 className="h-3 w-3" />
                            {t(lang, "recommendedKeep")}
                          </span>
                        )}
                      </div>
                      <div className="flex flex-1 flex-col p-2.5">
                        <div className="truncate font-semibold text-slate-900" title={it.original_name}>
                          {it.original_name}
                        </div>
                        <div className="tabular-nums mt-0.5 text-[11px] text-slate-500">
                          {formatBytes(it.size_bytes)}
                          {it.width && it.height ? ` · ${it.width}×${it.height}` : ""}
                        </div>
                        <div
                          className="mt-1 truncate font-mono text-[10px] text-slate-400"
                          title={it.current_path}
                        >
                          {it.current_path}
                        </div>
                        <div className="mt-auto flex items-center gap-1 pt-2.5">
                          <button
                            type="button"
                            onClick={() => api.revealItem(it.id).catch(() => {})}
                            className="rounded-md border border-slate-200 bg-white p-1.5 text-slate-600 hover:bg-slate-100"
                            title={t(lang, "revealExplorer")}
                          >
                            <FolderOpen className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={async () => {
                              try {
                                await api.quarantineItem(it.id);
                                onNotify(t(lang, "quarantine"));
                                load();
                                onGlobalRefresh();
                              } catch (err) {
                                onNotify(err instanceof Error ? err.message : String(err), "err");
                              }
                            }}
                            className="inline-flex flex-1 items-center justify-center gap-1 rounded-md border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] font-medium text-amber-800 hover:bg-amber-100"
                          >
                            <Archive className="h-3 w-3" />
                            {lang === "zh-CN" ? "隔离" : "Quarantine"}
                          </button>
                          <button
                            type="button"
                            onClick={async () => {
                              if (!window.confirm(t(lang, "confirmTrash"))) return;
                              try {
                                await api.trashItem(it.id);
                                onNotify(t(lang, "sendTrash"));
                                load();
                                onGlobalRefresh();
                              } catch (err) {
                                onNotify(err instanceof Error ? err.message : String(err), "err");
                              }
                            }}
                            className="rounded-md border border-rose-200 bg-rose-50 p-1.5 text-rose-600 hover:bg-rose-100"
                            title={t(lang, "sendTrash")}
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
