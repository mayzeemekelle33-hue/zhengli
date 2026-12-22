import { useCallback, useEffect, useState } from "react";
import { Plus, RotateCcw, Save, Sparkles, Trash2, Wand2, X } from "lucide-react";
import { api } from "../api";
import { RuleStudio } from "../components/RuleStudio";
import { categoryLabel, flattenSubcategories, t } from "../i18n";
import type {
  Language,
  ProposedSubcategory,
  RuleItem,
  TaxonomyConfig,
  TaxonomyPresetInfo,
} from "../types";

interface TaxonomyRulesPageProps {
  lang: Language;
  taxonomy: TaxonomyConfig | null;
  onTaxonomySaved: (t: TaxonomyConfig) => void;
  onGlobalRefresh: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

const FALLBACK_PRESETS: TaxonomyPresetInfo[] = [
  {
    id: "para_jd",
    label_zh: "PARA × Johnny.Decimal",
    label_en: "PARA × Johnny.Decimal",
    description_zh: "3–4级系统化全盘目录（10 项目 / 20 领域 / 30 资源 / 40 归档）",
    description_en: "3-4 level systematic disk skeleton (10 Projects / 20 Areas / 30 Resources / 40 Archive)",
    levels: "3-4",
  },
  {
    id: "asset_library",
    label_zh: "创意资源素材库",
    label_en: "Creative Asset Library",
    description_zh: "面向设计/影视/摄影的 3 级创意素材 DAM 分类树",
    description_en: "3-level creative DAM hierarchy for design, video & photography",
    levels: "3",
  },
  {
    id: "johnny_decimal",
    label_zh: "Johnny.Decimal 编号",
    label_en: "Johnny.Decimal Numeric",
    description_zh: "10–59 标准十进制数字编码目录体系",
    description_en: "10-59 standard numeric disk hierarchy",
    levels: "3",
  },
  {
    id: "general",
    label_zh: "通用个人",
    label_en: "General Personal",
    description_zh: "经典简洁双级个人文件与照片分类",
    description_en: "Classic clean 2-level personal file & photo organization",
    levels: "2",
  },
];

function domainBadgeClass(domain?: string): string {
  const d = (domain || "").toLowerCase();
  if (d.includes("project")) return "bg-blue-50 text-blue-700 border-blue-200";
  if (d.includes("area")) return "bg-emerald-50 text-emerald-700 border-emerald-200";
  if (d.includes("resource")) return "bg-violet-50 text-violet-700 border-violet-200";
  if (d.includes("archive")) return "bg-slate-100 text-slate-600 border-slate-200";
  return "bg-indigo-50 text-indigo-700 border-indigo-200";
}

export function TaxonomyRulesPage({
  lang,
  taxonomy,
  onTaxonomySaved,
  onGlobalRefresh,
  onNotify,
}: TaxonomyRulesPageProps) {
  const [tab, setTab] = useState<"taxonomy" | "proposals" | "rules">("taxonomy");
  const [draft, setDraft] = useState<TaxonomyConfig | null>(taxonomy);
  const [presets, setPresets] = useState<TaxonomyPresetInfo[]>(FALLBACK_PRESETS);
  const [proposals, setProposals] = useState<ProposedSubcategory[]>([]);
  const [proposalEdits, setProposalEdits] = useState<
    Record<string, { label_zh: string; label_en: string; merge_into: string }>
  >({});
  const [rules, setRules] = useState<RuleItem[]>([]);

  // Inline 3rd-level child quick-add state
  const [addingChildKey, setAddingChildKey] = useState<string | null>(null);
  const [childZh, setChildZh] = useState("");
  const [childEn, setChildEn] = useState("");
  const [childCode, setChildCode] = useState("");

  useEffect(() => {
    if (taxonomy) {
      setDraft(structuredClone(taxonomy));
    }
  }, [taxonomy]);

  useEffect(() => {
    api
      .listTaxonomyPresets()
      .then((list) => {
        if (Array.isArray(list) && list.length > 0) setPresets(list);
      })
      .catch(() => {
        // keep built-in 4 presets fallback
      });
  }, []);

  const loadAux = useCallback(async () => {
    try {
      const [p, r] = await Promise.all([api.listProposals("pending"), api.listRules()]);
      setProposals(p);
      setRules(r);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  }, [onNotify]);

  useEffect(() => {
    loadAux();
  }, [loadAux]);

  const saveTax = async () => {
    if (!draft) return;
    try {
      const saved = await api.saveTaxonomy(draft);
      onTaxonomySaved(saved);
      onNotify(t(lang, "savedToast"));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : String(err), "err");
    }
  };

  const addSub = (catIdx: number) => {
    if (!draft) return;
    const rawZh = window.prompt(lang === "zh-CN" ? "新子分类中文名：" : "Chinese label:");
    if (!rawZh?.trim()) return;
    const rawEn = window.prompt(lang === "zh-CN" ? "新子分类英文名/ID：" : "English label:", rawZh.trim());
    const en = (rawEn || rawZh).trim();
    const id =
      en
        .toLowerCase()
        .replace(/[^a-z0-9\u4e00-\u9fff]+/g, "_")
        .replace(/^_|_$/g, "") || `sub_${Date.now()}`;
    const next = structuredClone(draft);
    next.categories[catIdx].subcategories.push({
      id,
      code: "",
      label_zh: rawZh.trim(),
      label_en: en,
      description: "",
      sensitive: false,
      rename_enabled: false,
      path_template: null,
      keywords: [],
      children: [],
    });
    setDraft(next);
  };

  const commitAddChild = (cIdx: number, sIdx: number) => {
    if (!draft || !childZh.trim()) return;
    const en = (childEn.trim() || childZh.trim());
    const id =
      en
        .toLowerCase()
        .replace(/[^a-z0-9\u4e00-\u9fff]+/g, "_")
        .replace(/^_|_$/g, "") || `child_${Date.now()}`;
    const next = structuredClone(draft);
    const parentSub = next.categories[cIdx].subcategories[sIdx];
    if (!parentSub.children) parentSub.children = [];
    parentSub.children.push({
      id,
      code: childCode.trim(),
      label_zh: childZh.trim(),
      label_en: en,
      description: "",
      sensitive: parentSub.sensitive,
      rename_enabled: parentSub.rename_enabled,
      path_template: null,
      keywords: [],
      children: [],
    });
    setDraft(next);
    setAddingChildKey(null);
    setChildZh("");
    setChildEn("");
    setChildCode("");
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{t(lang, "taxTitle")}</h2>
          <p className="mt-0.5 text-xs text-slate-500">{t(lang, "taxSubtitle")}</p>
        </div>
        {tab === "taxonomy" && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={async () => {
                if (!window.confirm(lang === "zh-CN" ? "恢复默认分类树？" : "Reset taxonomy to defaults?"))
                  return;
                const res = await api.resetTaxonomy();
                onTaxonomySaved(res);
                onNotify(t(lang, "savedToast"));
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              {t(lang, "resetTaxonomy")}
            </button>
            <button
              type="button"
              onClick={saveTax}
              className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-700"
            >
              <Save className="h-3.5 w-3.5" />
              {t(lang, "saveTaxonomy")}
            </button>
          </div>
        )}
      </div>

      {/* Tabs */}
      <div className="flex gap-1.5 rounded-xl border border-slate-200 bg-white p-2 text-xs">
        <button
          type="button"
          onClick={() => setTab("taxonomy")}
          className={`rounded-lg px-3 py-1.5 font-medium ${
            tab === "taxonomy" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-100"
          }`}
        >
          {t(lang, "tabTaxonomy")}
        </button>
        <button
          type="button"
          onClick={() => setTab("proposals")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium ${
            tab === "proposals" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-100"
          }`}
        >
          <Sparkles className="h-3.5 w-3.5" />
          {t(lang, "tabProposals")} ({proposals.length})
        </button>
        <button
          type="button"
          onClick={() => setTab("rules")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium ${
            tab === "rules" ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-100"
          }`}
        >
          <Wand2 className="h-3.5 w-3.5" />
          {t(lang, "tabRules")} ({rules.length})
        </button>
      </div>

      {/* Taxonomy tree editor */}
      {tab === "taxonomy" && draft && (
        <div className="space-y-3">
          {/* Dynamic Presets Bar */}
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
            {presets.map((p) => {
              const active = (draft.preset || "general") === p.id;
              const label = lang === "zh-CN" ? p.label_zh : p.label_en;
              const desc = lang === "zh-CN" ? p.description_zh : p.description_en;
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={async () => {
                    if (active) return;
                    if (
                      !window.confirm(
                        lang === "zh-CN"
                          ? `切换为「${label}」分类预设？（将替换当前分类树并刷新待审核目标路径）`
                          : `Switch taxonomy to the "${label}" preset?`
                      )
                    ) {
                      return;
                    }
                    try {
                      const res = await api.applyTaxonomyPreset(p.id);
                      onTaxonomySaved(res);
                      onNotify(
                        lang === "zh-CN" ? `已切换为「${label}」预设` : `Switched to ${label} preset`
                      );
                    } catch (err) {
                      onNotify(err instanceof Error ? err.message : String(err), "err");
                    }
                  }}
                  className={`rounded-xl border p-3 text-left transition ${
                    active
                      ? "border-indigo-500 bg-indigo-50/70 ring-1 ring-indigo-500/30"
                      : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50/70"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className={`text-xs font-semibold ${
                        active ? "text-indigo-900" : "text-slate-900"
                      }`}
                    >
                      {label}
                    </span>
                    <span
                      className={`rounded-full px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                        active
                          ? "bg-indigo-600 text-white"
                          : "bg-slate-100 text-slate-500"
                      }`}
                    >
                      {String(p.levels)}L
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 text-[11px] text-slate-500">{desc}</p>
                </button>
              );
            })}
          </div>

          <div className="rounded-lg bg-blue-50/70 px-3 py-2 text-[11px] text-blue-800">
            {t(lang, "templateHint")}{" "}
            <span className="font-mono text-blue-700">
              {"{Domain} {Code} {Subpath} {Quarter} {Orientation} {Resolution} {SizeTier} {DurationTier} {Camera} {Parent} {PrimaryTag} {Regex.<name>}"}
            </span>
          </div>

          {draft.categories.map((cat, cIdx) => (
            <div key={cat.id} className="rounded-xl border border-slate-200 bg-white p-4 text-xs">
              <div className="flex flex-wrap items-center gap-2.5 border-b border-slate-100 pb-3">
                {cat.code && (
                  <span className="rounded bg-indigo-600 px-1.5 py-0.5 font-mono text-[11px] font-bold text-white">
                    {cat.code}
                  </span>
                )}
                {cat.domain && (
                  <span
                    className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${domainBadgeClass(
                      cat.domain
                    )}`}
                  >
                    {cat.domain}
                  </span>
                )}
                <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-slate-600">
                  {cat.id}
                </span>
                <input
                  value={cat.label_zh}
                  onChange={(e) => {
                    const next = structuredClone(draft);
                    next.categories[cIdx].label_zh = e.target.value;
                    setDraft(next);
                  }}
                  className="w-28 rounded-md border border-slate-200 px-2 py-1 font-semibold"
                />
                <input
                  value={cat.label_en}
                  onChange={(e) => {
                    const next = structuredClone(draft);
                    next.categories[cIdx].label_en = e.target.value;
                    setDraft(next);
                  }}
                  className="w-36 rounded-md border border-slate-200 px-2 py-1"
                />
                <div className="flex min-w-[240px] flex-1 items-center gap-1.5">
                  <span className="shrink-0 text-slate-400">{t(lang, "pathTemplate")}:</span>
                  <input
                    value={cat.path_template}
                    onChange={(e) => {
                      const next = structuredClone(draft);
                      next.categories[cIdx].path_template = e.target.value;
                      setDraft(next);
                    }}
                    className="flex-1 rounded-md border border-slate-200 px-2 py-1 font-mono text-[11px]"
                  />
                </div>
                <label className="flex items-center gap-1 text-slate-600">
                  <input
                    type="checkbox"
                    checked={cat.rename_enabled}
                    onChange={(e) => {
                      const next = structuredClone(draft);
                      next.categories[cIdx].rename_enabled = e.target.checked;
                      setDraft(next);
                    }}
                  />
                  {t(lang, "renameDefault")}
                </label>
                <button
                  type="button"
                  onClick={() => addSub(cIdx)}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                >
                  <Plus className="h-3 w-3" />
                  {t(lang, "addSubcategory")}
                </button>
              </div>

              <div className="mt-2.5 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                {cat.subcategories.map((sub, sIdx) => {
                  const subKey = `${cat.id}::${sub.id}`;
                  const isAddingChild = addingChildKey === subKey;
                  const children = sub.children || [];
                  return (
                    <div
                      key={sub.id}
                      className="flex flex-col gap-1.5 rounded-lg border border-slate-200/80 bg-slate-50/70 p-2.5"
                    >
                      {/* Row 1: code + labels + flags + delete */}
                      <div className="flex flex-wrap items-center gap-1.5">
                        {sub.code && (
                          <span className="rounded bg-indigo-100 px-1.5 py-0.5 font-mono text-[10px] font-bold text-indigo-800">
                            {sub.code}
                          </span>
                        )}
                        <input
                          value={sub.label_zh}
                          onChange={(e) => {
                            const next = structuredClone(draft);
                            next.categories[cIdx].subcategories[sIdx].label_zh = e.target.value;
                            setDraft(next);
                          }}
                          className="w-24 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[11px] font-medium"
                        />
                        <input
                          value={sub.label_en}
                          onChange={(e) => {
                            const next = structuredClone(draft);
                            next.categories[cIdx].subcategories[sIdx].label_en = e.target.value;
                            setDraft(next);
                          }}
                          className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[11px] text-slate-600"
                        />
                        <label
                          className="flex items-center gap-0.5 text-[10px] text-slate-500"
                          title={t(lang, "renameDefault")}
                        >
                          <input
                            type="checkbox"
                            checked={sub.rename_enabled}
                            onChange={(e) => {
                              const next = structuredClone(draft);
                              next.categories[cIdx].subcategories[sIdx].rename_enabled =
                                e.target.checked;
                              setDraft(next);
                            }}
                          />
                          RN
                        </label>
                        <label
                          className="flex items-center gap-0.5 text-[10px] text-amber-700"
                          title={t(lang, "sensitiveDefault")}
                        >
                          <input
                            type="checkbox"
                            checked={sub.sensitive}
                            onChange={(e) => {
                              const next = structuredClone(draft);
                              next.categories[cIdx].subcategories[sIdx].sensitive =
                                e.target.checked;
                              setDraft(next);
                            }}
                          />
                          S
                        </label>
                        {cat.subcategories.length > 1 && (
                          <button
                            type="button"
                            onClick={() => {
                              const next = structuredClone(draft);
                              next.categories[cIdx].subcategories.splice(sIdx, 1);
                              setDraft(next);
                            }}
                            className="text-slate-400 hover:text-rose-600"
                          >
                            <Trash2 className="h-3 w-3" />
                          </button>
                        )}
                      </div>

                      {/* Row 2: Subcategory Path Template Override */}
                      <input
                        value={sub.path_template || ""}
                        onChange={(e) => {
                          const val = e.target.value;
                          const next = structuredClone(draft);
                          next.categories[cIdx].subcategories[sIdx].path_template = val.trim()
                            ? val
                            : null;
                          setDraft(next);
                        }}
                        placeholder={
                          lang === "zh-CN"
                            ? "子路径模板（留空继承一级分类）"
                            : "Path template override (optional)"
                        }
                        className="w-full rounded border border-slate-200/80 bg-white/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-600 placeholder:text-slate-400 focus:border-blue-400 focus:outline-none"
                      />

                      {/* Row 3: Nested 3rd-level children chips + inline add */}
                      <div className="flex flex-wrap items-center gap-1 pt-0.5">
                        {children.map((ch, chIdx) => (
                          <span
                            key={ch.id}
                            className="inline-flex items-center gap-1 rounded-full border border-indigo-200/80 bg-white px-2 py-0.5 text-[10px] text-slate-700"
                            title={`${ch.label_zh} / ${ch.label_en} (${ch.id})`}
                          >
                            {ch.code && (
                              <span className="font-mono font-semibold text-indigo-600">
                                {ch.code}
                              </span>
                            )}
                            <span>{lang === "zh-CN" ? ch.label_zh : ch.label_en}</span>
                            <button
                              type="button"
                              onClick={() => {
                                const next = structuredClone(draft);
                                next.categories[cIdx].subcategories[sIdx].children?.splice(chIdx, 1);
                                setDraft(next);
                              }}
                              className="text-slate-400 hover:text-rose-600"
                              title={t(lang, "delete")}
                            >
                              <X className="h-2.5 w-2.5" />
                            </button>
                          </span>
                        ))}

                        {!isAddingChild ? (
                          <button
                            type="button"
                            onClick={() => {
                              setAddingChildKey(subKey);
                              setChildZh("");
                              setChildEn("");
                              setChildCode("");
                            }}
                            className="inline-flex items-center gap-0.5 rounded-full border border-dashed border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-500 hover:border-indigo-400 hover:text-indigo-700"
                          >
                            <Plus className="h-2.5 w-2.5" />
                            {lang === "zh-CN" ? "三级子类" : "Child"}
                          </button>
                        ) : (
                          <div className="mt-1 flex w-full flex-wrap items-center gap-1 rounded-md border border-indigo-200 bg-white p-1.5">
                            <input
                              value={childCode}
                              onChange={(e) => setChildCode(e.target.value)}
                              placeholder="21.01"
                              className="w-12 rounded border border-slate-200 px-1 py-0.5 font-mono text-[10px]"
                            />
                            <input
                              value={childZh}
                              onChange={(e) => setChildZh(e.target.value)}
                              placeholder={lang === "zh-CN" ? "中文名" : "ZH label"}
                              className="w-20 rounded border border-slate-200 px-1.5 py-0.5 text-[10px]"
                            />
                            <input
                              value={childEn}
                              onChange={(e) => setChildEn(e.target.value)}
                              placeholder="English"
                              className="min-w-[60px] flex-1 rounded border border-slate-200 px-1.5 py-0.5 text-[10px]"
                            />
                            <button
                              type="button"
                              onClick={() => commitAddChild(cIdx, sIdx)}
                              className="rounded bg-indigo-600 px-1.5 py-0.5 text-[10px] font-semibold text-white hover:bg-indigo-700"
                            >
                              OK
                            </button>
                            <button
                              type="button"
                              onClick={() => setAddingChildKey(null)}
                              className="p-0.5 text-slate-400 hover:text-slate-700"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      )}

      {/* AI Proposed Subcategories */}
      {tab === "proposals" && (
        <div className="rounded-xl border border-slate-200 bg-white p-4 text-xs">
          {proposals.length === 0 ? (
            <div className="py-12 text-center text-slate-400">{t(lang, "noProposals")}</div>
          ) : (
            <div className="divide-y divide-slate-100">
              {proposals.map((p) => {
                const edit = proposalEdits[p.id] || {
                  label_zh: p.label_zh,
                  label_en: p.label_en,
                  merge_into: "",
                };
                const catObj = taxonomy?.categories.find((c) => c.id === p.category_id);
                const existingSubs = flattenSubcategories(catObj, lang);
                const setEdit = (patch: Partial<typeof edit>) =>
                  setProposalEdits((prev) => ({ ...prev, [p.id]: { ...edit, ...patch } }));
                return (
                  <div key={p.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded bg-blue-50 px-2 py-0.5 font-medium text-blue-700">
                        {categoryLabel(taxonomy, p.category_id, lang)}
                      </span>
                      <input
                        value={edit.label_zh}
                        onChange={(e) => setEdit({ label_zh: e.target.value })}
                        placeholder="中文名"
                        className="w-28 rounded-md border border-slate-200 px-2 py-1 text-xs font-semibold text-slate-900"
                      />
                      <input
                        value={edit.label_en}
                        onChange={(e) => setEdit({ label_en: e.target.value })}
                        placeholder="English"
                        className="w-32 rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-700"
                      />
                      <span className="tabular-nums rounded-full bg-violet-50 px-2 py-0.5 text-[11px] text-violet-700">
                        {p.sample_count} {t(lang, "filesUnit")}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={async () => {
                          const res = await api.approveProposal(p.id, {
                            label_zh: edit.label_zh.trim() || p.label_zh,
                            label_en: edit.label_en.trim() || p.label_en,
                          });
                          const freshTax = await api.getTaxonomy();
                          onTaxonomySaved(freshTax);
                          onNotify(
                            `${lang === "zh-CN" ? "已新建分类并重分配" : "Approved & reassigned"}: ${res.reassigned_items}`
                          );
                          loadAux();
                          onGlobalRefresh();
                        }}
                        className="rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white hover:bg-blue-700"
                      >
                        {t(lang, "approveNewSub")}
                      </button>
                      <div className="flex items-center gap-1">
                        <select
                          value={edit.merge_into}
                          onChange={(e) => setEdit({ merge_into: e.target.value })}
                          className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700"
                        >
                          <option value="">{t(lang, "mergeInto")}...</option>
                          {existingSubs.map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.label}
                            </option>
                          ))}
                        </select>
                        {edit.merge_into && (
                          <button
                            type="button"
                            onClick={async () => {
                              const res = await api.approveProposal(p.id, {
                                merge_into_sub_id: edit.merge_into,
                              });
                              onNotify(
                                `${lang === "zh-CN" ? "已合并并重分配" : "Merged & reassigned"}: ${res.reassigned_items}`
                              );
                              loadAux();
                              onGlobalRefresh();
                            }}
                            className="rounded-lg bg-slate-800 px-2.5 py-1.5 font-medium text-white hover:bg-slate-900"
                          >
                            OK
                          </button>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={async () => {
                          await api.rejectProposal(p.id);
                          loadAux();
                          onGlobalRefresh();
                        }}
                        className="rounded-lg border border-slate-200 px-3 py-1.5 text-slate-600 hover:bg-slate-50"
                      >
                        {t(lang, "reject")}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Visual Rule Studio v2 */}
      {tab === "rules" && (
        <RuleStudio
          lang={lang}
          taxonomy={draft}
          rules={rules}
          onReloadRules={loadAux}
          onGlobalRefresh={onGlobalRefresh}
          onNotify={onNotify}
        />
      )}
    </div>
  );
}
