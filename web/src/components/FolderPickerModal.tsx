import { useEffect, useState } from "react";
import { ArrowUp, Folder, HardDrive, Home, X } from "lucide-react";
import { api } from "../api";
import { t } from "../i18n";
import type { Language } from "../types";

interface FolderPickerModalProps {
  open: boolean;
  initialPath?: string;
  lang: Language;
  onClose: () => void;
  onSelect: (path: string) => void;
}

export function FolderPickerModal({
  open,
  initialPath = "",
  lang,
  onClose,
  onSelect,
}: FolderPickerModalProps) {
  const [current, setCurrent] = useState("");
  const [parent, setParent] = useState("");
  const [shortcuts, setShortcuts] = useState<Array<{ name: string; path: string }>>([]);
  const [dirs, setDirs] = useState<Array<{ name: string; path: string }>>([]);
  const [manual, setManual] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = async (path: string) => {
    setLoading(true);
    setError("");
    try {
      const res = await api.listDirs(path);
      setCurrent(res.current);
      setParent(res.parent);
      setShortcuts(res.shortcuts);
      setDirs(res.dirs);
      setManual(res.current);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      if (path) {
        try {
          const root = await api.listDirs("");
          setCurrent(root.current);
          setParent(root.parent);
          setShortcuts(root.shortcuts);
          setDirs(root.dirs);
        } catch {
          // ignore
        }
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      load(initialPath || "");
    }
  }, [open, initialPath]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4 backdrop-blur-[1px]">
      <div className="flex max-h-[82vh] w-full max-w-xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
          <h3 className="text-sm font-semibold text-slate-900">{t(lang, "pickerTitle")}</h3>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex items-center gap-2 border-b border-slate-100 bg-slate-50 px-4 py-2">
          <button
            type="button"
            onClick={() => load("")}
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
            title={t(lang, "drivesRoot")}
          >
            <Home className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            disabled={!current}
            onClick={() => load(parent)}
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
          >
            <ArrowUp className="h-3.5 w-3.5" />
            {t(lang, "upOneLevel")}
          </button>
          <form
            className="flex flex-1 gap-1.5"
            onSubmit={(e) => {
              e.preventDefault();
              load(manual);
            }}
          >
            <input
              value={manual}
              onChange={(e) => setManual(e.target.value)}
              placeholder={t(lang, "drivesRoot")}
              className="flex-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
            />
          </form>
        </div>

        {error && (
          <div className="border-b border-rose-100 bg-rose-50 px-4 py-2 text-xs text-rose-700">
            {error}
          </div>
        )}

        <div className="flex-1 overflow-y-auto p-3">
          {shortcuts.length > 0 && (
            <div className="mb-3">
              <div className="mb-1.5 px-1 text-[11px] font-medium uppercase tracking-wide text-slate-400">
                {lang === "zh-CN" ? "常用文件夹" : "Quick Access"}
              </div>
              <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
                {shortcuts.map((s) => (
                  <button
                    key={s.path}
                    type="button"
                    onClick={() => load(s.path)}
                    className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-left text-xs font-medium text-slate-700 hover:border-blue-300 hover:bg-blue-50/60"
                  >
                    <Folder className="h-4 w-4 shrink-0 text-blue-600" />
                    <span className="truncate">{s.name}</span>
                  </button>
                ))}
              </div>
            </div>
          )}

          {loading ? (
            <div className="py-12 text-center text-xs text-slate-400">Loading...</div>
          ) : dirs.length === 0 ? (
            <div className="py-12 text-center text-xs text-slate-400">
              {lang === "zh-CN" ? "此目录下没有子文件夹" : "No subfolders here"}
            </div>
          ) : (
            <div className="space-y-0.5">
              {dirs.map((d) => (
                <button
                  key={d.path}
                  type="button"
                  onClick={() => load(d.path)}
                  className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs text-slate-800 hover:bg-slate-100"
                >
                  {current ? (
                    <Folder className="h-4 w-4 shrink-0 text-amber-500" />
                  ) : (
                    <HardDrive className="h-4 w-4 shrink-0 text-slate-500" />
                  )}
                  <span className="truncate font-medium">{d.name}</span>
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-4 py-3">
          <div className="min-w-0 flex-1 truncate pr-3 text-xs text-slate-500">
            {current || t(lang, "drivesRoot")}
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              {t(lang, "cancel")}
            </button>
            <button
              type="button"
              disabled={!current}
              onClick={() => {
                if (current) {
                  onSelect(current);
                  onClose();
                }
              }}
              className="rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-40"
            >
              {t(lang, "selectCurrent")}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
