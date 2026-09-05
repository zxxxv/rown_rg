import { MessageSquarePlus, Sparkles } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { type ChangeType, useChangelog } from "@/api/changelog";
import { LoadingSkeleton } from "@/components/feedback/LoadingSkeleton";
import { AppShell } from "@/components/layout/AppShell";
import { Input } from "@/components/ui/input";
import { ReleaseCard } from "@/features/updates/ReleaseCard";
import { TYPE_META, TYPE_ORDER } from "@/features/updates/tags";
import { useUnreadReleases } from "@/features/updates/useUnreadReleases";
import { useAuth } from "@/hooks/useAuth";
import { cn } from "@/lib/utils";

function matches(text: string, q: string): boolean {
  return text.toLowerCase().includes(q);
}

export default function UpdatesPage() {
  const { user, logout } = useAuth();
  const { data, isLoading, isError } = useChangelog();
  const { markAllSeen } = useUnreadReleases();
  const [types, setTypes] = useState<Set<ChangeType>>(new Set());
  const [query, setQuery] = useState("");

  // 실제로 화면을 연 순간에만 읽음 처리한다 - 사이드바 배지를 스치기만 해도
  // 꺼지면 "본 적 없는데 사라졌다"가 된다.
  useEffect(() => {
    if (data && data.releases.length > 0) markAllSeen();
  }, [data, markAllSeen]);

  const sheetUrl = data?.request_sheet_url ?? null;

  const releases = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.releases ?? [])
      .map((release) => ({
        ...release,
        entries: release.entries.filter((e) => {
          if (types.size > 0 && !types.has(e.type)) return false;
          if (!q) return true;
          return (
            matches(e.title, q) ||
            matches(e.body ?? "", q) ||
            e.areas.some((a) => matches(a, q)) ||
            matches(release.title, q) ||
            matches(release.version, q)
          );
        }),
      }))
      .filter((release) => release.entries.length > 0);
  }, [data, types, query]);

  const toggle = (t: ChangeType) =>
    setTypes((prev) => {
      const next = new Set(prev);
      if (next.has(t)) next.delete(t);
      else next.add(t);
      return next;
    });

  return (
    <AppShell
      user={user ? { name: user.name, role: user.role } : null}
      onLogout={() => void logout()}
    >
      <div className="flex flex-col gap-6">
        <header className="flex flex-col gap-1">
          <h1 className="flex items-center gap-2 text-3xl font-semibold text-fg">
            <Sparkles className="h-7 w-7 text-fg-secondary" aria-hidden />
            업데이트 소식
          </h1>
          <p className="text-sm text-fg-secondary">
            배포할 때마다 무엇이 새로 생기고 무엇을 고쳤는지 적습니다. 최신이 위에 있습니다.
          </p>
        </header>

        {sheetUrl ? (
          // 소식은 우리에서 사용자로 가는 한 방향이다 - 반대 방향으로 가는 길을
          // 같은 화면에 둔다. 접수는 이미 쓰고 있는 시트가 맡는다.
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-border-info bg-bg-info px-4 py-3 text-sm text-fg-info">
            <MessageSquarePlus className="h-4 w-4 shrink-0" aria-hidden />
            <span className="shrink-0 font-medium">고칠 것, 있었으면 하는 것</span>
            <span className="text-fg-secondary">
              요청 시트에 적어 주시면 여기에 반영 결과로 올라옵니다.
            </span>
            <a
              href={sheetUrl}
              target="_blank"
              rel="noreferrer"
              className="shrink-0 font-medium underline hover:no-underline"
            >
              요청 시트 열기
            </a>
          </div>
        ) : null}

        <div className="flex flex-col gap-3">
          {/* flex-wrap: 칩이 한 줄을 넘으면 다음 줄로 - 짓눌리면 한글이 세로로 꺾인다 */}
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => setTypes(new Set())}
              className={cn(
                "shrink-0 rounded-full border px-3 py-1 text-xs font-medium transition-colors",
                types.size === 0
                  ? "border-accent bg-accent text-accent-foreground"
                  : "border-border bg-bg text-fg-secondary hover:bg-bg-tertiary",
              )}
            >
              전체
            </button>
            {TYPE_ORDER.map((t) => {
              const on = types.has(t);
              return (
                <button
                  key={t}
                  type="button"
                  onClick={() => toggle(t)}
                  title={TYPE_META[t].help}
                  className={cn(
                    "shrink-0 rounded-full border px-3 py-1 text-xs font-medium transition-colors",
                    on
                      ? "border-accent bg-accent text-accent-foreground"
                      : "border-border bg-bg text-fg-secondary hover:bg-bg-tertiary",
                  )}
                >
                  {TYPE_META[t].label}
                </button>
              );
            })}
          </div>
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="내용 검색 (예: 출처, 프리셋)"
            className="h-9 max-w-sm"
            aria-label="업데이트 내용 검색"
          />
        </div>

        {isLoading ? <LoadingSkeleton variant="card" count={2} /> : null}

        {isError ? (
          <p className="rounded-lg border border-border bg-bg-secondary p-6 text-sm text-fg-secondary">
            소식을 불러오지 못했습니다. 잠시 후 새로고침해 주세요.
          </p>
        ) : null}

        {!isLoading && !isError && releases.length === 0 ? (
          <p className="rounded-lg border border-border bg-bg-secondary p-6 text-sm text-fg-secondary">
            {data && data.releases.length > 0
              ? "고른 조건에 맞는 소식이 없습니다."
              : "아직 기록된 소식이 없습니다."}
          </p>
        ) : null}

        <div className="flex flex-col gap-4">
          {releases.map((release) => (
            <ReleaseCard key={release.version} release={release} sheetUrl={sheetUrl} />
          ))}
        </div>
      </div>
    </AppShell>
  );
}
