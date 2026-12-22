import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Clock,
  Copy,
  Database,
  Play,
  Plus,
  Plug,
  RefreshCw,
  Save,
  ShieldCheck,
  Square,
  Trash2,
  Wrench,
  XCircle,
} from "lucide-react";
import { api, formatBytes } from "../api";
import { FolderPickerModal } from "../components/FolderPickerModal";
import { t } from "../i18n";
import type {
  AIHealth,
  AppSettings,
  Language,
  LocalOcrStatus,
  McpExportConfig,
  McpServerConfig,
  SemanticDownloadStatus,
  SemanticStatus,
  StrataAutoStopStatus,
  StrataInventory,
} from "../types";

interface SettingsPageProps {
  lang: Language;
  settings: AppSettings | null;
  aiHealth: AIHealth | null;
  onSaved: (s: AppSettings) => void;
  onAiChecked: (h: AIHealth) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function SettingsPage({
  lang,
  settings,
  aiHealth,
  onSaved,
  onAiChecked,
  onNotify,
}: SettingsPageProps) {
  const [draft, setDraft] = useState<AppSettings | null>(settings);
  const [testing, setTesting] = useState(false);
  const [startingStrata, setStartingStrata] = useState(false);
  const [stoppingStrata, setStoppingStrata] = useState(false);
  const [saving, setSaving] = useState(false);
  const [pickerTarget, setPickerTarget] = useState<"dest" | "strata_data" | "semantic_models" | null>(null);
  const [semStatus, setSemStatus] = useState<SemanticStatus | null>(null);
  const [semDownload, setSemDownload] = useState<SemanticDownloadStatus | null>(null);
  const [semBusy, setSemBusy] = useState(false);
  const [strataInv, setStrataInv] = useState<StrataInventory | null>(null);
  const [autoStopStatus, setAutoStopStatus] = useState<StrataAutoStopStatus | null>(null);
  const [diag, setDiag] = useState<{
    version: string;
    data_dir: string;
    fts_tokenizer: string;
    capabilities: Record<string, unknown>;
  } | null>(null);
  const [maintaining, setMaintaining] = useState(false);

  // Harness v0.7: Auto Memory, Skills & Bidirectional MCP
  const [memCount, setMemCount] = useState(0);
  const [skillsCount, setSkillsCount] = useState(0);
  const [skillsDir, setSkillsDir] = useState("");
  const [mcpAllowProposals, setMcpAllowProposals] = useState(false);
  const [mcpExport, setMcpExport] = useState<McpExportConfig | null>(null);
  const [mcpServers, setMcpServers] = useState<McpServerConfig[]>([]);
  const [newMcpName, setNewMcpName] = useState("");
  const [newMcpCmd, setNewMcpCmd] = useState("");
  const [newMcpArgs, setNewMcpArgs] = useState("");
  const [newMcpReadonlyTools, setNewMcpReadonlyTools] = useState("");
  const [testingMcpId, setTestingMcpId] = useState<string | null>(null);
  const [mcpTestTools, setMcpTestTools] = useState<
    Record<string, Array<{ name: string; description: string; readonly: boolean }>>
  >({});

  const loadHarnessExtras = useCallback(() => {
    api.agent
      .getMemoryInfo()
      .then((res) => setMemCount(res.count))
      .catch(() => {});
    api.agent
      .listSkills()
      .then((res) => {
        setSkillsCount(res.count);
        setSkillsDir(res.skills_dir);
      })
      .catch(() => {});
    api.agent
      .listMcpServers()
      .then(setMcpServers)
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (settings) setDraft(structuredClone(settings));
  }, [settings]);

  useEffect(() => {
    loadHarnessExtras();
  }, [loadHarnessExtras]);

  useEffect(() => {
    api.agent
      .getMcpExportConfig(mcpAllowProposals)
      .then(setMcpExport)
      .catch(() => {});
  }, [mcpAllowProposals]);

  useEffect(() => {
    api.health(false).then(setDiag).catch(() => {});
    api
      .strataInfo()
      .then((info) => {
        setStrataInv(info);
        if (info.auto_stop) setAutoStopStatus(info.auto_stop);
      })
      .catch(() => {});
    api.strataAutoStopStatus(true).then(setAutoStopStatus).catch(() => {});
    api
      .semanticStatus()
      .then((st) => {
        setSemStatus(st);
        if (st.download) setSemDownload(st.download);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (semDownload?.state !== "downloading") return;
    const timer = window.setInterval(() => {
      api
        .semanticDownloadStatus()
        .then((dl) => {
          setSemDownload(dl);
          if (dl.state !== "downloading") {
            api.semanticStatus().then(setSemStatus).catch(() => {});
          }
        })
        .catch(() => {});
    }, 1000);
    return () => window.clearInterval(timer);
  }, [semDownload?.state]);

  useEffect(() => {
    if (!aiHealth?.reachable || !settings?.strata_auto_stop_enabled) return;
    const timer = window.setInterval(() => {
      api.strataAutoStopStatus(false).then(setAutoStopStatus).catch(() => {});
    }, 10000);
    return () => window.clearInterval(timer);
  }, [aiHealth?.reachable, settings?.strata_auto_stop_enabled]);

  if (!draft) return null;

  const handleSave = async () => {
    setSaving(true);
    try {
      const saved = await api.saveSettings(draft);
      onSaved(saved);
      api.strataAutoStopStatus(false).then(setAutoStopStatus).catch(() => {});
      onNotify(t(lang, "savedToast"));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    setTesting(true);
    try {
      const res = await api.checkAi(draft);
      onAiChecked(res);
      if (res.reachable) {
        onNotify(
          lang === "zh-CN"
            ? `连接成功，发现 ${res.models.length} 个本地模型`
            : `Connected — ${res.models.length} local model(s) found`
        );
      } else {
        onNotify(res.error || "Offline", "err");
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setTesting(false);
    }
  };

  const handleStartStrata = async () => {
    setStartingStrata(true);
    try {
      const res = await api.startStrata(draft);
      if (res.health) onAiChecked(res.health);
      api.strataInfo().then(setStrataInv).catch(() => {});
      if (res.ok) {
        onNotify(
          res.already_running
            ? lang === "zh-CN"
              ? "本机 Strata 服务已在运行中"
              : "Local Strata server is already running"
            : lang === "zh-CN"
            ? `已启动 Strata 服务 (PID ${res.pid ?? "-"}) 并连通`
            : `Started Strata server (PID ${res.pid ?? "-"}) and connected`
        );
      } else {
        onNotify(res.error || "Failed to start Strata", "err");
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setStartingStrata(false);
    }
  };

  const handleStopStrata = async () => {
    setStoppingStrata(true);
    try {
      const res = await api.stopStrata(draft);
      if (res.health) onAiChecked(res.health);
      if (res.auto_stop) setAutoStopStatus(res.auto_stop);
      api.strataInfo().then(setStrataInv).catch(() => {});
      onNotify(
        res.ok
          ? res.already_stopped
            ? lang === "zh-CN"
              ? "本机 Strata 服务当前未运行"
              : "Local Strata server is already stopped"
            : lang === "zh-CN"
            ? "已停止本机 Strata 服务并释放显存/内存"
            : "Stopped local Strata server and released VRAM/RAM"
          : res.error || res.message || "Stop failed",
        res.ok ? "ok" : "err"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setStoppingStrata(false);
    }
  };

  const splitLines = (text: string) =>
    text
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);

  return (
    <div className="max-w-4xl space-y-5 text-xs">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{t(lang, "settingsTitle")}</h2>
          <p className="mt-0.5 text-xs text-slate-500">{t(lang, "settingsSubtitle")}</p>
        </div>
        <button
          type="button"
          disabled={saving}
          onClick={handleSave}
          className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
        >
          <Save className="h-3.5 w-3.5" />
          {t(lang, "saveSettings")}
        </button>
      </div>

      {/* General & Languages */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-semibold text-slate-900">{t(lang, "generalSection")}</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "uiLang")}</label>
            <select
              value={draft.ui_language}
              onChange={(e) => setDraft({ ...draft, ui_language: e.target.value as Language })}
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2"
            >
              <option value="zh-CN">简体中文</option>
              <option value="en">English</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "outLang")}</label>
            <select
              value={draft.output_language}
              onChange={(e) => setDraft({ ...draft, output_language: e.target.value as Language })}
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2"
            >
              <option value="zh-CN">简体中文（照片/视频/文档...）</option>
              <option value="en">English (Photos/Videos/Documents...)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "defaultDest")}</label>
            <div className="flex gap-2">
              <input
                value={draft.destination_root}
                onChange={(e) => setDraft({ ...draft, destination_root: e.target.value })}
                placeholder="D:\\Organized"
                className="flex-1 rounded-lg border border-slate-200 px-3 py-2"
              />
              <button
                type="button"
                onClick={() => setPickerTarget("dest")}
                className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-medium text-slate-700 hover:bg-slate-100"
              >
                {t(lang, "browse")}
              </button>
            </div>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "defaultAction")}</label>
            <select
              value={draft.default_action}
              onChange={(e) =>
                setDraft({ ...draft, default_action: e.target.value as "move" | "copy" })
              }
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2"
            >
              <option value="move">{t(lang, "actionMove")}</option>
              <option value="copy">{t(lang, "actionCopy")}</option>
            </select>
          </div>
        </div>
        <label className="flex items-center gap-2 text-slate-700">
          <input
            type="checkbox"
            checked={draft.cleanup_empty_dirs}
            onChange={(e) => setDraft({ ...draft, cleanup_empty_dirs: e.target.checked })}
          />
          {t(lang, "cleanupEmpty")}
        </label>
      </section>

      {/* Local AI Backend */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4.5 w-4.5 text-emerald-600" />
            <h3 className="text-sm font-semibold text-slate-900">{t(lang, "aiSection")}</h3>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {draft.ai_provider === "strata" && !aiHealth?.reachable && (
              <button
                type="button"
                disabled={startingStrata}
                onClick={handleStartStrata}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
              >
                <Play className={`h-3.5 w-3.5 fill-current ${startingStrata ? "animate-pulse" : ""}`} />
                {startingStrata ? t(lang, "startingStrata") : t(lang, "startStrataBtn")}
              </button>
            )}
            {draft.ai_provider === "strata" && aiHealth?.reachable && (
              <button
                type="button"
                disabled={stoppingStrata}
                onClick={handleStopStrata}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-3 py-1.5 font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-50"
              >
                <Square className={`h-3 w-3 ${stoppingStrata ? "animate-pulse" : ""}`} />
                {stoppingStrata ? t(lang, "stoppingStrata") : t(lang, "stopStrataBtn")}
              </button>
            )}
            <button
              type="button"
              disabled={testing}
              onClick={handleTest}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${testing ? "animate-spin" : ""}`} />
              {t(lang, "testConnection")}
            </button>
          </div>
        </div>

        {aiHealth && (
          <div
            className={`rounded-lg border px-3 py-2.5 ${
              aiHealth.reachable
                ? "border-emerald-200 bg-emerald-50/70 text-emerald-900"
                : "border-rose-200 bg-rose-50/70 text-rose-900"
            }`}
          >
            <div className="flex flex-wrap items-center gap-2 font-semibold">
              {aiHealth.reachable ? (
                <CheckCircle2 className="h-4 w-4 text-emerald-600" />
              ) : (
                <XCircle className="h-4 w-4 text-rose-600" />
              )}
              <span>
                {aiHealth.reachable
                  ? `${aiHealth.base_url} (${aiHealth.models.length} model)`
                  : `${aiHealth.base_url} — ${aiHealth.error}`}
              </span>
              {aiHealth.reachable && aiHealth.engine_version && (
                <span className="rounded-full bg-white px-2 py-0.5 font-mono text-[10px] text-emerald-800">
                  engine {aiHealth.engine_version}
                </span>
              )}
              {aiHealth.reachable && aiHealth.vision_enabled !== null && aiHealth.vision_enabled !== undefined && (
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                    aiHealth.vision_enabled
                      ? "bg-emerald-600 text-white"
                      : "bg-amber-100 text-amber-800"
                  }`}
                >
                  {aiHealth.vision_enabled ? "strata-vision ON" : "vision OFF"}
                </span>
              )}
            </div>
            {aiHealth.reachable && (aiHealth.gpu || aiHealth.ram) && (
              <div className="tabular-nums mt-1.5 flex flex-wrap gap-3 text-[11px] text-emerald-800">
                {aiHealth.gpu && (
                  <span>
                    GPU: {aiHealth.gpu.name || "CUDA"} · {aiHealth.gpu.used_mib ?? "?"}/
                    {aiHealth.gpu.total_mib ?? "?"} MiB
                    {aiHealth.gpu.temp_c ? ` · ${aiHealth.gpu.temp_c}°C` : ""}
                  </span>
                )}
                {aiHealth.ram && (
                  <span>
                    RAM: {aiHealth.ram.used_gib ?? "?"}/{aiHealth.ram.total_gib ?? "?"} GiB
                  </span>
                )}
                {aiHealth.context_length && <span>CTX: {aiHealth.context_length}</span>}
                {aiHealth.concurrency_serving && <span>Slots: {aiHealth.concurrency_serving}</span>}
              </div>
            )}
            {aiHealth.models.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {aiHealth.models.map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setDraft({ ...draft, ai_model: m })}
                    className={`rounded-full border px-2 py-0.5 font-mono text-[11px] ${
                      draft.ai_model === m
                        ? "border-blue-600 bg-blue-600 text-white"
                        : "border-emerald-300 bg-white text-emerald-900 hover:bg-emerald-100"
                    }`}
                  >
                    {m}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {draft.ai_provider === "strata" && strataInv && (
          <div className="rounded-lg border border-slate-200 bg-slate-50/80 p-3 text-[11px]">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`rounded-full px-2 py-0.5 font-medium ${
                    strataInv.cli_installed
                      ? "bg-emerald-100 text-emerald-800"
                      : "bg-rose-100 text-rose-700"
                  }`}
                >
                  CLI: {strataInv.cli_installed ? "OK" : "Missing"}
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 font-medium ${
                    strataInv.engine_installed
                      ? "bg-emerald-100 text-emerald-800"
                      : "bg-amber-100 text-amber-800"
                  }`}
                >
                  CUDA Engine: {strataInv.engine_installed ? "OK" : "Pending"}
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 font-medium ${
                    strataInv.vision_reader_installed
                      ? "bg-emerald-100 text-emerald-800"
                      : "bg-slate-200 text-slate-600"
                  }`}
                >
                  strata-vision: {strataInv.vision_reader_installed ? "Ready" : "Auto on launch"}
                </span>
                <span className="tabular-nums rounded-full bg-blue-50 px-2 py-0.5 font-medium text-blue-700">
                  {lang === "zh-CN"
                    ? `已安装模型配置: ${strataInv.profiles_count}`
                    : `Installed profiles: ${strataInv.profiles_count}`}
                </span>
              </div>
              <button
                type="button"
                onClick={() => {
                  navigator.clipboard.writeText(strataInv.install_command);
                  onNotify(lang === "zh-CN" ? "已复制 Strata 启动/下载命令" : "Copied Strata command");
                }}
                className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 font-mono text-[10px] text-slate-700 hover:bg-slate-100"
              >
                <Copy className="h-3 w-3" />
                {t(lang, "copyCmd")}
              </button>
            </div>
            <div className="mt-2 truncate rounded bg-white px-2 py-1 font-mono text-[10px] text-slate-600" title={strataInv.install_command}>
              {strataInv.install_command}
            </div>
          </div>
        )}

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "provider")}</label>
            <select
              value={draft.ai_provider}
              onChange={(e) => {
                const p = e.target.value as "strata" | "openai_compat";
                setDraft({
                  ...draft,
                  ai_provider: p,
                  ai_base_url:
                    p === "strata" ? "http://127.0.0.1:8080/v1" : "http://127.0.0.1:1234/v1",
                });
              }}
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2"
            >
              <option value="strata">Niko1221/Strata (127.0.0.1:8080/v1 · MoE + strata-vision)</option>
              <option value="openai_compat">OpenAI-Compatible Local (LM Studio / llama.cpp / vLLM)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "baseUrl")}</label>
            <input
              value={draft.ai_base_url}
              onChange={(e) => setDraft({ ...draft, ai_base_url: e.target.value })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono"
            />
          </div>
          <div className="sm:col-span-2">
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "vlmModel")}</label>
            <input
              value={draft.ai_model}
              onChange={(e) => setDraft({ ...draft, ai_model: e.target.value })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono"
            />
            {draft.ai_provider === "strata" && (
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
                <span>{lang === "zh-CN" ? "Strata 视觉 MoE 推荐：" : "Strata vision MoE presets:"}</span>
                {[
                  { family: "qwen4-35b-a3b", quant: "UD-IQ4_XS", model: "qwen4-35b-a3b-ud-iq4_xs", label: "Qwen4-35B-A3B UD-IQ4_XS (30.7 GB · 视觉)" },
                  { family: "qwen4-35b-a3b", quant: "UD-IQ3_XXS", model: "Qwen4-35B-A3B", label: "Qwen4-35B-A3B UD-IQ3_XXS (27.6 GB · 视觉)" },
                  { family: "qwen36", quant: "UD-Q4_K_XL", model: "Qwen3.6-35B-A3B", label: "Qwen3.6-35B-A3B (22.9 GB · 视觉)" },
                  { family: "ornith", quant: "Q4_K_M", model: "Ornith-1.5-35B-A3B", label: "Ornith-1.5-35B-A3B (21.7 GB · 视觉)" },
                ].map((preset) => (
                  <button
                    key={`${preset.family}-${preset.quant}`}
                    type="button"
                    onClick={() =>
                      setDraft({
                        ...draft,
                        ai_model: preset.model,
                        strata_family: preset.family,
                        strata_quant: preset.quant,
                      })
                    }
                    className={`rounded border px-2 py-0.5 font-mono text-[10px] ${
                      draft.strata_family === preset.family && draft.strata_quant === preset.quant
                        ? "border-blue-500 bg-blue-50 text-blue-700"
                        : "border-slate-200 bg-slate-50 hover:bg-blue-50 hover:text-blue-700"
                    }`}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
            )}
          </div>
          {draft.ai_provider === "strata" && (
            <>
              <div>
                <label className="mb-1 block font-medium text-slate-700">
                  {t(lang, "strataVisionMode")}
                </label>
                <select
                  value={draft.strata_vision}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      strata_vision: e.target.value as "on" | "gpu" | "cpu" | "off",
                    })
                  }
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2"
                >
                  <option value="on">on (auto: CPU &lt;24GB VRAM, GPU ≥24GB)</option>
                  <option value="gpu">gpu (force CUDA vision encoder)</option>
                  <option value="cpu">cpu (save VRAM for MoE experts)</option>
                  <option value="off">off (text-only)</option>
                </select>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="mb-1 block font-medium text-slate-700">
                    {t(lang, "strataContext")}
                  </label>
                  <select
                    value={draft.strata_context}
                    onChange={(e) => setDraft({ ...draft, strata_context: e.target.value })}
                    className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 font-mono"
                  >
                    <option value="16k">16k</option>
                    <option value="32k">32k</option>
                    <option value="64k">64k</option>
                    <option value="128k">128k</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block font-medium text-slate-700">
                    {t(lang, "strataParallel")}
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={16}
                    value={draft.strata_parallel}
                    onChange={(e) =>
                      setDraft({ ...draft, strata_parallel: Number(e.target.value) })
                    }
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-2 tabular-nums"
                  />
                </div>
              </div>
              <div className="sm:col-span-2">
                <label className="mb-1 block font-medium text-slate-700">
                  {lang === "zh-CN"
                    ? "指定 Strata 配置文件 JSON（优先使用，留空自动选择）"
                    : "Explicit Strata Profile JSON Path (optional, takes precedence)"}
                </label>
                <input
                  value={draft.strata_profile_path}
                  onChange={(e) => setDraft({ ...draft, strata_profile_path: e.target.value })}
                  placeholder="d:\zhengli\.zhengli\strata-qwen4-35b-a3b-ud-iq4_xs-asset.json"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono"
                />
                {strataInv && strataInv.profiles.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {strataInv.profiles.map((prof) => (
                      <button
                        key={prof.path}
                        type="button"
                        onClick={() =>
                          setDraft({
                            ...draft,
                            strata_profile_path: prof.path,
                            ai_model: prof.name || draft.ai_model,
                          })
                        }
                        title={prof.path}
                        className={`rounded border px-2 py-0.5 font-mono text-[10px] ${
                          draft.strata_profile_path.toLowerCase() === prof.path.toLowerCase()
                            ? "border-blue-500 bg-blue-50 text-blue-700"
                            : "border-slate-200 bg-slate-50 text-slate-600 hover:bg-blue-50"
                        }`}
                      >
                        {prof.filename} {prof.vision ? "· vision ON" : "· text"}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div>
                <label className="mb-1 block font-medium text-slate-700">
                  {t(lang, "strataPreset")}
                </label>
                <input
                  value={draft.strata_preset}
                  onChange={(e) => setDraft({ ...draft, strata_preset: e.target.value })}
                  placeholder="(auto latest profile)"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono"
                />
              </div>
              <div>
                <label className="mb-1 block font-medium text-slate-700">
                  {t(lang, "strataDataDir")}
                </label>
                <div className="flex gap-2">
                  <input
                    value={draft.strata_data_dir}
                    onChange={(e) => setDraft({ ...draft, strata_data_dir: e.target.value })}
                    placeholder="%LOCALAPPDATA%\\Strata\\Strata-data"
                    className="flex-1 rounded-lg border border-slate-200 px-3 py-2 font-mono"
                  />
                  <button
                    type="button"
                    onClick={() => setPickerTarget("strata_data")}
                    className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-medium text-slate-700 hover:bg-slate-100"
                  >
                    {t(lang, "browse")}
                  </button>
                </div>
              </div>
            </>
          )}
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "textModel")}</label>
            <input
              value={draft.ai_text_model}
              onChange={(e) => setDraft({ ...draft, ai_text_model: e.target.value })}
              placeholder="(reuse VLM)"
              className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "apiKey")}</label>
            <input
              type="password"
              value={draft.ai_api_key}
              onChange={(e) => setDraft({ ...draft, ai_api_key: e.target.value })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "concurrency")}</label>
            <input
              type="number"
              min={1}
              max={8}
              value={draft.ai_concurrency}
              onChange={(e) => setDraft({ ...draft, ai_concurrency: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "throttleMs")}</label>
            <input
              type="number"
              min={0}
              max={10000}
              step={100}
              value={draft.ai_throttle_ms}
              onChange={(e) => setDraft({ ...draft, ai_throttle_ms: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "maxImgDim")}</label>
            <input
              type="number"
              min={256}
              max={2048}
              step={128}
              value={draft.max_image_dim}
              onChange={(e) => setDraft({ ...draft, max_image_dim: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "videoFrames")}</label>
            <input
              type="number"
              min={1}
              max={9}
              value={draft.video_keyframes}
              onChange={(e) => setDraft({ ...draft, video_keyframes: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "pdfPages")}</label>
            <input
              type="number"
              min={1}
              max={4}
              value={draft.scanned_pdf_pages}
              onChange={(e) => setDraft({ ...draft, scanned_pdf_pages: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-3 py-2 tabular-nums"
            />
          </div>
        </div>
        <div className="space-y-2">
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.ai_thinking}
              onChange={(e) => setDraft({ ...draft, ai_thinking: e.target.checked })}
            />
            {t(lang, "enableThinking")}
          </label>
          {draft.ai_provider === "strata" && (
            <label className="flex items-center gap-2 text-slate-700">
              <input
                type="checkbox"
                checked={draft.strata_offline}
                onChange={(e) => setDraft({ ...draft, strata_offline: e.target.checked })}
              />
              {t(lang, "strataOffline")}
            </label>
          )}
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.ai_allow_lan}
              onChange={(e) => setDraft({ ...draft, ai_allow_lan: e.target.checked })}
            />
            {t(lang, "allowLan")}
          </label>
        </div>

        {draft.ai_provider === "strata" && (
          <div className="space-y-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Clock className="h-4 w-4 text-blue-600" />
                <div>
                  <div className="font-semibold text-slate-900">{t(lang, "autoStopTitle")}</div>
                  <div className="text-[11px] text-slate-500">{t(lang, "autoStopDesc")}</div>
                </div>
              </div>
              {autoStopStatus && autoStopStatus.enabled && autoStopStatus.model_running && (
                <span
                  className={`tabular-nums rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                    autoStopStatus.busy
                      ? "bg-blue-100 text-blue-800"
                      : "bg-amber-100 text-amber-800"
                  }`}
                >
                  {autoStopStatus.busy
                    ? t(lang, "autoStopBusy")
                    : autoStopStatus.remaining_seconds !== null
                    ? lang === "zh-CN"
                      ? `${t(lang, "autoStopCountdown")}: ${Math.floor(autoStopStatus.remaining_seconds / 60)}分 ${autoStopStatus.remaining_seconds % 60}秒`
                      : `${t(lang, "autoStopCountdown")}: ${Math.floor(autoStopStatus.remaining_seconds / 60)}m ${autoStopStatus.remaining_seconds % 60}s`
                    : ""}
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-4">
              <label className="flex items-center gap-2 font-medium text-slate-700">
                <input
                  type="checkbox"
                  checked={Boolean(draft.strata_auto_stop_enabled)}
                  onChange={(e) =>
                    setDraft({ ...draft, strata_auto_stop_enabled: e.target.checked })
                  }
                />
                {t(lang, "autoStopEnable")}
              </label>

              <div className="flex flex-wrap items-center gap-2">
                <span className="text-slate-600">{t(lang, "autoStopMinutes")}:</span>
                <input
                  type="number"
                  min={1}
                  max={720}
                  disabled={!draft.strata_auto_stop_enabled}
                  value={draft.strata_auto_stop_minutes ?? 15}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      strata_auto_stop_minutes: Math.max(
                        1,
                        Math.min(720, Number(e.target.value) || 15)
                      ),
                    })
                  }
                  className="w-20 rounded-md border border-slate-200 bg-white px-2 py-1 tabular-nums disabled:opacity-50"
                />
                <div className="flex flex-wrap items-center gap-1">
                  {[5, 15, 30, 60, 120].map((mins) => (
                    <button
                      key={mins}
                      type="button"
                      disabled={!draft.strata_auto_stop_enabled}
                      onClick={() => setDraft({ ...draft, strata_auto_stop_minutes: mins })}
                      className={`rounded border px-2 py-0.5 text-[11px] disabled:opacity-40 ${
                        (draft.strata_auto_stop_minutes ?? 15) === mins
                          ? "border-blue-600 bg-blue-600 text-white"
                          : "border-slate-200 bg-white text-slate-600 hover:bg-blue-50"
                      }`}
                    >
                      {mins}m
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {autoStopStatus?.last_auto_stop_at && (
              <div className="text-[11px] text-slate-500">
                {t(lang, "autoStopLastTriggered")}: {autoStopStatus.last_auto_stop_at}
                {autoStopStatus.last_auto_stop_ok === false && autoStopStatus.last_auto_stop_message
                  ? ` (${autoStopStatus.last_auto_stop_message})`
                  : ""}
              </div>
            )}
          </div>
        )}
      </section>

      {/* Stratified Resource/Asset Classifier Acceleration */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <div>
          <h3 className="text-sm font-semibold text-slate-900">
            {lang === "zh-CN" ? "素材分类加速管线（分层推理）" : "Asset Classifier Speed Pipeline"}
          </h3>
          <p className="mt-0.5 text-[11px] text-slate-500">
            {lang === "zh-CN"
              ? "L0 静态素材 0ms 快筛 + CPU 后台预取 + 静态前缀 KV 缓存复用 + 文本批量归类 + pHash 近重复复用 + 低置信度自动高清复核。"
              : "L0 deterministic routing + CPU prefetching + static KV prefix cache + batched text calls + near-dup pHash reuse + L2 high-res escalation."}
          </p>
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-6">
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "分析档位" : "Analysis Profile"}
            </label>
            <select
              value={draft.analysis_profile}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  analysis_profile: e.target.value as "fast" | "balanced" | "deep",
                })
              }
              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2"
            >
              <option value="fast">{lang === "zh-CN" ? "极速素材 (fast)" : "Fast"}</option>
              <option value="balanced">{lang === "zh-CN" ? "均衡 (balanced)" : "Balanced"}</option>
              <option value="deep">{lang === "zh-CN" ? "深度含OCR (deep)" : "Deep"}</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "快扫图边长(px)" : "Fast Image Dim"}
            </label>
            <input
              type="number"
              min={256}
              max={1536}
              step={64}
              value={draft.fast_image_dim}
              onChange={(e) => setDraft({ ...draft, fast_image_dim: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-2.5 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "文本批大小" : "Text Batch Size"}
            </label>
            <input
              type="number"
              min={1}
              max={16}
              value={draft.text_batch_size}
              onChange={(e) => setDraft({ ...draft, text_batch_size: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-2.5 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "预取线程数" : "Prefetch Workers"}
            </label>
            <input
              type="number"
              min={1}
              max={12}
              value={draft.prefetch_workers}
              onChange={(e) => setDraft({ ...draft, prefetch_workers: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-2.5 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "近重复复用阈值" : "Near-Dup Dist"}
            </label>
            <input
              type="number"
              min={0}
              max={8}
              value={draft.near_dup_reuse_distance}
              onChange={(e) =>
                setDraft({ ...draft, near_dup_reuse_distance: Number(e.target.value) })
              }
              className="w-full rounded-lg border border-slate-200 px-2.5 py-2 tabular-nums"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "DB 批写入大小" : "DB Batch Size"}
            </label>
            <input
              type="number"
              min={1}
              max={500}
              value={draft.db_batch_size ?? 50}
              onChange={(e) => setDraft({ ...draft, db_batch_size: Number(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 px-2.5 py-2 tabular-nums"
            />
          </div>
        </div>
        <div className="space-y-2">
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.enable_local_ocr ?? true}
              onChange={(e) => setDraft({ ...draft, enable_local_ocr: e.target.checked })}
            />
            {lang === "zh-CN"
              ? "启用本机零显存 WinRT OCR（0 VRAM 提取截图/票据/扫描件文字，供规则匹配与检索）"
              : "Enable local zero-VRAM WinRT OCR (extracts text from screenshots/receipts/scans on CPU)"}
          </label>
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.ocr_fast_route ?? true}
              onChange={(e) => setDraft({ ...draft, ocr_fast_route: e.target.checked })}
            />
            {lang === "zh-CN"
              ? "高文本图片直通批量文本 LLM（OCR ≥25 字的文档/截图跳过 5s 视觉大模型，提速 10x+）"
              : "Fast-route text-heavy images (≥25 OCR chars) to batched text LLM instead of slow VLM pass"}
          </label>
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.lazy_full_hash ?? true}
              onChange={(e) => setDraft({ ...draft, lazy_full_hash: e.target.checked })}
            />
            {lang === "zh-CN"
              ? "延迟全量哈希（优先 3×64KB 局部哈希，仅大小与局部哈希碰撞时才计算完整 SHA-256）"
              : "Lazy full SHA-256 hashing (compute full hash only on size + partial-hash collisions)"}
          </label>
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.asset_fast_rules}
              onChange={(e) => setDraft({ ...draft, asset_fast_rules: e.target.checked })}
            />
            {lang === "zh-CN"
              ? "启用 L0 静态素材快筛（字体/LUT/笔刷预设/3D模型/安装包/镜像/≤6秒短音效跳过大模型）"
              : "Enable L0 deterministic router (skip LLM for fonts, LUTs, presets, 3D, installers, ISOs, <=6s SFX)"}
          </label>
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.reuse_near_dup_classification}
              onChange={(e) =>
                setDraft({ ...draft, reuse_near_dup_classification: e.target.checked })
              }
            />
            {lang === "zh-CN"
              ? "启用 pHash 视觉近重复结果复用（连拍/缩放拷贝直接复用已分类标签）"
              : "Reuse VLM tags/categories for perceptual near-duplicate images"}
          </label>
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.auto_escalate_low_conf}
              onChange={(e) => setDraft({ ...draft, auto_escalate_low_conf: e.target.checked })}
            />
            {lang === "zh-CN"
              ? "低置信度（<70%）或疑似敏感图片自动升级高清 L2 深度复核"
              : "Auto-escalate low-confidence (<70%) or sensitive compact images to high-res L2 pass"}
          </label>
        </div>
      </section>

      {/* Safety, Privacy & Project Protection */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <h3 className="text-sm font-semibold text-slate-900">{t(lang, "safetySection")}</h3>
        <div className="space-y-2">
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={Boolean(draft.blur_sensitive_thumbnails)}
              onChange={(e) => setDraft({ ...draft, blur_sensitive_thumbnails: e.target.checked })}
            />
            {t(lang, "blurSensitive")}
          </label>
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={Boolean(draft.harness_mask_sensitive)}
              onChange={(e) => setDraft({ ...draft, harness_mask_sensitive: e.target.checked })}
            />
            {t(lang, "harnessMaskSensitive")}
          </label>
          <label className="flex items-center gap-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.hold_sensitive_from_automove}
              onChange={(e) => setDraft({ ...draft, hold_sensitive_from_automove: e.target.checked })}
            />
            {t(lang, "holdSensitive")}
          </label>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "projectPolicy")}</label>
            <select
              value={draft.project_policy}
              onChange={(e) =>
                setDraft({ ...draft, project_policy: e.target.value as "skip" | "move_whole" })
              }
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2"
            >
              <option value="skip">{t(lang, "projectSkip")}</option>
              <option value="move_whole">{t(lang, "projectMoveWhole")}</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "debounceSec")}</label>
            <input
              type="number"
              min={0.5}
              max={60}
              step={0.5}
              value={draft.watcher_debounce_sec}
              onChange={(e) =>
                setDraft({ ...draft, watcher_debounce_sec: Number(e.target.value) })
              }
              className="w-full rounded-lg border border-slate-200 px-3 py-2 tabular-nums"
            />
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "projectMarkers")}</label>
            <textarea
              rows={6}
              value={draft.project_markers.join("\n")}
              onChange={(e) => setDraft({ ...draft, project_markers: splitLines(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 p-2 font-mono text-[11px]"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "ignoreDirs")}</label>
            <textarea
              rows={6}
              value={draft.ignore_dir_names.join("\n")}
              onChange={(e) => setDraft({ ...draft, ignore_dir_names: splitLines(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 p-2 font-mono text-[11px]"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">{t(lang, "ignoreGlobs")}</label>
            <textarea
              rows={6}
              value={draft.ignore_file_globs.join("\n")}
              onChange={(e) => setDraft({ ...draft, ignore_file_globs: splitLines(e.target.value) })}
              className="w-full rounded-lg border border-slate-200 p-2 font-mono text-[11px]"
            />
          </div>
        </div>
      </section>

      {/* Diagnostics & Maintenance */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Wrench className="h-4 w-4 text-slate-600" />
            <h3 className="text-sm font-semibold text-slate-900">
              {t(lang, "diagnosticsSection")}
            </h3>
          </div>
          <button
            type="button"
            disabled={maintaining}
            onClick={async () => {
              setMaintaining(true);
              try {
                const res = await api.runMaintenance();
                onNotify(
                  lang === "zh-CN"
                    ? `已清理 ${res.orphan_thumbs_removed} 个孤儿缩略图 (${formatBytes(res.thumbs_reclaimed_bytes)})，DB 压缩释放 ${formatBytes(res.db.reclaimed_bytes)}`
                    : `Removed ${res.orphan_thumbs_removed} orphan thumb(s) (${formatBytes(res.thumbs_reclaimed_bytes)}); DB reclaimed ${formatBytes(res.db.reclaimed_bytes)}`
                );
              } catch (err) {
                onNotify(err instanceof Error ? err.message : String(err), "err");
              } finally {
                setMaintaining(false);
              }
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
          >
            <Database className={`h-3.5 w-3.5 ${maintaining ? "animate-pulse" : ""}`} />
            {t(lang, "runMaintenance")}
          </button>
        </div>

        {diag && (
          <div className="space-y-3">
            <div className="grid gap-2 text-[11px] sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-lg border border-slate-100 bg-slate-50 px-3 py-2">
                <div className="text-slate-400">Version</div>
                <div className="font-mono font-semibold text-slate-800">v{diag.version}</div>
              </div>
              <div className="rounded-lg border border-slate-100 bg-slate-50 px-3 py-2">
                <div className="text-slate-400">SQLite FTS5</div>
                <div className="font-mono font-semibold text-emerald-700">
                  tokenizer={diag.fts_tokenizer}
                </div>
              </div>
              {(() => {
                const rawOcr = diag.capabilities?.local_ocr;
                const ocr: LocalOcrStatus | null =
                  rawOcr && typeof rawOcr === "object"
                    ? (rawOcr as LocalOcrStatus)
                    : typeof rawOcr === "boolean"
                    ? { available: rawOcr, backend: rawOcr ? "winrt" : "none", languages: [] }
                    : null;
                return (
                  <div
                    className={`rounded-lg border px-3 py-2 ${
                      ocr?.available
                        ? "border-emerald-200 bg-emerald-50/70"
                        : "border-slate-200 bg-slate-50"
                    }`}
                  >
                    <div className="text-slate-400">{t(lang, "localOcrStatus")}</div>
                    <div
                      className={`truncate font-mono font-semibold ${
                        ocr?.available ? "text-emerald-700" : "text-slate-500"
                      }`}
                      title={
                        ocr?.languages?.length
                          ? `${ocr.backend} (${ocr.languages.join(", ")})`
                          : ocr?.error || ocr?.backend || "Unavailable"
                      }
                    >
                      {ocr
                        ? ocr.available
                          ? `${ocr.backend || "winrt"}${
                              ocr.languages?.length ? ` · ${ocr.languages.slice(0, 2).join(",")}` : ""
                            }`
                          : lang === "zh-CN"
                          ? "不可用"
                          : "Unavailable"
                        : "—"}
                    </div>
                  </div>
                );
              })()}
              <div className="rounded-lg border border-slate-100 bg-slate-50 px-3 py-2">
                <div className="text-slate-400">Data Dir</div>
                <div className="truncate font-mono text-slate-700" title={diag.data_dir}>
                  {diag.data_dir}
                </div>
              </div>
            </div>
            <div className="flex flex-wrap gap-1.5 text-[11px]">
              {Object.entries(diag.capabilities)
                .filter(([key]) => key !== "local_ocr")
                .map(([key, val]) => {
                  const ok =
                    val && typeof val === "object" && "available" in (val as Record<string, unknown>)
                      ? Boolean((val as Record<string, unknown>).available)
                      : Boolean(val);
                  return (
                    <span
                      key={key}
                      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono ${
                        ok
                          ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                          : "border-slate-200 bg-slate-50 text-slate-400"
                      }`}
                    >
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          ok ? "bg-emerald-500" : "bg-slate-300"
                        }`}
                      />
                      {key}
                    </span>
                  );
                })}
            </div>
          </div>
        )}
      </section>

      {/* Harness Maturity & Bidirectional MCP */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Plug className="h-4 w-4 text-blue-600" />
            <div>
              <h2 className="text-sm font-semibold text-slate-900">
                {lang === "zh-CN"
                  ? "内置 Harness 增强与双向 MCP 扩展"
                  : "Built-in Harness & Bidirectional MCP"}
              </h2>
              <p className="text-[11px] text-slate-500">
                {lang === "zh-CN"
                  ? "动态长期记忆、本地 .zhengli/skills 技能包，以及纯离线标准 stdio MCP 双向桥接"
                  : "Auto dynamic memory, .zhengli/skills packs, and bidirectional stdio MCP"}
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <span className="rounded-full bg-blue-50 px-2.5 py-0.5 font-medium text-blue-700">
              {lang === "zh-CN" ? `长期记忆 ${memCount} 条` : `Memories: ${memCount}`}
            </span>
            <span
              className="rounded-full bg-violet-50 px-2.5 py-0.5 font-medium text-violet-700"
              title={skillsDir}
            >
              {lang === "zh-CN" ? `本地 Skills ${skillsCount} 个` : `Skills: ${skillsCount}`}
            </span>
            <button
              type="button"
              onClick={async () => {
                try {
                  const res = await api.agent.clearMemory();
                  setMemCount(0);
                  onNotify(
                    lang === "zh-CN"
                      ? `已清空 ${res.cleared} 条自动长期记忆`
                      : `Cleared ${res.cleared} memories`
                  );
                } catch (err) {
                  onNotify(err instanceof Error ? err.message : String(err), "err");
                }
              }}
              className="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
            >
              {lang === "zh-CN" ? "清空自动记忆" : "Reset Memory"}
            </button>
          </div>
        </div>

        <div className="grid gap-3 md:grid-cols-2">
          <label className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.harness_auto_memory ?? true}
              onChange={(e) =>
                setDraft({ ...draft, harness_auto_memory: e.target.checked })
              }
            />
            {lang === "zh-CN"
              ? "启用自动长期记忆（对话后静默提炼用户偏好）"
              : "Enable automatic dynamic memory"}
          </label>
          <label className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2 text-slate-700">
            <input
              type="checkbox"
              checked={draft.harness_auto_skills ?? true}
              onChange={(e) =>
                setDraft({ ...draft, harness_auto_skills: e.target.checked })
              }
            />
            {lang === "zh-CN"
              ? `启用本地 Skills 技能包（扫描目录：${skillsDir || ".zhengli/skills"}）`
              : `Enable local skills (${skillsDir || ".zhengli/skills"})`}
          </label>
        </div>

        {/* Outbound zhengli-mcp config */}
        {mcpExport && (
          <div className="space-y-2.5 rounded-lg border border-slate-200 bg-slate-50/60 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="font-semibold text-slate-800">
                {lang === "zh-CN"
                  ? "对外提供标准 MCP Server (zhengli-mcp)"
                  : "Outbound MCP Server Config (zhengli-mcp)"}
              </div>
              <label className="flex items-center gap-1.5 text-[11px] text-slate-600">
                <input
                  type="checkbox"
                  checked={mcpAllowProposals}
                  onChange={(e) => setMcpAllowProposals(e.target.checked)}
                />
                {lang === "zh-CN"
                  ? "同时开放 propose_* 写提案工具（仍需回界面确认）"
                  : "Allow propose_* tools (still requires UI confirm)"}
              </label>
            </div>
            <div className="grid gap-3 lg:grid-cols-2">
              <div>
                <div className="mb-1 flex items-center justify-between text-[11px] text-slate-500">
                  <span>Antigravity / Claude / 通用 mcpServers JSON</span>
                  <button
                    type="button"
                    onClick={() => {
                      navigator.clipboard.writeText(mcpExport.standard_json);
                      onNotify(lang === "zh-CN" ? "已复制标准 MCP JSON 配置" : "Copied JSON");
                    }}
                    className="inline-flex items-center gap-1 text-blue-600 hover:underline"
                  >
                    <Copy className="h-3 w-3" />
                    {lang === "zh-CN" ? "复制" : "Copy"}
                  </button>
                </div>
                <pre className="max-h-36 overflow-auto rounded-lg bg-slate-900 p-2.5 font-mono text-[10.5px] text-slate-100">
                  {mcpExport.standard_json}
                </pre>
              </div>
              <div>
                <div className="mb-1 flex items-center justify-between text-[11px] text-slate-500">
                  <span>DeepSeek Harness (cordis.patch.yml)</span>
                  <button
                    type="button"
                    onClick={() => {
                      navigator.clipboard.writeText(mcpExport.dsh_cordis_yaml);
                      onNotify(lang === "zh-CN" ? "已复制 DSH cordis.patch.yml" : "Copied YAML");
                    }}
                    className="inline-flex items-center gap-1 text-blue-600 hover:underline"
                  >
                    <Copy className="h-3 w-3" />
                    {lang === "zh-CN" ? "复制" : "Copy"}
                  </button>
                </div>
                <pre className="max-h-36 overflow-auto rounded-lg bg-slate-900 p-2.5 font-mono text-[10.5px] text-slate-100">
                  {mcpExport.dsh_cordis_yaml}
                </pre>
              </div>
            </div>
          </div>
        )}

        {/* Inbound external stdio MCP servers */}
        <div className="space-y-2.5 rounded-lg border border-slate-200 p-3.5">
          <div className="font-semibold text-slate-800">
            {lang === "zh-CN"
              ? "对内挂载外部本地 stdio MCP Server（非只读工具自动转确认卡片）"
              : "Inbound External stdio MCP Servers (Write-guarded)"}
          </div>

          <div className="grid gap-2 md:grid-cols-4">
            <input
              value={newMcpName}
              onChange={(e) => setNewMcpName(e.target.value)}
              placeholder={lang === "zh-CN" ? "名称 (如 github)" : "Name (e.g. github)"}
              className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
            />
            <input
              value={newMcpCmd}
              onChange={(e) => setNewMcpCmd(e.target.value)}
              placeholder={lang === "zh-CN" ? "命令 (如 npx / python)" : "Command (npx / python)"}
              className="rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono text-xs"
            />
            <input
              value={newMcpArgs}
              onChange={(e) => setNewMcpArgs(e.target.value)}
              placeholder={lang === "zh-CN" ? "参数（空格分隔）" : "Args (space separated)"}
              className="rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono text-xs"
            />
            <div className="flex gap-1.5">
              <input
                value={newMcpReadonlyTools}
                onChange={(e) => setNewMcpReadonlyTools(e.target.value)}
                placeholder={lang === "zh-CN" ? "只读工具白名单(逗号)" : "Readonly tools(comma)"}
                className="min-w-0 flex-1 rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono text-xs"
              />
              <button
                type="button"
                onClick={async () => {
                  if (!newMcpName.trim() || !newMcpCmd.trim()) return;
                  try {
                    const args = newMcpArgs
                      .split(/\s+/)
                      .map((x) => x.trim())
                      .filter(Boolean);
                    const ro = newMcpReadonlyTools
                      .split(/[,，]/)
                      .map((x) => x.trim())
                      .filter(Boolean);
                    const list = await api.agent.saveMcpServer({
                      id: newMcpName.trim().toLowerCase().replace(/[^a-z0-9_-]/g, "_"),
                      name: newMcpName.trim(),
                      command: newMcpCmd.trim(),
                      args,
                      enabled: true,
                      readonly_tools: ro,
                      trust_all_readonly: false,
                    });
                    setMcpServers(list);
                    setNewMcpName("");
                    setNewMcpCmd("");
                    setNewMcpArgs("");
                    setNewMcpReadonlyTools("");
                    onNotify(lang === "zh-CN" ? "已添加 MCP Server" : "MCP Server added");
                  } catch (err) {
                    onNotify(err instanceof Error ? err.message : String(err), "err");
                  }
                }}
                className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
              >
                <Plus className="h-3.5 w-3.5" />
                {lang === "zh-CN" ? "添加" : "Add"}
              </button>
            </div>
          </div>

          {mcpServers.length > 0 && (
            <div className="space-y-2 pt-1">
              {mcpServers.map((srv) => (
                <div key={srv.id} className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={srv.enabled}
                        onChange={async (e) => {
                          const list = await api.agent.saveMcpServer({
                            ...srv,
                            enabled: e.target.checked,
                          });
                          setMcpServers(list);
                        }}
                      />
                      <span className="font-semibold text-slate-800">{srv.name}</span>
                      <span className="font-mono text-[10.5px] text-slate-500">
                        {srv.command} {(srv.args || []).join(" ")}
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        disabled={testingMcpId === srv.id}
                        onClick={async () => {
                          setTestingMcpId(srv.id);
                          try {
                            const res = await api.agent.testMcpServer(srv.id);
                            setMcpTestTools((p) => ({ ...p, [srv.id]: res.tools }));
                            onNotify(
                              lang === "zh-CN"
                                ? `连通成功 (${res.elapsed_ms}ms)，发现 ${res.tools.length} 个工具`
                                : `Connected (${res.elapsed_ms}ms), ${res.tools.length} tools`
                            );
                          } catch (err) {
                            onNotify(err instanceof Error ? err.message : String(err), "err");
                          } finally {
                            setTestingMcpId(null);
                          }
                        }}
                        className="rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {testingMcpId === srv.id
                          ? lang === "zh-CN"
                            ? "测试中..."
                            : "Testing..."
                          : lang === "zh-CN"
                          ? "测试连通"
                          : "Test"}
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          const list = await api.agent.deleteMcpServer(srv.id);
                          setMcpServers(list);
                        }}
                        className="rounded-md p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                  {mcpTestTools[srv.id] && (
                    <div className="mt-2 flex flex-wrap gap-1.5 border-t border-slate-200/70 pt-2">
                      {mcpTestTools[srv.id].map((tl) => (
                        <span
                          key={tl.name}
                          title={tl.description}
                          className={`rounded-md border px-2 py-0.5 font-mono text-[10px] ${
                            tl.readonly
                              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                              : "border-amber-200 bg-amber-50 text-amber-800"
                          }`}
                        >
                          {tl.name} · {tl.readonly ? "只读自动" : "写确认"}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* v0.9 Lightweight Multimodal Semantic Engine */}
      <section className="space-y-4 rounded-2xl border border-blue-200/80 bg-white p-5 shadow-2xs">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 className="text-sm font-bold text-slate-900">
              {lang === "zh-CN"
                ? "多模态语义引擎与智能显存礼让 (v0.9)"
                : "Multimodal Semantic Engine & Smart VRAM Yield (v0.9)"}
            </h3>
            <p className="mt-0.5 text-xs text-slate-500">
              {lang === "zh-CN"
                ? "双轻量 ONNX（SigLIP2 多语种图文 + BGE-small-zh 文档分块）+ sqlite-vec；Strata 空闲时自动走 DirectML GPU，运行中无感退回 CPU。"
                : "Dual ONNX (SigLIP2 multilingual + BGE-small-zh doc chunks) + sqlite-vec; auto-yields DirectML GPU when Strata runs."}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <button
              type="button"
              disabled={semBusy}
              onClick={async () => {
                setSemBusy(true);
                try {
                  const res = await api.semanticUnload();
                  setSemStatus(res.status);
                  onNotify(
                    lang === "zh-CN"
                      ? res.unloaded
                        ? "已释放 ONNX 会话与显存"
                        : "当前无常驻 ONNX 会话"
                      : res.unloaded
                      ? "ONNX sessions unloaded"
                      : "No loaded ONNX sessions"
                  );
                } catch (err) {
                  onNotify(err instanceof Error ? err.message : String(err), "err");
                } finally {
                  setSemBusy(false);
                }
              }}
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {lang === "zh-CN" ? "释放 ONNX 显存" : "Unload ONNX"}
            </button>
            <button
              type="button"
              disabled={semBusy || !semStatus?.any_ready}
              onClick={async () => {
                setSemBusy(true);
                try {
                  await api.semanticIndex({ rebuild: false });
                  onNotify(
                    lang === "zh-CN"
                      ? "已启动全盘增量 Pass 3S 语义索引（可在顶部进度条查看）"
                      : "Incremental Pass 3S semantic indexing started"
                  );
                } catch (err) {
                  onNotify(err instanceof Error ? err.message : String(err), "err");
                } finally {
                  setSemBusy(false);
                }
              }}
              className="rounded-lg bg-blue-600 px-3 py-1.5 font-semibold text-white hover:bg-blue-700 disabled:opacity-45"
            >
              {lang === "zh-CN" ? "增量建全盘语义索引" : "Run Semantic Index"}
            </button>
          </div>
        </div>

        {/* Live Model Status Cards */}
        <div className="grid gap-3 md:grid-cols-2">
          {Object.values(semStatus?.models || {}).map((m) => (
            <div
              key={m.model_id}
              className={`rounded-xl border p-3 text-xs ${
                m.ready ? "border-emerald-200 bg-emerald-50/50" : "border-amber-200 bg-amber-50/50"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-900">
                  {lang === "zh-CN" ? m.display_name_zh : m.display_name_en}
                </span>
                <span
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                    m.ready ? "bg-emerald-600 text-white" : "bg-amber-500 text-white"
                  }`}
                >
                  {m.ready ? <CheckCircle2 className="h-3 w-3" /> : <XCircle className="h-3 w-3" />}
                  {m.ready ? (lang === "zh-CN" ? "已就绪" : "Ready") : lang === "zh-CN" ? "未安装" : "Missing"}
                </span>
              </div>
              <div className="mt-1 font-mono text-[10.5px] text-slate-500">
                {m.repo_id} · {m.embedding_dim}d · {formatBytes(m.total_bytes || m.expected_bytes)}
              </div>
              {m.missing_files.length > 0 && (
                <div className="mt-1 text-[10.5px] text-amber-800">
                  {lang === "zh-CN" ? "缺少：" : "Missing: "}
                  {m.missing_files.join(", ")}
                </div>
              )}
            </div>
          ))}
        </div>

        {/* Runtime Metrics */}
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <span className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            {lang === "zh-CN" ? "计划设备：" : "Device: "}
            <strong className="font-mono">{semStatus?.planned_provider || "—"}</strong>
          </span>
          <span className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            {lang === "zh-CN" ? "空闲显存：" : "Free VRAM: "}
            <strong className="font-mono">
              {semStatus?.free_vram_mb !== null && semStatus?.free_vram_mb !== undefined
                ? `${semStatus.free_vram_mb} MiB`
                : "N/A"}
            </strong>
          </span>
          <span className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            {lang === "zh-CN" ? "sqlite-vec：" : "sqlite-vec: "}
            <strong>{semStatus?.index?.vec_enabled ? "ON" : "numpy fallback"}</strong>
          </span>
          <span className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            {lang === "zh-CN" ? "已建向量：" : "Indexed: "}
            <strong className="tabular-nums font-mono">
              {semStatus?.index?.visual_vectors ?? 0} {lang === "zh-CN" ? "图" : "vis"} /{" "}
              {semStatus?.index?.doc_chunks ?? 0} {lang === "zh-CN" ? "文档块" : "chunks"}
            </strong>
          </span>
        </div>

        {/* Download Controls */}
        <div className="grid gap-3 rounded-xl border border-slate-200/80 bg-slate-50/70 p-3 text-xs md:grid-cols-2">
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "模型下载镜像源" : "Model Mirror URL"}
            </label>
            <input
              value={draft.semantic_mirror_url ?? "https://hf-mirror.com"}
              onChange={(e) => setDraft({ ...draft, semantic_mirror_url: e.target.value })}
              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px]"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "本地 ONNX 模型目录（留空使用默认目录）" : "Local ONNX Models Dir (blank = default)"}
            </label>
            <div className="flex gap-1.5">
              <input
                value={draft.semantic_models_dir ?? ""}
                onChange={(e) => setDraft({ ...draft, semantic_models_dir: e.target.value })}
                placeholder={semStatus?.models_dir || ""}
                className="flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px]"
              />
              <button
                type="button"
                onClick={() => setPickerTarget("semantic_models")}
                className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
              >
                {lang === "zh-CN" ? "浏览" : "Browse"}
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3 md:col-span-2">
            {semDownload?.state === "downloading" ? (
              <>
                <div className="flex-1">
                  <div className="mb-1 flex justify-between text-[11px] text-slate-600">
                    <span className="truncate font-mono">{semDownload.current_file}</span>
                    <span className="tabular-nums font-semibold">
                      {semDownload.progress_pct}% ({formatBytes(semDownload.downloaded_bytes)} /{" "}
                      {formatBytes(semDownload.total_bytes)})
                    </span>
                  </div>
                  <div className="h-2 overflow-hidden rounded-full bg-white ring-1 ring-slate-200">
                    <div
                      className="h-full rounded-full bg-blue-600 transition-all"
                      style={{ width: `${Math.min(100, semDownload.progress_pct)}%` }}
                    />
                  </div>
                </div>
                <button
                  type="button"
                  onClick={async () => {
                    const st = await api.semanticCancelDownload();
                    setSemDownload(st);
                  }}
                  className="rounded-lg border border-rose-200 bg-white px-3 py-1.5 font-medium text-rose-600 hover:bg-rose-50"
                >
                  {lang === "zh-CN" ? "取消下载" : "Cancel"}
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={async () => {
                  try {
                    const st = await api.semanticDownloadModels({
                      model_ids: ["siglip2", "bge_zh"],
                      mirror_url: draft.semantic_mirror_url || "https://hf-mirror.com",
                    });
                    setSemDownload(st);
                    onNotify(lang === "zh-CN" ? "已开始下载/校验 ONNX 模型" : "Model download started");
                  } catch (err) {
                    onNotify(err instanceof Error ? err.message : String(err), "err");
                  }
                }}
                className="rounded-lg bg-slate-900 px-3 py-1.5 font-semibold text-white hover:bg-slate-800"
              >
                {lang === "zh-CN" ? "一键从镜像下载/校验模型" : "Download / Verify Models"}
              </button>
            )}
            {semDownload?.error && (
              <span className="text-[11px] text-rose-600">{semDownload.error}</span>
            )}
          </div>
        </div>

        {/* Policy Settings */}
        <div className="grid gap-3 text-xs md:grid-cols-3">
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "显存调度策略" : "Device Policy"}
            </label>
            <select
              value={draft.semantic_device_policy ?? "auto"}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  semantic_device_policy: e.target.value as "auto" | "cpu" | "dml",
                })
              }
              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
            >
              <option value="auto">{lang === "zh-CN" ? "智能礼让 (Auto DirectML/CPU)" : "Auto (DirectML/CPU Yield)"}</option>
              <option value="cpu">{lang === "zh-CN" ? "仅 CPU（零显存占用）" : "CPU Only (0 VRAM)"}</option>
              <option value="dml">{lang === "zh-CN" ? "优先 DirectML GPU" : "Prefer DirectML GPU"}</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-700">
              {lang === "zh-CN" ? "闲置自动释放显存（分钟）" : "Idle Unload (min)"}
            </label>
            <input
              type="number"
              min={1}
              max={120}
              value={draft.semantic_idle_unload_minutes ?? 5}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  semantic_idle_unload_minutes: Math.max(1, Number(e.target.value) || 5),
                })
              }
              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
            />
          </div>
          <label className="flex cursor-pointer items-center gap-2 self-end rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 font-medium text-slate-700">
            <input
              type="checkbox"
              checked={draft.semantic_pass3s_enabled ?? true}
              onChange={(e) =>
                setDraft({ ...draft, semantic_pass3s_enabled: e.target.checked })
              }
              className="rounded border-slate-300 text-blue-600"
            />
            {lang === "zh-CN" ? "整盘扫描默认开启 Pass 3S" : "Enable Pass 3S by default"}
          </label>
        </div>
      </section>

      <FolderPickerModal
        open={pickerTarget !== null}
        initialPath={
          pickerTarget === "strata_data"
            ? draft.strata_data_dir
            : pickerTarget === "semantic_models"
            ? draft.semantic_models_dir || semStatus?.models_dir || ""
            : draft.destination_root
        }
        lang={lang}
        onClose={() => setPickerTarget(null)}
        onSelect={(p) => {
          if (pickerTarget === "strata_data") setDraft({ ...draft, strata_data_dir: p });
          else if (pickerTarget === "semantic_models") setDraft({ ...draft, semantic_models_dir: p });
          else if (pickerTarget === "dest") setDraft({ ...draft, destination_root: p });
        }}
      />
    </div>
  );
}
