import { useCallback, useEffect, useRef, useState } from "react";
import {
  Bot,
  CopyCheck,
  FolderCheck,
  FolderSearch,
  HardDrive,
  History,
  Languages,
  LayoutGrid,
  Radio,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Tags,
} from "lucide-react";
import { api } from "./api";
import { GlobalScanBar } from "./components/GlobalScanBar";
import { QuickSearchModal } from "./components/QuickSearchModal";
import { t, type I18nKey } from "./i18n";
import { DashboardPage } from "./pages/DashboardPage";
import { DuplicatesPage } from "./pages/DuplicatesPage";
import { HistoryPage } from "./pages/HistoryPage";
import { LibraryPage } from "./pages/LibraryPage";
import { ReviewPage } from "./pages/ReviewPage";
import { SettingsPage } from "./pages/SettingsPage";
import { TaxonomyRulesPage } from "./pages/TaxonomyRulesPage";
import { VolumesPage } from "./pages/VolumesPage";
import { WatcherPage } from "./pages/WatcherPage";
import { WorkbenchPage } from "./pages/WorkbenchPage";
import { WorkspacePage } from "./pages/WorkspacePage";
import type {
  AIHealth,
  AppSettings,
  Language,
  ScanJob,
  StatsData,
  TaxonomyConfig,
} from "./types";

type TabId =
  | "workbench"
  | "workspace"
  | "volumes"
  | "library"
  | "dashboard"
  | "review"
  | "taxonomy"
  | "duplicates"
  | "watcher"
  | "history"
  | "settings";

export default function App() {
  const [tab, setTab] = useState<TabId>("workbench");
  const [pendingLibraryVolumeId, setPendingLibraryVolumeId] = useState<string | undefined>(undefined);
  const [pendingWorkbenchPath, setPendingWorkbenchPath] = useState<string | undefined>(undefined);
  const [pendingWorkspacePath, setPendingWorkspacePath] = useState<string | undefined>(undefined);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [taxonomy, setTaxonomy] = useState<TaxonomyConfig | null>(null);
  const [stats, setStats] = useState<StatsData | null>(null);
  const [jobs, setJobs] = useState<ScanJob[]>([]);
  const [aiHealth, setAiHealth] = useState<AIHealth | null>(null);
  const [refreshSignal, setRefreshSignal] = useState(0);
  const [quickSearchOpen, setQuickSearchOpen] = useState(false);
  const [toast, setToast] = useState<{ msg: string; tone: "ok" | "err" } | null>(null);
  const toastTimer = useRef<number | null>(null);

  // Global Ctrl+K / Cmd+K quick semantic search modal shortcut
  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        setQuickSearchOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const lang: Language = settings?.ui_language || "zh-CN";

  const notify = useCallback((msg: string, tone: "ok" | "err" = "ok") => {
    setToast({ msg, tone });
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(null), 3600);
  }, []);

  const refreshSummary = useCallback(async () => {
    try {
      const [st, jb] = await Promise.all([api.stats(), api.listJobs()]);
      setStats(st);
      setJobs(jb);
    } catch {
      // ignore transient reload errors
    }
  }, []);

  useEffect(() => {
    (async () => {
      try {
        const [s, tx, st, jb] = await Promise.all([
          api.getSettings(),
          api.getTaxonomy(),
          api.stats(),
          api.listJobs(),
        ]);
        setSettings(s);
        setTaxonomy(tx);
        setStats(st);
        setJobs(jb);
        document.documentElement.lang = s.ui_language;
        api.checkAi().then(setAiHealth).catch(() => {});
      } catch (err) {
        notify(err instanceof Error ? err.message : String(err), "err");
      }
    })();
  }, [notify]);

  // Real-time SSE updates from backend coordinator & folder watcher
  useEffect(() => {
    const es = new EventSource("/api/events");
    let debounceId: number | null = null;
    const bump = () => {
      if (debounceId) window.clearTimeout(debounceId);
      debounceId = window.setTimeout(() => {
        refreshSummary();
        setRefreshSignal((n) => n + 1);
      }, 250);
    };

    es.addEventListener("job_updated", (ev) => {
      try {
        const payload = JSON.parse((ev as MessageEvent).data);
        const updatedJob = payload.data as ScanJob;
        setJobs((prev) => {
          const idx = prev.findIndex((j) => j.id === updatedJob.id);
          if (idx === -1) return [updatedJob, ...prev];
          const copy = [...prev];
          copy[idx] = updatedJob;
          return copy;
        });
        if (updatedJob.status === "completed" || updatedJob.status === "failed") {
          bump();
        }
      } catch {
        bump();
      }
    });

    es.addEventListener("job_phase_updated", (ev) => {
      try {
        const payload = JSON.parse((ev as MessageEvent).data);
        const updatedJob = payload.data as ScanJob;
        setJobs((prev) => {
          const idx = prev.findIndex((j) => j.id === updatedJob.id);
          if (idx === -1) return [updatedJob, ...prev];
          const copy = [...prev];
          copy[idx] = updatedJob;
          return copy;
        });
        const phase = updatedJob.phase || "";
        if (
          phase === "pass1_done" ||
          phase === "pass2_done" ||
          phase === "completed" ||
          phase === "failed" ||
          updatedJob.status === "completed" ||
          updatedJob.status === "failed"
        ) {
          bump();
        }
      } catch {
        bump();
      }
    });

    for (const evt of [
      "item_classified",
      "rules_applied",
      "batch_executed",
      "batch_undone",
      "transaction_undone",
      "watcher_auto_moved",
      "watcher_staged",
      "watcher_status",
    ]) {
      es.addEventListener(evt, bump);
    }

    es.addEventListener("strata_auto_stopped", () => {
      api.checkAi().then(setAiHealth).catch(() => {});
      notify(
        lang === "zh-CN"
          ? "Strata 模型空闲超时，已自动停止并释放显存/内存"
          : "Strata model reached idle timeout and was automatically stopped to free VRAM/RAM"
      );
    });

    return () => {
      if (debounceId) window.clearTimeout(debounceId);
      es.close();
    };
  }, [refreshSummary, lang, notify]);

  const toggleLanguage = async () => {
    if (!settings) return;
    const nextLang: Language = settings.ui_language === "zh-CN" ? "en" : "zh-CN";
    try {
      const saved = await api.saveSettings({ ...settings, ui_language: nextLang });
      setSettings(saved);
      document.documentElement.lang = saved.ui_language;
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleNavigate = useCallback(
    (next: string, opts?: { volumeId?: string; path?: string }) => {
      if (next === "library" && opts?.volumeId) {
        setPendingLibraryVolumeId(opts.volumeId);
      }
      if (next === "workbench" && opts?.path) {
        setPendingWorkbenchPath(opts.path);
      }
      if (next === "workspace" && opts?.path) {
        setPendingWorkspacePath(opts.path);
      }
      setTab(next as TabId);
    },
    []
  );

  const navGroups: Array<{
    groupKey: I18nKey;
    items: Array<{
      id: TabId;
      labelKey: I18nKey;
      icon: React.ReactNode;
      badge?: number;
    }>;
  }> = [
    {
      groupKey: "navGroupMain",
      items: [
        {
          id: "workbench",
          labelKey: "navWorkbench",
          icon: <Sparkles className="h-4 w-4" />,
        },
        {
          id: "workspace",
          labelKey: "navWorkspace",
          icon: <Bot className="h-4 w-4" />,
        },
      ],
    },
    {
      groupKey: "navGroupDisks",
      items: [
        {
          id: "volumes",
          labelKey: "navVolumes",
          icon: <HardDrive className="h-4 w-4" />,
        },
        {
          id: "library",
          labelKey: "navLibrary",
          icon: <LayoutGrid className="h-4 w-4" />,
        },
      ],
    },
    {
      groupKey: "navGroupAdvanced",
      items: [
        {
          id: "dashboard",
          labelKey: "navDashboard",
          icon: <FolderSearch className="h-4 w-4" />,
        },
        {
          id: "review",
          labelKey: "navReview",
          icon: <FolderCheck className="h-4 w-4" />,
          badge: (stats?.needs_review || 0) + (stats?.approved || 0),
        },
        {
          id: "taxonomy",
          labelKey: "navTaxonomy",
          icon: <Tags className="h-4 w-4" />,
          badge: stats?.pending_proposals || 0,
        },
        {
          id: "duplicates",
          labelKey: "navDuplicates",
          icon: <CopyCheck className="h-4 w-4" />,
          badge: stats?.exact_duplicate_extras || 0,
        },
        {
          id: "watcher",
          labelKey: "navWatcher",
          icon: <Radio className="h-4 w-4" />,
          badge: stats?.active_watches || 0,
        },
      ],
    },
    {
      groupKey: "navGroupSystem",
      items: [
        { id: "history", labelKey: "navHistory", icon: <History className="h-4 w-4" /> },
        { id: "settings", labelKey: "navSettings", icon: <Settings className="h-4 w-4" /> },
      ],
    },
  ];

  const watcherStatus = stats?.watcher || { running: false, active_watch_ids: [], pending_count: 0 };

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-[#F8FAFC] text-slate-900">
      {/* Sidebar */}
      <aside className="flex w-60 shrink-0 flex-col border-r border-slate-200/80 bg-white">
        <div className="border-b border-slate-100 px-4 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-blue-600 text-sm font-bold text-white shadow-xs">
              整
            </div>
            <div>
              <div className="text-sm font-bold tracking-tight text-slate-900">
                {t(lang, "appName")}{" "}
                <span className="font-normal text-slate-400">
                  {lang === "zh-CN" ? "Zhengli" : "整理"}
                </span>
              </div>
              <div className="text-[11px] text-slate-400">{t(lang, "appSub")}</div>
            </div>
          </div>
          <div className="mt-3 inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">
            <ShieldCheck className="h-3 w-3" />
            {t(lang, "offlineBadge")}
          </div>
        </div>

        <nav className="flex-1 space-y-3.5 overflow-y-auto px-2.5 py-3">
          <button
            type="button"
            onClick={() => setQuickSearchOpen(true)}
            className="flex w-full items-center justify-between rounded-lg border border-slate-200 bg-slate-50/90 px-2.5 py-1.5 text-[11px] font-medium text-slate-600 transition hover:border-blue-300 hover:bg-blue-50/60 hover:text-blue-700"
          >
            <span className="flex items-center gap-2">
              <Search className="h-3.5 w-3.5" />
              {t(lang, "v9QuickSearchBtn")}
            </span>
            <kbd className="rounded border border-slate-200 bg-white px-1 py-0.5 font-mono text-[9.5px] text-slate-400">
              Ctrl K
            </kbd>
          </button>
          {navGroups.map((group) => (
            <div key={group.groupKey} className="space-y-0.5">
              <div className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                {t(lang, group.groupKey)}
              </div>
              {group.items.map((item) => {
                const active = tab === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setTab(item.id)}
                    className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-xs font-medium transition ${
                      active
                        ? "bg-blue-50 text-blue-700"
                        : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                    }`}
                  >
                    <span className="flex items-center gap-2.5">
                      {item.icon}
                      {t(lang, item.labelKey)}
                    </span>
                    {item.badge !== undefined && item.badge > 0 && (
                      <span
                        className={`tabular-nums rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${
                          active ? "bg-blue-600 text-white" : "bg-slate-100 text-slate-600"
                        }`}
                      >
                        {item.badge > 999 ? "999+" : item.badge}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="space-y-2 border-t border-slate-100 p-3 text-[11px]">
          <button
            type="button"
            onClick={() => setTab("settings")}
            className="flex w-full items-center justify-between rounded-lg bg-slate-50 px-2.5 py-1.5 hover:bg-slate-100"
          >
            <span className="flex items-center gap-1.5 text-slate-600">
              <span
                className={`h-2 w-2 rounded-full ${
                  aiHealth?.reachable
                    ? aiHealth.active_model_installed
                      ? "bg-emerald-500"
                      : "bg-amber-500"
                    : "bg-slate-400"
                }`}
              />
              {aiHealth?.reachable
                ? aiHealth.active_model_installed
                  ? t(lang, "aiOnline")
                  : t(lang, "aiModelMissing")
                : t(lang, "aiOffline")}
            </span>
            <span className="max-w-[92px] truncate font-mono text-[10px] text-slate-400">
              {settings?.ai_model || ""}
            </span>
          </button>

          <button
            type="button"
            onClick={() => setTab("watcher")}
            className="flex w-full items-center justify-between rounded-lg bg-slate-50 px-2.5 py-1.5 hover:bg-slate-100"
          >
            <span className="flex items-center gap-1.5 text-slate-600">
              <span
                className={`h-2 w-2 rounded-full ${
                  watcherStatus.running ? "bg-emerald-500 animate-pulse" : "bg-slate-300"
                }`}
              />
              {watcherStatus.running ? t(lang, "watcherOn") : t(lang, "watcherOff")}
            </span>
          </button>

          <button
            type="button"
            onClick={toggleLanguage}
            className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
          >
            <Languages className="h-3.5 w-3.5" />
            {lang === "zh-CN" ? "Switch to English" : "切换为 简体中文"}
          </button>
        </div>
      </aside>

      {/* Main Column with Persistent Global Scan Bar */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <GlobalScanBar
          lang={lang}
          jobs={jobs}
          onRefresh={refreshSummary}
          onViewAnalysis={() => setTab("workbench")}
          onNotify={notify}
        />

        {/* Main Content */}
        <main className="flex-1 overflow-y-auto bg-[#F8FAFC] p-5 sm:p-6">
          <div className="mx-auto flex h-full max-w-[1400px] flex-col">
            {/* Keep-Alive: Workbench & Workspace remain continuously mounted */}
            <div className={tab === "workbench" ? "flex h-full flex-col" : "hidden"}>
              <WorkbenchPage
                lang={lang}
                taxonomy={taxonomy}
                settings={settings}
                jobs={jobs}
                aiHealth={aiHealth}
                refreshSignal={refreshSignal}
                initialPath={pendingWorkbenchPath}
                onConsumeInitialPath={() => setPendingWorkbenchPath(undefined)}
                onAiChecked={setAiHealth}
                onRefresh={refreshSummary}
                onNavigate={handleNavigate}
                onNotify={notify}
              />
            </div>
            <div className={tab === "workspace" ? "flex h-full flex-col" : "hidden"}>
              <WorkspacePage
                lang={lang}
                taxonomy={taxonomy}
                settings={settings}
                aiHealth={aiHealth}
                refreshSignal={refreshSignal}
                initialScopePath={pendingWorkspacePath}
                onConsumeInitialScopePath={() => setPendingWorkspacePath(undefined)}
                onAiChecked={setAiHealth}
                onSettingsSaved={setSettings}
                onRefresh={refreshSummary}
                onNavigate={(next) => handleNavigate(next)}
                onNotify={notify}
              />
            </div>
          {tab === "volumes" && (
            <VolumesPage
              lang={lang}
              refreshSignal={refreshSignal}
              onBrowseVolume={(volId) => handleNavigate("library", { volumeId: volId })}
              onOpenWorkbench={(mountPath) => handleNavigate("workbench", { path: mountPath })}
              onGlobalRefresh={refreshSummary}
              onNotify={notify}
            />
          )}
          {tab === "dashboard" && (
            <DashboardPage
              lang={lang}
              stats={stats}
              jobs={jobs}
              taxonomy={taxonomy}
              settings={settings}
              aiHealth={aiHealth}
              onAiChecked={setAiHealth}
              onRefresh={refreshSummary}
              onNavigate={(next) => handleNavigate(next)}
              onNotify={notify}
            />
          )}
          {tab === "review" && (
            <ReviewPage
              lang={lang}
              taxonomy={taxonomy}
              blurSensitive={settings?.blur_sensitive_thumbnails ?? false}
              approvedCount={stats?.approved ?? 0}
              defaultConfidenceThreshold={settings?.default_confidence_threshold ?? 0.85}
              refreshSignal={refreshSignal}
              onGlobalRefresh={refreshSummary}
              onNotify={notify}
            />
          )}
          {tab === "library" && (
            <LibraryPage
              lang={lang}
              taxonomy={taxonomy}
              blurSensitive={settings?.blur_sensitive_thumbnails ?? false}
              refreshSignal={refreshSignal}
              initialVolumeId={pendingLibraryVolumeId}
              onConsumeInitialVolumeId={() => setPendingLibraryVolumeId(undefined)}
              onGlobalRefresh={refreshSummary}
              onNotify={notify}
            />
          )}
          {tab === "duplicates" && (
            <DuplicatesPage
              lang={lang}
              blurSensitive={settings?.blur_sensitive_thumbnails ?? false}
              defaultThreshold={settings?.phash_threshold ?? 8}
              refreshSignal={refreshSignal}
              onGlobalRefresh={refreshSummary}
              onNotify={notify}
            />
          )}
          {tab === "taxonomy" && (
            <TaxonomyRulesPage
              lang={lang}
              taxonomy={taxonomy}
              onTaxonomySaved={setTaxonomy}
              onGlobalRefresh={refreshSummary}
              onNotify={notify}
            />
          )}
          {tab === "watcher" && (
            <WatcherPage
              lang={lang}
              settings={settings}
              watcherStatus={watcherStatus}
              onGlobalRefresh={refreshSummary}
              onNotify={notify}
            />
          )}
          {tab === "history" && (
            <HistoryPage
              lang={lang}
              refreshSignal={refreshSignal}
              onGlobalRefresh={refreshSummary}
              onNotify={notify}
            />
          )}
          {tab === "settings" && (
            <SettingsPage
              lang={lang}
              settings={settings}
              aiHealth={aiHealth}
              onSaved={(s) => {
                setSettings(s);
                document.documentElement.lang = s.ui_language;
                refreshSummary();
              }}
              onAiChecked={setAiHealth}
              onNotify={notify}
            />
          )}
        </div>
      </main>
      </div>

      {/* Global Ctrl+K Quick Semantic Search Modal */}
      <QuickSearchModal
        open={quickSearchOpen}
        lang={lang}
        onClose={() => setQuickSearchOpen(false)}
        onOpenInWorkspace={(dirPath) => handleNavigate("workspace", { path: dirPath })}
        onNotify={notify}
      />

      {/* Toast */}
      {toast && (
        <div
          className={`fixed bottom-5 right-5 z-50 rounded-xl border px-4 py-2.5 text-xs font-medium shadow-lg ${
            toast.tone === "err"
              ? "border-rose-200 bg-rose-600 text-white"
              : "border-slate-800 bg-slate-900 text-white"
          }`}
        >
          {toast.msg}
        </div>
      )}
    </div>
  );
}
