export type Language = "zh-CN" | "en";

export type MediaKind =
  | "photo"
  | "raw"
  | "video"
  | "document"
  | "design"
  | "audio"
  | "ebook"
  | "code_data"
  | "archive_installer"
  | "other";

export type ItemStatus =
  | "pending"
  | "analyzing"
  | "needs_review"
  | "approved"
  | "executed"
  | "skipped"
  | "quarantined"
  | "trashed"
  | "error";

export interface SubcategoryDef {
  id: string;
  code?: string;
  label_zh: string;
  label_en: string;
  description: string;
  sensitive: boolean;
  rename_enabled: boolean;
  path_template: string | null;
  keywords?: string[];
  children?: SubcategoryDef[];
}

export interface CategoryDef {
  id: string;
  code?: string;
  domain?: string;
  label_zh: string;
  label_en: string;
  description: string;
  path_template: string;
  rename_enabled: boolean;
  sensitive: boolean;
  subcategories: SubcategoryDef[];
}

export interface TaxonomyPresetInfo {
  id: string;
  label_zh: string;
  label_en: string;
  description_zh: string;
  description_en: string;
  levels: string | number;
}

export interface TaxonomyConfig {
  version: number;
  preset?: string;
  categories: CategoryDef[];
  special: {
    needs_review_zh: string;
    needs_review_en: string;
    duplicates_zh: string;
    duplicates_en: string;
  };
}

export interface AppSettings {
  ui_language: Language;
  output_language: Language;
  destination_root: string;
  default_action: "move" | "copy";
  cleanup_empty_dirs: boolean;
  ai_provider: "strata" | "openai_compat";
  ai_base_url: string;
  ai_api_key: string;
  ai_model: string;
  ai_text_model: string;
  ai_thinking: boolean;
  ai_allow_lan: boolean;
  ai_timeout_sec: number;
  ai_concurrency: number;
  ai_throttle_ms: number;
  strata_profile_path: string;
  strata_family: string;
  strata_quant: string;
  strata_vision: "on" | "gpu" | "cpu" | "off";
  strata_context: string;
  strata_parallel: number;
  strata_preset: string;
  strata_data_dir: string;
  strata_offline: boolean;
  strata_auto_stop_enabled?: boolean;
  strata_auto_stop_minutes?: number;
  analysis_profile: "fast" | "balanced" | "deep";
  fast_image_dim: number;
  asset_fast_rules: boolean;
  reuse_near_dup_classification: boolean;
  near_dup_reuse_distance: number;
  auto_escalate_low_conf: boolean;
  text_batch_size: number;
  prefetch_workers: number;
  enable_local_ocr?: boolean;
  ocr_fast_route?: boolean;
  lazy_full_hash?: boolean;
  db_batch_size?: number;
  max_image_dim: number;
  thumb_dim: number;
  video_keyframes: number;
  scanned_pdf_pages: number;
  doc_text_chars: number;
  default_confidence_threshold: number;
  phash_threshold: number;
  watcher_debounce_sec: number;
  blur_sensitive_thumbnails: boolean;
  hold_sensitive_from_automove: boolean;
  harness_mask_sensitive?: boolean;
  preserve_mtime?: boolean;
  preserve_ctime?: boolean;
  disk_checkpoint_enabled?: boolean;
  harness_auto_memory?: boolean;
  harness_auto_skills?: boolean;
  harness_context_window?: number;
  harness_compact_ratio?: number;
  semantic_enabled?: boolean;
  semantic_device_policy?: "auto" | "cpu" | "dml";
  semantic_models_dir?: string;
  semantic_mirror_url?: string;
  semantic_idle_unload_minutes?: number;
  semantic_min_free_vram_mb?: number;
  semantic_pass3s_enabled?: boolean;
  semantic_similarity_threshold?: number;
  visual_tagger_backend?: "siglip_onnx" | "grid_vlm";
  project_policy: "skip" | "move_whole";
  project_markers: string[];
  ignore_dir_names: string[];
  ignore_file_globs: string[];
}

export interface StrataRecommendedModel {
  family: string;
  quant: string;
  model: string;
  title: string;
  size_gb: number;
  vision: boolean;
  recommended: boolean;
  note: string;
}

export interface StrataProfile {
  name: string;
  filename: string;
  path: string;
  arch: string;
  vision: boolean;
  context: number | null;
  custom?: boolean;
}

export interface StrataAutoStopStatus {
  enabled: boolean;
  timeout_minutes: number;
  model_running: boolean;
  busy: boolean;
  idle_seconds: number;
  remaining_seconds: number | null;
  last_activity_at?: string | null;
  last_auto_stop_at?: string | null;
  last_auto_stop_ok?: boolean | null;
  last_auto_stop_message?: string;
}

export interface StrataInventory {
  home: string;
  cli_installed: boolean;
  executable: string;
  engine_installed: boolean;
  engine_binaries: string[];
  vision_reader_installed: boolean;
  active_profile_path?: string;
  profiles: StrataProfile[];
  profiles_count: number;
  recommended_models: StrataRecommendedModel[];
  install_command: string;
  auto_stop?: StrataAutoStopStatus;
}

export interface AIHealth {
  reachable: boolean;
  provider: string;
  base_url: string;
  models: string[];
  active_model: string;
  active_model_installed: boolean;
  vision_enabled?: boolean | null;
  engine_version?: string;
  context_length?: number | null;
  concurrency_serving?: number | null;
  gpu?: {
    name?: string;
    used_mib?: number | null;
    total_mib?: number | null;
    util_pct?: number | null;
    temp_c?: number | null;
  } | null;
  ram?: { used_gib?: number | null; total_gib?: number | null } | null;
  strata_installed?: boolean;
  strata_engine_installed?: boolean;
  strata_vision_reader_installed?: boolean;
  strata_profiles_count?: number;
  strata_install_command?: string;
  recommended_models: string[];
  recommended_strata_models?: StrataRecommendedModel[];
  auto_stop?: StrataAutoStopStatus;
  error: string;
}

export interface WatcherStatus {
  running: boolean;
  active_watch_ids: string[];
  pending_count: number;
}

export interface StatsData {
  total_files: number;
  total_bytes: number;
  by_status: Record<string, number>;
  by_category: Record<string, number>;
  by_kind: Record<string, number>;
  needs_review: number;
  approved: number;
  executed: number;
  sensitive_count: number;
  pending_proposals: number;
  active_watches: number;
  exact_duplicate_extras: number;
  fts_tokenizer: string;
  watcher: WatcherStatus;
}

export interface FileItem {
  id: string;
  source_path: string;
  current_path: string;
  original_name: string;
  ext: string;
  media_kind: MediaKind;
  is_project_dir: boolean;
  size_bytes: number;
  mtime_ns: number;
  atime_ns?: number;
  last_used_iso?: string;
  days_since_used?: number | null;
  large_category?: "video" | "archive" | "installer" | "design" | "document" | "other";
  large_category_label?: string;
  delete_risk?: "low" | "medium" | "high";
  delete_risk_label?: string;
  delete_risk_reason?: string;
  partial_hash: string;
  sha256: string;
  phash: string;
  dhash: string;
  width: number | null;
  height: number | null;
  duration_sec: number | null;
  captured_at: string | null;
  metadata: Record<string, unknown>;
  sidecars: string[];
  thumb_relpath: string;
  category_id: string;
  subcategory_id: string;
  proposed_subcategory: string;
  confidence: number;
  caption: string;
  ocr_text: string;
  doc_snippet: string;
  tags: string[];
  suggested_filename: string;
  rename_enabled: boolean | null;
  sensitive: boolean;
  sensitive_reason: string;
  reasoning: string;
  classified_by: string;
  model_used: string;
  destination_path: string;
  planned_action: "move" | "copy" | "tag_only";
  status: ItemStatus;
  error_message: string;
  job_id: string | null;
  volume_id?: string;
  rel_path?: string;
  collision?: boolean;
  created_at: string;
  updated_at: string;
}

export interface JobStageCounts {
  disk_memory?: number;
  rule_l0?: number;
  rule_v2?: number;
  ocr_routed?: number;
  phash_cache?: number;
  sha_cache?: number;
  text_batch?: number;
  vlm?: number;
  escalated?: number;
  fallback?: number;
  [key: string]: number | undefined;
}

export interface ScanJob {
  id: string;
  source_dir: string;
  dest_root: string;
  in_place: boolean;
  recursive: boolean;
  action_mode: "move" | "copy";
  use_ai: boolean;
  status: "queued" | "running" | "paused" | "completed" | "cancelled" | "failed";
  total_files: number;
  processed_files: number;
  classified_files: number;
  cached_files: number;
  skipped_projects: number;
  skipped_project_list?: Array<{ path: string; marker: string }>;
  failed_files: number;
  current_file: string;
  error_message: string;
  volume_id?: string;
  phase?: string;
  job_mode?: string;
  pass_metrics?: Record<string, unknown>;
  strategy?: ClassificationStrategy | Record<string, unknown>;
  metrics?: {
    elapsed_sec: number;
    rate_per_min: number;
    eta_sec: number;
    l0_routed: number;
    near_dup_reused: number;
    batched_text: number;
    escalated: number;
    stage_counts?: JobStageCounts;
  };
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
}

export type RuleLogicOp = "all" | "any" | "none";

export type RuleOperator =
  | "eq"
  | "ne"
  | "in"
  | "not_in"
  | "contains"
  | "not_contains"
  | "startswith"
  | "endswith"
  | "regex"
  | "any_words"
  | "all_words"
  | "glob"
  | "gt"
  | "gte"
  | "lt"
  | "lte"
  | "exists"
  | "not_exists";

export type RuleConflictPolicy = "rename_new" | "skip" | "keep_newer" | "keep_larger";
export type RuleActionMode = "move" | "copy" | "skip" | "quarantine" | "trash";

export interface RuleConditionLeaf {
  field: string;
  op: RuleOperator;
  value?: unknown;
}

export interface RuleConditionGroup {
  op: RuleLogicOp;
  conditions: RuleCondition[];
}

export type RuleCondition = RuleConditionLeaf | RuleConditionGroup;

export interface RuleSpec {
  when?: RuleCondition;
}

export interface RuleActions {
  dest_template?: string;
  rename_template?: string;
  add_tags?: string[];
  action_mode?: RuleActionMode | "";
  skip_ai?: boolean;
}

export interface RuleItem {
  id: string;
  name: string;
  priority: number;
  enabled: boolean;
  ext_pattern: string;
  name_regex: string;
  source_glob: string;
  keyword: string;
  min_size_bytes: number | null;
  max_size_bytes: number | null;
  category_id: string;
  subcategory_id: string;
  sensitive: boolean;
  rename_enabled: boolean | null;
  spec?: RuleSpec;
  actions?: RuleActions;
  stop_on_match?: boolean;
  conflict_policy?: RuleConflictPolicy;
  created_at: string;
}

export interface RuleSimulationMatch {
  item_id: string;
  original_name: string;
  source_path: string;
  destination_path: string;
  winning_rule: string;
  tags: string[];
  captures: Record<string, string>;
  clause_trace: Array<Record<string, unknown>>;
}

export interface RuleSimulationResult {
  total_tested: number;
  matched_count: number;
  matches: RuleSimulationMatch[];
}

export interface RulePackInfo {
  id: string;
  label_zh?: string;
  label_en?: string;
  name_zh?: string;
  name_en?: string;
  name?: string;
  description_zh?: string;
  description_en?: string;
  description?: string;
  rule_count?: number;
  count?: number;
}

export interface DiskAuditBucket {
  key: string;
  count: number;
  bytes: number;
}

export interface DiskAuditAgeBucket {
  bucket: string;
  count: number;
  bytes: number;
}

export interface DiskAuditFolder {
  path: string;
  name: string;
  count: number;
  bytes: number;
}

export interface DiskAuditLargeFile {
  path: string;
  name: string;
  size_bytes: number;
  ext: string;
  media_kind: string;
  mtime_iso: string;
}

export interface DiskAuditReport {
  root: string;
  elapsed_ms: number;
  total_files: number;
  total_bytes: number;
  skipped_projects: Array<{ path: string; marker: string }>;
  by_kind: DiskAuditBucket[];
  by_ext: DiskAuditBucket[];
  by_age: DiskAuditAgeBucket[];
  top_folders: DiskAuditFolder[];
  largest_files: DiskAuditLargeFile[];
  exact_size_dup_groups: number;
  potential_dup_bytes: number;
  stale_90d_files: number;
  stale_90d_bytes: number;
}

export interface PlanTreeFile {
  id: string;
  original_name: string;
  source_path: string;
  destination_path: string;
  size_bytes: number;
  status: ItemStatus | string;
  classified_by: string;
  confidence: number;
  sensitive: boolean;
  collision: boolean;
  category_id: string;
  subcategory_id: string;
  tags: string[];
}

export interface PlanTreeNode {
  path: string;
  name: string;
  file_count: number;
  total_bytes: number;
  collision_count: number;
  sensitive_count: number;
  item_ids: string[];
  children: PlanTreeNode[];
  files: PlanTreeFile[];
}

export interface PlanTreeResponse {
  root: string;
  total_files: number;
  total_bytes: number;
  collision_count: number;
  sensitive_count: number;
  stage_counts: Record<string, number>;
  tree: PlanTreeNode;
}

export interface LocalOcrStatus {
  available: boolean;
  backend: string;
  languages: string[];
  error?: string;
}

export interface ProposedSubcategory {
  id: string;
  category_id: string;
  slug: string;
  label_zh: string;
  label_en: string;
  sample_count: number;
  status: "pending" | "approved" | "rejected" | "merged";
  merged_into: string;
  created_at: string;
  updated_at: string;
}

export interface WatchedFolder {
  id: string;
  source_dir: string;
  dest_root: string;
  in_place: boolean;
  recursive: boolean;
  enabled: boolean;
  auto_move: boolean;
  confidence_threshold: number;
  action_mode: "move" | "copy";
  use_ai: boolean;
  last_event_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DuplicateGroup {
  group_id: string;
  kind: "exact" | "near";
  sha256: string;
  distance: number;
  keep_id: string;
  reclaimable_bytes: number;
  match_level?: "exact_bytes" | "suspected_similar";
  verified_exact?: boolean;
  risk_hint?: string;
  items: FileItem[];
}

export interface DuplicateVerifyResult {
  verified_exact: boolean;
  checked_count: number;
  size_bytes: number;
  sha256: string;
  mismatched_paths: string[];
  missing_paths: string[];
  summary: string;
}

export interface FilePreviewBlock {
  type: "heading" | "paragraph" | "table";
  level?: "h1" | "h2" | "h3" | "p";
  text?: string;
  rows?: string[][];
}

export interface FilePreviewSlide {
  index: number;
  title: string;
  texts: string[];
  notes: string;
}

export interface FileContentPreview {
  kind:
    | "image"
    | "video"
    | "audio"
    | "pdf"
    | "docx"
    | "spreadsheet"
    | "pptx"
    | "text"
    | "unsupported"
    | "unavailable";
  exists: boolean;
  item_id?: string;
  name?: string;
  media_url?: string;
  preview_url?: string;
  poster_url?: string;
  playable_native?: boolean;
  width?: number | null;
  height?: number | null;
  duration_sec?: number | null;
  blocks?: FilePreviewBlock[];
  sheets?: string[];
  active_sheet?: string;
  columns?: string[];
  rows?: Array<Array<string | number | boolean | null>>;
  total_rows?: number;
  slides?: FilePreviewSlide[];
  total_slides?: number;
  page_count?: number;
  text_preview?: string;
  format?: string;
  content?: string;
  total_lines?: number;
  truncated?: boolean;
  ext?: string;
  size_bytes?: number;
  entries?: Array<{ name: string } | string>;
  message?: string;
}

export interface DuplicateReport {
  exact_groups: DuplicateGroup[];
  near_groups: DuplicateGroup[];
  exact_count: number;
  near_count: number;
  reclaimable_bytes: number;
}

export interface TransactionRecord {
  id: string;
  batch_id: string;
  file_item_id: string;
  src_path: string;
  dst_path: string;
  action: "move" | "copy" | "quarantine" | "trash" | "tag_only";
  sha256: string;
  original_name: string;
  sidecars_moved: Array<{ src: string; dst: string }>;
  cleaned_dirs: string[];
  status: "applied" | "failed" | "reverted";
  error_message: string;
  created_at: string;
  reverted_at: string | null;
}

export interface ExecutionBatch {
  id: string;
  job_id: string | null;
  source: string;
  total_items: number;
  succeeded_items: number;
  failed_items: number;
  rolled_back: boolean;
  created_at: string;
  rolled_back_at: string | null;
  transactions: TransactionRecord[];
}

export type ArchiveMode = "in_place" | "move_new" | "copy_new" | "tag_only";

export interface StrategyRule {
  id: string;
  name: string;
  media_kinds: string[];
  dimension: string;
  match_keywords: string[];
  match_tags: string[];
  match_exts: string[];
  min_size_mb: number | null;
  max_size_mb: number | null;
  has_alpha: boolean | null;
  orientation: string | null;
  target_folder_template: string;
  rename_template: string;
  reason: string;
}

export interface MediaGroupSummary {
  media_group: "video" | "image" | "document" | "audio" | "design" | "other";
  label_zh: string;
  label_en: string;
  count: number;
  total_bytes: number;
  dimension_label: string;
  folder_pattern: string;
  rationale: string;
}

export interface StrategyPreset {
  id: string;
  title_zh: string;
  title_en: string;
  subtitle_zh: string;
  subtitle_en: string;
  max_depth: number;
  merge_scatter_threshold: number;
  media_content_first_naming: boolean;
  sample_tree: string[];
  sample_rename: string;
}

export interface ClassificationStrategy {
  id: string;
  preset_id?: string;
  max_depth?: number;
  merge_scatter_threshold?: number;
  media_content_first_naming?: boolean;
  title: string;
  summary: string;
  rationale: string;
  source: "qwen4" | "memory" | "heuristic";
  generated_at: string;
  model_used: string;
  user_instructions: string[];
  recommend_rename: boolean;
  recommend_archive_mode: ArchiveMode;
  groups: MediaGroupSummary[];
  rules: StrategyRule[];
  fallback_folder: string;
}

export interface VolumeRecord {
  volume_id: string;
  volume_guid: string;
  serial_number: string;
  label: string;
  fs_type: string;
  total_bytes: number;
  free_bytes: number;
  last_mount_letter: string;
  checkpoint_path: string;
  is_online: boolean;
  last_seen_at: string | null;
  active_strategy?: ClassificationStrategy | Record<string, unknown>;
  disk_rules?: Array<Record<string, unknown>>;
  default_archive_mode: ArchiveMode | string;
  default_dest_relpath: string;
  default_rename_enabled: boolean;
  preserve_ctime: boolean;
  files_indexed: number;
  online_items?: number;
  checkpoint_synced_at: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface VolumeRefreshResult {
  volumes: VolumeRecord[];
  remapped_items: number;
  imported_checkpoints: number;
}

export interface VolumeInspectResult {
  volume: VolumeRecord | null;
  rel_path: string;
  memory_items: number;
  has_saved_strategy: boolean;
  checkpoint_exists: boolean;
}

export interface VolumeSyncResult {
  ok?: boolean;
  volume_id?: string;
  direction?: string;
  checkpoint_dir?: string;
  exported_items?: number;
  imported_items?: number;
  updated_items?: number;
  skipped_items?: number;
  strategy_imported?: boolean;
  synced_at?: string;
  exported?: Record<string, unknown>;
  imported?: Record<string, unknown>;
  export?: Record<string, unknown>;
  import?: Record<string, unknown>;
  error?: string;
  [key: string]: unknown;
}

export interface RenamePreviewItem {
  id: string;
  original_name: string;
  new_name: string;
  source_path: string;
  destination_path: string;
}

export interface StrategyApplyResponse {
  updated: number;
  rename_previews: RenamePreviewItem[];
  plan_tree: PlanTreeResponse;
  strategy: ClassificationStrategy;
  folder_stats?: {
    total_folders: number;
    max_depth: number;
    merged_scatter_folders: number;
    merged_scatter_items: number;
  };
}

export interface ExecuteResult {
  batch_id: string;
  total: number;
  succeeded: number;
  failed: number;
  timestamps_preserved?: number;
  skipped?: number;
  checkpoint_synced?: Record<string, unknown> | null;
}

export type AgentMode = "fast" | "deep";

export interface AgentSession {
  id: string;
  title: string;
  mode: AgentMode;
  scope: {
    volume_ids?: string[];
    attached_paths?: string[];
  };
  unlocked_sensitive: Array<{
    item_id?: string;
    path?: string;
    unlocked_at?: string;
  }>;
  summary_text?: string;
  compacted_before_msg_id?: string;
  created_at: string;
  updated_at: string;
}

export interface AgentContextStats {
  used_tokens: number;
  context_window: number;
  ratio: number;
  threshold_tokens?: number;
  compacted: boolean;
  active_messages: number;
  total_messages: number;
  needs_compaction: boolean;
}

export interface AgentTaskStep {
  title: string;
  status: "pending" | "in_progress" | "done";
}

export interface AgentBatchProgress {
  current: number;
  total: number;
  filename: string;
}

export interface McpServerConfig {
  id: string;
  name: string;
  command: string;
  args: string[];
  env?: Record<string, string>;
  cwd?: string;
  enabled: boolean;
  readonly_tools?: string[];
  trust_all_readonly?: boolean;
  connected?: boolean;
  cached_tools_count?: number;
}

export interface McpExportConfig {
  command: string;
  args: string[];
  allow_proposals: boolean;
  standard_json: string;
  dsh_cordis_yaml: string;
}

export interface AgentTraceStep {
  step: number;
  call_id: string;
  name: string;
  args_summary: string;
  ok: boolean;
  elapsed_ms: number;
  summary: string;
}

export interface AgentCitation {
  index: number;
  ref: string;
  item_id: string;
  name: string;
  path: string;
  media_kind: string;
  size_bytes: number;
  volume_id: string;
  volume_label: string;
  mount_letter: string;
  is_online: boolean;
  sensitive: boolean;
  location: string;
}

export interface AgentSensitiveBlock {
  blocked?: boolean;
  reason?: string;
  item_id: string;
  path: string;
  name: string;
  sensitive_reason: string;
  message: string;
}

export interface AgentProposal {
  id: string;
  session_id: string;
  message_id: string;
  kind:
    | "file_ops"
    | "metadata_update"
    | "write_report"
    | "edit_text"
    | "create_rule"
    | "organize_strategy"
    | "mcp_call";
  title: string;
  summary: string;
  payload: Record<string, unknown>;
  preview: Record<string, unknown>;
  status: "pending" | "applied" | "rejected" | "reverted" | "failed";
  batch_id: string;
  result: Record<string, unknown>;
  created_at: string;
  resolved_at: string | null;
}

export interface AgentMessage {
  id: string;
  session_id: string;
  role: "user" | "assistant";
  content: string;
  reasoning_content: string;
  trace: AgentTraceStep[];
  citations: AgentCitation[];
  usage: {
    prompt_tokens?: number;
    completion_tokens?: number;
    cached_tokens?: number;
    reasoning_tokens?: number;
  };
  created_at: string;
}

export type AgentStreamEvent =
  | { type: "status"; status: string; mode?: string }
  | { type: "reasoning_delta"; text: string }
  | { type: "content_delta"; text: string }
  | { type: "tool_start"; step: number; call_id: string; name: string; args_summary: string }
  | {
      type: "tool_result";
      step: number;
      call_id: string;
      name: string;
      args_summary: string;
      ok: boolean;
      elapsed_ms: number;
      summary: string;
    }
  | { type: "sensitive_blocked"; block: AgentSensitiveBlock }
  | { type: "proposal_created"; proposal: AgentProposal }
  | { type: "plan_updated"; steps: AgentTaskStep[] }
  | { type: "batch_progress"; current: number; total: number; filename: string }
  | {
      type: "compacted";
      compacted_count: number;
      summary: string;
      context_stats?: AgentContextStats;
    }
  | { type: "error"; error: string }
  | {
      type: "done";
      message: AgentMessage;
      citations: AgentCitation[];
      proposals: AgentProposal[];
      sensitive_blocks: AgentSensitiveBlock[];
      usage: Record<string, number>;
      context_stats?: AgentContextStats;
      cancelled?: boolean;
    };

// v0.8 Full-Disk Analysis, Merkle Dedup & Same-Volume Quarantine
export interface DiskOverviewSummary {
  total_files: number;
  total_bytes: number;
  large_files_count: number;
  large_files_bytes: number;
  cold_files_count: number;
  cold_files_bytes: number;
  installer_count: number;
  installer_bytes: number;
  exact_dup_groups: number;
  exact_dup_reclaimable_bytes: number;
  unorganized_count: number;
  tagged_fast_count: number;
  tagged_ai_count: number;
  sensitive_count: number;
  quarantined_count: number;
  quarantined_bytes: number;
}

export interface DiskOverviewResponse {
  job: ScanJob | null;
  summary: DiskOverviewSummary;
  dup_folders_count: number;
  dup_folders_reclaimable_bytes: number;
}

export interface DirSpaceNode {
  dir_path: string;
  name: string;
  parent_dir: string;
  depth: number;
  file_count: number;
  direct_file_count: number;
  total_bytes: number;
  direct_bytes: number;
  max_file_bytes: number;
  percent: number;
}

export interface DiskSpaceTreeResponse {
  parent_dir: string;
  root_total_bytes: number;
  children: DirSpaceNode[];
  direct_top_files: FileItem[];
}

export interface DiskLargeFilesResponse {
  total: number;
  total_bytes: number;
  items: FileItem[];
}

export interface DuplicateFolderDir {
  dir_path: string;
  file_count: number;
  total_bytes: number;
  oldest_mtime_ns: number;
  item_ids: string[];
}

export interface DuplicateFolderGroup {
  group_id: string;
  merkle_hash: string;
  folder_name: string;
  file_count: number;
  total_bytes: number;
  reclaimable_bytes: number;
  keep_dir: string;
  dirs: DuplicateFolderDir[];
}

export type ExactDupGroup = DuplicateGroup;
export type NearDupGroup = DuplicateGroup;

export interface DiskDuplicatesResponse {
  duplicate_folders: DuplicateFolderGroup[];
  exact_groups: ExactDupGroup[];
  near_groups: NearDupGroup[];
  reclaimable_bytes: number;
  folder_reclaimable_bytes: number;
}

export interface QuarantinedBatch {
  id: string;
  batch_id?: string;
  job_id?: string | null;
  mode?: string;
  source?: string;
  status?: string;
  total_items?: number;
  succeeded_items?: number;
  failed_items?: number;
  active_quarantined_count?: number;
  total_bytes?: number;
  quarantine_roots?: string[];
  rolled_back?: boolean;
  can_undo?: boolean;
  created_at: string;
  rolled_back_at?: string | null;
}

export interface DiskQuarantineResult {
  batch_id: string;
  batch_ids: string[];
  moved: number;
  reclaimed_bytes: number;
  quarantine_paths: string[];
  errors: string[];
}

export interface SemanticModelInfo {
  model_id: string;
  display_name_zh: string;
  display_name_en: string;
  repo_id: string;
  embedding_dim: number;
  ready: boolean;
  missing_files: string[];
  total_bytes: number;
  expected_bytes: number;
  dir_path: string;
  vision_onnx: string;
  text_onnx: string;
  doc_onnx: string;
  tokenizer: string;
}

export interface SemanticDownloadStatus {
  state: "idle" | "downloading" | "completed" | "failed" | "cancelled";
  model_ids: string[];
  mirror_url: string;
  models_dir: string;
  current_file: string;
  downloaded_bytes: number;
  total_bytes: number;
  progress_pct: number;
  error: string;
}

export interface SemanticStatus {
  enabled: boolean;
  device_policy: "auto" | "cpu" | "dml";
  available_providers: string[];
  planned_provider: string;
  planned_providers: string[];
  loaded: { vision: boolean; text: boolean; doc: boolean };
  active_providers: { vision: string; text: string; doc: string };
  free_vram_mb: number | null;
  strata_running: boolean;
  models_dir: string;
  all_ready: boolean;
  any_ready: boolean;
  models: Record<string, SemanticModelInfo>;
  index: {
    vec_enabled?: boolean;
    visual_vectors?: number;
    doc_chunks?: number;
    indexed_docs?: number;
    total_indexed_items?: number;
  };
  download?: SemanticDownloadStatus;
}

export interface SemanticSearchHit extends FileItem {
  rrf_score: number;
  match_reasons: string[];
  visual_score: number | null;
  doc_score: number | null;
  matched_snippet: string;
}

export interface SemanticSearchResponse {
  query: string;
  mode: "hybrid" | "visual" | "document" | "keyword";
  degraded_to_keyword: boolean;
  hits: SemanticSearchHit[];
  total: number;
  channels_used: string[];
}

export interface SemanticImageSearchResponse {
  hits: SemanticSearchHit[];
  total: number;
  degraded: boolean;
  error: string;
}

export interface SemanticSimilarClusterItem {
  id: string;
  source_path: string;
  current_path: string;
  original_name: string;
  ext: string;
  media_kind: string;
  width: number | null;
  height: number | null;
  size_bytes: number;
  mtime_ns: number;
  thumb_relpath: string;
  category_id: string;
  subcategory_id: string;
  sensitive: boolean;
}

export interface SemanticSimilarCluster {
  cluster_id: string;
  keep_id: string;
  avg_similarity: number;
  count: number;
  reclaimable_bytes: number;
  items: SemanticSimilarClusterItem[];
}

export interface SemanticSimilarClustersResponse {
  clusters: SemanticSimilarCluster[];
  total_clusters: number;
  reclaimable_bytes: number;
  threshold: number;
}
