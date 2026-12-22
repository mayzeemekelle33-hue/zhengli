import { useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  Copy,
  Download,
  Edit3,
  FileCode2,
  FlaskConical,
  Layers,
  PackagePlus,
  Play,
  Plus,
  Save,
  Sparkles,
  Trash2,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import { api } from "../api";
import { categoryLabel, flattenSubcategories, subcategoryLabel, t } from "../i18n";
import type {
  Language,
  RuleActionMode,
  RuleCondition,
  RuleConditionGroup,
  RuleConditionLeaf,
  RuleConflictPolicy,
  RuleItem,
  RuleLogicOp,
  RuleOperator,
  RulePackInfo,
  RuleSimulationResult,
  TaxonomyConfig,
} from "../types";

interface RuleStudioProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  rules: RuleItem[];
  onReloadRules: () => Promise<void> | void;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

interface FieldOption {
  value: string;
  zh: string;
  en: string;
  kind: "text" | "number" | "bool" | "list";
  placeholderZh?: string;
  placeholderEn?: string;
  group: "file" | "media" | "content";
}

const FIELD_OPTIONS: FieldOption[] = [
  { value: "name", zh: "文件名", en: "Filename", kind: "text", placeholderZh: "如 发票 或 ^IMG_\\d+", placeholderEn: "e.g. invoice or ^IMG_\\d+", group: "file" },
  { value: "stem", zh: "文件名（不含扩展名）", en: "Filename Stem", kind: "text", placeholderZh: "如 IMG_2025", placeholderEn: "e.g. IMG_2025", group: "file" },
  { value: "ext", zh: "扩展名", en: "Extension", kind: "text", placeholderZh: "如 .pdf 或 .jpg, .png", placeholderEn: "e.g. .pdf or .jpg, .png", group: "file" },
  { value: "path", zh: "完整路径", en: "Full Path", kind: "text", placeholderZh: "如 *Downloads*", placeholderEn: "e.g. *Downloads*", group: "file" },
  { value: "parent", zh: "父目录名", en: "Parent Folder", kind: "text", placeholderZh: "如 Screenshots", placeholderEn: "e.g. Screenshots", group: "file" },
  { value: "media_kind", zh: "媒体类型", en: "Media Kind", kind: "text", placeholderZh: "photo / video / document / design / audio", placeholderEn: "photo / video / document / design / audio", group: "file" },
  { value: "size_bytes", zh: "体积 (Bytes)", en: "Size (Bytes)", kind: "number", placeholderZh: "如 10485760 (10MB)", placeholderEn: "e.g. 10485760 (10MB)", group: "file" },
  { value: "size_mb", zh: "体积 (MB)", en: "Size (MB)", kind: "number", placeholderZh: "如 50 或 1.5", placeholderEn: "e.g. 50 or 1.5", group: "file" },
  { value: "age_days", zh: "文件天数 (Age)", en: "Age (Days)", kind: "number", placeholderZh: "如 90", placeholderEn: "e.g. 90", group: "file" },
  { value: "mtime_year", zh: "修改年份", en: "Modified Year", kind: "number", placeholderZh: "如 2025", placeholderEn: "e.g. 2025", group: "file" },
  { value: "has_sidecars", zh: "含伴生文件 (Sidecar)", en: "Has Sidecars", kind: "bool", group: "file" },

  { value: "width", zh: "图像宽度 (px)", en: "Width (px)", kind: "number", placeholderZh: "如 1920", placeholderEn: "e.g. 1920", group: "media" },
  { value: "height", zh: "图像高度 (px)", en: "Height (px)", kind: "number", placeholderZh: "如 1080", placeholderEn: "e.g. 1080", group: "media" },
  { value: "orientation", zh: "画幅方向", en: "Orientation", kind: "text", placeholderZh: "landscape / portrait / square", placeholderEn: "landscape / portrait / square", group: "media" },
  { value: "resolution_tier", zh: "分辨率档位", en: "Resolution Tier", kind: "text", placeholderZh: "4K+ / 2K / HD / SD / icon", placeholderEn: "4K+ / 2K / HD / SD / icon", group: "media" },
  { value: "has_alpha", zh: "透明通道 (Alpha)", en: "Has Alpha", kind: "bool", group: "media" },
  { value: "is_raw", zh: "相机 RAW 原始图", en: "Camera RAW (is_raw)", kind: "bool", group: "media" },
  { value: "animated", zh: "动态图像 (Animated)", en: "Animated Image", kind: "bool", group: "media" },
  { value: "dominant_color", zh: "主色调", en: "Dominant Color", kind: "text", placeholderZh: "如 blue / dark / warm", placeholderEn: "e.g. blue / dark / warm", group: "media" },
  { value: "duration_sec", zh: "视频/音频时长 (秒)", en: "Duration (sec)", kind: "number", placeholderZh: "如 6 或 1.5", placeholderEn: "e.g. 6 or 1.5", group: "media" },
  { value: "has_exif", zh: "含 EXIF 元数据", en: "Has EXIF", kind: "bool", group: "media" },
  { value: "exif_make", zh: "相机厂商 (EXIF)", en: "Camera Make (EXIF)", kind: "text", placeholderZh: "如 Sony / Canon / Apple", placeholderEn: "e.g. Sony / Canon / Apple", group: "media" },
  { value: "exif_model", zh: "相机型号 (EXIF)", en: "Camera Model (EXIF)", kind: "text", placeholderZh: "如 ILCE-7M4 / iPhone", placeholderEn: "e.g. ILCE-7M4 / iPhone", group: "media" },
  { value: "captured_year", zh: "拍摄年份 (EXIF)", en: "Captured Year", kind: "number", placeholderZh: "如 2024", placeholderEn: "e.g. 2024", group: "media" },
  { value: "has_gps", zh: "含 GPS 定位", en: "Has GPS", kind: "bool", group: "media" },

  { value: "ocr_text", zh: "OCR 识别文字", en: "OCR Text", kind: "text", placeholderZh: "如 电子发票, 税额, 收据", placeholderEn: "e.g. invoice, receipt, tax", group: "content" },
  { value: "doc_snippet", zh: "文档文本内容", en: "Document Text", kind: "text", placeholderZh: "如 合同, 报价单, 简历", placeholderEn: "e.g. contract, resume, report", group: "content" },
  { value: "pages", zh: "文档页数", en: "Document Pages", kind: "number", placeholderZh: "如 10", placeholderEn: "e.g. 10", group: "content" },
  { value: "is_scanned_pdf", zh: "扫描版 PDF", en: "Scanned PDF", kind: "bool", group: "content" },
  { value: "archive_member_exts", zh: "压缩包成员扩展名", en: "Archive Member Exts", kind: "list", placeholderZh: "如 .ttf, .otf 或 .cube", placeholderEn: "e.g. .ttf, .otf or .cube", group: "content" },
  { value: "keyword", zh: "综合关键词", en: "Any Name/Content Keyword", kind: "text", placeholderZh: "如 发票", placeholderEn: "e.g. invoice", group: "content" },
];

const FIELD_ALIAS_MAP: Record<string, string> = {
  original_name: "name",
  filename: "name",
  source_path: "path",
  parent_dir: "parent",
  size: "size_bytes",
  doc_text: "doc_snippet",
  content: "doc_snippet",
  text: "keyword",
  any_text: "keyword",
  duration: "duration_sec",
  "exif.make": "exif_make",
  "exif.model": "exif_model",
  "exif.camera": "exif_model",
  camera: "exif_model",
  "exif.has_gps": "has_gps",
  archive_members: "archive_member_exts",
  top_extensions: "archive_member_exts",
};

function normalizeCondTree(node: RuleCondition): RuleCondition {
  if (isGroup(node)) {
    const rawOp = String(node.op || "all").toLowerCase();
    const op: RuleLogicOp =
      rawOp === "any" || rawOp === "or"
        ? "any"
        : rawOp === "none" || rawOp === "not"
        ? "none"
        : "all";
    return {
      op,
      conditions: node.conditions.map((c) => normalizeCondTree(c)),
    };
  }
  const f = String(node.field || "name").toLowerCase();
  return {
    ...node,
    field: FIELD_ALIAS_MAP[f] || f,
  };
}

const OPERATOR_OPTIONS: Array<{ value: RuleOperator; zh: string; en: string }> = [
  { value: "eq", zh: "等于 (eq)", en: "equals (eq)" },
  { value: "ne", zh: "不等于 (ne)", en: "not equals (ne)" },
  { value: "in", zh: "属于列表 (in)", en: "in list (in)" },
  { value: "not_in", zh: "不属于列表 (not_in)", en: "not in list (not_in)" },
  { value: "contains", zh: "包含 (contains)", en: "contains" },
  { value: "not_contains", zh: "不包含 (not_contains)", en: "not contains" },
  { value: "startswith", zh: "开头为 (startswith)", en: "starts with" },
  { value: "endswith", zh: "结尾为 (endswith)", en: "ends with" },
  { value: "regex", zh: "正则匹配 (regex)", en: "regex" },
  { value: "any_words", zh: "任一关键词 (any_words)", en: "any words" },
  { value: "all_words", zh: "全部关键词 (all_words)", en: "all words" },
  { value: "glob", zh: "通配符 (glob)", en: "glob" },
  { value: "gt", zh: "大于 (gt)", en: ">" },
  { value: "gte", zh: "大于等于 (gte)", en: ">=" },
  { value: "lt", zh: "小于 (lt)", en: "<" },
  { value: "lte", zh: "小于等于 (lte)", en: "<=" },
  { value: "exists", zh: "非空/存在 (exists)", en: "exists" },
  { value: "not_exists", zh: "为空/不存在 (not_exists)", en: "not exists" },
];

const LIST_OPS = new Set<RuleOperator>(["in", "not_in", "any_words", "all_words"]);
const UNARY_OPS = new Set<RuleOperator>(["exists", "not_exists"]);

const FALLBACK_RULE_PACKS: RulePackInfo[] = [
  {
    id: "systematic_disk",
    label_zh: "系统磁盘归档包",
    label_en: "Systematic Disk",
    description_zh: "安装包、镜像、压缩包、源码、备份等高频规则",
    description_en: "Installers, ISOs, archives, backups, and common clutter",
  },
  {
    id: "creative_assets",
    label_zh: "创意素材库快规则",
    label_en: "Creative Assets",
    description_zh: "字体、LUT、笔刷、3D 模型、PNG 透明贴图、短音效",
    description_en: "Fonts, LUTs, brushes, 3D models, alpha PNGs, short SFX",
  },
  {
    id: "documents_ocr",
    label_zh: "票据与文档 OCR 包",
    label_en: "Documents & OCR",
    description_zh: "发票、收据、合同、简历、证件截图 OCR 识别归档",
    description_en: "Invoices, receipts, contracts, resumes & OCR screenshots",
  },
  {
    id: "downloads_cleanup",
    label_zh: "下载目录自动清理",
    label_en: "Downloads Cleanup",
    description_zh: "清理旧安装包、临时导出、过期大文件与屏幕截图",
    description_en: "Clean old installers, stale downloads & quick screenshots",
  },
];

function isGroup(cond: RuleCondition): cond is RuleConditionGroup {
  return "conditions" in cond && Array.isArray(cond.conditions);
}

function defaultLeaf(): RuleConditionLeaf {
  return { field: "ext", op: "in", value: [".pdf"] };
}

function defaultGroup(op: RuleLogicOp = "all"): RuleConditionGroup {
  return { op, conditions: [defaultLeaf()] };
}

function hydrateConditionsFromRule(r: RuleItem): RuleConditionGroup {
  if (r.spec?.when) {
    const normalized = normalizeCondTree(structuredClone(r.spec.when));
    if (isGroup(normalized) && normalized.conditions.length > 0) {
      return normalized;
    }
    if (!isGroup(normalized)) {
      return { op: "all", conditions: [normalized] };
    }
  }
  const legacy: RuleCondition[] = [];
  if (r.ext_pattern?.trim()) {
    const parts = r.ext_pattern
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    legacy.push({ field: "ext", op: parts.length > 1 ? "in" : "eq", value: parts.length > 1 ? parts : parts[0] });
  }
  if (r.name_regex?.trim()) {
    legacy.push({ field: "name", op: "regex", value: r.name_regex.trim() });
  }
  if (r.source_glob?.trim()) {
    legacy.push({ field: "path", op: "glob", value: r.source_glob.trim() });
  }
  if (r.keyword?.trim()) {
    legacy.push({ field: "keyword", op: "contains", value: r.keyword.trim() });
  }
  if (r.min_size_bytes !== null && r.min_size_bytes !== undefined) {
    legacy.push({ field: "size_bytes", op: "gte", value: r.min_size_bytes });
  }
  if (r.max_size_bytes !== null && r.max_size_bytes !== undefined) {
    legacy.push({ field: "size_bytes", op: "lte", value: r.max_size_bytes });
  }
  return { op: "all", conditions: legacy.length > 0 ? legacy : [defaultLeaf()] };
}

function formatLeafValueForInput(leaf: RuleConditionLeaf): string {
  if (leaf.value === undefined || leaf.value === null) return "";
  if (Array.isArray(leaf.value)) return leaf.value.join(", ");
  return String(leaf.value);
}

function parseInputToLeafValue(raw: string, field: string, op: RuleOperator): unknown {
  if (UNARY_OPS.has(op)) return undefined;
  const meta = FIELD_OPTIONS.find((f) => f.value === field);
  if (LIST_OPS.has(op)) {
    return raw
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);
  }
  if (meta?.kind === "bool") {
    return raw === "true";
  }
  if (meta?.kind === "number") {
    const trimmed = raw.trim();
    if (!trimmed) return "";
    const n = Number(trimmed);
    return Number.isFinite(n) ? n : trimmed;
  }
  return raw;
}

function finalizeConditionTree(node: RuleCondition): RuleCondition {
  if (isGroup(node)) {
    return {
      op: node.op,
      conditions: node.conditions.map((c) => finalizeConditionTree(c)),
    };
  }
  if (UNARY_OPS.has(node.op)) {
    return { field: node.field, op: node.op };
  }
  const value =
    typeof node.value === "string"
      ? parseInputToLeafValue(node.value, node.field, node.op)
      : node.value;
  return { field: node.field, op: node.op, value };
}

function countConditions(when?: RuleCondition): number {
  if (!when) return 0;
  if (!isGroup(when)) return 1;
  let count = 0;
  for (const c of when.conditions) {
    count += countConditions(c);
  }
  return count;
}

interface RuleDraft {
  editingId: string | null;
  name: string;
  priority: number;
  enabled: boolean;
  stop_on_match: boolean;
  conflict_policy: RuleConflictPolicy;
  category_id: string;
  subcategory_id: string;
  sensitive: boolean;
  rename_enabled: "default" | "on" | "off";
  when: RuleConditionGroup;
  add_tags_text: string;
  dest_template: string;
  rename_template: string;
  action_mode: RuleActionMode | "";
  skip_ai: boolean;
}

function createEmptyDraft(taxonomy: TaxonomyConfig | null, lang: Language): RuleDraft {
  const firstCat = taxonomy?.categories[0];
  const firstSubs = flattenSubcategories(firstCat, lang);
  return {
    editingId: null,
    name: "",
    priority: 50,
    enabled: true,
    stop_on_match: true,
    conflict_policy: "rename_new",
    category_id: firstCat?.id || "documents",
    subcategory_id: firstSubs[0]?.id || "misc",
    sensitive: false,
    rename_enabled: "default",
    when: defaultGroup("all"),
    add_tags_text: "",
    dest_template: "",
    rename_template: "",
    action_mode: "",
    skip_ai: true,
  };
}

export function RuleStudio({
  lang,
  taxonomy,
  rules,
  onReloadRules,
  onGlobalRefresh,
  onNotify,
}: RuleStudioProps) {
  const [draft, setDraft] = useState<RuleDraft>(() => createEmptyDraft(taxonomy, lang));
  const [packs, setPacks] = useState<RulePackInfo[]>(FALLBACK_RULE_PACKS);
  const [seedingPack, setSeedingPack] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Simulator state
  const [simulating, setSimulating] = useState(false);
  const [simScope, setSimScope] = useState<"draft" | "all">("draft");
  const [simResult, setSimResult] = useState<RuleSimulationResult | null>(null);
  const [expandedTrace, setExpandedTrace] = useState<Set<string>>(new Set());

  // Import/Export modal state
  const [ioOpen, setIoOpen] = useState(false);
  const [ioTab, setIoTab] = useState<"export" | "import">("export");
  const [exportFmt, setExportFmt] = useState<"yaml" | "json">("yaml");
  const [exportText, setExportText] = useState("");
  const [exportCount, setExportCount] = useState(0);
  const [exportLoading, setExportLoading] = useState(false);
  const [importText, setImportText] = useState("");
  const [importFmt, setImportFmt] = useState<"auto" | "yaml" | "json">("auto");
  const [importReplace, setImportReplace] = useState(false);
  const [importing, setImporting] = useState(false);

  useEffect(() => {
    api
      .listRulePacks()
      .then((list) => {
        if (Array.isArray(list) && list.length > 0) setPacks(list);
      })
      .catch(() => {
        // fallback stays active
      });
  }, []);

  useEffect(() => {
    if (!taxonomy) return;
    setDraft((prev) => {
      if (prev.editingId) return prev;
      const exists = taxonomy.categories.some((c) => c.id === prev.category_id);
      if (exists) return prev;
      const first = taxonomy.categories[0];
      if (!first) return prev;
      const subs = flattenSubcategories(first, lang);
      return {
        ...prev,
        category_id: first.id,
        subcategory_id: subs[0]?.id || "",
      };
    });
  }, [taxonomy, lang]);

  const selectedCatObj = useMemo(
    () => taxonomy?.categories.find((c) => c.id === draft.category_id),
    [taxonomy, draft.category_id]
  );
  const flatSubs = useMemo(
    () => flattenSubcategories(selectedCatObj, lang),
    [selectedCatObj, lang]
  );

  const loadRuleIntoEditor = (r: RuleItem, asCopy = false) => {
    setDraft({
      editingId: asCopy ? null : r.id,
      name: asCopy ? `${r.name} (copy)` : r.name,
      priority: r.priority,
      enabled: r.enabled,
      stop_on_match: r.stop_on_match ?? true,
      conflict_policy: (r.conflict_policy as RuleConflictPolicy) || "rename_new",
      category_id: r.category_id,
      subcategory_id: r.subcategory_id,
      sensitive: Boolean(r.sensitive),
      rename_enabled:
        r.rename_enabled === null || r.rename_enabled === undefined
          ? "default"
          : r.rename_enabled
          ? "on"
          : "off",
      when: hydrateConditionsFromRule(r),
      add_tags_text: (r.actions?.add_tags || []).join(", "),
      dest_template: r.actions?.dest_template || "",
      rename_template: r.actions?.rename_template || "",
      action_mode: (r.actions?.action_mode as RuleActionMode | "") || "",
      skip_ai: r.actions?.skip_ai ?? true,
    });
    setSimResult(null);
  };

  const buildPayload = (): Partial<RuleItem> => {
    const tags = draft.add_tags_text
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    const actions: NonNullable<RuleItem["actions"]> = {};
    if (tags.length > 0) actions.add_tags = tags;
    if (draft.dest_template.trim()) actions.dest_template = draft.dest_template.trim();
    if (draft.rename_template.trim()) actions.rename_template = draft.rename_template.trim();
    if (draft.action_mode) actions.action_mode = draft.action_mode;
    actions.skip_ai = draft.skip_ai;

    return {
      name: draft.name.trim() || (lang === "zh-CN" ? "未命名规则" : "Untitled Rule"),
      priority: Number.isFinite(draft.priority) ? draft.priority : 50,
      enabled: draft.enabled,
      ext_pattern: "",
      name_regex: "",
      source_glob: "",
      keyword: "",
      min_size_bytes: null,
      max_size_bytes: null,
      category_id: draft.category_id,
      subcategory_id: draft.subcategory_id,
      sensitive: draft.sensitive,
      rename_enabled:
        draft.rename_enabled === "default" ? null : draft.rename_enabled === "on",
      spec: { when: finalizeConditionTree(draft.when) as RuleConditionGroup },
      actions,
      stop_on_match: draft.stop_on_match,
      conflict_policy: draft.conflict_policy,
    };
  };

  const handleSaveRule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft.name.trim()) {
      onNotify(lang === "zh-CN" ? "请填写规则名称" : "Please enter a rule name", "err");
      return;
    }
    setSaving(true);
    try {
      const payload = buildPayload();
      if (draft.editingId) {
        await api.patchRule(draft.editingId, payload);
        onNotify(lang === "zh-CN" ? "规则已更新" : "Rule updated");
      } else {
        await api.createRule(payload);
        onNotify(lang === "zh-CN" ? "规则已创建" : "Rule created");
      }
      await onReloadRules();
      if (!draft.editingId) {
        setDraft(createEmptyDraft(taxonomy, lang));
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSaving(false);
    }
  };

  const handleSimulate = async (scope: "draft" | "all") => {
    setSimScope(scope);
    setSimulating(true);
    try {
      const res = await api.simulateRule(
        scope === "all"
          ? { rule: null, use_all_rules: true, limit: 200 }
          : { rule: buildPayload(), use_all_rules: false, limit: 200 }
      );
      setSimResult(res);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setSimulating(false);
    }
  };

  const openIoModal = async (initialTab: "export" | "import") => {
    setIoTab(initialTab);
    setIoOpen(true);
    if (initialTab === "export") {
      setExportLoading(true);
      try {
        const res = await api.exportRules(exportFmt);
        setExportText(res.content);
        setExportCount(res.count);
      } catch (err) {
        onNotify(err instanceof Error ? err.message : String(err), "err");
      } finally {
        setExportLoading(false);
      }
    }
  };

  const refreshExport = async (fmt: "yaml" | "json") => {
    setExportFmt(fmt);
    setExportLoading(true);
    try {
      const res = await api.exportRules(fmt);
      setExportText(res.content);
      setExportCount(res.count);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setExportLoading(false);
    }
  };

  const handleImportSubmit = async () => {
    if (!importText.trim()) {
      onNotify(lang === "zh-CN" ? "请粘贴或导入 YAML / JSON 内容" : "Paste or upload YAML/JSON first", "err");
      return;
    }
    setImporting(true);
    try {
      const res = await api.importRules({
        content: importText,
        format: importFmt,
        replace: importReplace,
      });
      onNotify(
        lang === "zh-CN"
          ? `导入完成：新增 ${res.imported} 条，跳过 ${res.skipped} 条`
          : `Imported ${res.imported} rule(s), skipped ${res.skipped}`
      );
      setIoOpen(false);
      setImportText("");
      await onReloadRules();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    } finally {
      setImporting(false);
    }
  };

  // Recursive immutable group updater
  const updateGroupAtPath = (
    root: RuleConditionGroup,
    path: number[],
    mutator: (g: RuleConditionGroup) => RuleConditionGroup
  ): RuleConditionGroup => {
    if (path.length === 0) return mutator(root);
    const [head, ...rest] = path;
    const nextConditions = root.conditions.map((c, idx) => {
      if (idx !== head || !isGroup(c)) return c;
      return updateGroupAtPath(c, rest, mutator);
    });
    return { ...root, conditions: nextConditions };
  };

  const renderConditionGroup = (group: RuleConditionGroup, path: number[], depth: number) => {
    const logicColors: Record<RuleLogicOp, string> = {
      all: "border-blue-200 bg-blue-50/40",
      any: "border-emerald-200 bg-emerald-50/40",
      none: "border-rose-200 bg-rose-50/40",
    };

    return (
      <div
        key={path.join("-") || "root"}
        className={`space-y-2 rounded-lg border p-2.5 ${logicColors[group.op]}`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">
              {depth === 0
                ? lang === "zh-CN"
                  ? "匹配逻辑"
                  : "Match"
                : lang === "zh-CN"
                ? "嵌套组"
                : "Subgroup"}
            </span>
            <select
              value={group.op}
              onChange={(e) => {
                const nextOp = e.target.value as RuleLogicOp;
                setDraft((prev) => ({
                  ...prev,
                  when: updateGroupAtPath(prev.when, path, (g) => ({ ...g, op: nextOp })),
                }));
              }}
              className="rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-semibold text-slate-800"
            >
              <option value="all">{lang === "zh-CN" ? "ALL · 全部满足" : "ALL (and)"}</option>
              <option value="any">{lang === "zh-CN" ? "ANY · 任一满足" : "ANY (or)"}</option>
              <option value="none">{lang === "zh-CN" ? "NONE · 均不满足" : "NONE (not)"}</option>
            </select>
          </div>

          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() =>
                setDraft((prev) => ({
                  ...prev,
                  when: updateGroupAtPath(prev.when, path, (g) => ({
                    ...g,
                    conditions: [...g.conditions, defaultLeaf()],
                  })),
                }))
              }
              className="inline-flex items-center gap-0.5 rounded-md border border-slate-200 bg-white px-2 py-1 text-[10px] font-medium text-slate-700 hover:bg-slate-50"
            >
              <Plus className="h-3 w-3" />
              {lang === "zh-CN" ? "条件" : "Clause"}
            </button>
            {depth < 2 && (
              <button
                type="button"
                onClick={() =>
                  setDraft((prev) => ({
                    ...prev,
                    when: updateGroupAtPath(prev.when, path, (g) => ({
                      ...g,
                      conditions: [...g.conditions, defaultGroup(g.op === "all" ? "any" : "all")],
                    })),
                  }))
                }
                className="inline-flex items-center gap-0.5 rounded-md border border-slate-200 bg-white px-2 py-1 text-[10px] font-medium text-indigo-700 hover:bg-indigo-50"
              >
                <Layers className="h-3 w-3" />
                {lang === "zh-CN" ? "条件组" : "Group"}
              </button>
            )}
            {depth > 0 && (
              <button
                type="button"
                onClick={() => {
                  const parentPath = path.slice(0, -1);
                  const removeIdx = path[path.length - 1];
                  setDraft((prev) => ({
                    ...prev,
                    when: updateGroupAtPath(prev.when, parentPath, (g) => ({
                      ...g,
                      conditions: g.conditions.filter((_, i) => i !== removeIdx),
                    })),
                  }));
                }}
                className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                title={t(lang, "delete")}
              >
                <Trash2 className="h-3 w-3" />
              </button>
            )}
          </div>
        </div>

        <div className="space-y-1.5">
          {group.conditions.map((cond, idx) => {
            if (isGroup(cond)) {
              return renderConditionGroup(cond, [...path, idx], depth + 1);
            }
            const fieldMeta = FIELD_OPTIONS.find((f) => f.value === cond.field);
            const hideVal = UNARY_OPS.has(cond.op);
            const isBool = fieldMeta?.kind === "bool" && !hideVal;
            return (
              <div
                key={`${path.join("-")}-leaf-${idx}`}
                className="flex flex-wrap items-center gap-1.5 rounded-md border border-slate-200/80 bg-white p-1.5"
              >
                <select
                  value={cond.field}
                  onChange={(e) => {
                    const nextField = e.target.value;
                    const nextMeta = FIELD_OPTIONS.find((f) => f.value === nextField);
                    const nextOp: RuleOperator =
                      nextMeta?.kind === "bool"
                        ? "eq"
                        : nextMeta?.kind === "number"
                        ? "gte"
                        : cond.op;
                    const nextVal = nextMeta?.kind === "bool" ? true : "";
                    setDraft((prev) => ({
                      ...prev,
                      when: updateGroupAtPath(prev.when, path, (g) => ({
                        ...g,
                        conditions: g.conditions.map((item, i) =>
                          i === idx ? { field: nextField, op: nextOp, value: nextVal } : item
                        ),
                      })),
                    }));
                  }}
                  className="w-36 rounded border border-slate-200 bg-slate-50 px-1.5 py-1 text-[11px] font-medium text-slate-800"
                >
                  {!fieldMeta && <option value={cond.field}>{cond.field}</option>}
                  <optgroup label={lang === "zh-CN" ? "文件属性" : "File"}>
                    {FIELD_OPTIONS.filter((f) => f.group === "file").map((f) => (
                      <option key={f.value} value={f.value}>
                        {lang === "zh-CN" ? f.zh : f.en}
                      </option>
                    ))}
                  </optgroup>
                  <optgroup label={lang === "zh-CN" ? "图像与视频 / EXIF" : "Media & EXIF"}>
                    {FIELD_OPTIONS.filter((f) => f.group === "media").map((f) => (
                      <option key={f.value} value={f.value}>
                        {lang === "zh-CN" ? f.zh : f.en}
                      </option>
                    ))}
                  </optgroup>
                  <optgroup label={lang === "zh-CN" ? "文本 / OCR / 压缩包" : "OCR / Doc / Archive"}>
                    {FIELD_OPTIONS.filter((f) => f.group === "content").map((f) => (
                      <option key={f.value} value={f.value}>
                        {lang === "zh-CN" ? f.zh : f.en}
                      </option>
                    ))}
                  </optgroup>
                </select>

                <select
                  value={cond.op}
                  onChange={(e) => {
                    const nextOp = e.target.value as RuleOperator;
                    setDraft((prev) => ({
                      ...prev,
                      when: updateGroupAtPath(prev.when, path, (g) => ({
                        ...g,
                        conditions: g.conditions.map((item, i) =>
                          i === idx && !isGroup(item)
                            ? {
                                ...item,
                                op: nextOp,
                                value: UNARY_OPS.has(nextOp)
                                  ? undefined
                                  : parseInputToLeafValue(
                                      formatLeafValueForInput(item),
                                      item.field,
                                      nextOp
                                    ),
                              }
                            : item
                        ),
                      })),
                    }));
                  }}
                  className="w-36 rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px] text-slate-700"
                >
                  {OPERATOR_OPTIONS.map((op) => (
                    <option key={op.value} value={op.value}>
                      {lang === "zh-CN" ? op.zh : op.en}
                    </option>
                  ))}
                </select>

                {!hideVal &&
                  (isBool ? (
                    <select
                      value={String(Boolean(cond.value))}
                      onChange={(e) => {
                        const val = e.target.value === "true";
                        setDraft((prev) => ({
                          ...prev,
                          when: updateGroupAtPath(prev.when, path, (g) => ({
                            ...g,
                            conditions: g.conditions.map((item, i) =>
                              i === idx && !isGroup(item) ? { ...item, value: val } : item
                            ),
                          })),
                        }));
                      }}
                      className="min-w-[100px] flex-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
                    >
                      <option value="true">{lang === "zh-CN" ? "是 (true)" : "True"}</option>
                      <option value="false">{lang === "zh-CN" ? "否 (false)" : "False"}</option>
                    </select>
                  ) : (
                    <input
                      value={formatLeafValueForInput(cond)}
                      onChange={(e) => {
                        const rawVal = e.target.value;
                        setDraft((prev) => ({
                          ...prev,
                          when: updateGroupAtPath(prev.when, path, (g) => ({
                            ...g,
                            conditions: g.conditions.map((item, i) =>
                              i === idx && !isGroup(item) ? { ...item, value: rawVal } : item
                            ),
                          })),
                        }));
                      }}
                      onBlur={(e) => {
                        const parsed = parseInputToLeafValue(e.target.value, cond.field, cond.op);
                        setDraft((prev) => ({
                          ...prev,
                          when: updateGroupAtPath(prev.when, path, (g) => ({
                            ...g,
                            conditions: g.conditions.map((item, i) =>
                              i === idx && !isGroup(item) ? { ...item, value: parsed } : item
                            ),
                          })),
                        }));
                      }}
                      placeholder={
                        LIST_OPS.has(cond.op)
                          ? lang === "zh-CN"
                            ? "逗号分隔多个值..."
                            : "Comma-separated values..."
                          : lang === "zh-CN"
                          ? fieldMeta?.placeholderZh || "输入匹配值..."
                          : fieldMeta?.placeholderEn || "Match value..."
                      }
                      className="min-w-[140px] flex-1 rounded border border-slate-200 px-2 py-1 font-mono text-[11px] text-slate-800 focus:border-blue-500 focus:outline-none"
                    />
                  ))}

                {group.conditions.length > 1 && (
                  <button
                    type="button"
                    onClick={() =>
                      setDraft((prev) => ({
                        ...prev,
                        when: updateGroupAtPath(prev.when, path, (g) => ({
                          ...g,
                          conditions: g.conditions.filter((_, i) => i !== idx),
                        })),
                      }))
                    }
                    className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                    title={t(lang, "delete")}
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            );
          })}
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-4 text-xs">
      {/* Top Toolbar: Apply Now + Starter Rule Packs + YAML/JSON I/O */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white p-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-slate-600">
            <PackagePlus className="h-3.5 w-3.5 text-indigo-600" />
            {t(lang, "starterRulePacks")}:
          </span>
          {packs.map((pack) => {
            const label =
              lang === "zh-CN"
                ? pack.label_zh || pack.name_zh || pack.name || pack.id
                : pack.label_en || pack.name_en || pack.name || pack.id;
            const desc =
              lang === "zh-CN"
                ? pack.description_zh || pack.description || ""
                : pack.description_en || pack.description || "";
            return (
              <button
                key={pack.id}
                type="button"
                disabled={seedingPack === pack.id}
                title={desc}
                onClick={async () => {
                  setSeedingPack(pack.id);
                  try {
                    const res = await api.seedRulePack(pack.id);
                    onNotify(
                      lang === "zh-CN"
                        ? `规则包「${label}」已导入 ${res.created} 条新规则`
                        : `Seeded ${res.created} rule(s) from "${label}"`
                    );
                    await onReloadRules();
                  } catch (err) {
                    onNotify(err instanceof Error ? err.message : String(err), "err");
                  } finally {
                    setSeedingPack(null);
                  }
                }}
                className="rounded-lg border border-indigo-200 bg-indigo-50/70 px-2.5 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
              >
                + {label}
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => openIoModal("export")}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-100"
          >
            <FileCode2 className="h-3.5 w-3.5 text-slate-600" />
            {t(lang, "yamlImportExport")}
          </button>
          <button
            type="button"
            onClick={async () => {
              try {
                const res = await api.applyRulesNow();
                onNotify(
                  lang === "zh-CN"
                    ? `已扫描 ${res.scanned} 个待审核项，规则命中更新 ${res.matched} 个`
                    : `Scanned ${res.scanned} pending item(s), matched ${res.matched}`
                );
                onGlobalRefresh();
              } catch (err) {
                onNotify(err instanceof Error ? err.message : String(err), "err");
              }
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-1.5 font-semibold text-emerald-700 hover:bg-emerald-100"
          >
            <Play className="h-3.5 w-3.5 fill-current" />
            {t(lang, "applyRulesNow")}
          </button>
        </div>
      </div>

      {/* Main Studio Grid: Editor + Live Simulator */}
      <div className="grid gap-4 xl:grid-cols-12">
        {/* Visual Rule Editor */}
        <form
          onSubmit={handleSaveRule}
          className="space-y-4 rounded-xl border border-slate-200 bg-white p-4 xl:col-span-7"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-blue-600" />
              <h3 className="text-sm font-semibold text-slate-900">
                {draft.editingId
                  ? lang === "zh-CN"
                    ? "编辑现有规则"
                    : "Edit Rule"
                  : lang === "zh-CN"
                  ? "新建可视化规则"
                  : "Create New Rule"}
              </h3>
              {draft.editingId && (
                <span className="rounded-full bg-amber-100 px-2 py-0.5 font-mono text-[10px] font-medium text-amber-800">
                  editing
                </span>
              )}
            </div>
            {draft.editingId && (
              <button
                type="button"
                onClick={() => {
                  setDraft(createEmptyDraft(taxonomy, lang));
                  setSimResult(null);
                }}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
              >
                <Plus className="h-3 w-3" />
                {lang === "zh-CN" ? "切回新建" : "New Rule"}
              </button>
            )}
          </div>

          {/* Rule Basics */}
          <div className="grid gap-3 sm:grid-cols-12">
            <div className="sm:col-span-6">
              <label className="mb-1 block text-[11px] font-medium text-slate-600">
                {t(lang, "ruleName")}
              </label>
              <input
                required
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                placeholder={lang === "zh-CN" ? "例如：电子发票 OCR 自动归档" : "e.g. Auto-file PDF invoices"}
                className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs focus:border-blue-500 focus:outline-none"
              />
            </div>
            <div className="sm:col-span-2">
              <label className="mb-1 block text-[11px] font-medium text-slate-600">
                {t(lang, "rulePriority")}
              </label>
              <input
                type="number"
                min={1}
                max={9999}
                value={draft.priority}
                onChange={(e) => setDraft({ ...draft, priority: Number(e.target.value) })}
                className="tabular-nums w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
              />
            </div>
            <div className="sm:col-span-4">
              <label className="mb-1 block text-[11px] font-medium text-slate-600">
                {lang === "zh-CN" ? "重名冲突策略" : "Conflict Policy"}
              </label>
              <select
                value={draft.conflict_policy}
                onChange={(e) =>
                  setDraft({ ...draft, conflict_policy: e.target.value as RuleConflictPolicy })
                }
                className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs"
              >
                <option value="rename_new">
                  {lang === "zh-CN" ? "重命名新文件 (_2)" : "Rename new (_2)"}
                </option>
                <option value="skip">{lang === "zh-CN" ? "跳过保留目标" : "Skip existing"}</option>
                <option value="keep_newer">
                  {lang === "zh-CN" ? "保留较新修改" : "Keep newer"}
                </option>
                <option value="keep_larger">
                  {lang === "zh-CN" ? "保留体积较大" : "Keep larger"}
                </option>
              </select>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px] text-slate-700">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={draft.enabled}
                onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })}
              />
              {lang === "zh-CN" ? "启用规则" : "Enabled"}
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={draft.stop_on_match}
                onChange={(e) => setDraft({ ...draft, stop_on_match: e.target.checked })}
              />
              {lang === "zh-CN"
                ? "命中即停止 (stop_on_match)"
                : "Stop matching subsequent rules"}
            </label>
            <label className="flex items-center gap-1.5 text-amber-800">
              <input
                type="checkbox"
                checked={draft.sensitive}
                onChange={(e) => setDraft({ ...draft, sensitive: e.target.checked })}
              />
              {t(lang, "sensitiveDefault")}
            </label>
          </div>

          {/* Composable Condition Tree */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-semibold text-slate-700">
                {lang === "zh-CN"
                  ? "1. 触发条件组 (支持嵌套 ALL / ANY / NONE 与正则命名捕获)"
                  : "1. Conditions (Nested ALL / ANY / NONE & Regex Captures)"}
              </span>
              <span className="font-mono text-[10px] text-slate-400">
                e.g. (?P&lt;ym&gt;20\d&#123;2&#125;-\d&#123;2&#125;)
              </span>
            </div>
            {renderConditionGroup(draft.when, [], 0)}
          </div>

          {/* Actions Panel */}
          <div className="space-y-3 rounded-lg border border-slate-200 bg-slate-50/60 p-3">
            <div className="text-[11px] font-semibold text-slate-700">
              {lang === "zh-CN"
                ? "2. 执行动作（分类、标签、路径与重命名模板）"
                : "2. Actions (Category, Tags, Path & Rename Templates)"}
            </div>
            <div className="grid gap-2.5 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-[11px] text-slate-600">{t(lang, "category")}</label>
                <select
                  value={draft.category_id}
                  onChange={(e) => {
                    const cid = e.target.value;
                    const c = taxonomy?.categories.find((x) => x.id === cid);
                    const subs = flattenSubcategories(c, lang);
                    setDraft({
                      ...draft,
                      category_id: cid,
                      subcategory_id: subs[0]?.id || "misc",
                    });
                  }}
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs"
                >
                  {taxonomy?.categories.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.code ? `${c.code} ` : ""}
                      {lang === "zh-CN" ? c.label_zh : c.label_en}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-600">
                  {t(lang, "subcategory")} ({lang === "zh-CN" ? "含三级子类" : "incl. nested"})
                </label>
                <select
                  value={draft.subcategory_id}
                  onChange={(e) => setDraft({ ...draft, subcategory_id: e.target.value })}
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs"
                >
                  {flatSubs.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="mb-1 block text-[11px] text-slate-600">
                  {lang === "zh-CN" ? "文件操作模式 (action_mode)" : "Action Mode"}
                </label>
                <select
                  value={draft.action_mode}
                  onChange={(e) =>
                    setDraft({ ...draft, action_mode: e.target.value as RuleActionMode | "" })
                  }
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs"
                >
                  <option value="">{lang === "zh-CN" ? "跟随扫描默认" : "Default (follow scan)"}</option>
                  <option value="move">{lang === "zh-CN" ? "移动 (move)" : "Move"}</option>
                  <option value="copy">{lang === "zh-CN" ? "复制 (copy)" : "Copy"}</option>
                  <option value="skip">{lang === "zh-CN" ? "忽略跳过 (skip)" : "Skip"}</option>
                  <option value="quarantine">{lang === "zh-CN" ? "隔离区 (quarantine)" : "Quarantine"}</option>
                  <option value="trash">{lang === "zh-CN" ? "移入回收站 (trash)" : "Recycle Bin"}</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-600">
                  {lang === "zh-CN" ? "附加标签 (逗号分隔)" : "Extra Tags (comma-separated)"}
                </label>
                <input
                  value={draft.add_tags_text}
                  onChange={(e) => setDraft({ ...draft, add_tags_text: e.target.value })}
                  placeholder={lang === "zh-CN" ? "如 发票, 财务, 2025" : "e.g. invoice, finance"}
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs"
                />
              </div>

              <div>
                <label className="mb-1 block text-[11px] text-slate-600">
                  {lang === "zh-CN" ? "自定义路径模板 (dest_template)" : "Custom Dest Template"}
                </label>
                <input
                  value={draft.dest_template}
                  onChange={(e) => setDraft({ ...draft, dest_template: e.target.value })}
                  placeholder="{Category}/{Subpath}/{YYYY-MM}"
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-600">
                  {lang === "zh-CN" ? "重命名模板 (rename_template)" : "Rename Template"}
                </label>
                <input
                  value={draft.rename_template}
                  onChange={(e) => setDraft({ ...draft, rename_template: e.target.value })}
                  placeholder="{YYYY-MM}_{Stem}"
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px]"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-600">
              <label className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={draft.skip_ai}
                  onChange={(e) => setDraft({ ...draft, skip_ai: e.target.checked })}
                />
                {lang === "zh-CN" ? "命中后跳过大模型 (skip_ai)" : "Skip LLM after match"}
              </label>
              <label className="flex items-center gap-1.5">
                <span>{t(lang, "renameDefault")}:</span>
                <select
                  value={draft.rename_enabled}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      rename_enabled: e.target.value as "default" | "on" | "off",
                    })
                  }
                  className="rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[11px]"
                >
                  <option value="default">{lang === "zh-CN" ? "继承分类" : "Inherit"}</option>
                  <option value="on">{lang === "zh-CN" ? "强制开启" : "Force ON"}</option>
                  <option value="off">{lang === "zh-CN" ? "强制关闭" : "Force OFF"}</option>
                </select>
              </label>
            </div>
          </div>

          {/* Editor Footer Actions */}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <button
              type="button"
              disabled={simulating}
              onClick={() => handleSimulate("draft")}
              className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3.5 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
            >
              <FlaskConical className={`h-3.5 w-3.5 ${simulating ? "animate-pulse" : ""}`} />
              {simulating && simScope === "draft" ? t(lang, "simulating") : t(lang, "simulateRuleBtn")}
            </button>

            <div className="flex items-center gap-2">
              {draft.editingId && (
                <button
                  type="button"
                  onClick={() => setDraft(createEmptyDraft(taxonomy, lang))}
                  className="rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-600 hover:bg-slate-50"
                >
                  {t(lang, "cancel")}
                </button>
              )}
              <button
                type="submit"
                disabled={saving}
                className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                {draft.editingId
                  ? lang === "zh-CN"
                    ? "保存修改"
                    : "Update Rule"
                  : t(lang, "addRule")}
              </button>
            </div>
          </div>
        </form>

        {/* Hazel-style Live Simulator Panel */}
        <div className="flex flex-col rounded-xl border border-slate-200 bg-white p-4 xl:col-span-5">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
            <div className="flex items-center gap-2">
              <FlaskConical className="h-4 w-4 text-indigo-600" />
              <h3 className="text-sm font-semibold text-slate-900">
                {lang === "zh-CN" ? "试运行预览 (Hazel 实时校验)" : "Live Rule Simulator"}
              </h3>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={simulating}
                onClick={() => handleSimulate("draft")}
                className={`rounded-md px-2 py-1 text-[11px] font-medium ${
                  simScope === "draft"
                    ? "bg-indigo-600 text-white"
                    : "border border-slate-200 text-slate-600 hover:bg-slate-50"
                }`}
              >
                {lang === "zh-CN" ? "测当前草稿" : "Test Draft"}
              </button>
              <button
                type="button"
                disabled={simulating}
                onClick={() => handleSimulate("all")}
                className={`rounded-md px-2 py-1 text-[11px] font-medium ${
                  simScope === "all"
                    ? "bg-indigo-600 text-white"
                    : "border border-slate-200 text-slate-600 hover:bg-slate-50"
                }`}
              >
                {lang === "zh-CN" ? "测全部启用规则" : "Test All Rules"}
              </button>
            </div>
          </div>

          {!simResult ? (
            <div className="flex flex-1 flex-col items-center justify-center py-12 text-center text-slate-400">
              <FlaskConical className="mb-2 h-8 w-8 text-slate-300" />
              <div className="text-xs font-medium text-slate-500">
                {lang === "zh-CN"
                  ? "点击「试运行规则」即时预览命中文件与 Before → After 路径"
                  : "Click 'Simulate Rule' to preview matched catalog files & Before → After paths"}
              </div>
              <div className="mt-1 text-[11px] text-slate-400">
                {lang === "zh-CN"
                  ? "纯内存只读预演，绝不修改数据库或磁盘文件"
                  : "Read-only dry run — never modifies DB or disk"}
              </div>
            </div>
          ) : (
            <div className="mt-3 flex flex-1 flex-col space-y-3">
              {/* Pass / Fail Summary Banner */}
              <div
                className={`flex items-center justify-between rounded-lg border px-3 py-2 ${
                  simResult.matched_count > 0
                    ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                    : "border-slate-200 bg-slate-50 text-slate-600"
                }`}
              >
                <div className="flex items-center gap-2 font-semibold">
                  {simResult.matched_count > 0 ? (
                    <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                  ) : (
                    <XCircle className="h-4 w-4 text-slate-400" />
                  )}
                  <span>
                    {simResult.matched_count > 0
                      ? lang === "zh-CN"
                        ? "PASS · 命中样本"
                        : "PASS · Matches Found"
                      : lang === "zh-CN"
                      ? "NO MATCH · 暂无命中"
                      : "NO MATCH"}
                  </span>
                </div>
                <span className="tabular-nums font-mono text-xs font-semibold">
                  {simResult.matched_count} / {simResult.total_tested}{" "}
                  {lang === "zh-CN" ? "已索引文件" : "tested"}
                </span>
              </div>

              {/* Match List */}
              {simResult.matches.length === 0 ? (
                <div className="rounded-lg border border-dashed border-slate-200 py-8 text-center text-[11px] text-slate-400">
                  {simResult.total_tested === 0
                    ? lang === "zh-CN"
                      ? "资产库中尚无已扫描文件。请先在「扫描与概览」扫描一个目录。"
                      : "No indexed files yet. Scan a folder first to test rules."
                    : lang === "zh-CN"
                    ? "当前规则条件未命中任何样本，请放宽条件或切换 ALL → ANY。"
                    : "No catalog files matched these conditions."}
                </div>
              ) : (
                <div className="max-h-[420px] space-y-2 overflow-y-auto pr-1">
                  {simResult.matches.map((m) => {
                    const captures = Object.entries(m.captures || {});
                    const showTrace = expandedTrace.has(m.item_id);
                    return (
                      <div
                        key={m.item_id}
                        className="rounded-lg border border-slate-200 bg-slate-50/50 p-2.5 text-[11px]"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-1.5">
                          <span className="truncate font-semibold text-slate-900">
                            {m.original_name}
                          </span>
                          <span className="rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-medium text-indigo-800">
                            {m.winning_rule}
                          </span>
                        </div>

                        {/* Before -> After */}
                        <div className="mt-1.5 space-y-0.5 rounded bg-white p-1.5 font-mono text-[10px]">
                          <div className="truncate text-slate-400" title={m.source_path}>
                            {m.source_path}
                          </div>
                          <div
                            className="flex items-center gap-1 truncate font-medium text-emerald-700"
                            title={m.destination_path}
                          >
                            <ArrowRight className="h-2.5 w-2.5 shrink-0" />
                            <span className="truncate">{m.destination_path}</span>
                          </div>
                        </div>

                        {/* Captures & Tags */}
                        {(captures.length > 0 || (m.tags && m.tags.length > 0)) && (
                          <div className="mt-1.5 flex flex-wrap gap-1">
                            {captures.map(([k, v]) => (
                              <span
                                key={k}
                                className="rounded bg-violet-100 px-1.5 py-0.5 font-mono text-[10px] text-violet-800"
                              >
                                {`{Regex.${k}}=${v}`}
                              </span>
                            ))}
                            {(m.tags || []).map((tag) => (
                              <span
                                key={tag}
                                className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] text-blue-700"
                              >
                                #{tag}
                              </span>
                            ))}
                          </div>
                        )}

                        {/* Optional clause trace */}
                        {m.clause_trace && m.clause_trace.length > 0 && (
                          <div className="mt-1.5">
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedTrace((prev) => {
                                  const next = new Set(prev);
                                  if (next.has(m.item_id)) next.delete(m.item_id);
                                  else next.add(m.item_id);
                                  return next;
                                })
                              }
                              className="text-[10px] font-medium text-slate-500 hover:text-indigo-600"
                            >
                              {showTrace
                                ? lang === "zh-CN"
                                  ? "收起条件明细"
                                  : "Hide clause trace"
                                : lang === "zh-CN"
                                ? `查看条件命中明细 (${m.clause_trace.length})`
                                : `Show clause trace (${m.clause_trace.length})`}
                            </button>
                            {showTrace && (
                              <div className="mt-1 space-y-0.5 rounded bg-slate-100 p-1.5 font-mono text-[10px] text-slate-600">
                                {m.clause_trace.map((tr, i) => {
                                  const passed = Boolean(tr.passed ?? tr.matched ?? true);
                                  const expectedVal = tr.expected ?? tr.value;
                                  return (
                                    <div key={i} className="flex items-center gap-1.5 truncate">
                                      <span
                                        className={
                                          passed ? "font-bold text-emerald-600" : "font-bold text-rose-500"
                                        }
                                      >
                                        {passed ? "✓" : "✗"}
                                      </span>
                                      <span className="truncate">
                                        {String(tr.field || "")} {String(tr.op || "")}{" "}
                                        {expectedVal !== undefined ? JSON.stringify(expectedVal) : ""}
                                        {tr.actual !== undefined && tr.actual !== null && tr.actual !== ""
                                          ? ` (got: ${String(tr.actual).slice(0, 40)})`
                                          : ""}
                                      </span>
                                    </div>
                                  );
                                })}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Existing Rules Table / List */}
      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-slate-900">
            {lang === "zh-CN" ? `已配置规则 (${rules.length})` : `Configured Rules (${rules.length})`}
          </h3>
          <span className="text-[11px] text-slate-400">
            {lang === "zh-CN"
              ? "按优先级升序执行（数值越小越先匹配）"
              : "Evaluated in ascending priority order"}
          </span>
        </div>

        {rules.length === 0 ? (
          <div className="py-10 text-center text-slate-400">{t(lang, "noRules")}</div>
        ) : (
          <div className="divide-y divide-slate-100">
            {rules.map((r) => {
              const clauseCount = countConditions(r.spec?.when);
              const isEditing = draft.editingId === r.id;
              return (
                <div
                  key={r.id}
                  className={`flex flex-wrap items-center justify-between gap-2 rounded-lg px-2 py-2.5 transition ${
                    isEditing ? "bg-blue-50/70" : "hover:bg-slate-50/70"
                  }`}
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <input
                      type="checkbox"
                      checked={r.enabled}
                      onChange={async (e) => {
                        await api.patchRule(r.id, { enabled: e.target.checked });
                        onReloadRules();
                      }}
                    />
                    <span className="tabular-nums rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-600">
                      P{r.priority}
                    </span>
                    <span className={`font-semibold ${r.enabled ? "text-slate-900" : "text-slate-400 line-through"}`}>
                      {r.name}
                    </span>

                    {clauseCount > 0 ? (
                      <span className="rounded bg-indigo-50 px-1.5 py-0.5 font-mono text-[10px] font-medium text-indigo-700">
                        {r.spec?.when && isGroup(r.spec.when)
                          ? r.spec.when.op.toUpperCase()
                          : "RULE"}{" "}
                        · {clauseCount} {lang === "zh-CN" ? "条件" : "clauses"}
                      </span>
                    ) : (
                      <>
                        {r.ext_pattern && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px]">
                            ext: {r.ext_pattern}
                          </span>
                        )}
                        {r.keyword && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px]">
                            kw: {r.keyword}
                          </span>
                        )}
                        {r.name_regex && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px]">
                            re: {r.name_regex}
                          </span>
                        )}
                        {r.source_glob && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px]">
                            glob: {r.source_glob}
                          </span>
                        )}
                      </>
                    )}

                    <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[11px] font-medium text-blue-700">
                      → {categoryLabel(taxonomy, r.category_id, lang)} /{" "}
                      {subcategoryLabel(taxonomy, r.category_id, r.subcategory_id, lang)}
                    </span>

                    {r.actions?.action_mode && (
                      <span className="rounded bg-amber-50 px-1.5 py-0.5 font-mono text-[10px] text-amber-800">
                        {r.actions.action_mode}
                      </span>
                    )}
                    {r.stop_on_match === false && (
                      <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-700">
                        {lang === "zh-CN" ? "继续后续" : "continue"}
                      </span>
                    )}
                    {r.conflict_policy && r.conflict_policy !== "rename_new" && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                        {r.conflict_policy}
                      </span>
                    )}
                    {(r.actions?.add_tags || []).slice(0, 3).map((tag) => (
                      <span
                        key={tag}
                        className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600"
                      >
                        #{tag}
                      </span>
                    ))}
                  </div>

                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => loadRuleIntoEditor(r, false)}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:border-blue-300 hover:text-blue-700"
                    >
                      <Edit3 className="h-3 w-3" />
                      {lang === "zh-CN" ? "编辑" : "Edit"}
                    </button>
                    <button
                      type="button"
                      onClick={() => loadRuleIntoEditor(r, true)}
                      title={lang === "zh-CN" ? "复制为新规则" : "Duplicate rule"}
                      className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={async () => {
                        await api.deleteRule(r.id);
                        if (draft.editingId === r.id) {
                          setDraft(createEmptyDraft(taxonomy, lang));
                        }
                        onReloadRules();
                      }}
                      className="rounded-md p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* YAML / JSON Import & Export Modal */}
      {ioOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4 backdrop-blur-[1px]"
          onClick={() => setIoOpen(false)}
        >
          <div
            className="flex max-h-[85vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-100 px-5 py-3.5">
              <div className="flex items-center gap-2">
                <FileCode2 className="h-4 w-4 text-blue-600" />
                <h3 className="text-sm font-semibold text-slate-900">
                  {t(lang, "yamlImportExport")}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setIoOpen(false)}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex gap-1.5 border-b border-slate-100 bg-slate-50/70 px-5 py-2">
              <button
                type="button"
                onClick={() => openIoModal("export")}
                className={`inline-flex items-center gap-1 rounded-lg px-3 py-1.5 text-xs font-medium ${
                  ioTab === "export" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-200/70"
                }`}
              >
                <Download className="h-3.5 w-3.5" />
                {lang === "zh-CN" ? "导出规则集" : "Export Rulebook"}
              </button>
              <button
                type="button"
                onClick={() => setIoTab("import")}
                className={`inline-flex items-center gap-1 rounded-lg px-3 py-1.5 text-xs font-medium ${
                  ioTab === "import" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-200/70"
                }`}
              >
                <Upload className="h-3.5 w-3.5" />
                {lang === "zh-CN" ? "导入规则集" : "Import Rulebook"}
              </button>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto p-5">
              {ioTab === "export" ? (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="inline-flex overflow-hidden rounded-lg border border-slate-200 text-xs">
                      <button
                        type="button"
                        onClick={() => refreshExport("yaml")}
                        className={`px-3 py-1 font-semibold ${
                          exportFmt === "yaml"
                            ? "bg-slate-800 text-white"
                            : "bg-white text-slate-600 hover:bg-slate-50"
                        }`}
                      >
                        YAML
                      </button>
                      <button
                        type="button"
                        onClick={() => refreshExport("json")}
                        className={`px-3 py-1 font-semibold ${
                          exportFmt === "json"
                            ? "bg-slate-800 text-white"
                            : "bg-white text-slate-600 hover:bg-slate-50"
                        }`}
                      >
                        JSON
                      </button>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="tabular-nums text-[11px] text-slate-400">
                        {exportCount} {lang === "zh-CN" ? "条规则" : "rules"}
                      </span>
                      <button
                        type="button"
                        onClick={() => {
                          navigator.clipboard.writeText(exportText);
                          onNotify(lang === "zh-CN" ? "已复制到剪贴板" : "Copied to clipboard");
                        }}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                      >
                        <Copy className="h-3 w-3" />
                        {lang === "zh-CN" ? "复制" : "Copy"}
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          const blob = new Blob([exportText], { type: "text/plain;charset=utf-8" });
                          const url = URL.createObjectURL(blob);
                          const a = document.createElement("a");
                          a.href = url;
                          a.download = `zhengli-rules.${exportFmt}`;
                          a.click();
                          URL.revokeObjectURL(url);
                        }}
                        className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1 text-xs font-semibold text-white hover:bg-blue-700"
                      >
                        <Download className="h-3 w-3" />
                        {lang === "zh-CN" ? "下载文件" : "Download"}
                      </button>
                    </div>
                  </div>

                  <textarea
                    readOnly
                    rows={15}
                    value={exportLoading ? "Loading..." : exportText}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 p-3 font-mono text-[11px] text-slate-800 focus:outline-none"
                  />
                </>
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <select
                        value={importFmt}
                        onChange={(e) =>
                          setImportFmt(e.target.value as "auto" | "yaml" | "json")
                        }
                        className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs"
                      >
                        <option value="auto">{lang === "zh-CN" ? "自动识别格式" : "Auto-detect"}</option>
                        <option value="yaml">YAML</option>
                        <option value="json">JSON</option>
                      </select>
                      <label className="flex items-center gap-1.5 text-xs text-rose-700">
                        <input
                          type="checkbox"
                          checked={importReplace}
                          onChange={(e) => setImportReplace(e.target.checked)}
                        />
                        {lang === "zh-CN" ? "覆盖清空现有规则" : "Replace existing rules"}
                      </label>
                    </div>
                    <label className="cursor-pointer rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100">
                      <input
                        type="file"
                        accept=".yaml,.yml,.json,.txt"
                        className="hidden"
                        onChange={(e) => {
                          const file = e.target.files?.[0];
                          if (!file) return;
                          file.text().then((txt) => setImportText(txt));
                        }}
                      />
                      {lang === "zh-CN" ? "选择本地文件..." : "Load file..."}
                    </label>
                  </div>

                  <textarea
                    rows={13}
                    value={importText}
                    onChange={(e) => setImportText(e.target.value)}
                    placeholder={
                      lang === "zh-CN"
                        ? "在此粘贴 YAML 或 JSON 规则集内容..."
                        : "Paste YAML or JSON rulebook content here..."
                    }
                    className="w-full rounded-lg border border-slate-200 p-3 font-mono text-[11px] text-slate-800 focus:border-blue-500 focus:outline-none"
                  />

                  <div className="flex justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => setIoOpen(false)}
                      className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
                    >
                      {t(lang, "cancel")}
                    </button>
                    <button
                      type="button"
                      disabled={importing}
                      onClick={handleImportSubmit}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                    >
                      <Upload className="h-3.5 w-3.5" />
                      {lang === "zh-CN" ? "导入规则" : "Import"}
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
