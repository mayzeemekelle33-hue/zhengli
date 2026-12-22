import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Archive,
  ArrowUp,
  ChevronRight,
  Eye,
  File as FileIcon,
  Folder,
  FolderInput,
  FolderOpen,
  HardDrive,
  RefreshCw,
} from "lucide-react";
import { api, formatBytes, formatShortDate } from "../api";
import { KIND_LABELS, t } from "../i18n";
import type { DirSpaceNode, FileItem, Language } from "../types";

export interface DiskSpaceTreeProps {
  lang: Language;
  rootPath: string;
  volumeId?: string;
  refreshSignal?: number;
  onSelectForBranchC: (dirPath: string) => void;
  onQuarantineDir: (dirPath: string) => void;
  onInspectFile?: (item: FileItem) => void;
  onPreviewFile?: (item: FileItem, list?: FileItem[]) => void;
  onNotify?: (msg: string, tone?: "ok" | "err") => void;
}

function normalizeWinPath(p: string): string {
  const cleaned = p.trim().replace(/\//g, "\\");
  if (/^[A-Za-z]:\\?$/.test(cleaned)) {
    return `${cleaned[0].toUpperCase()}:\\`;
  }
  return cleaned.replace(/\\+$/, "");
}

function isSamePath(a: string, b: string): boolean {
  if (!a || !b) return false;
  return normalizeWinPath(a).toLowerCase() === normalizeWinPath(b).toLowerCase();
}

function parentOfPath(p: string): string {
  const norm = normalizeWinPath(p);
  if (/^[A-Za-z]:\\$/.test(norm)) return "";
  const idx = norm.lastIndexOf("\\");
  if (idx <= 0) return "";
  const head = norm.slice(0, idx);
  if (/^[A-Za-z]:$/.test(head)) return `${head}\\`;
  return head;
}

function buildBreadcrumbs(rootPath: string, currentPath: string): Array<{ label: string; path: string }> {
  const cur = normalizeWinPath(currentPath);
  if (!cur) return [];
  const root = normalizeWinPath(rootPath);
  if (!root || !cur.toLowerCase().startsWith(root.toLowerCase())) {
    const parts = cur.split("\\").filter(Boolean);
    const out: Array<{ label: string; path: string }> = [];
    let acc = "";
    for (let i = 0; i < parts.length; i++) {
      if (i === 0 && /^[A-Za-z]:$/.test(parts[i])) {
        acc = `${parts[i]}\\`;
        out.push({ label: acc, path: acc });
      } else {
        acc = acc.endsWith("\\") ? `${acc}${parts[i]}` : `${acc}\\${parts[i]}`;
        out.push({ label: parts[i], path: acc });
      }
    }
    return out;
  }
  const out: Array<{ label: string; path: string }> = [{ label: root, path: root }];
  const rest = cur.slice(root.length).replace(/^\\+/, "");
  if (!rest) return out;
  let acc = root;
  for (const seg of rest.split("\\").filter(Boolean)) {
    acc = acc.endsWith("\\") ? `${acc}${seg}` : `${acc}\\${seg}`;
    out.push({ label: seg, path: acc });
  }
  return out;
}

function barTone(idx: number): string {
  if (idx === 0) return "bg-blue-600";
  if (idx === 1) return "bg-blue-500";
  if (idx === 2) return "bg-blue-400";
  return "bg-slate-400";
}

export function DiskSpaceTree({
  lang,
  rootPath,
  volumeId,
  refreshSignal,
  onSelectForBranchC,
  onQuarantineDir,
  onInspectFile,
  onPreviewFile,
  onNotify,
}: DiskSpaceTreeProps) {
  const isZh = lang === "zh-CN";
  const [currentDir, setCurrentDir] = useState(rootPath || "");
  const [loading, setLoading] = useState(false);
  const [effectiveParent, setEffectiveParent] = useState("");
  const [rootTotalBytes, setRootTotalBytes] = useState(0);
  const [children, setChildren] = useState<DirSpaceNode[]>([]);
  const [directFiles, setDirectFiles] = useState<FileItem[]>([]);

  useEffect(() => {
    setCurrentDir(rootPath || "");
  }, [rootPath, volumeId]);

  const loadTree = useCallback(
    async (targetDir: string) => {
      setLoading(true);
      try {
        const res = await api.diskSpaceTree({
          parent_dir: targetDir || undefined,
          root_path: rootPath || undefined,
          volume_id: volumeId || undefined,
          limit: 50,
        });
        setEffectiveParent(res.parent_dir || targetDir || rootPath || "");
        setRootTotalBytes(res.root_total_bytes || 0);
        setChildren(res.children || []);
        setDirectFiles(res.direct_top_files || []);
      } catch (err) {
        onNotify?.(err instanceof Error ? err.message : String(err), "err");
      } finally {
        setLoading(false);
      }
    },
    [rootPath, volumeId, onNotify]
  );

  useEffect(() => {
    loadTree(currentDir);
  }, [currentDir, refreshSignal, loadTree]);

  const breadcrumbs = useMemo(
    () => buildBreadcrumbs(rootPath, effectiveParent || currentDir),
    [rootPath, effectiveParent, currentDir]
  );

  const canGoUp = useMemo(() => {
    const cur = effectiveParent || currentDir;
    if (!cur) return false;
    if (rootPath && isSamePath(cur, rootPath)) return false;
    const p = parentOfPath(cur);
    if (!p) return false;
    if (rootPath) {
      const rootNorm = normalizeWinPath(rootPath).toLowerCase();
      return p.toLowerCase().startsWith(rootNorm) || isSamePath(p, rootPath);
    }
    return true;
  }, [effectiveParent, currentDir, rootPath]);

  const maxChildBytes = useMemo(
    () => children.reduce((m, c) => Math.max(m, c.total_bytes || 0), 0),
    [children]
  );

  const handleGoUp = () => {
    const p = parentOfPath(effectiveParent || currentDir);
    if (p) setCurrentDir(p);
  };

  return (
    <div className="space-y-3">
      {/* Toolbar & Breadcrumbs */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1 rounded-xl border border-slate-200/80 bg-slate-50 px-3 py-1.5 text-[11px]">
          <HardDrive className="mr-1 h-3.5 w-3.5 shrink-0 text-blue-600" />
          {breadcrumbs.length > 0 ? (
            breadcrumbs.map((bc, idx) => {
              const isLast = idx === breadcrumbs.length - 1;
              return (
                <span key={bc.path} className="inline-flex items-center gap-1">
                  {idx > 0 && <ChevronRight className="h-3 w-3 text-slate-300" />}
                  <button
                    type="button"
                    disabled={isLast}
                    onClick={() => setCurrentDir(bc.path)}
                    className={`max-w-[200px] truncate rounded px-1 py-0.5 font-mono transition ${
                      isLast
                        ? "font-semibold text-slate-900"
                        : "text-blue-600 hover:bg-blue-50"
                    }`}
                    title={bc.path}
                  >
                    {bc.label}
                  </button>
                </span>
              );
            })
          ) : (
            <span className="text-slate-500">{isZh ? "根目录" : "Root"}</span>
          )}
          {rootTotalBytes > 0 && (
            <span className="tabular-nums ml-auto rounded-full bg-white px-2 py-0.5 font-mono text-[10.5px] font-semibold text-slate-700 ring-1 ring-slate-200/80">
              {formatBytes(rootTotalBytes)}
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {canGoUp && (
            <button
              type="button"
              onClick={handleGoUp}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-slate-700 transition hover:bg-slate-50"
            >
              <ArrowUp className="h-3.5 w-3.5" />
              {t(lang, "v8ParentDir")}
            </button>
          )}
          <button
            type="button"
            disabled={loading}
            onClick={() => loadTree(currentDir)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-slate-600 transition hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />
            {isZh ? "刷新" : "Refresh"}
          </button>
        </div>
      </div>

      {/* Subdirectory Proportional Bars */}
      {loading && children.length === 0 && directFiles.length === 0 ? (
        <div className="py-8 text-center text-xs text-slate-400">
          {isZh ? "正在统计目录体积分布..." : "Loading directory space tree..."}
        </div>
      ) : children.length === 0 && directFiles.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-200 py-8 text-center text-xs text-slate-400">
          {isZh
            ? "当前目录暂无子目录体积统计。请先启动整盘分析并等待 Pass 1 空间普查完成。"
            : "No space stats yet. Start a Full-Disk Analysis and wait for Pass 1."}
        </div>
      ) : (
        <div className="space-y-1.5">
          {children.map((node, idx) => {
            const barWidth =
              maxChildBytes > 0 ? Math.max(2, Math.round((node.total_bytes / maxChildBytes) * 100)) : 2;
            const pctVal =
              Number.isFinite(node.percent) && node.percent > 0
                ? node.percent
                : rootTotalBytes > 0
                ? (node.total_bytes / rootTotalBytes) * 100
                : 0;

            return (
              <div
                key={node.dir_path}
                className="group rounded-xl border border-slate-200/70 bg-slate-50/40 px-3 py-2 transition hover:border-blue-200 hover:bg-blue-50/20"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <button
                    type="button"
                    onClick={() => setCurrentDir(node.dir_path)}
                    className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    title={node.dir_path}
                  >
                    <Folder className="h-4 w-4 shrink-0 text-blue-500/80" />
                    <span className="truncate text-xs font-medium text-slate-900 group-hover:text-blue-600">
                      {node.name || node.dir_path}
                    </span>
                    <span className="tabular-nums shrink-0 rounded-full bg-white px-2 py-0.5 text-[10px] font-medium text-slate-500 ring-1 ring-slate-200/80">
                      {node.file_count.toLocaleString()} {t(lang, "filesUnit")}
                    </span>
                  </button>

                  <div className="flex shrink-0 items-center gap-2.5">
                    <span className="tabular-nums font-mono text-xs font-semibold text-slate-900">
                      {formatBytes(node.total_bytes)}
                    </span>
                    <span className="tabular-nums w-11 text-right font-mono text-[10.5px] text-slate-500">
                      {pctVal.toFixed(1)}%
                    </span>

                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => setCurrentDir(node.dir_path)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[10.5px] font-medium text-slate-700 transition hover:border-blue-200 hover:text-blue-600"
                      >
                        <FolderOpen className="h-3 w-3" />
                        {isZh ? "进入" : "Open"}
                      </button>
                      <button
                        type="button"
                        onClick={() => onSelectForBranchC(node.dir_path)}
                        className="inline-flex items-center gap-1 rounded-lg border border-blue-200 bg-blue-50 px-2 py-1 text-[10.5px] font-medium text-blue-700 transition hover:bg-blue-100"
                      >
                        <FolderInput className="h-3 w-3" />
                        {isZh ? "去整理" : "Organize"}
                      </button>
                      <button
                        type="button"
                        onClick={() => onQuarantineDir(node.dir_path)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[10.5px] font-medium text-slate-500 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
                        title={t(lang, "v8QuarantineDir")}
                      >
                        <Archive className="h-3 w-3" />
                        {isZh ? "隔离" : "Isolate"}
                      </button>
                    </div>
                  </div>
                </div>

                {/* Calm Blue/Slate Proportional Bar */}
                <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-200/70">
                  <div
                    className={`h-full rounded-full transition-all duration-300 ${barTone(idx)}`}
                    style={{ width: `${barWidth}%` }}
                  />
                </div>
              </div>
            );
          })}

          {/* Direct Top Files inside current directory */}
          {directFiles.length > 0 && (
            <div className="mt-3 border-t border-slate-100 pt-3">
              <div className="mb-1.5 text-[11px] font-medium text-slate-500">
                {t(lang, "v8DirectTopFiles")} ({directFiles.length})
              </div>
              <div className="divide-y divide-slate-100 rounded-xl border border-slate-200/80 bg-white">
                {directFiles.map((file) => (
                  <div
                    key={file.id}
                    className="flex items-center justify-between gap-3 px-3 py-2 text-xs transition hover:bg-slate-50"
                  >
                    <button
                      type="button"
                      onClick={() => onInspectFile?.(file)}
                      className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    >
                      <FileIcon className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span
                        className="truncate font-medium text-slate-800 hover:text-blue-600"
                        title={file.source_path}
                      >
                        {file.original_name}
                      </span>
                      <span className="shrink-0 rounded-md bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                        {file.large_category_label || KIND_LABELS[file.media_kind]?.[lang] || file.media_kind}
                      </span>
                    </button>
                    <div className="flex shrink-0 items-center gap-2.5">
                      <span className="tabular-nums hidden font-mono text-[10.5px] text-slate-400 sm:inline">
                        {formatShortDate(file.updated_at)}
                      </span>
                      <span className="tabular-nums font-mono text-[11px] font-semibold text-slate-900">
                        {formatBytes(file.size_bytes)}
                      </span>
                      <button
                        type="button"
                        onClick={() => (onPreviewFile ? onPreviewFile(file, directFiles) : onInspectFile?.(file))}
                        className="rounded-lg border border-slate-200 bg-white p-1 text-slate-500 transition hover:border-blue-200 hover:bg-blue-50 hover:text-blue-600"
                        title={isZh ? "内置预览" : "Preview"}
                      >
                        <Eye className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
