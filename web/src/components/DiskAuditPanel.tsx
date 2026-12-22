import { useMemo, useState } from "react";
import {
  Clock,
  Copy,
  FileArchive,
  FolderGit2,
  FolderOpen,
  Gauge,
  HardDrive,
  Layers,
  Play,
  X,
} from "lucide-react";
import { formatBytes, formatShortDate } from "../api";
import { KIND_LABELS, t } from "../i18n";
import type { DiskAuditReport, Language } from "../types";

interface DiskAuditPanelProps {
  report: DiskAuditReport;
  lang: Language;
  onClose: () => void;
  onStartScan?: () => void;
}

const KIND_BAR_COLORS: Record<string, string> = {
  video: "bg-violet-500",
  photo: "bg-blue-500",
  raw: "bg-indigo-500",
  design: "bg-fuchsia-500",
  document: "bg-emerald-500",
  archive_installer: "bg-amber-500",
  audio: "bg-cyan-500",
  code_data: "bg-teal-500",
  ebook: "bg-orange-500",
  other: "bg-slate-400",
};

function ageBucketLabel(bucket: string, lang: Language): string {
  const b = bucket.trim().toLowerCase();
  const map: Record<string, { "zh-CN": string; en: string }> = {
    "<7d": { "zh-CN": "7 天内", en: "< 7 days" },
    "0-7d": { "zh-CN": "7 天内", en: "0-7 days" },
    "7-30d": { "zh-CN": "7–30 天", en: "7-30 days" },
    "30-90d": { "zh-CN": "30–90 天", en: "30-90 days" },
    "90-365d": { "zh-CN": "90 天–1 年 (陈旧)", en: "90d-1y (stale)" },
    "90d-1y": { "zh-CN": "90 天–1 年 (陈旧)", en: "90d-1y (stale)" },
    ">365d": { "zh-CN": "超过 1 年 (长期陈旧)", en: "> 1 year (stale)" },
    ">1y": { "zh-CN": "超过 1 年 (长期陈旧)", en: "> 1 year (stale)" },
    "1y+": { "zh-CN": "超过 1 年 (长期陈旧)", en: "> 1 year (stale)" },
  };
  return map[b]?.[lang] || bucket;
}

function isStaleBucket(bucket: string): boolean {
  const b = bucket.trim().toLowerCase();
  return (
    b === "90-365d" ||
    b === "90d-1y" ||
    b === ">365d" ||
    b === ">1y" ||
    b === "1y+" ||
    b.startsWith("90") ||
    b.startsWith(">")
  );
}

export function DiskAuditPanel({ report, lang, onClose, onStartScan }: DiskAuditPanelProps) {
  const [extMetric, setExtMetric] = useState<"bytes" | "count">("bytes");
  const [showProjects, setShowProjects] = useState(false);

  const totalBytes = Math.max(1, report.total_bytes || 0);
  const totalFiles = Math.max(1, report.total_files || 0);

  const topFolders = useMemo(() => (report.top_folders || []).slice(0, 8), [report.top_folders]);
  const maxFolderBytes = Math.max(1, ...topFolders.map((f) => f.bytes));

  const byKind = useMemo(
    () => [...(report.by_kind || [])].sort((a, b) => b.bytes - a.bytes),
    [report.by_kind]
  );
  const maxKindBytes = Math.max(1, ...byKind.map((k) => k.bytes));

  const topExts = useMemo(() => {
    const arr = [...(report.by_ext || [])];
    arr.sort((a, b) => (extMetric === "bytes" ? b.bytes - a.bytes : b.count - a.count));
    return arr.slice(0, 10);
  }, [report.by_ext, extMetric]);
  const maxExtVal = Math.max(
    1,
    ...topExts.map((e) => (extMetric === "bytes" ? e.bytes : e.count))
  );

  const byAge = useMemo(() => report.by_age || [], [report.by_age]);
  const maxAgeBytes = Math.max(1, ...byAge.map((a) => a.bytes));

  const largestFiles = useMemo(() => (report.largest_files || []).slice(0, 10), [report.largest_files]);
  const maxLargeBytes = Math.max(1, ...largestFiles.map((f) => f.size_bytes));

  const filesPerSec =
    report.elapsed_ms > 0
      ? Math.round((report.total_files / Math.max(report.elapsed_ms, 1)) * 1000)
      : report.total_files;

  const pctOfBytes = (bytes: number) => {
    const pct = (bytes / totalBytes) * 100;
    return pct >= 10 ? `${pct.toFixed(0)}%` : pct >= 0.1 ? `${pct.toFixed(1)}%` : "<0.1%";
  };

  return (
    <section className="rounded-xl border border-indigo-200 bg-white shadow-xs">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 bg-gradient-to-r from-indigo-50/80 via-blue-50/40 to-white px-5 py-3.5">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <HardDrive className="h-4 w-4 text-indigo-600" />
            <h3 className="text-sm font-semibold text-slate-900">{t(lang, "diskAuditTitle")}</h3>
            <span className="tabular-nums inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-800">
              <Gauge className="h-3 w-3" />
              {Math.round(report.elapsed_ms)} ms
            </span>
          </div>
          <div className="mt-1 truncate font-mono text-[11px] text-slate-500" title={report.root}>
            {report.root}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {onStartScan && (
            <button
              type="button"
              onClick={onStartScan}
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-700"
            >
              <Play className="h-3 w-3 fill-current" />
              {t(lang, "startScan")}
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-200 bg-white p-1.5 text-slate-400 hover:bg-slate-50 hover:text-slate-700"
            title={t(lang, "close")}
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      <div className="space-y-4 p-5">
        {/* KPI Strip */}
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 xl:grid-cols-6">
          <div className="rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2.5">
            <div className="text-[11px] font-medium text-slate-500">
              {lang === "zh-CN" ? "文件总数" : "Total Files"}
            </div>
            <div className="tabular-nums mt-1 text-lg font-bold text-slate-900">
              {report.total_files.toLocaleString()}
            </div>
            <div className="tabular-nums text-[10px] text-slate-400">
              {topFolders.length} {lang === "zh-CN" ? "个一级子目录" : "top folders"}
            </div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2.5">
            <div className="text-[11px] font-medium text-slate-500">
              {lang === "zh-CN" ? "总占用体积" : "Total Size"}
            </div>
            <div className="tabular-nums mt-1 text-lg font-bold text-blue-700">
              {formatBytes(report.total_bytes)}
            </div>
            <div className="tabular-nums text-[10px] text-slate-400">
              {lang === "zh-CN" ? "均值" : "avg"}{" "}
              {formatBytes(Math.round(report.total_bytes / totalFiles))}
            </div>
          </div>

          <div className="rounded-lg border border-rose-100 bg-rose-50/40 px-3 py-2.5">
            <div className="flex items-center gap-1 text-[11px] font-medium text-rose-700">
              <Copy className="h-3 w-3" />
              {lang === "zh-CN" ? "潜在重复浪费" : "Potential Dup Waste"}
            </div>
            <div className="tabular-nums mt-1 text-lg font-bold text-rose-600">
              {formatBytes(report.potential_dup_bytes)}
            </div>
            <div className="tabular-nums text-[10px] text-rose-500">
              {report.exact_size_dup_groups.toLocaleString()}{" "}
              {lang === "zh-CN" ? "组同体积候选" : "size-match groups"}
            </div>
          </div>

          <div className="rounded-lg border border-amber-100 bg-amber-50/40 px-3 py-2.5">
            <div className="flex items-center gap-1 text-[11px] font-medium text-amber-800">
              <Clock className="h-3 w-3" />
              {lang === "zh-CN" ? "陈旧堆积 (>90天)" : "Stale (>90d)"}
            </div>
            <div className="tabular-nums mt-1 text-lg font-bold text-amber-700">
              {report.stale_90d_files.toLocaleString()}
            </div>
            <div className="tabular-nums text-[10px] text-amber-600">
              {formatBytes(report.stale_90d_bytes)} ({pctOfBytes(report.stale_90d_bytes)})
            </div>
          </div>

          <button
            type="button"
            onClick={() => report.skipped_projects.length > 0 && setShowProjects((v) => !v)}
            className="rounded-lg border border-indigo-100 bg-indigo-50/40 px-3 py-2.5 text-left transition hover:border-indigo-200"
          >
            <div className="flex items-center gap-1 text-[11px] font-medium text-indigo-700">
              <FolderGit2 className="h-3 w-3" />
              {lang === "zh-CN" ? "受保护项目" : "Protected Projects"}
            </div>
            <div className="tabular-nums mt-1 text-lg font-bold text-indigo-700">
              {report.skipped_projects.length}
            </div>
            <div className="text-[10px] text-indigo-500">
              {report.skipped_projects.length > 0
                ? lang === "zh-CN"
                  ? showProjects
                    ? "点击收起目录"
                    : "点击查看跳过列表"
                  : showProjects
                  ? "Click to hide"
                  : "Click to inspect"
                : lang === "zh-CN"
                ? "未发现代码/工程目录"
                : "No projects detected"}
            </div>
          </button>

          <div className="rounded-lg border border-emerald-100 bg-emerald-50/40 px-3 py-2.5">
            <div className="flex items-center gap-1 text-[11px] font-medium text-emerald-700">
              <Gauge className="h-3 w-3" />
              {lang === "zh-CN" ? "扫描耗时" : "Audit Speed"}
            </div>
            <div className="tabular-nums mt-1 text-lg font-bold text-emerald-700">
              {Math.round(report.elapsed_ms)} ms
            </div>
            <div className="tabular-nums text-[10px] text-emerald-600">
              ~{filesPerSec.toLocaleString()} {lang === "zh-CN" ? "文件/秒" : "files/s"}
            </div>
          </div>
        </div>

        {/* Protected Projects Drawer */}
        {showProjects && report.skipped_projects.length > 0 && (
          <div className="max-h-36 overflow-y-auto rounded-lg border border-indigo-100 bg-indigo-50/40 p-3 text-[11px]">
            <div className="mb-1.5 font-semibold text-indigo-900">
              {t(lang, "protectedProjectsTitle")} ({report.skipped_projects.length}):
            </div>
            <div className="grid gap-1 sm:grid-cols-2">
              {report.skipped_projects.map((sp) => (
                <div
                  key={sp.path}
                  className="flex items-center justify-between gap-2 rounded bg-white/80 px-2 py-1 font-mono text-[10px] text-indigo-800"
                >
                  <span className="truncate" title={sp.path}>
                    {sp.path}
                  </span>
                  <span className="shrink-0 rounded bg-indigo-100 px-1.5 py-0.5 text-indigo-700">
                    {sp.marker}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* WizTree-style Stacked Byte Proportion Ribbon */}
        {byKind.length > 0 && report.total_bytes > 0 && (
          <div className="space-y-1.5">
            <div className="flex h-3.5 w-full overflow-hidden rounded-full bg-slate-100">
              {byKind.map((k) => {
                const widthPct = (k.bytes / totalBytes) * 100;
                if (widthPct < 0.4) return null;
                const label = KIND_LABELS[k.key]?.[lang] || k.key;
                return (
                  <div
                    key={k.key}
                    className={`${KIND_BAR_COLORS[k.key] || "bg-slate-400"} h-full transition-all`}
                    style={{ width: `${widthPct}%` }}
                    title={`${label}: ${formatBytes(k.bytes)} (${pctOfBytes(k.bytes)}, ${k.count} ${t(lang, "filesUnit")})`}
                  />
                );
              })}
            </div>
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-slate-500">
              {byKind.slice(0, 7).map((k) => (
                <span key={k.key} className="inline-flex items-center gap-1">
                  <span
                    className={`h-2 w-2 rounded-full ${KIND_BAR_COLORS[k.key] || "bg-slate-400"}`}
                  />
                  <span>{KIND_LABELS[k.key]?.[lang] || k.key}</span>
                  <span className="tabular-nums text-slate-400">{pctOfBytes(k.bytes)}</span>
                </span>
              ))}
            </div>
          </div>
        )}

        {/* 4 Breakdown Charts (2x2 Grid) */}
        <div className="grid gap-4 lg:grid-cols-2">
          {/* Top Folders */}
          <div className="rounded-lg border border-slate-200 p-3.5">
            <div className="mb-2.5 flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                <FolderOpen className="h-3.5 w-3.5 text-blue-600" />
                {lang === "zh-CN" ? "目录占用排行 (Top Folders)" : "Top Folders by Size"}
              </span>
              <span className="text-[10px] text-slate-400">
                {lang === "zh-CN" ? "按体积排序" : "by bytes"}
              </span>
            </div>
            {topFolders.length === 0 ? (
              <div className="py-4 text-center text-xs text-slate-400">—</div>
            ) : (
              <div className="space-y-2">
                {topFolders.map((f) => {
                  const barPct = Math.max(3, Math.round((f.bytes / maxFolderBytes) * 100));
                  return (
                    <div key={f.path} className="text-[11px]" title={f.path}>
                      <div className="mb-0.5 flex items-center justify-between gap-2">
                        <span className="truncate font-medium text-slate-700">{f.name || f.path}</span>
                        <span className="tabular-nums shrink-0 text-slate-500">
                          {formatBytes(f.bytes)} · {f.count.toLocaleString()}{" "}
                          <span className="text-slate-400">({pctOfBytes(f.bytes)})</span>
                        </span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
                        <div className="h-full rounded-full bg-blue-500" style={{ width: `${barPct}%` }} />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Media Kinds */}
          <div className="rounded-lg border border-slate-200 p-3.5">
            <div className="mb-2.5 flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                <Layers className="h-3.5 w-3.5 text-indigo-600" />
                {lang === "zh-CN" ? "媒体类型分布 (Media Kinds)" : "Media Kinds Breakdown"}
              </span>
              <span className="text-[10px] text-slate-400">
                {byKind.length} {lang === "zh-CN" ? "类" : "kinds"}
              </span>
            </div>
            {byKind.length === 0 ? (
              <div className="py-4 text-center text-xs text-slate-400">—</div>
            ) : (
              <div className="space-y-2">
                {byKind.map((k) => {
                  const barPct = Math.max(3, Math.round((k.bytes / maxKindBytes) * 100));
                  const barColor = KIND_BAR_COLORS[k.key] || "bg-slate-400";
                  return (
                    <div key={k.key} className="text-[11px]">
                      <div className="mb-0.5 flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
                          <span className={`h-2 w-2 rounded-full ${barColor}`} />
                          {KIND_LABELS[k.key]?.[lang] || k.key}
                        </span>
                        <span className="tabular-nums text-slate-500">
                          {formatBytes(k.bytes)} · {k.count.toLocaleString()}{" "}
                          <span className="text-slate-400">({pctOfBytes(k.bytes)})</span>
                        </span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
                        <div className={`h-full rounded-full ${barColor}`} style={{ width: `${barPct}%` }} />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Top Extensions */}
          <div className="rounded-lg border border-slate-200 p-3.5">
            <div className="mb-2.5 flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                <FileArchive className="h-3.5 w-3.5 text-emerald-600" />
                {lang === "zh-CN" ? "高频扩展名 (Top Extensions)" : "Top Extensions"}
              </span>
              <div className="inline-flex overflow-hidden rounded-md border border-slate-200 text-[10px]">
                <button
                  type="button"
                  onClick={() => setExtMetric("bytes")}
                  className={`px-2 py-0.5 font-medium ${
                    extMetric === "bytes" ? "bg-slate-800 text-white" : "bg-white text-slate-500"
                  }`}
                >
                  {lang === "zh-CN" ? "体积" : "Size"}
                </button>
                <button
                  type="button"
                  onClick={() => setExtMetric("count")}
                  className={`px-2 py-0.5 font-medium ${
                    extMetric === "count" ? "bg-slate-800 text-white" : "bg-white text-slate-500"
                  }`}
                >
                  {lang === "zh-CN" ? "数量" : "Count"}
                </button>
              </div>
            </div>
            {topExts.length === 0 ? (
              <div className="py-4 text-center text-xs text-slate-400">—</div>
            ) : (
              <div className="space-y-1.5">
                {topExts.map((ext) => {
                  const val = extMetric === "bytes" ? ext.bytes : ext.count;
                  const barPct = Math.max(3, Math.round((val / maxExtVal) * 100));
                  return (
                    <div key={ext.key || "(none)"} className="flex items-center gap-2 text-[11px]">
                      <span className="w-16 shrink-0 truncate rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-700">
                        {ext.key || "(none)"}
                      </span>
                      <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-100">
                        <div
                          className="h-full rounded-full bg-emerald-500"
                          style={{ width: `${barPct}%` }}
                        />
                      </div>
                      <span className="tabular-nums w-32 shrink-0 text-right text-slate-500">
                        {formatBytes(ext.bytes)} · {ext.count}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* File Age Distribution */}
          <div className="rounded-lg border border-slate-200 p-3.5">
            <div className="mb-2.5 flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                <Clock className="h-3.5 w-3.5 text-amber-600" />
                {lang === "zh-CN" ? "文件年龄分布 (File Age)" : "File Age Distribution"}
              </span>
              <span className="text-[10px] text-amber-600">
                {lang === "zh-CN" ? "橙色表示 >90 天陈旧文件" : "Amber = >90d stale"}
              </span>
            </div>
            {byAge.length === 0 ? (
              <div className="py-4 text-center text-xs text-slate-400">—</div>
            ) : (
              <div className="space-y-2">
                {byAge.map((a) => {
                  const barPct = Math.max(3, Math.round((a.bytes / maxAgeBytes) * 100));
                  const stale = isStaleBucket(a.bucket);
                  return (
                    <div key={a.bucket} className="text-[11px]">
                      <div className="mb-0.5 flex items-center justify-between gap-2">
                        <span
                          className={`font-medium ${stale ? "text-amber-800" : "text-slate-700"}`}
                        >
                          {ageBucketLabel(a.bucket, lang)}
                        </span>
                        <span className="tabular-nums text-slate-500">
                          {formatBytes(a.bytes)} · {a.count.toLocaleString()}{" "}
                          <span className="text-slate-400">({pctOfBytes(a.bytes)})</span>
                        </span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
                        <div
                          className={`h-full rounded-full ${stale ? "bg-amber-500" : "bg-sky-500"}`}
                          style={{ width: `${barPct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        {/* Top 10 Largest Files */}
        <div className="rounded-lg border border-slate-200">
          <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50/70 px-3.5 py-2">
            <span className="text-xs font-semibold text-slate-800">
              {lang === "zh-CN" ? "最大文件 Top 10" : "Top 10 Largest Files"}
            </span>
            <span className="text-[10px] text-slate-400">
              {lang === "zh-CN" ? "定位大体积视频/镜像/压缩包" : "Spot oversized videos, ISOs & archives"}
            </span>
          </div>
          {largestFiles.length === 0 ? (
            <div className="py-6 text-center text-xs text-slate-400">—</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-[11px]">
                <thead className="border-b border-slate-100 text-[10px] font-semibold text-slate-400">
                  <tr>
                    <th className="w-8 px-3 py-1.5">#</th>
                    <th className="px-2 py-1.5">{lang === "zh-CN" ? "文件名 / 路径" : "File / Path"}</th>
                    <th className="w-24 px-2 py-1.5">{lang === "zh-CN" ? "类型" : "Kind"}</th>
                    <th className="w-32 px-2 py-1.5">{lang === "zh-CN" ? "修改时间" : "Modified"}</th>
                    <th className="w-40 px-3 py-1.5 text-right">{lang === "zh-CN" ? "体积" : "Size"}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {largestFiles.map((f, idx) => {
                    const sizePct = Math.max(4, Math.round((f.size_bytes / maxLargeBytes) * 100));
                    const parts = f.path.split(/[\\/]/);
                    const parentHint = parts.slice(-3, -1).join("\\");
                    return (
                      <tr key={f.path} className="hover:bg-slate-50/70">
                        <td className="tabular-nums px-3 py-1.5 font-mono text-slate-400">
                          {idx + 1}
                        </td>
                        <td className="max-w-[360px] px-2 py-1.5" title={f.path}>
                          <div className="truncate font-medium text-slate-800">{f.name}</div>
                          {parentHint && (
                            <div className="truncate font-mono text-[10px] text-slate-400">
                              {parentHint}
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                            {KIND_LABELS[f.media_kind]?.[lang] || f.media_kind}
                          </span>
                        </td>
                        <td className="tabular-nums px-2 py-1.5 font-mono text-[10px] text-slate-500">
                          {formatShortDate(f.mtime_iso)}
                        </td>
                        <td className="px-3 py-1.5 text-right">
                          <div className="flex items-center justify-end gap-2">
                            <div className="hidden h-1.5 w-16 overflow-hidden rounded-full bg-slate-100 sm:block">
                              <div
                                className="h-full rounded-full bg-indigo-500"
                                style={{ width: `${sizePct}%` }}
                              />
                            </div>
                            <span className="tabular-nums font-semibold text-slate-800">
                              {formatBytes(f.size_bytes)}
                            </span>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
