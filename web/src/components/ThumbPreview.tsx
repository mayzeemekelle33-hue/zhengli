import { useState } from "react";
import {
  Archive,
  BookOpen,
  Camera,
  Code2,
  Eye,
  EyeOff,
  File,
  FileText,
  Film,
  FolderGit2,
  Image as ImageIcon,
  Music,
  Palette,
  ShieldAlert,
} from "lucide-react";
import { formatDuration, thumbUrl } from "../api";
import { t } from "../i18n";
import type { FileItem, Language, MediaKind } from "../types";

export function MediaKindIcon({ kind, className = "h-8 w-8" }: { kind: MediaKind; className?: string }) {
  switch (kind) {
    case "photo":
      return <ImageIcon className={`${className} text-sky-500`} />;
    case "raw":
      return <Camera className={`${className} text-indigo-500`} />;
    case "video":
      return <Film className={`${className} text-violet-500`} />;
    case "document":
      return <FileText className={`${className} text-amber-600`} />;
    case "design":
      return <Palette className={`${className} text-pink-500`} />;
    case "audio":
      return <Music className={`${className} text-emerald-500`} />;
    case "ebook":
      return <BookOpen className={`${className} text-teal-600`} />;
    case "code_data":
      return <Code2 className={`${className} text-slate-600`} />;
    case "archive_installer":
      return <Archive className={`${className} text-orange-500`} />;
    default:
      return <File className={`${className} text-slate-400`} />;
  }
}

interface ThumbPreviewProps {
  item: FileItem;
  blurSensitive: boolean;
  lang: Language;
  aspectClass?: string;
  compact?: boolean;
}

export function ThumbPreview({
  item,
  blurSensitive,
  lang,
  aspectClass = "aspect-[4/3]",
  compact = false,
}: ThumbPreviewProps) {
  const [revealed, setRevealed] = useState(false);
  const [imgErr, setImgErr] = useState(false);
  const url = imgErr ? null : thumbUrl(item);
  const shouldBlur = item.sensitive && blurSensitive && !revealed;

  return (
    <div
      className={`relative overflow-hidden bg-slate-100 ${aspectClass} flex items-center justify-center select-none`}
    >
      {url ? (
        <img
          src={url}
          alt={item.original_name}
          loading="lazy"
          onError={() => setImgErr(true)}
          className={`h-full w-full object-cover ${
            shouldBlur ? "sensitive-blur" : "sensitive-revealed"
          }`}
        />
      ) : (
        <div className="flex flex-col items-center gap-1.5 text-slate-400">
          {item.is_project_dir ? (
            <FolderGit2 className={compact ? "h-6 w-6 text-indigo-500" : "h-9 w-9 text-indigo-500"} />
          ) : (
            <MediaKindIcon kind={item.media_kind} className={compact ? "h-6 w-6" : "h-9 w-9"} />
          )}
          {!compact && (
            <span className="rounded bg-white/90 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-slate-600 shadow-xs">
              {item.is_project_dir ? "PROJECT" : item.ext.replace(".", "") || "FILE"}
            </span>
          )}
        </div>
      )}

      {/* Sensitive click-to-reveal overlay (only when blurSensitive is explicitly enabled) */}
      {shouldBlur && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            setRevealed(true);
          }}
          className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-slate-900/35 px-2 text-center text-white transition hover:bg-slate-900/45"
        >
          <ShieldAlert className={compact ? "h-4 w-4 text-amber-300" : "h-5 w-5 text-amber-300"} />
          {!compact && (
            <span className="inline-flex items-center gap-1 rounded-full bg-black/55 px-2.5 py-0.5 text-[11px] font-medium">
              <Eye className="h-3 w-3" />
              {t(lang, "clickReveal")}
            </span>
          )}
        </button>
      )}

      {/* Non-blocking subtle corner dot when sensitive & blurSensitive is OFF */}
      {item.sensitive && !blurSensitive && (
        <span
          className="pointer-events-none absolute right-2 top-2 h-2.5 w-2.5 rounded-full bg-amber-500 shadow-xs ring-2 ring-white/95"
          title={item.sensitive_reason || t(lang, "sensitiveTag")}
        />
      )}

      {item.sensitive && blurSensitive && revealed && !compact && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            setRevealed(false);
          }}
          className="absolute bottom-1.5 right-1.5 inline-flex items-center gap-1 rounded-md bg-slate-900/75 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-slate-900"
        >
          <EyeOff className="h-3 w-3" />
          {t(lang, "hidePreview")}
        </button>
      )}

      {/* Bottom-left badges: duration / RAW / sidecars */}
      {!compact && (
        <div className="pointer-events-none absolute bottom-1.5 left-1.5 flex items-center gap-1">
          {item.duration_sec !== null && item.duration_sec > 0 && (
            <span className="tabular-nums rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-white">
              {formatDuration(item.duration_sec)}
            </span>
          )}
          {item.media_kind === "raw" && (
            <span className="rounded bg-indigo-600/90 px-1.5 py-0.5 text-[10px] font-semibold text-white">
              RAW
            </span>
          )}
          {item.sidecars.length > 0 && (
            <span className="rounded bg-slate-900/75 px-1.5 py-0.5 text-[10px] font-medium text-white">
              +{item.sidecars.length}
            </span>
          )}
        </div>
      )}
    </div>
  );
}
