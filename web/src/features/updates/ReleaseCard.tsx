import { ChevronDown, ChevronRight, Sparkles } from "lucide-react";
import { useState } from "react";
import ReactMarkdown from "react-markdown";
import { Link } from "react-router-dom";
import remarkGfm from "remark-gfm";
import type { ChangeEntry, Release } from "@/api/changelog";
import { cn } from "@/lib/utils";
import { formatReleaseAge, formatReleaseDate, TYPE_META } from "./tags";

/** 변경 1건 - 제목만 보이고, 상세는 눌러야 열린다.
 *
 * 접어 두는 이유: 배포 하나에 5~6건이 붙으면 전부 펼친 화면은 아무도 안 읽는다.
 * 제목 한 줄이 그 자체로 완결이어야 한다는 작성 규칙(README)과 한 벌이다.
 */
function EntryRow({ entry, sheetUrl }: { entry: ChangeEntry; sheetUrl?: string | null }) {
  const [open, setOpen] = useState(false);
  const meta = TYPE_META[entry.type];
  const hasBody = Boolean(entry.body?.trim());
  // 요청 번호는 접수 시트의 NO다 - 시트 주소가 없으면 갈 곳이 없으니 글자로만 둔다.
  const refLabel = entry.refs.length > 0 ? `요청 #${entry.refs.join(", #")}` : null;

  return (
    <li className="border-t border-border-subtle py-3 first:border-t-0">
      <div className="flex items-start gap-2">
        <span
          className={cn(
            "mt-0.5 shrink-0 rounded-sm px-1.5 py-0.5 text-[11px] font-semibold",
            meta.badge,
          )}
          title={meta.help}
        >
          {meta.label}
        </span>
        <div className="min-w-0 flex-1">
          {hasBody ? (
            <button
              type="button"
              onClick={() => setOpen((v) => !v)}
              className="flex w-full items-start gap-1 text-left"
              aria-expanded={open}
            >
              {open ? (
                <ChevronDown className="mt-1 h-3.5 w-3.5 shrink-0 text-fg-tertiary" aria-hidden />
              ) : (
                <ChevronRight className="mt-1 h-3.5 w-3.5 shrink-0 text-fg-tertiary" aria-hidden />
              )}
              <span className="text-sm text-fg">{entry.title}</span>
            </button>
          ) : (
            <span className="block pl-[18px] text-sm text-fg">{entry.title}</span>
          )}

          {/* 영역·요청자·링크는 제목 아래 한 줄로 - 제목 옆에 붙이면 한글이 세로로 꺾인다 */}
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 pl-[18px]">
            {entry.areas.map((area) => (
              <span key={area} className="text-[11px] text-fg-tertiary">
                {area}
              </span>
            ))}
            {entry.credit ? (
              <span className="inline-flex items-center gap-1 rounded-sm bg-bg-secondary px-1.5 py-0.5 text-[11px] text-fg-secondary">
                <Sparkles className="h-3 w-3 shrink-0" aria-hidden />
                {entry.credit}님 요청 반영
              </span>
            ) : null}
            {refLabel ? (
              sheetUrl ? (
                <a
                  href={sheetUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="shrink-0 text-[11px] text-fg-tertiary underline decoration-dotted hover:text-fg-secondary"
                >
                  {refLabel}
                </a>
              ) : (
                <span className="shrink-0 text-[11px] text-fg-tertiary">{refLabel}</span>
              )
            ) : null}
            {entry.link ? (
              <Link
                to={entry.link}
                className="inline-flex shrink-0 items-center gap-0.5 text-[11px] font-medium text-fg-info hover:underline"
              >
                화면 열기
                <ChevronRight className="h-3 w-3" aria-hidden />
              </Link>
            ) : null}
          </div>

          {open && entry.body ? (
            <div className="mt-2 max-w-3xl pl-[18px] text-sm leading-relaxed text-fg-secondary">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{entry.body}</ReactMarkdown>
            </div>
          ) : null}
        </div>
      </div>
    </li>
  );
}

export function ReleaseCard({ release, sheetUrl }: { release: Release; sheetUrl?: string | null }) {
  const entries = [...release.entries].sort(
    (a, b) => TYPE_META[a.type].order - TYPE_META[b.type].order,
  );

  return (
    <section
      id={`v${release.version}`}
      className="rounded-lg border border-border bg-bg-secondary/40 p-4 sm:p-5"
    >
      <header className="flex flex-col gap-1 pb-2">
        {/* shrink-0: 좁은 폭에서 버전·날짜가 짓눌리면 한 글자씩 세로로 꺾인다 */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="shrink-0 font-mono text-sm font-semibold text-fg">
            {release.version}
          </span>
          <span
            className="shrink-0 text-xs text-fg-tertiary"
            title={formatReleaseDate(release.date)}
          >
            {formatReleaseAge(release.date)}
          </span>
        </div>
        <h2 className="text-base font-semibold text-fg">{release.title}</h2>
      </header>
      <ul className="flex flex-col">
        {entries.map((entry) => (
          <EntryRow key={`${entry.type}:${entry.title}`} entry={entry} sheetUrl={sheetUrl} />
        ))}
      </ul>
    </section>
  );
}
