import { useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, RotateCcw } from "lucide-react";
import { api, formatShortDate } from "../api";
import { t } from "../i18n";
import type { ExecutionBatch, Language } from "../types";

interface HistoryPageProps {
  lang: Language;
  refreshSignal: number;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function HistoryPage({
  lang,
  refreshSignal,
  onGlobalRefresh,
  onNotify,
}: HistoryPageProps) {
  const [batches, setBatches] = useState<ExecutionBatch[]>([]);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const load = useCallback(async () => {
    try {
      const data = await api.listBatches();
      setBatches(data);
      if (data.length > 0 && expanded.size === 0) {
        setExpanded(new Set([data[0].id]));
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  }, [onNotify]);

  useEffect(() => {
    load();
  }, [load, refreshSignal]);

  const toggle = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-base font-semibold text-slate-900">{t(lang, "historyTitle")}</h2>
        <p className="mt-0.5 text-xs text-slate-500">{t(lang, "historySubtitle")}</p>
      </div>

      {batches.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-200 bg-white py-16 text-center text-xs text-slate-400">
          {t(lang, "noBatches")}
        </div>
      ) : (
        <div className="space-y-3 text-xs">
          {batches.map((b) => {
            const isOpen = expanded.has(b.id);
            const hasUndoable = b.transactions.some(
              (tx) => tx.status === "applied" && tx.action !== "trash"
            );
            return (
              <div key={b.id} className="overflow-hidden rounded-xl border border-slate-200 bg-white">
                <div
                  onClick={() => toggle(b.id)}
                  className="flex cursor-pointer flex-wrap items-center justify-between gap-3 px-4 py-3 hover:bg-slate-50"
                >
                  <div className="flex items-center gap-2.5">
                    {isOpen ? (
                      <ChevronDown className="h-4 w-4 text-slate-400" />
                    ) : (
                      <ChevronRight className="h-4 w-4 text-slate-400" />
                    )}
                    <span className="font-mono font-semibold text-slate-900">{b.id}</span>
                    <span className="rounded bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                      {b.source}
                    </span>
                    <span className="tabular-nums text-slate-500">
                      {b.succeeded_items}/{b.total_items} ok
                      {b.failed_items > 0 ? ` · ${b.failed_items} failed` : ""}
                    </span>
                    <span className="tabular-nums text-[11px] text-slate-400">
                      {formatShortDate(b.created_at)}
                    </span>
                  </div>
                  <div onClick={(e) => e.stopPropagation()}>
                    {b.rolled_back ? (
                      <span className="rounded-full bg-slate-100 px-2.5 py-1 text-[11px] font-medium text-slate-500">
                        {t(lang, "rolledBack")}
                      </span>
                    ) : hasUndoable ? (
                      <button
                        type="button"
                        onClick={async () => {
                          if (!window.confirm(t(lang, "confirmUndoBatch"))) return;
                          try {
                            const res = await api.undoBatch(b.id);
                            onNotify(
                              `${lang === "zh-CN" ? "已撤销" : "Reverted"}: ${res.reverted}` +
                                (res.failed ? ` (${res.failed} failed)` : "")
                            );
                            load();
                            onGlobalRefresh();
                          } catch (err) {
                            onNotify(err instanceof Error ? err.message : String(err), "err");
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] font-semibold text-amber-900 hover:bg-amber-100"
                      >
                        <RotateCcw className="h-3.5 w-3.5" />
                        {t(lang, "undoBatch")}
                      </button>
                    ) : null}
                  </div>
                </div>

                {isOpen && (
                  <div className="divide-y divide-slate-100 border-t border-slate-100 bg-slate-50/40 px-4 py-1">
                    {b.transactions.map((tx) => (
                      <div key={tx.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span
                              className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                                tx.status === "reverted"
                                  ? "bg-slate-200 text-slate-600"
                                  : tx.status === "failed"
                                  ? "bg-rose-100 text-rose-700"
                                  : tx.action === "trash"
                                  ? "bg-rose-50 text-rose-600"
                                  : "bg-emerald-50 text-emerald-700"
                              }`}
                            >
                              {tx.action} · {tx.status}
                            </span>
                            <span className="font-medium text-slate-800">{tx.original_name}</span>
                            {tx.sidecars_moved.length > 0 && (
                              <span className="text-[10px] text-slate-400">
                                +{tx.sidecars_moved.length} {t(lang, "sidecarCount")}
                              </span>
                            )}
                          </div>
                          <div className="mt-0.5 break-all font-mono text-[10px] text-slate-500">
                            {tx.src_path} → {tx.dst_path}
                          </div>
                          {tx.error_message && (
                            <div className="mt-0.5 text-[10px] text-rose-600">{tx.error_message}</div>
                          )}
                        </div>
                        {tx.status === "applied" && tx.action !== "trash" && (
                          <button
                            type="button"
                            onClick={async () => {
                              try {
                                const res = await api.undoTransaction(tx.id);
                                if (res.ok) {
                                  onNotify(lang === "zh-CN" ? "已还原该文件" : "File restored");
                                  load();
                                  onGlobalRefresh();
                                } else {
                                  onNotify(res.reason || "Undo failed", "err");
                                }
                              } catch (err) {
                                onNotify(err instanceof Error ? err.message : String(err), "err");
                              }
                            }}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] text-slate-700 hover:bg-slate-100"
                          >
                            <RotateCcw className="h-3 w-3" />
                            {t(lang, "undoOne")}
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
