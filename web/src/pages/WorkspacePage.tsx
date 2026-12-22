import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  Bot,
  Brain,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  FileSpreadsheet,
  FileText,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Loader2,
  Minimize2,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldAlert,
  Sparkles,
  Square,
  Trash2,
  Unlock,
  Wrench,
  X,
  Zap,
} from "lucide-react";
import { api, formatBytes, formatShortDate, streamAgentChat, streamAgentRegenerate } from "../api";
import { FolderPickerModal } from "../components/FolderPickerModal";
import { ItemDetailDrawer } from "../components/ItemDetailDrawer";
import { MarkdownView } from "../components/MarkdownView";
import type {
  AIHealth,
  AgentBatchProgress,
  AgentCitation,
  AgentContextStats,
  AgentMessage,
  AgentMode,
  AgentProposal,
  AgentSensitiveBlock,
  AgentSession,
  AgentStreamEvent,
  AgentTaskStep,
  AgentTraceStep,
  AppSettings,
  FileItem,
  Language,
  TaxonomyConfig,
  VolumeRecord,
} from "../types";

interface WorkspacePageProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  settings: AppSettings | null;
  aiHealth: AIHealth | null;
  refreshSignal: number;
  initialScopePath?: string;
  onConsumeInitialScopePath?: () => void;
  onAiChecked: (health: AIHealth) => void;
  onSettingsSaved?: (s: AppSettings) => void;
  onRefresh: () => void;
  onNavigate: (tab: string) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

interface QuickStarter {
  id: string;
  titleZh: string;
  titleEn: string;
  descZh: string;
  descEn: string;
  promptZh: string;
  promptEn: string;
  mode: AgentMode;
}

const QUICK_STARTERS: QuickStarter[] = [
  {
    id: "disk-audit",
    titleZh: "跨盘空间与大文件/重复排查",
    titleEn: "Cross-Disk Space & Duplicates",
    descZh: "统计各硬盘分布、占用最多的 Top-10 大文件及重复文件可回收空间",
    descEn: "Summarize disk usage, top 10 largest files, and reclaimable duplicates",
    promptZh: "请统计目前所有已入库硬盘和各类型文件的数量与空间占用，列出体积最大的前 10 个文件，并分析重复文件可清理的空间。",
    promptEn: "Summarize total counts and storage by volume and media kind, list the top 10 largest files, and calculate reclaimable duplicate space.",
    mode: "fast",
  },
  {
    id: "spreadsheet-sum",
    titleZh: "发票与 Excel / CSV 汇总统计",
    titleEn: "Invoice & Spreadsheet Aggregation",
    descZh: "查找表格或台账，按类别精确计算 sum/avg/count 并导出汇总表",
    descEn: "Find Excel/CSV files, filter rows, compute exact sums and group totals",
    promptZh: "请帮我检索入库及挂载路径下的 Excel 或 CSV 表格/发票清单文件，先列出有哪些表格，再等我确认后读取并汇总关键金额与分类统计。",
    promptEn: "Search for Excel or CSV spreadsheets in my library and attached paths, list what you find, and summarize their totals.",
    mode: "fast",
  },
  {
    id: "folder-brief",
    titleZh: "指定目录资料大纲与简报",
    titleEn: "Folder Knowledge Brief",
    descZh: "梳理目录下主要文档、视频、设计素材的结构与核心内容摘要",
    descEn: "Summarize documents, videos, and assets inside your indexed or attached folders",
    promptZh: "请列出当前作用域内各目录和硬盘的资料概览，按重点主题帮我梳理一份清晰的资料清单与内容简报。",
    promptEn: "List the indexed folders and volumes in scope and produce a clear structured brief of the key materials.",
    mode: "fast",
  },
  {
    id: "doc-diff",
    titleZh: "两份文档 / 合同条款差异对比",
    titleEn: "Compare Two Documents",
    descZh: "精准对比两份 Word / PDF / Markdown 的增删改段落差异",
    descEn: "Structured line/clause diff across Word, PDF, or Markdown files",
    promptZh: "请先帮我搜索出名称最相近或带版本号的两份文档（如合同、方案或报告），列出候选让我确认，或直接对比最新两版的内容差异。",
    promptEn: "Find candidate document versions in my library (contracts, specs, reports) and compare their differences.",
    mode: "deep",
  },
  {
    id: "visual-pick",
    titleZh: "按视觉特征挑素材并生成归档提案",
    titleEn: "Visual Asset Picker & Archive Plan",
    descZh: "按横竖屏、4K、透明底、配色筛选图片/视频，并生成可撤销整理提案",
    descEn: "Filter assets by resolution/orientation/alpha and propose a reversible move plan",
    promptZh: "请帮我检索所有已入库的 4K 素材或带透明通道的 PNG 设计素材，列出清单，并询问我想按什么目录结构生成归档移动提案。",
    promptEn: "Search my library for 4K assets or transparent PNG design files, summarize them, and prepare an organization proposal.",
    mode: "fast",
  },
  {
    id: "rule-or-edit",
    titleZh: "一句话建自动规则或修改文本",
    titleEn: "Create Rule or Edit Text File",
    descZh: "用自然语言生成 Rulebook 自动分类规则（含命中测试），或精准修订 MD/JSON",
    descEn: "Draft a Rulebook v2 rule with live match simulation or propose a text patch",
    promptZh: "我想用一句话创建一条自动分类规则（或者修订某个 Markdown/JSON 文档）。请先查看我现有的规则或最近文档，给出建议模板。",
    promptEn: "Help me create an automated classification rule or edit a Markdown/JSON file based on my existing workspace.",
    mode: "fast",
  },
];

const PROPOSAL_KIND_LABELS: Record<AgentProposal["kind"], { zh: string; en: string; color: string }> = {
  file_ops: { zh: "文件变更提案", en: "File Operations", color: "bg-blue-50 text-blue-700 border-blue-200" },
  metadata_update: { zh: "元数据更新", en: "Metadata Update", color: "bg-indigo-50 text-indigo-700 border-indigo-200" },
  write_report: { zh: "导出新报告", en: "Write Report", color: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  edit_text: { zh: "文本补丁编辑", en: "Edit Text File", color: "bg-amber-50 text-amber-800 border-amber-200" },
  create_rule: { zh: "新建自动规则", en: "Create Rule", color: "bg-violet-50 text-violet-700 border-violet-200" },
  organize_strategy: { zh: "分类整理策略", en: "Organize Strategy", color: "bg-cyan-50 text-cyan-800 border-cyan-200" },
  mcp_call: { zh: "外部 MCP 调用", en: "External MCP Call", color: "bg-fuchsia-50 text-fuchsia-800 border-fuchsia-200" },
};

export function WorkspacePage({
  lang,
  taxonomy,
  settings,
  aiHealth,
  refreshSignal,
  initialScopePath,
  onConsumeInitialScopePath,
  onAiChecked,
  onSettingsSaved,
  onRefresh,
  onNavigate,
  onNotify,
}: WorkspacePageProps) {
  const isZh = lang === "zh-CN";

  const [sessions, setSessions] = useState<AgentSession[]>([]);
  const [sessionsLoaded, setSessionsLoaded] = useState(false);
  const [activeSessionId, setActiveSessionId] = useState<string>("");
  const [activeSession, setActiveSession] = useState<AgentSession | null>(null);
  const [messages, setMessages] = useState<AgentMessage[]>([]);
  const [proposals, setProposals] = useState<AgentProposal[]>([]);
  const [volumes, setVolumes] = useState<VolumeRecord[]>([]);

  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [mode, setMode] = useState<AgentMode>("fast");
  const [inputText, setInputText] = useState("");
  const [streaming, setStreaming] = useState(false);

  // Live streaming buffer for the in-progress assistant turn
  const [liveReasoning, setLiveReasoning] = useState("");
  const [liveContent, setLiveContent] = useState("");
  const [liveTrace, setLiveTrace] = useState<AgentTraceStep[]>([]);
  const [liveRunningTool, setLiveRunningTool] = useState<{ name: string; args: string } | null>(null);
  const [liveSensitiveBlocks, setLiveSensitiveBlocks] = useState<AgentSensitiveBlock[]>([]);
  const [livePlan, setLivePlan] = useState<AgentTaskStep[]>([]);
  const [liveBatchProgress, setLiveBatchProgress] = useState<AgentBatchProgress | null>(null);
  const [contextStats, setContextStats] = useState<AgentContextStats | null>(null);
  const [compacting, setCompacting] = useState(false);
  const [summaryExpanded, setSummaryExpanded] = useState(false);

  // Scoped folders/volumes UI states
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [fileAttachOpen, setFileAttachOpen] = useState(false);
  const [fileAttachInput, setFileAttachInput] = useState("");
  const [volumeDropdownOpen, setVolumeDropdownOpen] = useState(false);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");
  const [startingStrata, setStartingStrata] = useState(false);

  // Citation detail drawer
  const [inspectItem, setInspectItem] = useState<FileItem | null>(null);
  const [expandedTraceMsg, setExpandedTraceMsg] = useState<Record<string, boolean>>({});
  const [expandedReasonMsg, setExpandedReasonMsg] = useState<Record<string, boolean>>({});
  const [expandedPropPreview, setExpandedPropPreview] = useState<Record<string, boolean>>({});
  const [busyProposalId, setBusyProposalId] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const chatBottomRef = useRef<HTMLDivElement | null>(null);
  const attachingInitialRef = useRef<string>("");

  const loadSessionsAndVolumes = useCallback(async () => {
    try {
      const [sessList, vols] = await Promise.all([
        api.agent.listSessions(),
        api.listVolumes().catch(() => [] as VolumeRecord[]),
      ]);
      setSessions(sessList);
      setVolumes(vols);
      if (sessList.length > 0 && !activeSessionId) {
        setActiveSessionId(sessList[0].id);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSessionsLoaded(true);
    }
  }, [activeSessionId, onNotify]);

  useEffect(() => {
    loadSessionsAndVolumes();
  }, [loadSessionsAndVolumes, refreshSignal]);

  const loadSessionDetail = useCallback(
    async (sid: string) => {
      if (!sid) {
        setActiveSession(null);
        setMessages([]);
        setProposals([]);
        setContextStats(null);
        return;
      }
      try {
        const res = await api.agent.getSessionMessages(sid);
        setActiveSession(res.session);
        setMode(res.session.mode);
        setMessages(res.messages);
        setProposals(res.proposals);
        if (res.context_stats) setContextStats(res.context_stats);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      }
    },
    [onNotify]
  );

  useEffect(() => {
    if (activeSessionId) {
      loadSessionDetail(activeSessionId);
    }
  }, [activeSessionId, loadSessionDetail]);

  // Pre-attach folder/path navigated from Branch D of WorkbenchPage
  useEffect(() => {
    const clean = initialScopePath?.trim();
    if (!clean || !sessionsLoaded) return;
    if (attachingInitialRef.current === clean) return;
    attachingInitialRef.current = clean;
    (async () => {
      try {
        if (activeSessionId) {
          const updated = await api.agent.attachPath(activeSessionId, clean);
          setActiveSession(updated);
          setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
        } else {
          const created = await api.agent.createSession({ mode, attached_paths: [clean] });
          setSessions((prev) => [created, ...prev]);
          setActiveSessionId(created.id);
          setActiveSession(created);
        }
        onNotify(isZh ? `已带入 AI 工作区分析范围：${clean}` : `Attached to AI Workspace: ${clean}`);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      } finally {
        attachingInitialRef.current = "";
        onConsumeInitialScopePath?.();
      }
    })();
  }, [initialScopePath, sessionsLoaded, activeSessionId, mode, isZh, onNotify, onConsumeInitialScopePath]);

  useEffect(() => {
    chatBottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, liveContent, liveTrace.length, proposals.length]);

  const ensureSession = async (overrideMode?: AgentMode): Promise<AgentSession> => {
    if (activeSession) return activeSession;
    const created = await api.agent.createSession({ mode: overrideMode || mode });
    setSessions((prev) => [created, ...prev]);
    setActiveSessionId(created.id);
    setActiveSession(created);
    return created;
  };

  const handleNewSession = async () => {
    if (streaming) return;
    try {
      const created = await api.agent.createSession({ mode });
      setSessions((prev) => [created, ...prev]);
      setActiveSessionId(created.id);
      setActiveSession(created);
      setMessages([]);
      setProposals([]);
      setLiveSensitiveBlocks([]);
      setLivePlan([]);
      setLiveBatchProgress(null);
      setContextStats(null);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleDeleteSession = async (sid: string) => {
    try {
      await api.agent.deleteSession(sid);
      setSessions((prev) => prev.filter((s) => s.id !== sid));
      if (activeSessionId === sid) {
        const rest = sessions.filter((s) => s.id !== sid);
        const nextId = rest[0]?.id || "";
        setActiveSessionId(nextId);
        if (!nextId) {
          setActiveSession(null);
          setMessages([]);
          setProposals([]);
        }
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleSaveRename = async (sid: string) => {
    const clean = renameText.trim();
    setRenamingId(null);
    if (!clean) return;
    try {
      const updated = await api.agent.updateSession(sid, { title: clean });
      setSessions((prev) => prev.map((s) => (s.id === sid ? updated : s)));
      if (activeSession?.id === sid) setActiveSession(updated);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleModeChange = async (nextMode: AgentMode) => {
    setMode(nextMode);
    if (activeSession) {
      try {
        const updated = await api.agent.updateSession(activeSession.id, { mode: nextMode });
        setActiveSession(updated);
      } catch {
        // non-fatal
      }
    }
  };

  const handleToggleVolumeScope = async (vid: string) => {
    const sess = await ensureSession();
    const cur = new Set(sess.scope?.volume_ids || []);
    if (cur.has(vid)) cur.delete(vid);
    else cur.add(vid);
    try {
      const updated = await api.agent.updateSession(sess.id, {
        volume_ids: Array.from(cur),
      });
      setActiveSession(updated);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleClearVolumeScope = async () => {
    if (!activeSession) return;
    try {
      const updated = await api.agent.updateSession(activeSession.id, { volume_ids: [] });
      setActiveSession(updated);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleAttachPath = async (rawPath: string) => {
    const clean = rawPath.trim();
    if (!clean) return;
    try {
      const sess = await ensureSession();
      const updated = await api.agent.attachPath(sess.id, clean);
      setActiveSession(updated);
      setFileAttachInput("");
      setFileAttachOpen(false);
      onNotify(isZh ? `已挂载到当前对话作用域：${clean}` : `Attached: ${clean}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleDetachPath = async (p: string) => {
    if (!activeSession) return;
    try {
      const updated = await api.agent.detachPath(activeSession.id, p);
      setActiveSession(updated);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const sendPrompt = async (promptText: string, overrideMode?: AgentMode) => {
    const clean = promptText.trim();
    if (!clean || streaming) return;

    const targetMode = overrideMode || mode;
    if (overrideMode && overrideMode !== mode) setMode(overrideMode);

    let sess: AgentSession;
    try {
      sess = await ensureSession(targetMode);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
      return;
    }

    const optimisticUserMsg: AgentMessage = {
      id: `tmp_user_${Date.now()}`,
      session_id: sess.id,
      role: "user",
      content: clean,
      reasoning_content: "",
      trace: [],
      citations: [],
      usage: {},
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUserMsg]);
    setInputText("");
    setStreaming(true);
    setLiveReasoning("");
    setLiveContent("");
    setLiveTrace([]);
    setLiveRunningTool(null);
    setLiveSensitiveBlocks([]);
    setLivePlan([]);
    setLiveBatchProgress(null);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    const handleStreamEv = (ev: AgentStreamEvent) => {
      if (ev.type === "reasoning_delta") {
        setLiveReasoning((prev) => prev + ev.text);
      } else if (ev.type === "content_delta") {
        setLiveContent((prev) => prev + ev.text);
      } else if (ev.type === "tool_start") {
        setLiveRunningTool({ name: ev.name, args: ev.args_summary });
      } else if (ev.type === "tool_result") {
        setLiveRunningTool(null);
        setLiveBatchProgress(null);
        setLiveTrace((prev) => [
          ...prev,
          {
            step: ev.step,
            call_id: ev.call_id,
            name: ev.name,
            args_summary: ev.args_summary,
            ok: ev.ok,
            elapsed_ms: ev.elapsed_ms,
            summary: ev.summary,
          },
        ]);
      } else if (ev.type === "plan_updated") {
        setLivePlan(ev.steps);
      } else if (ev.type === "batch_progress") {
        setLiveBatchProgress({
          current: ev.current,
          total: ev.total,
          filename: ev.filename,
        });
      } else if (ev.type === "compacted") {
        if (ev.context_stats) setContextStats(ev.context_stats);
        onNotify(
          isZh
            ? `上下文已自动压缩（归纳了早期 ${ev.compacted_count} 条对话以保持 32K 最佳性能）`
            : `Auto-compacted ${ev.compacted_count} earlier messages`
        );
      } else if (ev.type === "sensitive_blocked") {
        setLiveSensitiveBlocks((prev) => [...prev, ev.block]);
      } else if (ev.type === "proposal_created") {
        setProposals((prev) => {
          if (prev.some((p) => p.id === ev.proposal.id)) return prev;
          return [...prev, ev.proposal];
        });
      } else if (ev.type === "error") {
        onNotify(ev.error, "err");
      } else if (ev.type === "done") {
        setLiveRunningTool(null);
        setLiveBatchProgress(null);
        setLiveReasoning("");
        setLiveContent("");
        setLiveTrace([]);
        if (ev.context_stats) setContextStats(ev.context_stats);
        loadSessionDetail(sess.id);
        api.agent.listSessions().then(setSessions).catch(() => {});
      }
    };

    try {
      await streamAgentChat(sess.id, { message: clean, mode: targetMode }, handleStreamEv, ctrl.signal);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      }
      await loadSessionDetail(sess.id);
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setLiveRunningTool(null);
      setLiveBatchProgress(null);
    }
  };

  const handleRegenerateLast = async () => {
    if (!activeSession || streaming) return;
    setStreaming(true);
    setLiveReasoning("");
    setLiveContent("");
    setLiveTrace([]);
    setLiveRunningTool(null);
    setLiveSensitiveBlocks([]);
    setLivePlan([]);
    setLiveBatchProgress(null);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    try {
      await streamAgentRegenerate(
        activeSession.id,
        { mode },
        (ev) => {
          if (ev.type === "reasoning_delta") setLiveReasoning((p) => p + ev.text);
          else if (ev.type === "content_delta") setLiveContent((p) => p + ev.text);
          else if (ev.type === "tool_start") setLiveRunningTool({ name: ev.name, args: ev.args_summary });
          else if (ev.type === "tool_result") {
            setLiveRunningTool(null);
            setLiveBatchProgress(null);
            setLiveTrace((p) => [
              ...p,
              {
                step: ev.step,
                call_id: ev.call_id,
                name: ev.name,
                args_summary: ev.args_summary,
                ok: ev.ok,
                elapsed_ms: ev.elapsed_ms,
                summary: ev.summary,
              },
            ]);
          } else if (ev.type === "plan_updated") setLivePlan(ev.steps);
          else if (ev.type === "batch_progress")
            setLiveBatchProgress({ current: ev.current, total: ev.total, filename: ev.filename });
          else if (ev.type === "sensitive_blocked")
            setLiveSensitiveBlocks((p) => [...p, ev.block]);
          else if (ev.type === "proposal_created")
            setProposals((p) => (p.some((x) => x.id === ev.proposal.id) ? p : [...p, ev.proposal]));
          else if (ev.type === "error") onNotify(ev.error, "err");
          else if (ev.type === "done") {
            setLiveRunningTool(null);
            setLiveBatchProgress(null);
            setLiveReasoning("");
            setLiveContent("");
            setLiveTrace([]);
            if (ev.context_stats) setContextStats(ev.context_stats);
            loadSessionDetail(activeSession.id);
          }
        },
        ctrl.signal
      );
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      }
      await loadSessionDetail(activeSession.id);
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setLiveRunningTool(null);
      setLiveBatchProgress(null);
    }
  };

  const handleManualCompact = async () => {
    if (!activeSession || streaming || compacting) return;
    setCompacting(true);
    try {
      const res = await api.agent.compactSession(activeSession.id);
      setActiveSession(res.session);
      setContextStats(res.context_stats);
      onNotify(
        res.compacted_count > 0
          ? isZh
            ? `已压缩 ${res.compacted_count} 条早期消息`
            : `Compacted ${res.compacted_count} messages`
          : isZh
          ? "当前活跃消息较少，无需压缩"
          : "Context already compact"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setCompacting(false);
    }
  };

  const handleToggleHarnessSetting = async (
    key: "harness_auto_memory" | "harness_auto_skills",
    val: boolean
  ) => {
    if (!settings) return;
    try {
      const saved = await api.saveSettings({ ...settings, [key]: val });
      onSettingsSaved?.(saved);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleStopStream = async () => {
    if (activeSession) {
      api.agent.cancelTurn(activeSession.id).catch(() => {});
    }
    abortRef.current?.abort();
  };

  const handleUnlockSensitive = async (block: AgentSensitiveBlock) => {
    if (!activeSession) return;
    try {
      const updated = await api.agent.unlockSensitive(activeSession.id, {
        item_id: block.item_id,
        path: block.path,
      });
      setActiveSession(updated);
      setLiveSensitiveBlocks((prev) =>
        prev.filter((b) => !(b.item_id === block.item_id && b.path === block.path))
      );
      onNotify(
        isZh
          ? `已授权本次会话读取「${block.name}」，可点击继续或重新提问`
          : `Unlocked "${block.name}" for this session`
      );
      await sendPrompt(
        isZh
          ? `我已授权本次会话读取敏感文件「${block.name}」，请继续读取并回答刚才的问题。`
          : `I have unlocked "${block.name}" for this session. Please proceed with reading and answering.`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleProposalAction = async (
    prop: AgentProposal,
    action: "confirm" | "reject" | "undo"
  ) => {
    setBusyProposalId(prop.id);
    try {
      if (action === "confirm") {
        const res = await api.agent.confirmProposal(prop.id);
        setProposals((prev) => prev.map((p) => (p.id === prop.id ? res.proposal : p)));
        onNotify(isZh ? `已执行提案：${prop.title}` : `Applied: ${prop.title}`);
        onRefresh();
      } else if (action === "reject") {
        const res = await api.agent.rejectProposal(prop.id);
        setProposals((prev) => prev.map((p) => (p.id === prop.id ? res.proposal : p)));
      } else {
        const res = await api.agent.undoProposal(prop.id);
        setProposals((prev) => prev.map((p) => (p.id === prop.id ? res.proposal : p)));
        onNotify(isZh ? `已撤销提案变更并恢复原状` : `Proposal rolled back`);
        onRefresh();
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setBusyProposalId(null);
    }
  };

  const handleCiteClick = async (cit: AgentCitation) => {
    if (!cit.is_online) {
      onNotify(
        isZh
          ? `该文件位于离线硬盘「${cit.volume_label || cit.volume_id}」，接入硬盘并刷新后可打开原件。`
          : `File is on offline disk "${cit.volume_label || cit.volume_id}".`,
        "err"
      );
      return;
    }
    if (cit.item_id) {
      try {
        const fullItem = await api.getItem(cit.item_id);
        setInspectItem(fullItem);
        return;
      } catch {
        // fallback to reveal
      }
    }
    if (activeSession && cit.path) {
      try {
        await api.agent.revealPath(activeSession.id, cit.path);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      }
    }
  };

  const handleRevealCitation = async (cit: AgentCitation) => {
    if (!cit.is_online) {
      onNotify(
        isZh
          ? `硬盘「${cit.volume_label || cit.volume_id}」当前离线`
          : `Disk "${cit.volume_label || cit.volume_id}" is offline`,
        "err"
      );
      return;
    }
    try {
      if (cit.item_id) {
        await api.revealItem(cit.item_id);
      } else if (activeSession && cit.path) {
        await api.agent.revealPath(activeSession.id, cit.path);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const handleStartStrata = async () => {
    setStartingStrata(true);
    try {
      await api.startStrata();
      const h = await api.checkAi();
      onAiChecked(h);
      onNotify(isZh ? "Strata 本地模型已启动并就绪" : "Strata local model started");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setStartingStrata(false);
    }
  };

  const proposalsByMsgId = useMemo(() => {
    const map = new Map<string, AgentProposal[]>();
    const unlinked: AgentProposal[] = [];
    for (const p of proposals) {
      if (p.message_id) {
        const arr = map.get(p.message_id) || [];
        arr.push(p);
        map.set(p.message_id, arr);
      } else {
        unlinked.push(p);
      }
    }
    return { map, unlinked };
  }, [proposals]);

  const selectedVolIds = activeSession?.scope?.volume_ids || [];
  const attachedPaths = activeSession?.scope?.attached_paths || [];
  const strataReady = Boolean(aiHealth?.reachable && aiHealth?.active_model_installed);

  const renderProposalCard = (prop: AgentProposal) => {
    const badge = PROPOSAL_KIND_LABELS[prop.kind] || PROPOSAL_KIND_LABELS.file_ops;
    const isExpanded = expandedPropPreview[prop.id] ?? prop.status === "pending";
    const rows = Array.isArray(prop.preview?.rows)
      ? (prop.preview.rows as Array<Record<string, unknown>>)
      : [];
    const diffText = typeof prop.preview?.diff === "string" ? prop.preview.diff : "";
    const contentPreview =
      typeof prop.preview?.content_preview === "string" ? prop.preview.content_preview : "";
    const rulePreview =
      prop.preview?.rule && typeof prop.preview.rule === "object"
        ? (prop.preview.rule as Record<string, unknown>)
        : null;
    const stratRules = Array.isArray(prop.preview?.rules)
      ? (prop.preview.rules as Array<Record<string, unknown>>)
      : [];
    const busy = busyProposalId === prop.id;

    return (
      <div
        key={prop.id}
        className="mt-3 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50/80 px-3.5 py-2.5">
          <div className="flex items-center gap-2">
            <span
              className={`rounded-md border px-2 py-0.5 text-[10px] font-semibold ${badge.color}`}
            >
              {isZh ? badge.zh : badge.en}
            </span>
            <span className="text-xs font-semibold text-slate-800">{prop.title}</span>
          </div>
          <div className="flex items-center gap-2">
            {prop.status === "applied" && (
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                <Check className="h-3 w-3" />
                {isZh ? "已执行" : "Applied"}
              </span>
            )}
            {prop.status === "reverted" && (
              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                {isZh ? "已撤销还原" : "Reverted"}
              </span>
            )}
            {prop.status === "rejected" && (
              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-500">
                {isZh ? "已取消" : "Dismissed"}
              </span>
            )}
            <button
              type="button"
              onClick={() =>
                setExpandedPropPreview((prev) => ({ ...prev, [prop.id]: !isExpanded }))
              }
              className="text-[11px] text-slate-500 hover:text-slate-800"
            >
              {isExpanded ? (isZh ? "收起详情" : "Hide") : isZh ? "展开预览" : "Preview"}
            </button>
          </div>
        </div>

        <div className="px-3.5 py-2.5">
          <p className="text-xs text-slate-600">{prop.summary}</p>

          {isExpanded && rows.length > 0 && (
            <div className="mt-2.5 max-h-56 overflow-auto rounded-lg border border-slate-200">
              <table className="min-w-full divide-y divide-slate-200 text-left text-[11px]">
                <thead className="bg-slate-50 text-slate-500">
                  <tr>
                    <th className="px-2.5 py-1.5 font-medium">{isZh ? "动作/对象" : "Action"}</th>
                    <th className="px-2.5 py-1.5 font-medium">{isZh ? "变更前" : "Before"}</th>
                    <th className="px-2.5 py-1.5 font-medium">{isZh ? "变更后" : "After"}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 bg-white">
                  {rows.slice(0, 40).map((r, ri) => (
                    <tr key={ri}>
                      <td className="whitespace-nowrap px-2.5 py-1.5 font-medium text-slate-700">
                        {String(r.action || r.name || "-")}
                      </td>
                      <td className="max-w-[240px] truncate px-2.5 py-1.5 font-mono text-[10px] text-slate-500">
                        {typeof r.before === "object" ? JSON.stringify(r.before) : String(r.before || "-")}
                      </td>
                      <td className="max-w-[260px] truncate px-2.5 py-1.5 font-mono text-[10px] text-blue-700">
                        {typeof r.after === "object" ? JSON.stringify(r.after) : String(r.after || "-")}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {isExpanded && diffText && (
            <pre className="mt-2.5 max-h-64 overflow-auto rounded-lg border border-slate-200 bg-slate-900 p-3 font-mono text-[10.5px] leading-relaxed text-slate-100">
              {diffText}
            </pre>
          )}

          {isExpanded && contentPreview && (
            <pre className="mt-2.5 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg border border-slate-200 bg-slate-50 p-3 font-mono text-[11px] text-slate-700">
              {contentPreview}
            </pre>
          )}

          {isExpanded && rulePreview && (
            <div className="mt-2.5 rounded-lg border border-violet-100 bg-violet-50/40 p-2.5 text-[11px] text-slate-700">
              <div>
                <span className="font-semibold">{isZh ? "规则名称：" : "Rule: "}</span>
                {String(rulePreview.name || "")} · {isZh ? "预计命中 " : "Matched "}
                <span className="font-bold text-violet-700">
                  {String(prop.preview?.matched_count ?? 0)}
                </span>{" "}
                {isZh ? "个文件" : "files"}
              </div>
              {Array.isArray(prop.preview?.sample_matches) &&
                prop.preview.sample_matches.length > 0 && (
                  <div className="mt-1 text-[10.5px] text-slate-500">
                    {isZh ? "命中示例：" : "Samples: "}
                    {(prop.preview.sample_matches as string[]).join(" · ")}
                  </div>
                )}
            </div>
          )}

          {isExpanded && stratRules.length > 0 && (
            <div className="mt-2.5 space-y-1 rounded-lg border border-cyan-100 bg-cyan-50/40 p-2.5 text-[11px] text-slate-700">
              {stratRules.map((sr, sri) => (
                <div key={sri} className="flex items-center justify-between gap-2">
                  <span className="font-medium">{String(sr.label || "")}</span>
                  <span className="font-mono text-[10px] text-cyan-800">
                    {String(sr.template || "")}
                  </span>
                </div>
              ))}
            </div>
          )}

          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5">
            <span className="text-[10.5px] text-slate-400">
              {isZh
                ? "安全护栏：默认保留原修改/创建时间 · 全程支持一键撤销 · 严禁硬删除"
                : "Safety: preserves mtime/ctime · 1-click Undo · no hard delete"}
            </span>

            <div className="flex items-center gap-2">
              {prop.kind === "organize_strategy" && (
                <button
                  type="button"
                  onClick={() => onNavigate("workbench")}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50"
                >
                  <ExternalLink className="h-3 w-3" />
                  {isZh ? "去 5 步工作台微调" : "Open Workbench"}
                </button>
              )}

              {prop.status === "pending" && (
                <>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleProposalAction(prop, "reject")}
                    className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                  >
                    {isZh ? "取消" : "Dismiss"}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleProposalAction(prop, "confirm")}
                    className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                  >
                    {busy ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Check className="h-3 w-3" />
                    )}
                    {isZh ? "确认执行" : "Confirm & Apply"}
                  </button>
                </>
              )}

              {prop.status === "applied" && prop.batch_id && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => handleProposalAction(prop, "undo")}
                  className="inline-flex items-center gap-1 rounded-lg border border-amber-200 bg-amber-50 px-3 py-1 text-[11px] font-semibold text-amber-800 hover:bg-amber-100 disabled:opacity-50"
                >
                  {busy ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <RotateCcw className="h-3 w-3" />
                  )}
                  {isZh ? "一键撤销" : "Undo"}
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="flex h-full min-h-[540px] overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs">
      {/* Left Sessions Sidebar */}
      {sidebarOpen && (
        <aside className="flex w-64 shrink-0 flex-col border-r border-slate-200 bg-slate-50/60">
          <div className="flex items-center justify-between border-b border-slate-200 px-3 py-3">
            <div className="flex items-center gap-2">
              <Bot className="h-4 w-4 text-blue-600" />
              <span className="text-xs font-bold text-slate-800">
                {isZh ? "历史分析会话" : "AI Sessions"}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setSidebarOpen(false)}
              className="rounded-md p-1 text-slate-400 hover:bg-slate-200/70 hover:text-slate-700"
              title={isZh ? "收起会话栏" : "Collapse"}
            >
              <PanelLeftClose className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="p-2.5">
            <button
              type="button"
              disabled={streaming}
              onClick={handleNewSession}
              className="flex w-full items-center justify-center gap-1.5 rounded-xl bg-blue-600 px-3 py-2 text-xs font-semibold text-white shadow-xs hover:bg-blue-700 disabled:opacity-50"
            >
              <Plus className="h-3.5 w-3.5" />
              {isZh ? "新建资料分析对话" : "New AI Chat"}
            </button>
          </div>

          <div className="flex-1 space-y-1 overflow-y-auto px-2 pb-3">
            {sessions.length === 0 && (
              <div className="px-2 py-6 text-center text-[11px] text-slate-400">
                {isZh ? "暂无历史会话，点击上方或右侧模板即可开始。" : "No sessions yet."}
              </div>
            )}
            {sessions.map((s) => {
              const active = s.id === activeSessionId;
              return (
                <div
                  key={s.id}
                  className={`group flex items-center justify-between rounded-xl px-2.5 py-2 text-xs transition ${
                    active
                      ? "bg-white font-medium text-blue-700 shadow-xs ring-1 ring-slate-200"
                      : "text-slate-600 hover:bg-white/70"
                  }`}
                >
                  {renamingId === s.id ? (
                    <input
                      autoFocus
                      value={renameText}
                      onChange={(e) => setRenameText(e.target.value)}
                      onBlur={() => handleSaveRename(s.id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") handleSaveRename(s.id);
                        if (e.key === "Escape") setRenamingId(null);
                      }}
                      className="w-full rounded border border-blue-300 bg-white px-1.5 py-0.5 text-xs text-slate-800 outline-none"
                    />
                  ) : (
                    <button
                      type="button"
                      onClick={() => !streaming && setActiveSessionId(s.id)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="truncate text-xs">
                        {s.title || (isZh ? "未命名对话" : "Untitled chat")}
                      </div>
                      <div className="mt-0.5 flex items-center gap-1.5 text-[10px] text-slate-400">
                        <span>{s.mode === "deep" ? (isZh ? "深度" : "Deep") : isZh ? "快速" : "Fast"}</span>
                        <span>·</span>
                        <span>{formatShortDate(s.updated_at)}</span>
                      </div>
                    </button>
                  )}

                  {renamingId !== s.id && (
                    <div className="ml-1 hidden shrink-0 items-center gap-0.5 group-hover:flex">
                      <button
                        type="button"
                        onClick={() => {
                          setRenamingId(s.id);
                          setRenameText(s.title);
                        }}
                        className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                        title={isZh ? "重命名" : "Rename"}
                      >
                        <Pencil className="h-3 w-3" />
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDeleteSession(s.id)}
                        className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                        title={isZh ? "删除" : "Delete"}
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </aside>
      )}

      {/* Main Workspace Panel */}
      <section className="flex min-w-0 flex-1 flex-col bg-white">
        {/* Top Context Bar */}
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            {!sidebarOpen && (
              <button
                type="button"
                onClick={() => setSidebarOpen(true)}
                className="rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50"
                title={isZh ? "展开会话栏" : "Open sessions"}
              >
                <PanelLeftOpen className="h-4 w-4" />
              </button>
            )}

            {/* Mode toggle */}
            <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
              <button
                type="button"
                onClick={() => handleModeChange("fast")}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                  mode === "fast"
                    ? "bg-white text-blue-700 shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Zap className="h-3 w-3" />
                {isZh ? "快速模式" : "Fast"}
              </button>
              <button
                type="button"
                onClick={() => handleModeChange("deep")}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                  mode === "deep"
                    ? "bg-white text-indigo-700 shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Brain className="h-3 w-3" />
                {isZh ? "深度分析" : "Deep Think"}
              </button>
            </div>

            {/* Volume Scope Dropdown */}
            <div className="relative">
              <button
                type="button"
                onClick={() => setVolumeDropdownOpen((o) => !o)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
              >
                <HardDrive className="h-3.5 w-3.5 text-slate-500" />
                {selectedVolIds.length === 0
                  ? isZh
                    ? "作用域：全部已入库盘"
                    : "Scope: All Indexed Disks"
                  : isZh
                  ? `已选 ${selectedVolIds.length} 块硬盘`
                  : `${selectedVolIds.length} Disk(s)`}
                <ChevronDown className="h-3 w-3 text-slate-400" />
              </button>

              {volumeDropdownOpen && (
                <div className="absolute left-0 z-30 mt-1 w-64 rounded-xl border border-slate-200 bg-white p-2 shadow-lg">
                  <div className="mb-1 flex items-center justify-between px-1.5 py-1 text-[10px] font-semibold text-slate-400">
                    <span>{isZh ? "限定检索硬盘" : "Filter Disks"}</span>
                    <button
                      type="button"
                      onClick={handleClearVolumeScope}
                      className="text-blue-600 hover:underline"
                    >
                      {isZh ? "全部" : "All"}
                    </button>
                  </div>
                  {volumes.length === 0 ? (
                    <div className="px-2 py-2 text-[11px] text-slate-400">
                      {isZh ? "暂无已登记硬盘" : "No volumes registered"}
                    </div>
                  ) : (
                    <div className="max-h-48 space-y-1 overflow-y-auto">
                      {volumes.map((v) => {
                        const checked = selectedVolIds.includes(v.volume_id);
                        return (
                          <label
                            key={v.volume_id}
                            className="flex cursor-pointer items-center justify-between rounded-lg px-2 py-1.5 text-xs hover:bg-slate-50"
                          >
                            <span className="flex items-center gap-2 truncate">
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => handleToggleVolumeScope(v.volume_id)}
                                className="rounded border-slate-300"
                              />
                              <span
                                className={`h-2 w-2 shrink-0 rounded-full ${
                                  v.is_online ? "bg-emerald-500" : "bg-amber-400"
                                }`}
                              />
                              <span className="truncate font-medium text-slate-700">
                                {v.label || v.last_mount_letter || v.volume_id}
                              </span>
                            </span>
                            <span className="ml-1 shrink-0 font-mono text-[10px] text-slate-400">
                              {v.files_indexed}
                            </span>
                          </label>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Attach Folder / File */}
            <button
              type="button"
              onClick={() => setFolderPickerOpen(true)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
            >
              <FolderPlus className="h-3.5 w-3.5 text-blue-600" />
              {isZh ? "+ 挂载文件夹" : "+ Attach Folder"}
            </button>

            <button
              type="button"
              onClick={() => setFileAttachOpen((v) => !v)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
            >
              <FileText className="h-3.5 w-3.5 text-slate-500" />
              {isZh ? "+ 挂载单文件" : "+ Attach File"}
            </button>
          </div>

          {/* Harness Toggles, 32K Context Gauge & Strata Status */}
          <div className="flex flex-wrap items-center gap-2">
            {settings && (
              <>
                <button
                  type="button"
                  onClick={() =>
                    handleToggleHarnessSetting(
                      "harness_auto_memory",
                      !(settings.harness_auto_memory ?? true)
                    )
                  }
                  className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-medium transition ${
                    (settings.harness_auto_memory ?? true)
                      ? "border-blue-200 bg-blue-50 text-blue-700"
                      : "border-slate-200 bg-slate-50 text-slate-400"
                  }`}
                  title={isZh ? "对话后静默提炼偏好记忆并动态注入" : "Auto dynamic memory"}
                >
                  <Sparkles className="h-3 w-3" />
                  {isZh ? "自动记忆" : "Memory"}
                </button>
                <button
                  type="button"
                  onClick={() =>
                    handleToggleHarnessSetting(
                      "harness_auto_skills",
                      !(settings.harness_auto_skills ?? true)
                    )
                  }
                  className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-medium transition ${
                    (settings.harness_auto_skills ?? true)
                      ? "border-violet-200 bg-violet-50 text-violet-700"
                      : "border-slate-200 bg-slate-50 text-slate-400"
                  }`}
                  title={isZh ? "允许模型按需加载 .zhengli/skills 专业规范" : "Auto skill packs"}
                >
                  <BookOpen className="h-3 w-3" />
                  Skills
                </button>
              </>
            )}

            {contextStats && (
              <div className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 font-mono text-[10.5px] text-slate-600">
                <span>
                  {(contextStats.used_tokens / 1000).toFixed(1)}K /{" "}
                  {Math.round(contextStats.context_window / 1024)}K
                </span>
                {activeSession && contextStats.active_messages > 6 && (
                  <button
                    type="button"
                    disabled={compacting || streaming}
                    onClick={handleManualCompact}
                    title={isZh ? "压缩早期上下文" : "Compact context"}
                    className="ml-0.5 rounded p-0.5 text-blue-600 hover:bg-blue-100 disabled:opacity-40"
                  >
                    {compacting ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Minimize2 className="h-3 w-3" />
                    )}
                  </button>
                )}
              </div>
            )}

            {strataReady ? (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-700">
                <span className="h-2 w-2 rounded-full bg-emerald-500" />
                Strata · {settings?.ai_model || "Qwen4-35B-A3B"}
              </span>
            ) : (
              <button
                type="button"
                disabled={startingStrata}
                onClick={handleStartStrata}
                className="inline-flex items-center gap-1 rounded-lg bg-amber-500 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-amber-600 disabled:opacity-60"
              >
                {startingStrata ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Play className="h-3 w-3" />
                )}
                {isZh ? "一键启动 Strata 模型" : "Start Strata"}
              </button>
            )}
          </div>
        </header>

        {/* File Attach Input Drawer + Attached Chips */}
        {(fileAttachOpen || attachedPaths.length > 0) && (
          <div className="border-b border-slate-100 bg-slate-50/70 px-4 py-2">
            {fileAttachOpen && (
              <div className="mb-2 flex items-center gap-2">
                <input
                  value={fileAttachInput}
                  onChange={(e) => setFileAttachInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") handleAttachPath(fileAttachInput);
                  }}
                  placeholder={
                    isZh
                      ? "粘贴任意本机文件夹或完整文件路径（例如 D:\\Work\\2026发票.xlsx）"
                      : "Paste local file or folder path..."
                  }
                  className="flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-800 outline-none focus:border-blue-500"
                />
                <button
                  type="button"
                  onClick={() => handleAttachPath(fileAttachInput)}
                  className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
                >
                  {isZh ? "挂载" : "Attach"}
                </button>
                <button
                  type="button"
                  onClick={() => setFileAttachOpen(false)}
                  className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            )}

            {attachedPaths.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[10.5px] font-medium text-slate-500">
                  {isZh ? "临时挂载范围：" : "Attached:"}
                </span>
                {attachedPaths.map((ap) => (
                  <span
                    key={ap}
                    className="inline-flex items-center gap-1 rounded-md border border-blue-200 bg-blue-50 px-2 py-0.5 font-mono text-[10.5px] text-blue-800"
                  >
                    <FolderOpen className="h-3 w-3 shrink-0" />
                    <span className="max-w-[240px] truncate" title={ap}>
                      {ap}
                    </span>
                    <button
                      type="button"
                      onClick={() => handleDetachPath(ap)}
                      className="rounded p-0.5 hover:bg-blue-200/70"
                    >
                      <X className="h-2.5 w-2.5" />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Messages & Empty Starter Area */}
        <div className="flex-1 overflow-y-auto px-5 py-4">
          {messages.length === 0 && !streaming ? (
            <div className="mx-auto max-w-3xl py-6">
              <div className="mb-6 text-center">
                <div className="mx-auto mb-3 flex h-11 w-11 items-center justify-center rounded-2xl bg-blue-50 text-blue-600">
                  <Sparkles className="h-5 w-5" />
                </div>
                <h2 className="text-base font-bold text-slate-900">
                  {isZh
                    ? "Zhengli AI 智能工作区（本地 Harness · 0 额外显存）"
                    : "Zhengli AI Workspace (Local Harness · 0 Extra VRAM)"}
                </h2>
                <p className="mt-1 text-xs text-slate-500">
                  {isZh
                    ? "基于 Qwen4 + FTS5 跨盘索引与实时文件深读器：查空间、算表格、读 PDF/Word、看图问答、并在您确认后安全更改磁盘文件。"
                    : "Powered by Qwen4 + FTS5 + on-demand deep readers with full confirmation & Undo."}
                </p>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {QUICK_STARTERS.map((card) => (
                  <button
                    key={card.id}
                    type="button"
                    onClick={() => sendPrompt(isZh ? card.promptZh : card.promptEn, card.mode)}
                    className="group rounded-xl border border-slate-200 bg-slate-50/50 p-3.5 text-left transition hover:border-blue-300 hover:bg-blue-50/30"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-800 group-hover:text-blue-700">
                        {isZh ? card.titleZh : card.titleEn}
                      </span>
                      <span className="rounded bg-white px-1.5 py-0.5 text-[10px] text-slate-400 ring-1 ring-slate-200">
                        {card.mode === "deep" ? (isZh ? "深度" : "Deep") : isZh ? "快速" : "Fast"}
                      </span>
                    </div>
                    <p className="mt-1.5 text-[11px] leading-relaxed text-slate-500">
                      {isZh ? card.descZh : card.descEn}
                    </p>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="mx-auto max-w-4xl space-y-5">
              {messages.map((msg) => {
                if (msg.role === "user") {
                  return (
                    <div key={msg.id} className="flex justify-end">
                      <div className="max-w-[82%] whitespace-pre-wrap rounded-2xl rounded-tr-sm bg-blue-600 px-4 py-2.5 text-xs leading-relaxed text-white shadow-xs">
                        {msg.content}
                      </div>
                    </div>
                  );
                }

                const msgProposals = proposalsByMsgId.map.get(msg.id) || [];
                const showReason = expandedReasonMsg[msg.id] ?? false;
                const showTrace = expandedTraceMsg[msg.id] ?? false;
                const cachedTokens = Number(msg.usage?.cached_tokens || 0);

                return (
                  <div key={msg.id} className="space-y-2">
                    <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
                      {/* Thinking / Reasoning Collapsible */}
                      {msg.reasoning_content && (
                        <div className="mb-2.5 rounded-lg border border-indigo-100 bg-indigo-50/40 px-3 py-1.5">
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedReasonMsg((p) => ({ ...p, [msg.id]: !showReason }))
                            }
                            className="flex w-full items-center justify-between text-[11px] font-medium text-indigo-700"
                          >
                            <span className="flex items-center gap-1.5">
                              <Brain className="h-3.5 w-3.5" />
                              {isZh ? "模型深度思考过程" : "Reasoning Trace"}
                            </span>
                            {showReason ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                          </button>
                          {showReason && (
                            <pre className="mt-1.5 max-h-48 overflow-auto whitespace-pre-wrap border-t border-indigo-100 pt-1.5 font-sans text-[11px] leading-relaxed text-indigo-900/80">
                              {msg.reasoning_content}
                            </pre>
                          )}
                        </div>
                      )}

                      {/* Tool Call Trace Collapsible */}
                      {msg.trace && msg.trace.length > 0 && (
                        <div className="mb-3 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-1.5">
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedTraceMsg((p) => ({ ...p, [msg.id]: !showTrace }))
                            }
                            className="flex w-full items-center justify-between text-[11px] font-medium text-slate-600"
                          >
                            <span className="flex items-center gap-1.5">
                              <Wrench className="h-3.5 w-3.5 text-slate-500" />
                              {isZh
                                ? `已执行 ${msg.trace.length} 步本地工具调用`
                                : `${msg.trace.length} tool step(s)`}
                              {cachedTokens > 0 && (
                                <span className="rounded bg-emerald-50 px-1.5 py-0.5 font-mono text-[10px] text-emerald-700">
                                  KV cached {cachedTokens} tok
                                </span>
                              )}
                            </span>
                            {showTrace ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                          </button>
                          {showTrace && (
                            <div className="mt-2 space-y-1 border-t border-slate-200/80 pt-2">
                              {msg.trace.map((st, idx) => (
                                <div
                                  key={`${st.call_id}-${idx}`}
                                  className="flex items-start justify-between gap-2 rounded bg-white px-2.5 py-1.5 text-[11px] ring-1 ring-slate-200/70"
                                >
                                  <div className="min-w-0 flex-1">
                                    <span className="font-mono font-semibold text-slate-800">
                                      {st.name}
                                    </span>
                                    {st.args_summary && (
                                      <span className="ml-1.5 font-mono text-[10px] text-slate-400">
                                        {st.args_summary}
                                      </span>
                                    )}
                                    <div className="mt-0.5 text-[10.5px] text-slate-500">
                                      {st.summary}
                                    </div>
                                  </div>
                                  <span
                                    className={`shrink-0 font-mono text-[10px] ${
                                      st.ok ? "text-emerald-600" : "text-amber-600"
                                    }`}
                                  >
                                    {st.elapsed_ms} ms
                                  </span>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )}

                      {/* Answer Markdown */}
                      <MarkdownView
                        text={msg.content}
                        citations={msg.citations}
                        onCiteClick={handleCiteClick}
                      />

                      {/* Grounded Citations */}
                      {msg.citations && msg.citations.length > 0 && (
                        <div className="mt-3 border-t border-slate-100 pt-2.5">
                          <div className="mb-1.5 text-[10.5px] font-semibold text-slate-400">
                            {isZh ? "引用文件与盘符出处：" : "Referenced Files:"}
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {msg.citations.map((cit) => (
                              <div
                                key={`${cit.index}-${cit.ref}`}
                                className="inline-flex items-center overflow-hidden rounded-lg border border-slate-200 bg-slate-50 text-[11px]"
                              >
                                <button
                                  type="button"
                                  onClick={() => handleCiteClick(cit)}
                                  title={cit.path}
                                  className="inline-flex items-center gap-1.5 px-2 py-1 text-slate-700 hover:bg-blue-50 hover:text-blue-700"
                                >
                                  <span className="font-mono font-bold text-blue-600">
                                    [{cit.index}]
                                  </span>
                                  <span className="max-w-[180px] truncate font-medium">
                                    {cit.name}
                                  </span>
                                  {cit.size_bytes > 0 && (
                                    <span className="text-[10px] text-slate-400">
                                      {formatBytes(cit.size_bytes)}
                                    </span>
                                  )}
                                  {!cit.is_online && (
                                    <span className="rounded bg-amber-100 px-1 py-0.5 text-[9.5px] font-semibold text-amber-800">
                                      {isZh ? "离线" : "Offline"}
                                    </span>
                                  )}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => handleRevealCitation(cit)}
                                  title={isZh ? "在资源管理器显示" : "Reveal in Explorer"}
                                  className="border-l border-slate-200 px-1.5 py-1 text-slate-400 hover:bg-slate-200/70 hover:text-slate-700"
                                >
                                  <FolderOpen className="h-3 w-3" />
                                </button>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* Bottom Export, Regenerate & Copy Bar */}
                      {!msg.id.startsWith("tmp_") && (
                        <div className="mt-3 flex flex-wrap items-center justify-end gap-2 border-t border-slate-100 pt-2">
                          {messages[messages.length - 1]?.id === msg.id && !streaming && (
                            <button
                              type="button"
                              onClick={handleRegenerateLast}
                              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                            >
                              <RefreshCw className="h-3 w-3" />
                              {isZh ? "重新生成" : "Regenerate"}
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => {
                              navigator.clipboard.writeText(msg.content);
                              onNotify(isZh ? "已复制回答文本" : "Copied");
                            }}
                            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                          >
                            <Copy className="h-3 w-3" />
                            {isZh ? "复制" : "Copy"}
                          </button>
                          <a
                            href={api.agent.exportMessageUrl(msg.id, "md")}
                            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                          >
                            <Download className="h-3 w-3" />
                            Markdown
                          </a>
                          <a
                            href={api.agent.exportMessageUrl(msg.id, "csv")}
                            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                          >
                            <FileSpreadsheet className="h-3 w-3" />
                            CSV
                          </a>
                        </div>
                      )}
                    </div>

                    {/* Linked Action Proposals */}
                    {msgProposals.map(renderProposalCard)}
                  </div>
                );
              })}

              {/* Unlinked proposals created during an active stream */}
              {proposalsByMsgId.unlinked.map(renderProposalCard)}

              {/* Sensitive File Unlock Banners */}
              {liveSensitiveBlocks.map((blk, i) => (
                <div
                  key={`${blk.item_id}-${blk.path}-${i}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900"
                >
                  <div className="flex items-center gap-2">
                    <ShieldAlert className="h-4 w-4 shrink-0 text-amber-600" />
                    <span>
                      {isZh
                        ? `检测到敏感文件「${blk.name}」，已默认拦截原文内容读取。`
                        : `Sensitive file "${blk.name}" blocked from model reading by default.`}
                    </span>
                  </div>
                  <button
                    type="button"
                    disabled={streaming}
                    onClick={() => handleUnlockSensitive(blk)}
                    className="inline-flex items-center gap-1 rounded-lg bg-amber-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-amber-700 disabled:opacity-50"
                  >
                    <Unlock className="h-3 w-3" />
                    {isZh ? "仅本次会话授权读取并继续" : "Unlock for This Session"}
                  </button>
                </div>
              ))}

              {/* Compacted Early History Summary Banner */}
              {activeSession?.summary_text && (
                <div className="rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2 text-[11px] text-slate-600">
                  <button
                    type="button"
                    onClick={() => setSummaryExpanded((v) => !v)}
                    className="flex w-full items-center justify-between font-medium text-slate-700"
                  >
                    <span className="flex items-center gap-1.5">
                      <Minimize2 className="h-3.5 w-3.5 text-blue-600" />
                      {isZh ? "已自动压缩早期对话摘要（保留关键事实与出处）" : "Compacted Early Context Summary"}
                    </span>
                    {summaryExpanded ? (
                      <ChevronDown className="h-3.5 w-3.5" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5" />
                    )}
                  </button>
                  {summaryExpanded && (
                    <div className="mt-2 whitespace-pre-wrap border-t border-slate-200 pt-2 text-[11px] leading-relaxed text-slate-600">
                      {activeSession.summary_text}
                    </div>
                  )}
                </div>
              )}

              {/* Active Task Plan Checklist */}
              {livePlan.length > 0 && (
                <div className="rounded-xl border border-blue-200 bg-blue-50/40 px-3.5 py-2.5">
                  <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold text-blue-800">
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    {isZh ? "任务执行进度清单" : "Task Execution Plan"}
                  </div>
                  <div className="grid gap-1 sm:grid-cols-2">
                    {livePlan.map((step, sidx) => (
                      <div key={sidx} className="flex items-center gap-1.5 text-[11px] text-slate-700">
                        <span
                          className={`h-2 w-2 shrink-0 rounded-full ${
                            step.status === "done"
                              ? "bg-emerald-500"
                              : step.status === "in_progress"
                              ? "bg-blue-500 animate-pulse"
                              : "bg-slate-300"
                          }`}
                        />
                        <span className={step.status === "done" ? "line-through text-slate-400" : ""}>
                          {step.title}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Active Streaming Buffer */}
              {streaming && (
                <div className="rounded-2xl border border-blue-200 bg-blue-50/20 p-4 shadow-xs">
                  {liveBatchProgress && (
                    <div className="mb-2.5 flex items-center justify-between rounded-lg border border-blue-200 bg-white px-3 py-1.5 text-[11px] text-blue-800">
                      <span className="flex items-center gap-2 truncate">
                        <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" />
                        {isZh
                          ? `正在批量提炼第 ${liveBatchProgress.current}/${liveBatchProgress.total} 份：`
                          : `Batch extracting ${liveBatchProgress.current}/${liveBatchProgress.total}: `}
                        <strong className="truncate font-mono">{liveBatchProgress.filename}</strong>
                      </span>
                      <span className="ml-2 shrink-0 font-mono text-[10px] text-blue-600">
                        {Math.round((liveBatchProgress.current / Math.max(1, liveBatchProgress.total)) * 100)}%
                      </span>
                    </div>
                  )}
                  {liveReasoning && (
                    <div className="mb-2.5 rounded-lg border border-indigo-100 bg-indigo-50/50 p-2.5">
                      <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-indigo-700">
                        <Brain className="h-3.5 w-3.5 animate-pulse" />
                        {isZh ? "深度思考中..." : "Thinking..."}
                      </div>
                      <pre className="max-h-36 overflow-auto whitespace-pre-wrap font-sans text-[11px] text-indigo-900/80">
                        {liveReasoning}
                      </pre>
                    </div>
                  )}

                  {(liveTrace.length > 0 || liveRunningTool) && (
                    <div className="mb-2.5 space-y-1 rounded-lg border border-slate-200 bg-slate-50/80 p-2.5 text-[11px]">
                      {liveTrace.map((st, idx) => (
                        <div key={idx} className="flex items-center justify-between text-slate-600">
                          <span className="truncate font-mono">
                            ✓ {st.name} {st.summary ? `— ${st.summary}` : ""}
                          </span>
                          <span className="ml-2 shrink-0 font-mono text-[10px] text-slate-400">
                            {st.elapsed_ms}ms
                          </span>
                        </div>
                      ))}
                      {liveRunningTool && (
                        <div className="flex items-center gap-2 font-mono text-blue-700">
                          <Loader2 className="h-3 w-3 animate-spin" />
                          <span>
                            {liveRunningTool.name} {liveRunningTool.args}
                          </span>
                        </div>
                      )}
                    </div>
                  )}

                  {liveContent ? (
                    <MarkdownView text={liveContent} />
                  ) : (
                    !liveRunningTool &&
                    !liveReasoning && (
                      <div className="flex items-center gap-2 text-xs text-slate-500">
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-600" />
                        {isZh ? "正在调取本地模型与文件索引..." : "Consulting local model..."}
                      </div>
                    )
                  )}
                </div>
              )}

              <div ref={chatBottomRef} />
            </div>
          )}
        </div>

        {/* Bottom Composer */}
        <footer className="border-t border-slate-200 bg-slate-50/60 px-4 py-3">
          {!strataReady && (
            <div className="mx-auto mb-2 flex max-w-4xl items-center gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-800">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-600" />
              <span>
                {isZh
                  ? "本地 Strata 模型当前未在线，点击右上角「一键启动 Strata 模型」后即可开始多步资料分析。"
                  : "Strata local server is offline. Click Start Strata above."}
              </span>
            </div>
          )}

          <div className="mx-auto flex max-w-4xl items-end gap-2">
            <textarea
              rows={2}
              value={inputText}
              disabled={streaming}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  sendPrompt(inputText);
                }
              }}
              placeholder={
                isZh
                  ? "输入想查询、统计、对比、看图或整理磁盘文件的需求…（Enter 发送，Shift+Enter 换行）"
                  : "Ask about your local files, spreadsheets, PDFs, images, or propose file organization..."
              }
              className="max-h-40 min-h-[46px] flex-1 resize-y rounded-xl border border-slate-300 bg-white px-3.5 py-2.5 text-xs leading-relaxed text-slate-800 outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-500/15 disabled:bg-slate-100"
            />
            {streaming ? (
              <button
                type="button"
                onClick={handleStopStream}
                className="inline-flex h-[46px] shrink-0 items-center gap-1.5 rounded-xl bg-rose-600 px-4 text-xs font-semibold text-white hover:bg-rose-700"
              >
                <Square className="h-3.5 w-3.5 fill-current" />
                {isZh ? "停止生成" : "Stop"}
              </button>
            ) : (
              <button
                type="button"
                disabled={!inputText.trim()}
                onClick={() => sendPrompt(inputText)}
                className="inline-flex h-[46px] shrink-0 items-center gap-1.5 rounded-xl bg-blue-600 px-4 text-xs font-semibold text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Send className="h-3.5 w-3.5" />
                {isZh ? "发送" : "Send"}
              </button>
            )}
          </div>
        </footer>
      </section>

      {/* Folder Picker Modal for attaching arbitrary local directory */}
      <FolderPickerModal
        open={folderPickerOpen}
        lang={lang}
        onClose={() => setFolderPickerOpen(false)}
        onSelect={(selectedDir) => {
          setFolderPickerOpen(false);
          handleAttachPath(selectedDir);
        }}
      />

      {/* High-res File Preview & Override Drawer for clicked indexed Citations */}
      <ItemDetailDrawer
        item={inspectItem}
        taxonomy={taxonomy}
        lang={lang}
        blurSensitive={settings?.blur_sensitive_thumbnails ?? true}
        onClose={() => setInspectItem(null)}
        onUpdated={(updated) => setInspectItem(updated)}
        onActionDone={onRefresh}
        onNotify={onNotify}
      />
    </div>
  );
}
