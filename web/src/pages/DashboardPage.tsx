import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  FolderGit2,
  FolderSearch,
  HardDrive,
  Pause,
  Play,
  Sparkles,
  Square,
} from "lucide-react";
import { api, formatBytes, formatShortDate } from "../api";
import { DiskAuditPanel } from "../components/DiskAuditPanel";
import { FolderPickerModal } from "../components/FolderPickerModal";
import { JOB_STATUS_LABELS, KIND_LABELS, categoryLabel, t } from "../i18n";
import type {
  AIHealth,
  AppSettings,
  DiskAuditReport,
  Language,
  ScanJob,
  StatsData,
  TaxonomyConfig,
} from "../types";

interface DashboardPageProps {
  lang: Language;
  stats: StatsData | null;
  jobs: ScanJob[];
  taxonomy: TaxonomyConfig | null;
  settings: AppSettings | null;
  aiHealth: AIHealth | null;
  onAiChecked: (h: AIHealth) => void;
  onRefresh: () => void;
  onNavigate: (tab: string) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function DashboardPage({
  lang,
  stats,
  jobs,
  taxonomy,
  settings,
  aiHealth,
  onAiChecked,
  onRefresh,
  onNavigate,
  onNotify,
}: DashboardPageProps) {
  const [sourceDir, setSourceDir] = useState("");
  const [destRoot, setDestRoot] = useState(settings?.destination_root || "");
  const [inPlace, setInPlace] = useState(false);
  const [recursive, setRecursive] = useState(true);
  const [actionMode, setActionMode] = useState<"move" | "copy">(settings?.default_action || "move");
  const [useAi, setUseAi] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [auditing, setAuditing] = useState(false);
  const [auditReport, setAuditReport] = useState<DiskAuditReport | null>(null);
  const [startingStrata, setStartingStrata] = useState(false);
  const [pickerTarget, setPickerTarget] = useState<"source" | "dest" | null>(null);
  const [expandedProjects, setExpandedProjects] = useState<Set<string>>(new Set());

  const runScan = async () => {
    if (!sourceDir.trim()) {
      onNotify(lang === "zh-CN" ? "请先选择源文件夹" : "Please pick a source folder first", "err");
      return;
    }
    setSubmitting(true);
    try {
      await api.startScan({
        source_dir: sourceDir.trim(),
        dest_root: inPlace ? "" : (destRoot.trim() || settings?.destination_root || ""),
        in_place: inPlace,
        recursive,
        action_mode: actionMode,
        use_ai: useAi,
      });
      onNotify(lang === "zh-CN" ? "扫描任务已启动" : "Scan job started");
      onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSubmitting(false);
    }
  };

  const handleStartScan = async (e: React.FormEvent) => {
    e.preventDefault();
    await runScan();
  };

  const handleQuickAudit = async () => {
    if (!sourceDir.trim()) {
      onNotify(lang === "zh-CN" ? "请先选择源文件夹再体检" : "Please pick a source folder first", "err");
      return;
    }
    setAuditing(true);
    try {
      const report = await api.auditDisk({
        source_dir: sourceDir.trim(),
        recursive,
      });
      setAuditReport(report);
      onNotify(
        lang === "zh-CN"
          ? `体检完成：${report.total_files.toLocaleString()} 个文件 (${formatBytes(report.total_bytes)})，耗时 ${Math.round(report.elapsed_ms)} ms`
          : `Audit complete: ${report.total_files.toLocaleString()} files (${formatBytes(report.total_bytes)}) in ${Math.round(report.elapsed_ms)} ms`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setAuditing(false);
    }
  };

  const kpis = [
    {
      label: t(lang, "totalFiles"),
      value: stats?.total_files ?? 0,
      sub: formatBytes(stats?.total_bytes ?? 0),
      tone: "text-slate-900",
      onClick: () => onNavigate("library"),
    },
    {
      label: t(lang, "needsReview"),
      value: stats?.needs_review ?? 0,
      sub: stats?.pending_proposals
        ? `+${stats.pending_proposals} ${lang === "zh-CN" ? "新类建议" : "proposals"}`
        : lang === "zh-CN"
        ? "等待确认"
        : "pending",
      tone: "text-blue-600",
      onClick: () => onNavigate("review"),
    },
    {
      label: t(lang, "approvedReady"),
      value: stats?.approved ?? 0,
      sub: lang === "zh-CN" ? "可执行" : "ready",
      tone: "text-indigo-600",
      onClick: () => onNavigate("review"),
    },
    {
      label: t(lang, "executedFiles"),
      value: stats?.executed ?? 0,
      sub: lang === "zh-CN" ? "支持撤销" : "reversible",
      tone: "text-emerald-600",
      onClick: () => onNavigate("history"),
    },
    {
      label: t(lang, "sensitiveFiles"),
      value: stats?.sensitive_count ?? 0,
      sub: lang === "zh-CN" ? "已模糊保护" : "protected",
      tone: "text-amber-600",
      onClick: () => onNavigate("review"),
    },
    {
      label: t(lang, "duplicateExtras"),
      value: stats?.exact_duplicate_extras ?? 0,
      sub: "SHA-256",
      tone: "text-rose-600",
      onClick: () => onNavigate("duplicates"),
    },
  ];

  const catEntries = Object.entries(stats?.by_category || {});
  const maxCat = Math.max(1, ...catEntries.map(([, v]) => v));
  const kindEntries = Object.entries(stats?.by_kind || {});
  const maxKind = Math.max(1, ...kindEntries.map(([, v]) => v));

  return (
    <div className="space-y-6">
      {/* AI offline / missing model gentle callout */}
      {aiHealth && (!aiHealth.reachable || !aiHealth.active_model_installed) && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-xs text-amber-900">
          <div className="flex items-start gap-2.5">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <div>
              <div className="font-semibold">
                {!aiHealth.reachable
                  ? lang === "zh-CN"
                    ? `本地模型服务 (${aiHealth.provider}) 当前未连接`
                    : `Local AI server (${aiHealth.provider}) is offline`
                  : lang === "zh-CN"
                  ? `模型 ${aiHealth.active_model} 尚未拉取`
                  : `Model ${aiHealth.active_model} is not installed yet`}
              </div>
              <div className="mt-0.5 text-amber-800/90">
                {lang === "zh-CN"
                  ? "当前默认使用本地 Strata 引擎与 Qwen4-35B-A3B UD-IQ4_XS（GGUF 含 mmproj-BF16 视觉读图器）。离线时仍可使用 L0 规则与启发式预演扫描。"
                  : "Configured for local Strata with Qwen4-35B-A3B UD-IQ4_XS (GGUF with mmproj-BF16 vision reader). Offline L0 routing and fallback remain available."}
              </div>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {!aiHealth.reachable && aiHealth.provider === "strata" && (
              <button
                type="button"
                disabled={startingStrata}
                onClick={async () => {
                  setStartingStrata(true);
                  try {
                    const res = await api.startStrata();
                    if (res.health) onAiChecked(res.health);
                    if (res.ok) {
                      onNotify(
                        lang === "zh-CN"
                          ? "已启动本机 Strata 服务并连通"
                          : "Started local Strata server"
                      );
                    } else {
                      onNotify(res.error || "Failed to start Strata", "err");
                    }
                  } catch (err) {
                    onNotify(err instanceof Error ? err.message : String(err), "err");
                  } finally {
                    setStartingStrata(false);
                  }
                }}
                className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
              >
                <Play className="h-3 w-3 fill-current" />
                {startingStrata ? t(lang, "startingStrata") : t(lang, "startStrataBtn")}
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                const cmd =
                  aiHealth.strata_install_command ||
                  "strata launch --family qwen36 --model UD-Q4_K_XL --vision on --context 32k --access local --port 8080 --no-tui --yes";
                navigator.clipboard.writeText(cmd);
                onNotify(`${lang === "zh-CN" ? "已复制命令" : "Copied"}: ${cmd}`);
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-amber-300 bg-white px-2.5 py-1.5 font-mono text-[11px] font-medium text-amber-900 hover:bg-amber-100"
            >
              <Copy className="h-3 w-3" />
              {t(lang, "copyCmd")}
            </button>
            <button
              type="button"
              onClick={() => onNavigate("settings")}
              className="rounded-lg border border-amber-300 bg-white px-3 py-1.5 font-medium text-amber-900 hover:bg-amber-100"
            >
              {t(lang, "navSettings")}
            </button>
          </div>
        </div>
      )}

      {/* KPI Grid */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
        {kpis.map((k) => (
          <button
            key={k.label}
            type="button"
            onClick={k.onClick}
            className="rounded-xl border border-slate-200 bg-white p-4 text-left transition hover:border-slate-300 hover:shadow-xs"
          >
            <div className="text-xs font-medium text-slate-500">{k.label}</div>
            <div className={`tabular-nums mt-1.5 text-2xl font-bold tracking-tight ${k.tone}`}>
              {k.value.toLocaleString()}
            </div>
            <div className="tabular-nums mt-0.5 text-[11px] text-slate-400">{k.sub}</div>
          </button>
        ))}
      </div>

      {/* Scan Launcher */}
      <form
        onSubmit={handleStartScan}
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-2xs"
      >
        <div className="mb-4 flex items-center gap-2">
          <FolderSearch className="h-4.5 w-4.5 text-blue-600" />
          <h2 className="text-sm font-semibold text-slate-900">{t(lang, "newScanTitle")}</h2>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <div>
            <label className="mb-1.5 block text-xs font-medium text-slate-700">
              {t(lang, "sourceFolder")}
            </label>
            <div className="flex gap-2">
              <input
                value={sourceDir}
                onChange={(e) => setSourceDir(e.target.value)}
                placeholder={t(lang, "sourcePlaceholder")}
                className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => setPickerTarget("source")}
                className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100"
              >
                {t(lang, "browse")}
              </button>
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-xs font-medium text-slate-700">
              {t(lang, "destFolder")}
            </label>
            <div className="flex gap-2">
              <input
                disabled={inPlace}
                value={inPlace ? sourceDir : destRoot}
                onChange={(e) => setDestRoot(e.target.value)}
                placeholder={settings?.destination_root || t(lang, "destPlaceholder")}
                className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-900 focus:border-blue-500 focus:outline-none disabled:bg-slate-100 disabled:text-slate-400"
              />
              <button
                type="button"
                disabled={inPlace}
                onClick={() => setPickerTarget("dest")}
                className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
              >
                {t(lang, "browse")}
              </button>
            </div>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-4 border-t border-slate-100 pt-4">
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-slate-700">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={recursive}
                onChange={(e) => setRecursive(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              {t(lang, "recursive")}
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={inPlace}
                onChange={(e) => setInPlace(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              {t(lang, "inPlace")}
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={useAi}
                onChange={(e) => setUseAi(e.target.checked)}
                className="rounded border-slate-300 text-blue-600"
              />
              <Sparkles className="h-3.5 w-3.5 text-blue-600" />
              {t(lang, "useAi")}
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              value={actionMode}
              onChange={(e) => setActionMode(e.target.value as "move" | "copy")}
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs font-medium text-slate-700"
            >
              <option value="move">{t(lang, "actionMove")}</option>
              <option value="copy">{t(lang, "actionCopy")}</option>
            </select>
            <button
              type="button"
              disabled={auditing}
              onClick={handleQuickAudit}
              className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3.5 py-2 text-xs font-semibold text-indigo-700 transition hover:bg-indigo-100 disabled:opacity-50"
            >
              <HardDrive className={`h-3.5 w-3.5 ${auditing ? "animate-pulse" : ""}`} />
              {auditing ? t(lang, "diskAuditing") : t(lang, "diskAuditBtn")}
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white shadow-xs transition hover:bg-blue-700 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              {t(lang, "startScan")}
            </button>
          </div>
        </div>
      </form>

      {/* Instant Disk Audit (WizTree View) */}
      {auditReport && (
        <DiskAuditPanel
          report={auditReport}
          lang={lang}
          onClose={() => setAuditReport(null)}
          onStartScan={runScan}
        />
      )}

      {/* Jobs + Charts */}
      <div className="grid gap-6 xl:grid-cols-3">
        <div className="rounded-xl border border-slate-200 bg-white p-5 xl:col-span-2">
          <h3 className="mb-3 text-sm font-semibold text-slate-900">{t(lang, "recentJobs")}</h3>
          {jobs.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-200 py-10 text-center text-xs text-slate-400">
              {t(lang, "noJobs")}
            </div>
          ) : (
            <div className="space-y-3">
              {jobs.slice(0, 8).map((job) => {
                const pct =
                  job.total_files > 0
                    ? Math.min(100, Math.round((job.processed_files / job.total_files) * 100))
                    : job.status === "completed"
                    ? 100
                    : 0;
                const badgeCls =
                  job.status === "running"
                    ? "bg-blue-50 text-blue-700 border-blue-200"
                    : job.status === "paused"
                    ? "bg-amber-50 text-amber-700 border-amber-200"
                    : job.status === "completed"
                    ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                    : job.status === "failed"
                    ? "bg-rose-50 text-rose-700 border-rose-200"
                    : "bg-slate-100 text-slate-600 border-slate-200";

                return (
                  <div
                    key={job.id}
                    className="rounded-lg border border-slate-200 bg-slate-50/50 p-3.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${badgeCls}`}>
                            {JOB_STATUS_LABELS[job.status]?.[lang] || job.status}
                          </span>
                          <span className="truncate font-mono font-medium text-slate-800">
                            {job.source_dir}
                          </span>
                        </div>
                        <div className="mt-1 truncate font-mono text-[11px] text-slate-400">
                          → {job.dest_root} · {formatShortDate(job.created_at)}
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {job.status === "running" && (
                          <button
                            type="button"
                            onClick={async () => {
                              await api.pauseJob(job.id);
                              onRefresh();
                            }}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                          >
                            <Pause className="h-3 w-3" />
                            {t(lang, "pause")}
                          </button>
                        )}
                        {job.status === "paused" && (
                          <button
                            type="button"
                            onClick={async () => {
                              await api.resumeJob(job.id);
                              onRefresh();
                            }}
                            className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-blue-700"
                          >
                            <Play className="h-3 w-3" />
                            {t(lang, "resume")}
                          </button>
                        )}
                        {(job.status === "running" || job.status === "paused" || job.status === "queued") && (
                          <button
                            type="button"
                            onClick={async () => {
                              await api.cancelJob(job.id);
                              onRefresh();
                            }}
                            className="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-white px-2.5 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50"
                          >
                            <Square className="h-3 w-3" />
                            {t(lang, "cancel")}
                          </button>
                        )}
                        {job.status === "completed" && (
                          <button
                            type="button"
                            onClick={() => onNavigate("review")}
                            className="inline-flex items-center gap-1 rounded-md border border-emerald-200 bg-white px-2.5 py-1 text-[11px] font-medium text-emerald-700 hover:bg-emerald-50"
                          >
                            <CheckCircle2 className="h-3 w-3" />
                            {t(lang, "navReview")}
                          </button>
                        )}
                      </div>
                    </div>

                    <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
                      <div
                        className={`h-full rounded-full transition-all ${
                          job.status === "failed"
                            ? "bg-rose-500"
                            : job.status === "completed"
                            ? "bg-emerald-500"
                            : "bg-blue-600"
                        }`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>

                    <div className="tabular-nums mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
                        <span>
                          {job.processed_files} / {job.total_files} ({pct}%) · {job.cached_files}{" "}
                          {t(lang, "cached")} ·
                        </span>
                        {job.skipped_projects > 0 && (job.skipped_project_list?.length || 0) > 0 ? (
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedProjects((prev) => {
                                const next = new Set(prev);
                                if (next.has(job.id)) next.delete(job.id);
                                else next.add(job.id);
                                return next;
                              })
                            }
                            className="inline-flex items-center gap-1 font-medium text-indigo-600 hover:underline"
                          >
                            <FolderGit2 className="h-3 w-3" />
                            {job.skipped_projects} {t(lang, "skippedProjects")}
                          </button>
                        ) : (
                          <span>
                            {job.skipped_projects} {t(lang, "skippedProjects")}
                          </span>
                        )}
                        {job.failed_files > 0 && (
                          <span className="text-rose-600">
                            · {job.failed_files} {t(lang, "failed")}
                          </span>
                        )}
                        {job.metrics && job.metrics.rate_per_min > 0 && (
                          <span className="rounded bg-slate-200/70 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                            {job.metrics.rate_per_min} {lang === "zh-CN" ? "个/分" : "/min"}
                            {job.status === "running" && job.metrics.eta_sec > 0
                              ? ` · ETA ${Math.ceil(job.metrics.eta_sec)}s`
                              : ""}
                          </span>
                        )}
                        {(() => {
                          const sc = job.metrics?.stage_counts;
                          const badges: Array<{ label: string; count: number; cls: string }> = [
                            {
                              label: lang === "zh-CN" ? "硬盘记忆" : "DiskMem",
                              count: sc?.disk_memory ?? 0,
                              cls: "bg-emerald-50 text-emerald-700 border-emerald-200/70",
                            },
                            {
                              label: "L0",
                              count: sc?.rule_l0 ?? job.metrics?.l0_routed ?? 0,
                              cls: "bg-emerald-50 text-emerald-700 border-emerald-200/70",
                            },
                            {
                              label: "Rule v2",
                              count: sc?.rule_v2 ?? 0,
                              cls: "bg-indigo-50 text-indigo-700 border-indigo-200/70",
                            },
                            {
                              label: "OCR",
                              count: sc?.ocr_routed ?? 0,
                              cls: "bg-cyan-50 text-cyan-700 border-cyan-200/70",
                            },
                            {
                              label: "pHash",
                              count: sc?.phash_cache ?? job.metrics?.near_dup_reused ?? 0,
                              cls: "bg-sky-50 text-sky-700 border-sky-200/70",
                            },
                            {
                              label: "SHA",
                              count: sc?.sha_cache ?? 0,
                              cls: "bg-teal-50 text-teal-700 border-teal-200/70",
                            },
                            {
                              label: lang === "zh-CN" ? "Batch" : "Batch",
                              count: sc?.text_batch ?? job.metrics?.batched_text ?? 0,
                              cls: "bg-violet-50 text-violet-700 border-violet-200/70",
                            },
                            {
                              label: "VLM",
                              count: sc?.vlm ?? 0,
                              cls: "bg-blue-50 text-blue-700 border-blue-200/70",
                            },
                            {
                              label: "L2",
                              count: sc?.escalated ?? job.metrics?.escalated ?? 0,
                              cls: "bg-amber-50 text-amber-700 border-amber-200/70",
                            },
                            {
                              label: "Fallback",
                              count: sc?.fallback ?? 0,
                              cls: "bg-slate-100 text-slate-600 border-slate-200",
                            },
                          ].filter((b) => b.count > 0);
                          return badges.map((b) => (
                            <span
                              key={b.label}
                              className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${b.cls}`}
                            >
                              {b.label}:{b.count}
                            </span>
                          ));
                        })()}
                      </div>
                      {job.current_file && (
                        <div className="max-w-xs truncate text-blue-600">{job.current_file}</div>
                      )}
                    </div>
                    {expandedProjects.has(job.id) &&
                      job.skipped_project_list &&
                      job.skipped_project_list.length > 0 && (
                        <div className="mt-2 max-h-32 overflow-y-auto rounded-md border border-indigo-100 bg-indigo-50/50 p-2 text-[10px]">
                          <div className="mb-1 font-semibold text-indigo-900">
                            {t(lang, "protectedProjectsTitle")}:
                          </div>
                          <ul className="space-y-0.5 font-mono text-indigo-800">
                            {job.skipped_project_list.map((sp) => (
                              <li key={sp.path} className="flex justify-between gap-2 truncate">
                                <span className="truncate">{sp.path}</span>
                                <span className="shrink-0 rounded bg-white px-1 text-indigo-600">
                                  {sp.marker}
                                </span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    {job.error_message && (
                      <div className="mt-1.5 text-[11px] text-amber-700">{job.error_message}</div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="space-y-4">
          <div className="rounded-xl border border-slate-200 bg-white p-5">
            <h3 className="mb-3 text-sm font-semibold text-slate-900">{t(lang, "categoryDist")}</h3>
            {catEntries.length === 0 ? (
              <p className="text-xs text-slate-400">—</p>
            ) : (
              <div className="space-y-2.5">
                {catEntries.map(([cid, count]) => (
                  <div key={cid} className="text-xs">
                    <div className="mb-1 flex justify-between">
                      <span className="font-medium text-slate-700">
                        {categoryLabel(taxonomy, cid, lang)}
                      </span>
                      <span className="tabular-nums text-slate-500">{count}</span>
                    </div>
                    <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
                      <div
                        className="h-full rounded-full bg-blue-500"
                        style={{ width: `${Math.max(4, Math.round((count / maxCat) * 100))}%` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="rounded-xl border border-slate-200 bg-white p-5">
            <h3 className="mb-3 text-sm font-semibold text-slate-900">{t(lang, "kindDist")}</h3>
            {kindEntries.length === 0 ? (
              <p className="text-xs text-slate-400">—</p>
            ) : (
              <div className="space-y-2">
                {kindEntries.map(([kind, count]) => (
                  <div key={kind} className="flex items-center gap-2 text-xs">
                    <span className="w-20 shrink-0 truncate text-slate-600">
                      {KIND_LABELS[kind]?.[lang] || kind}
                    </span>
                    <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-100">
                      <div
                        className="h-full rounded-full bg-slate-500"
                        style={{ width: `${Math.max(4, Math.round((count / maxKind) * 100))}%` }}
                      />
                    </div>
                    <span className="tabular-nums w-10 text-right text-slate-500">{count}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      <FolderPickerModal
        open={pickerTarget !== null}
        initialPath={pickerTarget === "source" ? sourceDir : destRoot}
        lang={lang}
        onClose={() => setPickerTarget(null)}
        onSelect={(selected) => {
          if (pickerTarget === "source") setSourceDir(selected);
          else if (pickerTarget === "dest") setDestRoot(selected);
        }}
      />
    </div>
  );
}
