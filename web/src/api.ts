import type {
  AIHealth,
  AgentContextStats,
  AgentMessage,
  AgentMode,
  AgentProposal,
  AgentSession,
  AgentStreamEvent,
  AppSettings,
  McpExportConfig,
  McpServerConfig,
  ArchiveMode,
  ClassificationStrategy,
  DiskAuditReport,
  DiskDuplicatesResponse,
  DiskLargeFilesResponse,
  DiskOverviewResponse,
  DiskQuarantineResult,
  DiskSpaceTreeResponse,
  DuplicateReport,
  DuplicateVerifyResult,
  ExecuteResult,
  ExecutionBatch,
  FileContentPreview,
  FileItem,
  Language,
  PlanTreeResponse,
  ProposedSubcategory,
  QuarantinedBatch,
  RuleItem,
  RulePackInfo,
  RuleSimulationResult,
  ScanJob,
  SemanticDownloadStatus,
  SemanticImageSearchResponse,
  SemanticSearchResponse,
  SemanticSimilarClustersResponse,
  SemanticStatus,
  StatsData,
  StrataAutoStopStatus,
  StrataInventory,
  StrategyApplyResponse,
  StrategyPreset,
  TaxonomyConfig,
  TaxonomyPresetInfo,
  VolumeInspectResult,
  VolumeRecord,
  VolumeRefreshResult,
  VolumeSyncResult,
  WatchedFolder,
  WatcherStatus,
} from "./types";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const body = await resp.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      // ignore non-json errors
    }
    throw new Error(detail);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  health: (checkAi = false) =>
    req<{
      ok: boolean;
      version: string;
      data_dir: string;
      fts_tokenizer: string;
      capabilities: Record<string, unknown>;
      watcher: WatcherStatus;
      ai: AIHealth | null;
    }>(`/api/health?check_ai=${checkAi}`),
  stats: () => req<StatsData>("/api/stats"),
  checkAi: (override?: AppSettings) =>
    req<AIHealth>("/api/ai/check", {
      method: "POST",
      body: override ? JSON.stringify(override) : undefined,
    }),
  strataInfo: () => req<StrataInventory>("/api/ai/strata/info"),
  startStrata: (override?: AppSettings) =>
    req<{
      ok: boolean;
      started: boolean;
      already_running: boolean;
      needs_model_install: boolean;
      executable: string;
      pid: number | null;
      install_command: string;
      health: AIHealth;
      error: string;
    }>("/api/ai/start-strata", {
      method: "POST",
      body: override ? JSON.stringify(override) : undefined,
    }),
  stopStrata: (override?: AppSettings) =>
    req<{
      ok: boolean;
      stopped?: boolean;
      already_stopped?: boolean;
      method?: string;
      pids?: number[];
      health?: AIHealth;
      auto_stop?: StrataAutoStopStatus;
      message?: string;
      error?: string;
    }>("/api/ai/stop-strata", {
      method: "POST",
      body: override ? JSON.stringify(override) : undefined,
    }),
  strataAutoStopStatus: (probe = false) =>
    req<StrataAutoStopStatus>(`/api/ai/auto-stop?probe=${probe}`),

  getSettings: () => req<AppSettings>("/api/settings"),
  saveSettings: (s: AppSettings) =>
    req<AppSettings>("/api/settings", { method: "PUT", body: JSON.stringify(s) }),

  getTaxonomy: () => req<TaxonomyConfig>("/api/taxonomy"),
  saveTaxonomy: (t: TaxonomyConfig) =>
    req<TaxonomyConfig>("/api/taxonomy", { method: "PUT", body: JSON.stringify(t) }),
  resetTaxonomy: () => req<TaxonomyConfig>("/api/taxonomy/reset", { method: "POST" }),
  listTaxonomyPresets: () => req<TaxonomyPresetInfo[]>("/api/taxonomy/presets"),
  applyTaxonomyPreset: (presetId: string) =>
    req<TaxonomyConfig>(`/api/taxonomy/preset/${encodeURIComponent(presetId)}`, { method: "POST" }),

  auditDisk: (body: { source_dir: string; recursive?: boolean }) =>
    req<DiskAuditReport>("/api/audit/disk", {
      method: "POST",
      body: JSON.stringify({ recursive: true, ...body }),
    }),

  getPlanTree: (params?: {
    status?: string;
    job_id?: string;
    volume_id?: string;
    category_id?: string;
    q?: string;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.job_id) qs.set("job_id", params.job_id);
    if (params?.volume_id) qs.set("volume_id", params.volume_id);
    if (params?.category_id) qs.set("category_id", params.category_id);
    if (params?.q) qs.set("q", params.q);
    if (params?.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<PlanTreeResponse>(`/api/plan/tree${suffix}`);
  },
  planTreeAction: (body: {
    item_ids: string[];
    action: "approve" | "skip" | "needs_review" | "reassign";
    category_id?: string;
    subcategory_id?: string;
  }) =>
    req<{ updated: number }>("/api/plan/tree/action", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listProposals: (status = "pending") =>
    req<ProposedSubcategory[]>(`/api/proposals?status=${encodeURIComponent(status)}`),
  approveProposal: (
    id: string,
    body: { label_zh?: string; label_en?: string; merge_into_sub_id?: string }
  ) =>
    req<{ proposal: ProposedSubcategory; reassigned_items: number }>(
      `/api/proposals/${id}/approve`,
      { method: "POST", body: JSON.stringify(body) }
    ),
  rejectProposal: (id: string) =>
    req<ProposedSubcategory>(`/api/proposals/${id}/reject`, { method: "POST" }),

  listJobs: () => req<ScanJob[]>("/api/jobs"),
  startScan: (body: {
    source_dir: string;
    dest_root: string;
    in_place: boolean;
    recursive: boolean;
    action_mode: "move" | "copy";
    use_ai: boolean;
  }) => req<ScanJob>("/api/jobs/scan", { method: "POST", body: JSON.stringify(body) }),
  pauseJob: (id: string) => req<ScanJob>(`/api/jobs/${id}/pause`, { method: "POST" }),
  resumeJob: (id: string) => req<ScanJob>(`/api/jobs/${id}/resume`, { method: "POST" }),
  cancelJob: (id: string) => req<ScanJob>(`/api/jobs/${id}/cancel`, { method: "POST" }),

  listItems: (params: Record<string, string | number | boolean | undefined | null>) => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v === undefined || v === null || v === "") continue;
      qs.set(k, String(v));
    }
    return req<{ items: FileItem[]; total: number; limit: number; offset: number }>(
      `/api/items?${qs.toString()}`
    );
  },
  getItem: (id: string) => req<FileItem>(`/api/items/${id}`),
  getFileContentPreview: (itemId: string, sheet?: string) => {
    const qs = sheet ? `?sheet=${encodeURIComponent(sheet)}` : "";
    return req<FileContentPreview>(
      `/api/items/${encodeURIComponent(itemId)}/content-preview${qs}`
    );
  },
  patchItem: (id: string, body: Record<string, unknown>) =>
    req<FileItem>(`/api/items/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  bulkUpdate: (body: {
    item_ids: string[];
    status?: "needs_review" | "approved" | "skipped";
    category_id?: string;
    subcategory_id?: string;
    rename_enabled?: boolean;
    planned_action?: "move" | "copy";
  }) => req<{ updated: number }>("/api/items/bulk-update", { method: "POST", body: JSON.stringify(body) }),
  saveRuleFromItem: (
    id: string,
    body: { match_by: "extension" | "keyword" | "folder_ext"; keyword?: string; name?: string }
  ) => req<RuleItem>(`/api/items/${id}/save-rule`, { method: "POST", body: JSON.stringify(body) }),
  reclassifyItems: (body: {
    item_ids?: string[];
    include_all_fallback?: boolean;
    use_ai?: boolean;
    skip_rules?: boolean;
  }) =>
    req<{
      total: number;
      updated: number;
      failed: number;
      ai_reachable: boolean;
      items: FileItem[];
    }>("/api/items/reclassify", { method: "POST", body: JSON.stringify(body) }),
  approveHighConf: (min_confidence?: number) =>
    req<{ approved: number; threshold_pct: number }>("/api/items/approve-high-conf", {
      method: "POST",
      body: JSON.stringify(min_confidence === undefined ? {} : { min_confidence }),
    }),
  executeItems: (body: {
    item_ids?: string[];
    include_all_approved?: boolean;
    action_override?: "move" | "copy";
    archive_mode?: ArchiveMode;
    preserve_mtime?: boolean;
    preserve_ctime?: boolean;
    sync_disk_memory?: boolean;
  }) =>
    req<ExecuteResult>("/api/items/execute", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  quarantineItem: (id: string) => req(`/api/items/${id}/quarantine`, { method: "POST" }),
  trashItem: (id: string) => req(`/api/items/${id}/trash`, { method: "POST" }),
  revealItem: (id: string) => req(`/api/items/${id}/reveal`, { method: "POST" }),

  duplicates: (phashThreshold?: number) =>
    req<DuplicateReport>(
      phashThreshold === undefined
        ? "/api/duplicates"
        : `/api/duplicates?phash_threshold=${phashThreshold}`
    ),
  dismissDuplicates: (item_ids: string[], kind = "any") =>
    req<{ dismissed_pairs: number }>("/api/duplicates/dismiss", {
      method: "POST",
      body: JSON.stringify({ item_ids, kind }),
    }),
  quarantineAllExact: () =>
    req<{ batch_id: string; total: number; succeeded: number; failed: number }>(
      "/api/duplicates/quarantine-all-exact",
      { method: "POST" }
    ),

  listRules: () => req<RuleItem[]>("/api/rules"),
  createRule: (body: Partial<RuleItem>) =>
    req<RuleItem>("/api/rules", { method: "POST", body: JSON.stringify(body) }),
  patchRule: (id: string, body: Partial<RuleItem>) =>
    req<RuleItem>(`/api/rules/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteRule: (id: string) => req(`/api/rules/${id}`, { method: "DELETE" }),
  seedRules: () => req<{ created: number }>("/api/rules/seed-presets", { method: "POST" }),
  applyRulesNow: () => req<{ scanned: number; matched: number }>("/api/rules/apply", { method: "POST" }),
  simulateRule: (body: {
    rule?: Partial<RuleItem> | null;
    use_all_rules?: boolean;
    limit?: number;
  }) =>
    req<RuleSimulationResult>("/api/rules/simulate", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  exportRules: (format: "yaml" | "json" = "yaml") =>
    req<{ format: string; content: string; count: number }>(
      `/api/rules/export?format=${encodeURIComponent(format)}`
    ),
  importRules: (body: {
    content: string;
    format?: "auto" | "yaml" | "json";
    replace?: boolean;
  }) =>
    req<{ imported: number; skipped: number }>("/api/rules/import", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listRulePacks: () => req<RulePackInfo[]>("/api/rules/packs"),
  seedRulePack: (packId: string) =>
    req<{ created: number; pack_id?: string }>(
      `/api/rules/seed-pack/${encodeURIComponent(packId)}`,
      { method: "POST" }
    ),
  runMaintenance: () =>
    req<{
      orphan_thumbs_removed: number;
      thumbs_reclaimed_bytes: number;
      db: { bytes_before: number; bytes_after: number; reclaimed_bytes: number };
    }>("/api/maintenance/cleanup", { method: "POST" }),

  listWatches: () => req<WatchedFolder[]>("/api/watches"),
  upsertWatch: (body: Partial<WatchedFolder>) =>
    req<WatchedFolder>("/api/watches", { method: "POST", body: JSON.stringify(body) }),
  deleteWatch: (id: string) => req(`/api/watches/${id}`, { method: "DELETE" }),
  startWatcher: () => req<WatcherStatus>("/api/watcher/start", { method: "POST" }),
  stopWatcher: () => req<WatcherStatus>("/api/watcher/stop", { method: "POST" }),

  listBatches: () => req<ExecutionBatch[]>("/api/batches"),
  undoBatch: (id: string) =>
    req<{ batch_id: string; reverted: number; failed: number }>(`/api/batches/${id}/undo`, {
      method: "POST",
    }),
  undoTransaction: (id: string) =>
    req<{ tx_id: string; ok: boolean; reason?: string }>(`/api/transactions/${id}/undo`, {
      method: "POST",
    }),

  listDirs: (path = "") =>
    req<{
      current: string;
      parent: string;
      shortcuts: Array<{ name: string; path: string }>;
      dirs: Array<{ name: string; path: string }>;
    }>(`/api/fs/list?path=${encodeURIComponent(path)}`),

  // v0.5 Physical Volumes & Disk Memory
  listVolumes: (refresh = false) =>
    req<VolumeRecord[]>(`/api/volumes?refresh=${refresh ? "true" : "false"}`),
  refreshVolumes: () =>
    req<VolumeRefreshResult>("/api/volumes/refresh", { method: "POST" }),
  inspectVolume: (path: string) =>
    req<VolumeInspectResult>("/api/volumes/inspect", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  syncVolume: (id: string, direction: "both" | "export" | "import" = "both") =>
    req<VolumeSyncResult>(`/api/volumes/${encodeURIComponent(id)}/sync`, {
      method: "POST",
      body: JSON.stringify({ direction }),
    }),
  patchVolume: (
    id: string,
    patch: {
      label?: string;
      default_archive_mode?: ArchiveMode | string;
      default_rename_enabled?: boolean;
      preserve_ctime?: boolean;
    }
  ) =>
    req<VolumeRecord>(`/api/volumes/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  // v0.5 Dynamic Classification Strategy (Qwen4 + Heuristic)
  listStrategyPresets: (lang?: Language) => {
    const qs = lang ? `?lang=${encodeURIComponent(lang)}` : "";
    return req<StrategyPreset[]>(`/api/strategy/presets${qs}`);
  },
  proposeStrategy: (body: {
    job_id?: string;
    item_ids?: string[];
    volume_id?: string;
    use_ai?: boolean;
    force_new?: boolean;
    preset_id?: string;
    max_depth?: number;
    merge_scatter_threshold?: number;
    media_content_first_naming?: boolean;
  }) =>
    req<{ strategy: ClassificationStrategy; item_count: number }>("/api/strategy/propose", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  refineStrategy: (body: {
    strategy: ClassificationStrategy | Record<string, unknown>;
    instruction: string;
    job_id?: string;
    item_ids?: string[];
    volume_id?: string;
    use_ai?: boolean;
  }) =>
    req<{ strategy: ClassificationStrategy; item_count: number }>("/api/strategy/refine", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  applyStrategy: (body: {
    strategy: ClassificationStrategy | Record<string, unknown>;
    job_id?: string;
    item_ids?: string[];
    volume_id?: string;
    source_dir?: string;
    archive_mode: ArchiveMode;
    dest_root?: string;
    rename_enabled?: boolean;
    preserve_mtime?: boolean;
    preserve_ctime?: boolean;
    save_to_volume?: boolean;
    preview_only?: boolean;
    max_depth?: number;
    merge_scatter_threshold?: number;
    media_content_first_naming?: boolean;
  }) =>
    req<StrategyApplyResponse>("/api/strategy/apply", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // v0.8 Full-Disk Analysis, Merkle Dedup & Same-Volume Quarantine
  diskScan: (body: {
    source_dir: string;
    recursive?: boolean;
    run_pass3a_tags?: boolean;
    run_pass3b_ai_visual?: boolean;
    run_pass3s_semantic?: boolean;
  }) =>
    req<ScanJob>("/api/disk/scan", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  diskOverview: (params?: { volume_id?: string; job_id?: string; path_prefix?: string }) => {
    const qs = new URLSearchParams();
    if (params?.volume_id) qs.set("volume_id", params.volume_id);
    if (params?.job_id) qs.set("job_id", params.job_id);
    if (params?.path_prefix) qs.set("path_prefix", params.path_prefix);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<DiskOverviewResponse>(`/api/disk/overview${suffix}`);
  },
  diskSpaceTree: (params?: {
    parent_dir?: string;
    root_path?: string;
    volume_id?: string;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.parent_dir) qs.set("parent_dir", params.parent_dir);
    if (params?.root_path) qs.set("root_path", params.root_path);
    if (params?.volume_id) qs.set("volume_id", params.volume_id);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<DiskSpaceTreeResponse>(`/api/disk/space-tree${suffix}`);
  },
  diskLargeFiles: (params?: {
    volume_id?: string;
    job_id?: string;
    path_prefix?: string;
    min_size_mb?: number;
    cold_days?: number;
    media_kind?: string;
    large_category?: string;
    risk_level?: string;
    ext?: string;
    installers_only?: boolean;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.volume_id) qs.set("volume_id", params.volume_id);
    if (params?.job_id) qs.set("job_id", params.job_id);
    if (params?.path_prefix) qs.set("path_prefix", params.path_prefix);
    if (params?.min_size_mb !== undefined && params.min_size_mb > 0) {
      qs.set("min_size_mb", String(params.min_size_mb));
    }
    if (params?.cold_days !== undefined && params.cold_days > 0) {
      qs.set("cold_days", String(params.cold_days));
    }
    if (params?.media_kind) qs.set("media_kind", params.media_kind);
    if (params?.large_category) qs.set("large_category", params.large_category);
    if (params?.risk_level) qs.set("risk_level", params.risk_level);
    if (params?.ext) qs.set("ext", params.ext);
    if (params?.installers_only) qs.set("installers_only", "true");
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<DiskLargeFilesResponse>(`/api/disk/large-files${suffix}`);
  },
  diskVerifyDuplicates: (body: { item_ids?: string[]; paths?: string[] }) =>
    req<DuplicateVerifyResult>("/api/disk/verify-duplicates", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  diskDuplicates: (params?: {
    volume_id?: string;
    job_id?: string;
    path_prefix?: string;
    phash_threshold?: number;
    min_folder_files?: number;
    min_folder_mb?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.volume_id) qs.set("volume_id", params.volume_id);
    if (params?.job_id) qs.set("job_id", params.job_id);
    if (params?.path_prefix) qs.set("path_prefix", params.path_prefix);
    if (params?.phash_threshold !== undefined) {
      qs.set("phash_threshold", String(params.phash_threshold));
    }
    if (params?.min_folder_files !== undefined) {
      qs.set("min_folder_files", String(params.min_folder_files));
    }
    if (params?.min_folder_mb !== undefined) {
      qs.set("min_folder_mb", String(params.min_folder_mb));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<DiskDuplicatesResponse>(`/api/disk/duplicates${suffix}`);
  },
  diskQuarantine: (body: { item_ids?: string[]; dir_paths?: string[]; same_volume?: boolean }) =>
    req<DiskQuarantineResult>("/api/disk/quarantine", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  diskQuarantineBatches: () =>
    req<{ batches: QuarantinedBatch[] }>("/api/disk/quarantine"),
  diskTrashQuarantineBatch: (batchId: string) =>
    req<{ batch_id: string; trashed: number; reclaimed_bytes: number; errors: string[] }>(
      `/api/disk/quarantine/${encodeURIComponent(batchId)}/trash`,
      { method: "POST" }
    ),
  diskTagVisual: (body: {
    dir_path?: string;
    item_ids?: string[];
    media_kind?: string;
    max_items?: number;
  }) =>
    req<ScanJob>("/api/disk/tag-visual", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  diskTagVideos: (body: {
    dir_path?: string;
    item_ids?: string[];
    mode?: "fast_onnx" | "deep_vlm";
    max_items?: number;
    force?: boolean;
  }) =>
    req<ScanJob>("/api/disk/tag-videos", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // v0.9 Lightweight Multimodal Semantic Engine (SigLIP2 + BGE-small-zh + sqlite-vec)
  semanticStatus: () => req<SemanticStatus>("/api/semantic/status"),
  semanticDownloadModels: (body?: { model_ids?: string[]; mirror_url?: string }) =>
    req<SemanticDownloadStatus>("/api/semantic/models/download", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  semanticDownloadStatus: () =>
    req<SemanticDownloadStatus>("/api/semantic/models/download-status"),
  semanticCancelDownload: () =>
    req<SemanticDownloadStatus>("/api/semantic/models/cancel-download", {
      method: "POST",
    }),
  semanticUnload: () =>
    req<{ unloaded: boolean; status: SemanticStatus }>("/api/semantic/models/unload", {
      method: "POST",
    }),
  semanticIndex: (body?: {
    dir_path?: string;
    volume_id?: string;
    item_ids?: string[];
    rebuild?: boolean;
  }) =>
    req<ScanJob>("/api/semantic/index", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  semanticSearch: (params: {
    q: string;
    mode?: "hybrid" | "visual" | "document" | "keyword";
    volume_id?: string;
    path_prefix?: string;
    media_kind?: string;
    category_id?: string;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    qs.set("q", params.q);
    if (params.mode) qs.set("mode", params.mode);
    if (params.volume_id) qs.set("volume_id", params.volume_id);
    if (params.path_prefix) qs.set("path_prefix", params.path_prefix);
    if (params.media_kind) qs.set("media_kind", params.media_kind);
    if (params.category_id) qs.set("category_id", params.category_id);
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    return req<SemanticSearchResponse>(`/api/semantic/search?${qs.toString()}`);
  },
  semanticSearchByImage: (body: {
    item_id?: string;
    image_b64?: string;
    volume_id?: string;
    path_prefix?: string;
    limit?: number;
  }) =>
    req<SemanticImageSearchResponse>("/api/semantic/search-by-image", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  semanticSimilarClusters: (params?: {
    volume_id?: string;
    path_prefix?: string;
    threshold?: number;
    max_clusters?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.volume_id) qs.set("volume_id", params.volume_id);
    if (params?.path_prefix) qs.set("path_prefix", params.path_prefix);
    if (params?.threshold !== undefined) qs.set("threshold", String(params.threshold));
    if (params?.max_clusters !== undefined) qs.set("max_clusters", String(params.max_clusters));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<SemanticSimilarClustersResponse>(`/api/semantic/similar-clusters${suffix}`);
  },

  // v0.6 AI Workspace & Built-in File Agent Harness
  agent: {
    listSessions: () => req<AgentSession[]>("/api/agent/sessions"),
    createSession: (body?: {
      title?: string;
      mode?: AgentMode;
      volume_ids?: string[];
      attached_paths?: string[];
    }) =>
      req<AgentSession>("/api/agent/sessions", {
        method: "POST",
        body: JSON.stringify(body || {}),
      }),
    updateSession: (
      id: string,
      patch: {
        title?: string;
        mode?: AgentMode;
        volume_ids?: string[];
        attached_paths?: string[];
      }
    ) =>
      req<AgentSession>(`/api/agent/sessions/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      }),
    deleteSession: (id: string) =>
      req<{ ok: boolean }>(`/api/agent/sessions/${encodeURIComponent(id)}`, {
        method: "DELETE",
      }),
    getSessionMessages: (id: string) =>
      req<{
        session: AgentSession;
        messages: AgentMessage[];
        proposals: AgentProposal[];
        context_stats?: AgentContextStats;
      }>(`/api/agent/sessions/${encodeURIComponent(id)}/messages`),
    compactSession: (id: string) =>
      req<{
        ok: boolean;
        compacted_count: number;
        summary_text: string;
        context_stats: AgentContextStats;
        session: AgentSession;
      }>(`/api/agent/sessions/${encodeURIComponent(id)}/compact`, {
        method: "POST",
      }),
    getMemoryInfo: () =>
      req<{ count: number; items: Array<Record<string, unknown>> }>("/api/agent/memory"),
    clearMemory: () =>
      req<{ ok: boolean; cleared: number }>("/api/agent/memory", { method: "DELETE" }),
    listSkills: () =>
      req<{
        skills_dir: string;
        count: number;
        skills: Array<{ name: string; description: string; file: string; path: string }>;
      }>("/api/agent/skills"),
    getMcpExportConfig: (allowProposals = false) =>
      req<McpExportConfig>(
        `/api/agent/mcp/export-config?allow_proposals=${allowProposals ? "true" : "false"}`
      ),
    listMcpServers: () => req<McpServerConfig[]>("/api/agent/mcp/servers"),
    saveMcpServer: (cfg: McpServerConfig) =>
      req<McpServerConfig[]>("/api/agent/mcp/servers", {
        method: "POST",
        body: JSON.stringify(cfg),
      }),
    deleteMcpServer: (id: string) =>
      req<McpServerConfig[]>(`/api/agent/mcp/servers/${encodeURIComponent(id)}`, {
        method: "DELETE",
      }),
    testMcpServer: (id: string) =>
      req<{
        ok: boolean;
        server_id: string;
        elapsed_ms: number;
        tools: Array<{ name: string; description: string; readonly: boolean }>;
      }>(`/api/agent/mcp/servers/${encodeURIComponent(id)}/test`, { method: "POST" }),
    cancelTurn: (id: string) =>
      req<{ ok: boolean; cancelled: boolean }>(
        `/api/agent/sessions/${encodeURIComponent(id)}/cancel`,
        { method: "POST" }
      ),
    attachPath: (sessionId: string, path: string) =>
      req<AgentSession>(`/api/agent/sessions/${encodeURIComponent(sessionId)}/attach`, {
        method: "POST",
        body: JSON.stringify({ path }),
      }),
    detachPath: (sessionId: string, path: string) =>
      req<AgentSession>(
        `/api/agent/sessions/${encodeURIComponent(sessionId)}/attach?path=${encodeURIComponent(path)}`,
        { method: "DELETE" }
      ),
    unlockSensitive: (sessionId: string, body: { item_id?: string; path?: string }) =>
      req<AgentSession>(`/api/agent/sessions/${encodeURIComponent(sessionId)}/unlock-sensitive`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    confirmProposal: (proposalId: string) =>
      req<{ ok: boolean; proposal: AgentProposal; batch_id?: string; result?: Record<string, unknown> }>(
        `/api/agent/proposals/${encodeURIComponent(proposalId)}/confirm`,
        { method: "POST" }
      ),
    rejectProposal: (proposalId: string) =>
      req<{ ok: boolean; proposal: AgentProposal }>(
        `/api/agent/proposals/${encodeURIComponent(proposalId)}/reject`,
        { method: "POST" }
      ),
    undoProposal: (proposalId: string) =>
      req<{ ok: boolean; proposal: AgentProposal; undo?: Record<string, unknown> }>(
        `/api/agent/proposals/${encodeURIComponent(proposalId)}/undo`,
        { method: "POST" }
      ),
    revealPath: (sessionId: string, path: string) =>
      req<{ ok: boolean; path: string }>("/api/agent/reveal-path", {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId, path }),
      }),
    exportMessageUrl: (messageId: string, format: "md" | "csv") =>
      `/api/agent/messages/${encodeURIComponent(messageId)}/export?format=${format}`,
  },
};

async function _consumeAgentSse(
  url: string,
  body: Record<string, unknown>,
  onEvent: (ev: AgentStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errJson = await res.json();
      detail = errJson.detail || detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  const reader = res.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buffer = "";

  const flushFrame = (frame: string) => {
    const lines = frame.split(/\r?\n/);
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length === 0) return;
    try {
      const parsed = JSON.parse(dataLines.join("\n")) as AgentStreamEvent;
      onEvent(parsed);
    } catch {
      // ignore malformed frame
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      if (frame.trim()) flushFrame(frame);
    }
  }
  if (buffer.trim()) {
    flushFrame(buffer);
  }
}

export function streamAgentChat(
  sessionId: string,
  payload: { message: string; mode?: AgentMode },
  onEvent: (ev: AgentStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  return _consumeAgentSse(
    `/api/agent/sessions/${encodeURIComponent(sessionId)}/chat`,
    payload,
    onEvent,
    signal
  );
}

export function streamAgentRegenerate(
  sessionId: string,
  payload: { mode?: AgentMode },
  onEvent: (ev: AgentStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  return _consumeAgentSse(
    `/api/agent/sessions/${encodeURIComponent(sessionId)}/regenerate`,
    payload,
    onEvent,
    signal
  );
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

export function formatDuration(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || !Number.isFinite(sec)) return "";
  const total = Math.max(0, Math.round(sec));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return "";
  return iso.replace("T", " ").slice(0, 16);
}

export function thumbUrl(item: FileItem): string | null {
  if (!item.thumb_relpath) return null;
  return `/api/items/${item.id}/thumbnail?v=${encodeURIComponent(item.updated_at)}`;
}

export function previewUrl(item: FileItem): string {
  return `/api/items/${item.id}/preview?v=${encodeURIComponent(item.updated_at)}`;
}

export function mediaUrl(itemId: string): string {
  return `/api/items/${encodeURIComponent(itemId)}/media`;
}
