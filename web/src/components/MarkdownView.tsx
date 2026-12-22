import React from "react";
import type { AgentCitation } from "../types";

interface MarkdownViewProps {
  text: string;
  citations?: AgentCitation[];
  onCiteClick?: (cit: AgentCitation) => void;
}

function renderInline(
  line: string,
  citations: AgentCitation[],
  onCiteClick?: (cit: AgentCitation) => void
): React.ReactNode[] {
  // Split inline code, bold, and [N] citation markers safely without HTML injection.
  const tokenRe = /(`[^`]+`|\*\*[^*]+\*\*|\[\d+\])/g;
  const parts = line.split(tokenRe);
  const byIdx = new Map<number, AgentCitation>();
  for (const c of citations) byIdx.set(c.index, c);

  return parts.map((part, i) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      return (
        <code
          key={i}
          className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[11px] text-slate-800"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      return (
        <strong key={i} className="font-semibold text-slate-900">
          {part.slice(2, -2)}
        </strong>
      );
    }
    const citeMatch = /^\[(\d+)\]$/.exec(part);
    if (citeMatch) {
      const idxNum = Number(citeMatch[1]);
      const cit = byIdx.get(idxNum);
      if (cit) {
        return (
          <button
            key={i}
            type="button"
            onClick={() => onCiteClick?.(cit)}
            title={`${cit.name} — ${cit.path}`}
            className="mx-0.5 inline-flex items-center rounded bg-blue-50 px-1.5 py-0.5 align-baseline text-[10px] font-semibold text-blue-700 hover:bg-blue-100"
          >
            [{idxNum}]
          </button>
        );
      }
    }
    return <React.Fragment key={i}>{part}</React.Fragment>;
  });
}

export function MarkdownView({ text, citations = [], onCiteClick }: MarkdownViewProps) {
  const lines = (text || "").replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block
    if (line.trim().startsWith("```")) {
      const lang = line.trim().slice(3).trim();
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push(
        <div key={`code-${i}`} className="my-2 overflow-hidden rounded-lg border border-slate-200 bg-slate-900">
          {lang && (
            <div className="border-b border-slate-800 px-3 py-1 font-mono text-[10px] uppercase text-slate-400">
              {lang}
            </div>
          )}
          <pre className="overflow-x-auto p-3 font-mono text-[11px] leading-relaxed text-slate-100">
            {codeLines.join("\n")}
          </pre>
        </div>
      );
      continue;
    }

    // Markdown pipe table
    if (
      line.trim().startsWith("|") &&
      i + 1 < lines.length &&
      /^\s*\|?(\s*:?-{2,}:?\s*\|)+/.test(lines[i + 1])
    ) {
      const headerCells = line
        .trim()
        .replace(/^\|/, "")
        .replace(/\|$/, "")
        .split("|")
        .map((c) => c.trim());
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        bodyRows.push(
          lines[i]
            .trim()
            .replace(/^\|/, "")
            .replace(/\|$/, "")
            .split("|")
            .map((c) => c.trim())
        );
        i++;
      }
      blocks.push(
        <div key={`tbl-${i}`} className="my-2 overflow-x-auto rounded-lg border border-slate-200">
          <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
            <thead className="bg-slate-50">
              <tr>
                {headerCells.map((h, hi) => (
                  <th key={hi} className="px-3 py-2 font-semibold text-slate-700">
                    {renderInline(h, citations, onCiteClick)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 bg-white">
              {bodyRows.map((row, ri) => (
                <tr key={ri} className="hover:bg-slate-50/70">
                  {headerCells.map((_, ci) => (
                    <td key={ci} className="px-3 py-1.5 text-slate-700">
                      {renderInline(row[ci] ?? "", citations, onCiteClick)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Headings
    const hMatch = /^(#{1,4})\s+(.*)$/.exec(line);
    if (hMatch) {
      const lvl = hMatch[1].length;
      const cls =
        lvl === 1
          ? "mt-3 mb-1.5 text-base font-bold text-slate-900"
          : lvl === 2
          ? "mt-3 mb-1 text-sm font-bold text-slate-900"
          : "mt-2 mb-1 text-xs font-semibold text-slate-800";
      blocks.push(
        <div key={`h-${i}`} className={cls}>
          {renderInline(hMatch[2], citations, onCiteClick)}
        </div>
      );
      i++;
      continue;
    }

    // Unordered / ordered list
    if (/^\s*([-*•]|\d+\.)\s+/.test(line)) {
      const items: Array<{ ordered: boolean; text: string }> = [];
      const ordered = /^\s*\d+\./.test(line);
      while (i < lines.length && /^\s*([-*•]|\d+\.)\s+/.test(lines[i])) {
        items.push({
          ordered: /^\s*\d+\./.test(lines[i]),
          text: lines[i].replace(/^\s*([-*•]|\d+\.)\s+/, ""),
        });
        i++;
      }
      const ListTag = ordered ? "ol" : "ul";
      blocks.push(
        <ListTag
          key={`list-${i}`}
          className={`my-1.5 space-y-1 pl-5 text-xs leading-relaxed text-slate-700 ${
            ordered ? "list-decimal" : "list-disc"
          }`}
        >
          {items.map((it, li) => (
            <li key={li}>{renderInline(it.text, citations, onCiteClick)}</li>
          ))}
        </ListTag>
      );
      continue;
    }

    // Blank line
    if (!line.trim()) {
      i++;
      continue;
    }

    // Paragraph
    const para: string[] = [line];
    i++;
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith("```") &&
      !lines[i].trim().startsWith("|") &&
      !/^#{1,4}\s+/.test(lines[i]) &&
      !/^\s*([-*•]|\d+\.)\s+/.test(lines[i])
    ) {
      para.push(lines[i]);
      i++;
    }
    blocks.push(
      <p key={`p-${i}`} className="my-1.5 text-xs leading-relaxed text-slate-700">
        {renderInline(para.join(" "), citations, onCiteClick)}
      </p>
    );
  }

  return <div className="space-y-0.5 break-words">{blocks}</div>;
}
