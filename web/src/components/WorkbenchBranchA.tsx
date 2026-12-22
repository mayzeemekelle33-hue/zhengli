import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Archive,
  ChevronDown,
  ChevronRight,
  Clock,
  Eye,
  FolderOpen,
  HardDrive,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { api, formatBytes } from "../api";
import { DiskSpaceTree } from "./DiskSpaceTree";
import { KIND_LABELS, t } from "../i18n";
import type { FileItem, Language } from "../types";

export interface WorkbenchBranchAProps {
  lang: Language;
  activeRoot: string;
  volumeId?: string;
  refreshSignal: number;
  quarantining: boolean;
  onQuarantine: (payload: { item_ids?: string[]; dir_paths?: string[] }) => void;
  onSelectForBranchC: (dirPath: string) => void;
  onPreviewFile: (item: FileItem, list?: FileItem[]) => void;
  onInspectFile: (item: FileItem, list?: FileItem[]) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

type LargeFilterPill =
  | "all"
  | "video"
  | "archive"
  | "installer"
  | "cold180"
  | "risk_low"
  | "risk_high";

function formatNsDate(ns: number | null | undefined): string {
  if (!ns || !Number.isFinite(ns) || ns <= 0) return "-";
  const ms = Math.floor(ns / 1_000_000);
  if (ms <= 0) return "-";
  try {
    return new Date(ms).toISOString().slice(0, 10);
  } catch {
    return "-";
  }
}

function formatLastUsed(item: FileItem): string {
  if (item.last_used_iso) {
    return item.last_used_iso.slice(0, 10);
  }
  const bestNs = Math.max(item.atime_ns || 0, item.mtime_ns || 0);
  return formatNsDate(bestNs);
}

function riskBadgeStyle(risk?: FileItem["delete_risk"]): {
  cls: string;
  labelZh: string;
  labelEn: string;
} {
  if (risk === "low") {
    return {
      cls: "border-emerald-200 bg-emerald-50 text-emerald-700",
      labelZh: "低风险 · 可清理",
      labelEn: "Low Risk",
    };
  }
  if (risk === "high") {
    return {
      cls: "border-rose-200 bg-rose-50 text-rose-700",
      labelZh: "高风险 · 慎删",
      labelEn: "High Risk",
    };
  }
  return {
    cls: "border-amber-200 bg-amber-50 text-amber-700",
    labelZh: "中风险 · 先预览",
    labelEn: "Medium Risk",
  };
}

function categoryBadgeLabel(item: FileItem, lang: Language): string {
  if (item.large_category_label) return item.large_category_label;
  const map: Record<string, { zh: string; en: string }> = {
    video: { zh: "大视频", en: "Video" },
    archive: { zh: "压缩包", en: "Archive" },
    installer: { zh: "安装包/镜像", en: "Installer" },
    design: { zh: "设计工程", en: "Design" },
    document: { zh: "大文档", en: "Document" },
    other: { zh: "其他大文件", en: "Other" },
  };
  if (item.large_category && map[item.large_category]) {
    return lang === "zh-CN" ? map[item.large_category].zh : map[item.large_category].en;
  }
  return KIND_LABELS[item.media_kind]?.[lang] || item.media_kind;
}

const PAGE_SIZE = 100;

export function WorkbenchBranchA({
  lang,
  activeRoot,
  volumeId,
  refreshSignal,
  quarantining,
  onQuarantine,
  onSelectForBranchC,
  onPreviewFile,
  onInspectFile,
  onNotify,
}: WorkbenchBranchAProps) {
  const isZh = lang === "zh-CN";
  const [spaceTreeOpen, setSpaceTreeOpen] = useState(false);

  const [filterPill, setFilterPill] = useState<LargeFilterPill>("all");
  const [minSizeMb, setMinSizeMb] = useState<number>(0);
  const [offset, setOffset] = useState<number>(0);
  const [total, setTotal] = useState<number>(0);
  const [totalBytes, setTotalBytes] = useState<number>(0);
  const [items, setItems] = useState<FileItem[]>([]);
  const [loading, setLoading] = useState(false);

  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [confirmHighRiskOpen, setConfirmHighRiskOpen] = useState(false);

  const loadLargeFiles = useCallback(async () => {
    setLoading(true);
    try {
      const largeCategory =
        filterPill === "video" || filterPill === "archive" || filterPill === "installer"
          ? filterPill
          : undefined;
      const riskLevel =
        filterPill === "risk_low"
          ? "low"
          : filterPill === "risk_high"
          ? "high"
          : undefined;
      const res = await api.diskLargeFiles({
        volume_id: volumeId || undefined,
        path_prefix: activeRoot || undefined,
        min_size_mb: minSizeMb,
        cold_days: filterPill === "cold180" ? 180 : 0,
        large_category: largeCategory,
        risk_level: riskLevel,
        limit: PAGE_SIZE,
        offset,
      });
      setItems(res.items || []);
      setTotal(res.total || 0);
      setTotalBytes(res.total_bytes || 0);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setLoading(false);
    }
  }, [volumeId, activeRoot, filterPill, minSizeMb, offset, onNotify]);

  useEffect(() => {
    loadLargeFiles();
  }, [loadLargeFiles, refreshSignal]);

  const selectedItems = useMemo(
    () => items.filter((it) => selectedIds.has(it.id)),
    [items, selectedIds]
  );

  const selectedBytes = useMemo(
    () => selectedItems.reduce((sum, it) => sum + (it.size_bytes || 0), 0),
    [selectedItems]
  );

  const selectedHighRiskItems = useMemo(
    () => selectedItems.filter((it) => it.delete_risk === "high"),
    [selectedItems]
  );

  const lowRiskOnPage = useMemo(
    () => items.filter((it) => it.delete_risk === "low"),
    [items]
  );

  const handleSelectLowRiskOnly = () => {
    if (lowRiskOnPage.length === 0) {
      onNotify(
        isZh ? "当前页没有低风险可清理文件" : "No low-risk items on this page"
      );
      return;
    }
    const next = new Set(lowRiskOnPage.map((it) => it.id));
    const bytes = lowRiskOnPage.reduce((s, it) => s + (it.size_bytes || 0), 0);
    setSelectedIds(next);
    setConfirmHighRiskOpen(false);
    onNotify(
      isZh
        ? `已一键勾选 ${next.size} 个低风险可清理文件（${formatBytes(bytes)}）`
        : `Selected ${next.size} low-risk item(s) (${formatBytes(bytes)})`
    );
  };

  const handleClickQuarantine = () => {
    if (selectedIds.size === 0) return;
    if (selectedHighRiskItems.length > 0) {
      setConfirmHighRiskOpen(true);
      return;
    }
    onQuarantine({ item_ids: Array.from(selectedIds) });
    setSelectedIds(new Set());
  };

  const handleConfirmHighRiskQuarantine = () => {
    setConfirmHighRiskOpen(false);
    onQuarantine({ item_ids: Array.from(selectedIds) });
    setSelectedIds(new Set());
  };

  const handleReveal = async (item: FileItem) => {
    try {
      await api.revealItem(item.id);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const pills: Array<{ id: LargeFilterPill; label: string }> = [
    { id: "all", label: isZh ? "全部大文件" : "All Large" },
    { id: "video", label: isZh ? "大视频" : "Videos" },
    { id: "archive", label: isZh ? "压缩包" : "Archives" },
    { id: "installer", label: isZh ? "安装包/镜像" : "Installers" },
    { id: "cold180", label: isZh ? "冷数据 ≥180天" : "Cold ≥180d" },
    { id: "risk_low", label: isZh ? "低风险可清理" : "Low Risk" },
    { id: "risk_high", label: isZh ? "高风险慎删" : "High Risk" },
  ];

  return (
    <div className="space-y-4">
      {/* Collapsible Directory Space Tree */}
      <section className="overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-2xs">
        <button
          type="button"
          onClick={() => setSpaceTreeOpen((v) => !v)}
          className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left transition hover:bg-slate-50/70"
        >
          <div className="flex min-w-0 items-center gap-2.5">
            {spaceTreeOpen ? (
              <ChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
            ) : (
              <ChevronRight className="h-4 w-4 shrink-0 text-slate-400" />
            )}
            <HardDrive className="h-4 w-4 shrink-0 text-blue-600" />
            <span className="text-sm font-semibold text-slate-900">
              {isZh ? "目录空间占用分布树" : "Directory Space Tree"}
            </span>
            {activeRoot && (
              <span className="hidden truncate rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[10.5px] text-slate-500 sm:inline">
                {activeRoot}
              </span>
            )}
          </div>
          <span className="shrink-0 text-[11px] font-medium text-blue-600">
            {spaceTreeOpen ? (isZh ? "收起" : "Collapse") : isZh ? "展开分析" : "Expand"}
          </span>
        </button>

        {spaceTreeOpen && (
          <div className="border-t border-slate-100 p-4">
            <DiskSpaceTree
              lang={lang}
              rootPath={activeRoot}
              volumeId={volumeId}
              refreshSignal={refreshSignal}
              onSelectForBranchC={onSelectForBranchC}
              onQuarantineDir={(dirPath) => onQuarantine({ dir_paths: [dirPath] })}
              onInspectFile={(item) => onInspectFile(item)}
              onPreviewFile={onPreviewFile}
              onNotify={onNotify}
            />
          </div>
        )}
      </section>

      {/* Main Large Files & Risk Assessment Table */}
      <section className="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-2xs">
        {/* Filter Pills Row */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {pills.map((pill) => {
              const active = filterPill === pill.id;
              return (
                <button
                  key={pill.id}
                  type="button"
                  onClick={() => {
                    setFilterPill(pill.id);
                    setOffset(0);
                    setSelectedIds(new Set());
                    setConfirmHighRiskOpen(false);
                  }}
                  className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                    active
                      ? pill.id === "risk_low"
                        ? "bg-emerald-600 text-white"
                        : pill.id === "risk_high"
                        ? "bg-rose-600 text-white"
                        : "bg-blue-600 text-white"
                      : "border border-slate-200/80 bg-slate-50 text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  }`}
                >
                  {pill.label}
                </button>
              );
            })}

            <select
              value={minSizeMb}
              onChange={(e) => {
                setMinSizeMb(Number(e.target.value));
                setOffset(0);
                setSelectedIds(new Set());
              }}
              className="ml-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
            >
              <option value={0}>{isZh ? "不限体积" : "Any size"}</option>
              <option value={50}>≥ 50 MB</option>
              <option value={100}>≥ 100 MB</option>
              <option value={500}>≥ 500 MB</option>
              <option value={1024}>≥ 1 GB</option>
              <option value={4096}>≥ 4 GB</option>
            </select>
          </div>

          <div className="flex items-center gap-2">
            <span className="tabular-nums text-[11px] text-slate-500">
              {total.toLocaleString()} {t(lang, "filesUnit")} · {formatBytes(totalBytes)}
            </span>
            <button
              type="button"
              disabled={loading}
              onClick={loadLargeFiles}
              className="rounded-lg border border-slate-200 bg-white p-1.5 text-slate-500 transition hover:bg-slate-50 disabled:opacity-50"
              title={isZh ? "刷新列表" : "Refresh"}
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
          </div>
        </div>

        {/* Safe Selection Action Bar */}
        <div className="my-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleSelectLowRiskOnly}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs font-medium text-emerald-700 transition hover:bg-emerald-100"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              {isZh ? "一键仅选低风险可清理" : "Select Low-Risk Only"}
              {lowRiskOnPage.length > 0 && (
                <span className="tabular-nums rounded-full bg-white px-1.5 py-0.2 text-[10px] font-semibold text-emerald-700">
                  {lowRiskOnPage.length}
                </span>
              )}
            </button>
            {selectedIds.size > 0 && (
              <button
                type="button"
                onClick={() => {
                  setSelectedIds(new Set());
                  setConfirmHighRiskOpen(false);
                }}
                className="text-xs text-slate-500 hover:text-slate-800"
              >
                {isZh ? "清空选择" : "Clear"}
              </button>
            )}
          </div>

          <div className="flex items-center gap-2">
            {selectedHighRiskItems.length > 0 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-rose-200 bg-rose-50 px-2.5 py-1 text-[11px] font-medium text-rose-700">
                <ShieldAlert className="h-3 w-3" />
                {isZh
                  ? `含 ${selectedHighRiskItems.length} 项高风险文件`
                  : `${selectedHighRiskItems.length} high-risk`}
              </span>
            )}
            <button
              type="button"
              disabled={quarantining || selectedIds.size === 0}
              onClick={handleClickQuarantine}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold text-white transition disabled:opacity-45 ${
                selectedHighRiskItems.length > 0
                  ? "bg-rose-600 hover:bg-rose-700"
                  : "bg-blue-600 hover:bg-blue-700"
              }`}
            >
              <Archive className="h-3.5 w-3.5" />
              {isZh ? "移入同盘安全隔离区" : "Quarantine Selected"}
              {selectedIds.size > 0 &&
                ` (${selectedIds.size} · ${formatBytes(selectedBytes)})`}
            </button>
          </div>
        </div>

        {/* High-Risk Explicit Warning Confirmation Banner */}
        {confirmHighRiskOpen && selectedHighRiskItems.length > 0 && (
          <div className="mb-3 rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-900">
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
              <div className="min-w-0 flex-1 space-y-2">
                <div className="font-semibold text-rose-900">
                  {isZh
                    ? `二次确认：选中的文件中包含 ${selectedHighRiskItems.length} 个高风险项（建议先预览或核验用途）`
                    : `Warning: Selection includes ${selectedHighRiskItems.length} high-risk file(s)`}
                </div>
                <ul className="space-y-1 text-[11px] text-rose-800">
                  {selectedHighRiskItems.slice(0, 5).map((it) => (
                    <li key={it.id} className="truncate font-mono">
                      • {it.original_name}
                      {it.delete_risk_reason ? ` — ${it.delete_risk_reason}` : ""}
                    </li>
                  ))}
                  {selectedHighRiskItems.length > 5 && (
                    <li className="text-rose-700">
                      {isZh
                        ? `…以及另外 ${selectedHighRiskItems.length - 5} 个高风险文件`
                        : `…and ${selectedHighRiskItems.length - 5} more`}
                    </li>
                  )}
                </ul>
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    onClick={handleConfirmHighRiskQuarantine}
                    className="rounded-lg bg-rose-600 px-3 py-1.5 text-[11px] font-semibold text-white hover:bg-rose-700"
                  >
                    {isZh ? "我已确认，仍移入隔离区（可撤销）" : "Confirm Quarantine"}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedIds((prev) => {
                        const next = new Set(prev);
                        for (const hi of selectedHighRiskItems) next.delete(hi.id);
                        return next;
                      });
                      setConfirmHighRiskOpen(false);
                    }}
                    className="rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-[11px] font-medium text-rose-700 hover:bg-rose-100"
                  >
                    {isZh ? "自动剔除高风险项" : "Exclude High-Risk"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmHighRiskOpen(false)}
                    className="px-2 py-1.5 text-[11px] font-medium text-slate-600 hover:text-slate-900"
                  >
                    {isZh ? "取消" : "Cancel"}
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Table */}
        <div className="max-h-[520px] overflow-auto rounded-xl border border-slate-200/80">
          {loading && items.length === 0 ? (
            <div className="py-14 text-center text-xs text-slate-400">
              {isZh ? "正在分析大文件、最后使用时间与删除风险..." : "Loading large files & risk levels..."}
            </div>
          ) : items.length === 0 ? (
            <div className="py-14 text-center text-xs text-slate-400">
              {isZh
                ? "当前筛选条件下暂无文件。可切换分类标签、放宽体积阈值，或先运行整盘分析。"
                : "No matching files. Adjust filters or run a Full-Disk Analysis."}
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 z-10 border-b border-slate-200/80 bg-slate-50 text-[11px] font-semibold text-slate-500">
                <tr>
                  <th className="w-9 px-3 py-2.5">
                    <input
                      type="checkbox"
                      checked={items.length > 0 && items.every((it) => selectedIds.has(it.id))}
                      onChange={(e) => {
                        if (e.target.checked) {
                          setSelectedIds(new Set(items.map((it) => it.id)));
                        } else {
                          setSelectedIds(new Set());
                          setConfirmHighRiskOpen(false);
                        }
                      }}
                      className="rounded border-slate-300 text-blue-600"
                    />
                  </th>
                  <th className="px-2 py-2.5">{isZh ? "文件名称 / 类型 / 路径" : "File / Category / Path"}</th>
                  <th className="w-24 px-2 py-2.5 text-right">{isZh ? "体积" : "Size"}</th>
                  <th className="w-40 px-2 py-2.5">{isZh ? "最后使用 / 修改" : "Last Used / Modified"}</th>
                  <th className="w-48 px-2 py-2.5">{isZh ? "删除风险评估" : "Delete Risk"}</th>
                  <th className="w-24 px-3 py-2.5 text-right">{isZh ? "操作" : "Actions"}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {items.map((item) => {
                  const checked = selectedIds.has(item.id);
                  const risk = riskBadgeStyle(item.delete_risk);
                  const lastUsedDate = formatLastUsed(item);
                  const modifiedDate = formatNsDate(item.mtime_ns);
                  const daysUnused = item.days_since_used;

                  return (
                    <tr
                      key={item.id}
                      className={`transition hover:bg-slate-50/80 ${checked ? "bg-blue-50/50" : ""}`}
                    >
                      <td className="px-3 py-2.5 align-top">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => {
                            setConfirmHighRiskOpen(false);
                            setSelectedIds((prev) => {
                              const next = new Set(prev);
                              if (next.has(item.id)) next.delete(item.id);
                              else next.add(item.id);
                              return next;
                            });
                          }}
                          className="mt-0.5 rounded border-slate-300 text-blue-600"
                        />
                      </td>

                      <td className="px-2 py-2.5 align-top">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => onInspectFile(item, items)}
                            className="max-w-[360px] truncate text-left font-medium text-slate-900 hover:text-blue-600"
                            title={item.original_name}
                          >
                            {item.original_name}
                          </button>
                          <span className="shrink-0 rounded-md bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                            {categoryBadgeLabel(item, lang)}
                          </span>
                        </div>
                        <div
                          className="mt-0.5 max-w-[440px] truncate font-mono text-[10.5px] text-slate-400"
                          title={item.current_path || item.source_path}
                        >
                          {item.current_path || item.source_path}
                        </div>
                      </td>

                      <td className="tabular-nums whitespace-nowrap px-2 py-2.5 text-right align-top font-mono font-semibold text-slate-900">
                        {formatBytes(item.size_bytes)}
                      </td>

                      <td className="tabular-nums whitespace-nowrap px-2 py-2.5 align-top text-[11px]">
                        <div className="flex items-center gap-1.5 text-slate-700">
                          <Clock className="h-3 w-3 shrink-0 text-slate-400" />
                          <span>{lastUsedDate}</span>
                          {typeof daysUnused === "number" && Number.isFinite(daysUnused) && (
                            <span
                              className={`rounded px-1 py-0.2 text-[10px] font-medium ${
                                daysUnused >= 180
                                  ? "bg-amber-50 text-amber-700"
                                  : "bg-slate-100 text-slate-500"
                              }`}
                            >
                              {isZh ? `${daysUnused}天前` : `${daysUnused}d`}
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 pl-4.5 text-[10.5px] text-slate-400">
                          {isZh ? "修改: " : "Mod: "}
                          {modifiedDate}
                        </div>
                      </td>

                      <td className="px-2 py-2.5 align-top">
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-semibold ${risk.cls}`}
                        >
                          {item.delete_risk === "low" ? (
                            <ShieldCheck className="h-3 w-3" />
                          ) : item.delete_risk === "high" ? (
                            <ShieldAlert className="h-3 w-3" />
                          ) : (
                            <AlertTriangle className="h-3 w-3" />
                          )}
                          {item.delete_risk_label || (isZh ? risk.labelZh : risk.labelEn)}
                        </span>
                        {item.delete_risk_reason && (
                          <div className="mt-1 line-clamp-2 text-[10.5px] leading-snug text-slate-500">
                            {item.delete_risk_reason}
                          </div>
                        )}
                      </td>

                      <td className="whitespace-nowrap px-3 py-2.5 text-right align-top">
                        <div className="inline-flex items-center gap-1">
                          <button
                            type="button"
                            onClick={() => onPreviewFile(item, items)}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 transition hover:border-blue-200 hover:bg-blue-50 hover:text-blue-600"
                            title={isZh ? "内置预览" : "Preview"}
                          >
                            <Eye className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => handleReveal(item)}
                            className="inline-flex items-center rounded-lg border border-slate-200 bg-white p-1 text-slate-500 transition hover:border-slate-300 hover:bg-slate-100 hover:text-slate-800"
                            title={isZh ? "在资源管理器中定位" : "Reveal in folder"}
                          >
                            <FolderOpen className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>

        {/* Pagination */}
        {total > PAGE_SIZE && (
          <div className="mt-3 flex items-center justify-end gap-2 text-xs">
            <button
              type="button"
              disabled={offset === 0}
              onClick={() => {
                setOffset((o) => Math.max(0, o - PAGE_SIZE));
                setSelectedIds(new Set());
              }}
              className="rounded-lg border border-slate-200 px-2.5 py-1 text-slate-600 hover:bg-slate-50 disabled:opacity-40"
            >
              {t(lang, "prevPage")}
            </button>
            <span className="tabular-nums text-slate-500">
              {offset + 1} - {Math.min(total, offset + PAGE_SIZE)} / {total}
            </span>
            <button
              type="button"
              disabled={offset + PAGE_SIZE >= total}
              onClick={() => {
                setOffset((o) => o + PAGE_SIZE);
                setSelectedIds(new Set());
              }}
              className="rounded-lg border border-slate-200 px-2.5 py-1 text-slate-600 hover:bg-slate-50 disabled:opacity-40"
            >
              {t(lang, "nextPage")}
            </button>
          </div>
        )}
      </section>
    </div>
  );
}
