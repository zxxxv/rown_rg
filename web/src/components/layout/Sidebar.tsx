import {
  Activity,
  ChevronLeft,
  ChevronRight,
  Cpu,
  ExternalLink,
  FolderTree,
  Globe,
  KeyRound,
  Library,
  MessageSquarePlus,
  ScrollText,
  Settings2,
  ShieldCheck,
  Sparkles,
  SquareStack,
  Users,
} from "lucide-react";
import { NavLink } from "react-router-dom";
import { useProjectList } from "@/api/projects";
import type { UserRole } from "@/components/auth/RequireAuth";
import { BrandMark } from "@/components/BrandMark";
import { useUnreadReleases } from "@/features/updates/useUnreadReleases";
import { cn } from "@/lib/utils";

interface NavItem {
  to: string;
  label: string;
  icon: typeof FolderTree;
  minRole?: UserRole;
  disabled?: boolean;
  phaseBadge?: string;
}

const MAIN_NAV: NavItem[] = [
  { to: "/projects", label: "프로젝트", icon: FolderTree },
  { to: "/library", label: "라이브러리", icon: Library },
  { to: "/prompts", label: "프롬프트", icon: ScrollText, minRole: "worker" },
];

// 주 메뉴가 아니라 바닥 - 매일 쓰는 길이 아니고, 안 읽은 게 있을 때만 눈에 띄면 된다.
const UPDATES_NAV: NavItem = { to: "/updates", label: "업데이트 소식", icon: Sparkles };

const ADMIN_NAV: NavItem[] = [
  { to: "/admin/dashboard", label: "대시보드", icon: ShieldCheck, minRole: "admin" },
  { to: "/admin/gpu", label: "GPU 모니터", icon: Cpu, minRole: "super_admin" },
  { to: "/admin/users", label: "사용자", icon: Users, minRole: "admin" },
  { to: "/admin/tokens", label: "조직 한도", icon: Activity, minRole: "admin" },
  { to: "/admin/ip", label: "IP 관리", icon: Globe, minRole: "super_admin" },
  { to: "/admin/settings", label: "시스템 설정", icon: Settings2, minRole: "super_admin" },
  {
    to: "/admin/hwpx-style",
    label: "HWPX 양식",
    icon: SquareStack,
    minRole: "admin",
    disabled: true,
    phaseBadge: "준비 중",
  },
];

const ROLE_RANK: Record<UserRole, number> = {
  viewer: 1,
  worker: 2,
  admin: 3,
  super_admin: 4,
};

function visible(role: UserRole, item: NavItem): boolean {
  if (!item.minRole) return true;
  return ROLE_RANK[role] >= ROLE_RANK[item.minRole];
}

export interface SidebarProps {
  role: UserRole;
  collapsed: boolean;
  /** 접기 토글 - 모바일 서랍처럼 접을 수 없는 자리에서는 생략한다(버튼도 숨김) */
  onToggleCollapsed?: () => void;
  /** 링크로 이동했을 때 - 모바일 서랍이 스스로 닫히게 한다 */
  onNavigate?: () => void;
}

export function Sidebar({ role, collapsed, onToggleCollapsed, onNavigate }: SidebarProps) {
  // 서버 status 필터 사용 - 작성 중(writing) 최신 3건
  const activeQuery = useProjectList({ status: "writing", limit: 3 });
  const activeProjects = activeQuery.data ?? [];
  const showAdmin = ROLE_RANK[role] >= ROLE_RANK.admin;
  const { unreadCount, requestSheetUrl, latestVersion } = useUnreadReleases();

  return (
    <aside
      className={cn(
        // 캐럿 브라우징(F7)이 켜져 있으면 메뉴 글자에 입력 커서가 깜박인다 - 내비게이션
        // 텍스트는 선택 대상이 아니라 선택 자체를 막는다(2026-08-10 지적).
        "flex select-none flex-col border-r border-border bg-bg-secondary transition-[width] duration-200",
        collapsed ? "w-16" : "w-48 2xl:w-56",
      )}
    >
      <div
        className={cn(
          "flex h-14 items-center border-b border-border px-4",
          collapsed ? "justify-center" : "justify-between",
        )}
      >
        {!collapsed && (
          // 브랜드 라벨은 클릭·더블클릭 시 텍스트가 잡히면 지저분하다 - 선택 비활성
          <span className="flex select-none items-center gap-2 text-sm font-semibold text-fg">
            <BrandMark className="h-6 w-6 shrink-0" />
            로운 리포트
          </span>
        )}
        {onToggleCollapsed ? (
          <button
            type="button"
            onClick={onToggleCollapsed}
            className="inline-flex h-7 w-7 items-center justify-center rounded-sm text-fg-secondary hover:bg-bg-tertiary"
            aria-label={collapsed ? "사이드바 펼치기" : "사이드바 접기"}
          >
            {collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
          </button>
        ) : null}
      </div>

      <nav className="flex flex-1 flex-col gap-1 overflow-y-auto p-2">
        {MAIN_NAV.filter((n) => visible(role, n)).map((item) => (
          <SideLink key={item.to} item={item} collapsed={collapsed} onNavigate={onNavigate} />
        ))}

        {!collapsed && activeProjects.length > 0 ? (
          <div className="mt-3 flex flex-col gap-1 border-t border-border pt-3">
            {/* 폴링할 때마다 스피너가 깜박여 시선을 뺏었다 - 진행률 막대가 이미
                상태를 보여준다(2026-08-10 지적). */}
            <div className="px-3 pb-1">
              <span className="text-[10px] font-medium uppercase tracking-wide text-fg-tertiary">
                진행 중
              </span>
            </div>
            {activeProjects.map((p) => (
              <NavLink
                key={p.id}
                to={`/projects/${p.id}/overview`}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cn(
                    "flex flex-col gap-1 rounded px-3 py-1.5 text-xs transition-colors",
                    isActive
                      ? "bg-bg-tertiary text-fg"
                      : "text-fg-secondary hover:bg-bg-tertiary hover:text-fg",
                  )
                }
              >
                <span className="line-clamp-1">{p.title}</span>
                <div className="h-0.5 w-full overflow-hidden rounded-full bg-bg-tertiary">
                  <div
                    className="h-full bg-accent transition-[width]"
                    style={{ width: `${p.progress ?? 0}%` }}
                  />
                </div>
              </NavLink>
            ))}
          </div>
        ) : null}

        {showAdmin ? (
          <div className="mt-3 flex flex-col gap-1 border-t border-border pt-3">
            {!collapsed ? (
              <div className="flex items-center gap-2 px-3 pb-1">
                <KeyRound className="h-3 w-3 text-fg-tertiary" aria-hidden />
                <span className="text-[10px] font-medium uppercase tracking-wide text-fg-tertiary">
                  관리자
                </span>
              </div>
            ) : null}
            {ADMIN_NAV.filter((n) => visible(role, n)).map((item) => (
              <SideLink key={item.to} item={item} collapsed={collapsed} onNavigate={onNavigate} />
            ))}
          </div>
        ) : null}

        {/* 메뉴 맨 끝 - aside는 본문 길이만큼 늘어나므로 화면 바닥에 붙이면 프로젝트
            목록처럼 긴 페이지에서 스크롤 밖으로 밀린다(안 읽음 배지가 안 보이면
            달아 둔 뜻이 없다). 접힌 상태에서는 아이콘 위 점으로 알린다. */}
        <div className="mt-3 flex flex-col gap-1 border-t border-border pt-3">
          <SideLink
            item={UPDATES_NAV}
            collapsed={collapsed}
            onNavigate={onNavigate}
            badge={unreadCount > 0 ? unreadCount : undefined}
          />
          {requestSheetUrl ? (
            // 접수 창구는 앱 밖(구글 시트)에 이미 있다 - 새로 만들지 않고 길만 낸다.
            <a
              href={requestSheetUrl}
              target="_blank"
              rel="noreferrer"
              title="요청·문의 시트를 새 탭으로 엽니다"
              className="inline-flex items-center gap-3 rounded px-3 py-2 text-sm text-fg-secondary transition-colors hover:bg-bg-tertiary hover:text-fg"
            >
              <MessageSquarePlus className="h-4 w-4 shrink-0" aria-hidden />
              {!collapsed ? (
                <>
                  <span className="flex-1">요청·문의</span>
                  <ExternalLink className="h-3 w-3 shrink-0 text-fg-tertiary" aria-hidden />
                </>
              ) : null}
            </a>
          ) : null}
          {/* 지금 쓰고 있는 버전 - 문제를 알릴 때 "어느 버전에서"가 저절로 붙는다 */}
          {!collapsed && latestVersion ? (
            <span className="px-3 pt-1 font-mono text-[10px] text-fg-tertiary">
              v{latestVersion}
            </span>
          ) : null}
        </div>
      </nav>
    </aside>
  );
}

function SideLink({
  item,
  collapsed,
  onNavigate,
  badge,
}: {
  item: NavItem;
  collapsed: boolean;
  onNavigate?: () => void;
  /** 안 읽은 개수 - 0이면 넘기지 않는다 */
  badge?: number;
}) {
  if (item.disabled) {
    return (
      <span
        className={cn(
          "inline-flex cursor-not-allowed items-center gap-3 rounded px-3 py-2 text-sm text-fg-tertiary opacity-60",
        )}
        aria-disabled
      >
        <item.icon className="h-4 w-4 shrink-0" />
        {!collapsed ? (
          <>
            <span className="flex-1">{item.label}</span>
            {item.phaseBadge ? (
              <span className="rounded-sm border border-border bg-bg-secondary px-1.5 py-0.5 text-[9px] text-fg-tertiary">
                {item.phaseBadge}
              </span>
            ) : null}
          </>
        ) : null}
      </span>
    );
  }
  return (
    <NavLink
      to={item.to}
      onClick={onNavigate}
      end={item.to === "/projects"}
      className={({ isActive }) =>
        cn(
          "inline-flex items-center gap-3 rounded px-3 py-2 text-sm transition-colors",
          isActive
            ? "bg-bg-tertiary text-fg"
            : "text-fg-secondary hover:bg-bg-tertiary hover:text-fg",
        )
      }
    >
      <span className="relative shrink-0">
        <item.icon className="h-4 w-4" />
        {collapsed && badge ? (
          <span className="absolute -right-1 -top-1 h-2 w-2 rounded-full bg-accent" aria-hidden />
        ) : null}
      </span>
      {!collapsed && <span className="flex-1">{item.label}</span>}
      {!collapsed && badge ? (
        <span className="shrink-0 rounded-full bg-accent px-1.5 py-0.5 text-[10px] font-semibold text-accent-foreground">
          {badge}
        </span>
      ) : null}
    </NavLink>
  );
}
