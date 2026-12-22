import { useState } from "react";
import { ArrowRight, Film, HardDrive, Pause, Play, Sparkles, Square } from "lucide-react";
import { api } from "../api";
import { t } from "../i18n";
import type { Language, ScanJob } from "../types";

export interface GlobalScanBarProps {
  lang: Language;
  jobs: ScanJob[];
  onRefresh: () => void;
  onViewAnalysis: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

function phaseBadgeInfo(job: ScanJob, lang: Language): { label: string; cls: string; icon: React.ReactNode } {
  const phase = job.phase || "";
  const mode = job.job_mode || "standard";

  if (phase === "pass1_space" || phase === "pass1_done") {
    return {
      label: t(lang, "v8Pass1Label"),
      cls: "border-amber-300 bg-amber-100/90 text-amber-900",
      icon: <HardDrive className="h-3 w-3" />,
    };
  }
  if (phase === "pass2_dedup" || phase === "pass2_done") {
    return {
      label: t(lang, "v8Pass2Label"),
      cls: "border-violet-300 bg-violet-100/90 text-violet-900",
      icon: <HardDrive className="h-3 w-3" />,
    };
  }
  if (phase === "pass3_fast_tag") {
    return {
      label: t(lang, "v8Pass3aLabel"),
      cls: "border-cyan-300 bg-cyan-100/90 text-cyan-900",
      icon: <Sparkles className="h-3 w-3" />,
    };
  }
  if (phase === "pass3s_semantic" || mode === "semantic_index") {
    return {
      label: t(lang, "v8Pass3sLabel"),
      cls: "border-emerald-300 bg-emerald-100/90 text-emerald-900",
      icon: <Sparkles className="h-3 w-3" />,
    };
  }
  if (phase === "pass3v_video" || mode === "video_tag") {
    return {
      label: t(lang, "v11Pass3vLabel"),
      cls: "border-indigo-300 bg-indigo-100/90 text-indigo-900",
      icon: <Film className="h-3 w-3" />,
    };
  }
  if (phase === "pass3b_visual" || mode === "visual_grid") {
    return {
      label: t(lang, "v8Pass3bLabel"),
      cls: "border-blue-300 bg-blue-100/90 text-blue-900",
      icon: <Sparkles className="h-3 w-3" />,
    };
  }
  return {
    label: t(lang, "v8StandardScanLabel"),
    cls: "border-slate-300 bg-slate-100 text-slate-800",
    icon: <HardDrive className="h-3 w-3" />,
  };
}

export function GlobalScanBar({
  lang,
  jobs,
  onRefresh,
  onViewAnalysis,
  onNotify,
}: GlobalScanBarProps) {
  const [busyId, setBusyId] = useState<string | null>(null);

  const activeJobs = jobs.filter((j) => j.status === "running" || j.status === "paused");
  if (activeJobs.length === 0) return null;

  const job = activeJobs.find((j) => j.status === "running") || activeJobs[0];
  const isPaused = job.status === "paused";
  const pct =
    job.total_files > 0
      ? Math.min(100, Math.round((job.processed_files / job.total_files) * 100))
      : 0;
  const badge = phaseBadgeInfo(job, lang);
  const busy = busyId === job.id;

  const runAction = async (fn: () => Promise<unknown>) => {
    setBusyId(job.id);
    try {
      await fn();
      onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div
      className={`z-20 flex shrink-0 flex-wrap items-center justify-between gap-3 border-b px-5 py-2 text-xs shadow-2xs transition-colors ${
        isPaused
          ? "border-amber-200 bg-amber-50/90 text-amber-950"
          : "border-blue-200 bg-blue-50/90 text-blue-950"
      }`}
    >
      <div className="flex min-w-0 flex-1 items-center gap-2.5">
        <span
          className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-semibold ${badge.cls}`}
        >
          {badge.icon}
          {badge.label}
        </span>

        {activeJobs.length > 1 && (
          <span className="shrink-0 rounded-full bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-white">
            +{activeJobs.length - 1}
          </span>
        )}

        <span
          className="max-w-[220px] truncate font-mono text-[11px] font-semibold"
          title={job.source_dir}
        >
          {job.source_dir || (lang === "zh-CN" ? "选定子集" : "Selected Subset")}
        </span>

        {/* Progress Bar */}
        <div className="flex min-w-[140px] max-w-[320px] flex-1 items-center gap-2">
          <div className="h-2 flex-1 overflow-hidden rounded-full bg-white/80 ring-1 ring-slate-200/80">
            <div
              className={`h-full rounded-full transition-all duration-300 ${
                isPaused
                  ? "bg-amber-500"
                  : job.total_files === 0
                  ? "w-1/3 animate-pulse bg-blue-500"
                  : "bg-blue-600"
              }`}
              style={job.total_files > 0 ? { width: `${pct}%` } : undefined}
            />
          </div>
          <span className="tabular-nums shrink-0 font-mono text-[11px] font-semibold">
            {job.total_files > 0 ? `${pct}%` : isPaused ? (lang === "zh-CN" ? "暂停" : "Paused") : "..."}
          </span>
        </div>

        <span className="tabular-nums hidden shrink-0 text-[11px] text-slate-600 md:inline">
          {job.processed_files.toLocaleString()}
          {job.total_files > 0 ? ` / ${job.total_files.toLocaleString()}` : ""}
        </span>

        {job.current_file && !isPaused && (
          <span
            className="hidden max-w-[180px] truncate font-mono text-[10px] text-slate-500 xl:inline"
            title={job.current_file}
          >
            {job.current_file}
          </span>
        )}
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        {isPaused ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => runAction(() => api.resumeJob(job.id))}
            className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
          >
            <Play className="h-3 w-3 fill-current" />
            {t(lang, "resume")}
          </button>
        ) : (
          <button
            type="button"
            disabled={busy}
            onClick={() => runAction(() => api.pauseJob(job.id))}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <Pause className="h-3 w-3" />
            {t(lang, "pause")}
          </button>
        )}

        <button
          type="button"
          disabled={busy}
          onClick={() => runAction(() => api.cancelJob(job.id))}
          className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-white px-2.5 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-50"
        >
          <Square className="h-3 w-3" />
          {t(lang, "cancel")}
        </button>

        <button
          type="button"
          onClick={onViewAnalysis}
          className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-slate-800"
        >
          {t(lang, "v8ViewAnalysis")}
          <ArrowRight className="h-3 w-3" />
        </button>
      </div>
    </div>
  );
}
