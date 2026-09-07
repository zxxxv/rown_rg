import type { ChangeType } from "@/api/changelog";

/** 태그 1종의 표시 규칙.
 *
 * 색은 디자인 토큰만 쓴다(임의 색을 넣으면 화면마다 갈라진다).
 * quality만 채운 배지인 이유: 화면은 그대로인데 나오는 보고서가 좋아지는 변경이
 * 이 제품 작업의 절반인데, 소프트 배지 6개 중 하나로 두면 눈에 안 띈다.
 */
export interface TypeMeta {
  label: string;
  badge: string;
  /** 한 릴리스 안에서 무엇을 위에 둘지 - 주의가 필요한 것부터 */
  order: number;
  help: string;
}

export const TYPE_META: Record<ChangeType, TypeMeta> = {
  change: {
    label: "변경",
    badge: "bg-bg-warning text-fg-warning",
    order: 0,
    help: "기존 사용법이 달라진 것",
  },
  feat: {
    label: "신규",
    badge: "bg-bg-success text-fg-success",
    order: 1,
    help: "없던 기능",
  },
  improve: {
    label: "개선",
    badge: "bg-bg-info text-fg-info",
    order: 2,
    help: "있던 기능이 더 나아진 것",
  },
  fix: {
    label: "수정",
    badge: "bg-bg-danger text-fg-danger",
    order: 3,
    help: "문제 해결",
  },
  quality: {
    label: "품질",
    badge: "bg-accent text-accent-foreground",
    order: 4,
    help: "화면은 그대로지만 나오는 보고서가 좋아진 것",
  },
  remove: {
    label: "제거",
    badge: "bg-bg-tertiary text-fg-tertiary",
    order: 5,
    help: "없어진 것",
  },
};

/** 필터 칩·정렬 순서 - TYPE_META의 order와 같다. */
export const TYPE_ORDER: ChangeType[] = (Object.keys(TYPE_META) as ChangeType[]).sort(
  (a, b) => TYPE_META[a].order - TYPE_META[b].order,
);

/** ISO 날짜를 사람이 읽는 꼴로. */
export function formatReleaseDate(date: string): string {
  const [y, m, d] = date.split("-");
  if (!y || !m || !d) return date;
  return `${y}년 ${Number(m)}월 ${Number(d)}일`;
}

/** 버전 옆에 붙는 두 번째 줄.
 *
 * 버전이 곧 날짜(2026.09.05)라서 절대 날짜를 한 번 더 적으면 같은 말을 두 번 한다.
 * 사람이 실제로 궁금해하는 건 "얼마나 된 소식인가"라 그걸 적고, 한 달이 넘어가
 * 감이 안 오는 것부터 날짜로 되돌린다.
 */
export function formatReleaseAge(date: string, today: Date = new Date()): string {
  const then = new Date(`${date}T00:00:00`);
  if (Number.isNaN(then.getTime())) return date;
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  const days = Math.round((start.getTime() - then.getTime()) / 86_400_000);
  if (days <= 0) return "오늘";
  if (days === 1) return "어제";
  if (days < 7) return `${days}일 전`;
  if (days < 28) return `${Math.floor(days / 7)}주 전`;
  return formatReleaseDate(date);
}
