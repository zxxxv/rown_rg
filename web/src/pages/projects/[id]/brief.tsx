import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Check,
  ChevronDown,
  ChevronRight,
  Loader2,
  Pencil,
  RefreshCw,
  Search,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import {
  AiPlanSchema,
  type BriefSection,
  type DesignBriefPayload,
  decideDesignBrief,
  getDesignBrief,
  type PatentPlan,
  parseDesignBriefPayload,
} from "@/api/checkpoints";
import { ApiError } from "@/api/client";
import { progressKeys, useProgressSnapshot } from "@/api/progress";
import { useProject } from "@/api/projects";
import type { Outline } from "@/api/types";
import { EmptyState } from "@/components/feedback/EmptyState";
import { LoadingSkeleton } from "@/components/feedback/LoadingSkeleton";
import { AppShell } from "@/components/layout/AppShell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { HelpTip } from "@/components/ui/help-tip";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import {
  type DraftChapter,
  draftId,
  fromOutline,
  OutlineEditor,
  toOutline,
} from "@/features/project-config/OutlineEditor";
import { useAuth } from "@/hooks/useAuth";
import { POLL_PAGE_MS } from "@/lib/intervals";
import { cn } from "@/lib/utils";

/** 브리프 절 목록 → 목차 편집기 초안. 편집은 생성 화면과 같은 편집기를 재사용한다. */
function toDraftChapters(sections: BriefSection[]): DraftChapter[] {
  const byChapter = new Map<number, DraftChapter>();
  for (const s of sections) {
    let chapter = byChapter.get(s.chapter_number);
    if (!chapter) {
      chapter = { _id: draftId(), title: s.chapter_title, sections: [] };
      byChapter.set(s.chapter_number, chapter);
    }
    chapter.sections.push({
      _id: draftId(),
      title: s.title,
      direction: s.direction,
      key_points: s.key_points,
      analysts: s.analysts,
      patent_keyword: "",
      patent_keyword_en: "",
      builds_on: s.builds_on ?? [],
    });
  }
  return [...byChapter.entries()].sort((a, b) => a[0] - b[0]).map(([, c]) => c);
}

const MODE_LABEL: Record<string, string> = {
  economy: "절약",
  standard: "표준",
  premium: "고급",
};

/** 시작 전 규모 - "비싼 런"이 얼마짜리인지 먼저 보여준다(실측 단가 기반 범위 추정).
    남은 한도가 예상 비용에 못 미쳐도 차단하지 않는다 - 숫자 두 개를 나란히 보여주고
    판단은 사람이 한다(경고만, 2026-08-15 결정). */
/** 좌측 고정 검토 요약(2026-08-21 개편) - 이 화면의 용무는 '승인 또는 목차 수정'이다.
    결정에 필요한 요약(규모·비용·한도)과 점검 배지, 결정 버튼이 스크롤 없이 항상
    보이게 하고, 경고는 개수로 먼저 알린 뒤 클릭으로 해당 카드에 데려간다. */
function ReviewSummary({
  brief,
  gateOpen,
  submitting,
  onApprove,
  onEdit,
  onReplan,
  resolvedNote,
}: {
  brief: DesignBriefPayload;
  gateOpen: boolean;
  submitting: boolean;
  onApprove: () => void;
  onEdit: () => void;
  onReplan: () => void;
  resolvedNote: string | null;
}) {
  const est = brief.estimate;
  const remaining = est?.remaining_limit_usd;
  // 경고 기준은 **이 보고서의 예상 비용 상단**이다. 예전엔 모드별 고정값(고급 $30/
  // 표준 $20/절약 $15)과 견줬는데, 그건 35절짜리 기준이라 5절 보고서에서 "예상
  // $4.5~9인데 $30보다 한도가 적다"는 앞뒤 안 맞는 경고가 떴다(2026-08-27 지적).
  // 같은 카드 안의 두 숫자가 서로를 부정하면 둘 다 안 읽힌다.
  const expected = est?.cost_usd_max;
  const short = remaining != null && expected != null && remaining < expected;
  const checks = [
    {
      id: "check-overlaps",
      label: "목차 소재 겹침",
      count: brief.ai_plan?.outline_overlaps?.length ?? 0,
      danger: true,
    },
    {
      id: "check-dupq",
      label: "중복 검색 질의",
      count: brief.duplicate_queries.length,
      danger: true,
    },
    {
      id: "check-noagent",
      label: "에이전트 없는 절",
      count: brief.warnings.sections_without_analyst.length,
      danger: true,
    },
    {
      id: "check-ownership",
      label: "소재 분담",
      count: brief.ai_plan?.topic_ownership?.length ?? 0,
      danger: false,
    },
  ].filter((c) => c.count > 0);
  // 한 목록에 섞여 있으면 "소재 분담 5"가 문제 5건으로 읽힌다(2026-08-27 지적).
  // 사람이 볼 것과 이미 끝난 것을 갈라 놓고, 끝난 쪽은 개수 대신 '적용됨'이라 쓴다.
  const todo = checks.filter((c) => c.danger);
  const done = checks.filter((c) => !c.danger);
  const jump = (id: string) =>
    document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-bg-secondary p-4 lg:sticky lg:top-4">
      <p className="text-sm font-medium text-fg">검토 요약</p>
      {est && est.n_sections > 0 ? (
        <dl className="flex flex-col gap-1 text-xs">
          <div className="flex justify-between gap-2">
            <dt className="shrink-0 text-fg-tertiary">규모</dt>
            <dd className="text-right text-fg-secondary">
              {est.n_sections}개 절 · A4 {est.pages_min}~{est.pages_max}쪽
            </dd>
          </div>
          <div className="flex justify-between gap-2">
            <dt className="shrink-0 text-fg-tertiary">예상 비용</dt>
            <dd className="text-right text-fg-secondary">
              ${est.cost_usd_min}~${est.cost_usd_max} (
              {MODE_LABEL[est.model_mode] ?? est.model_mode})
            </dd>
          </div>
          {remaining != null ? (
            <div className="flex justify-between gap-2">
              <dt className="shrink-0 text-fg-tertiary">남은 한도</dt>
              <dd
                className={cn(
                  "text-right",
                  short ? "font-medium text-fg-warning" : "text-fg-secondary",
                )}
              >
                ${remaining}
              </dd>
            </div>
          ) : null}
          {/* 한도는 이 설계를 만들던 **그 시점**의 잔액이다(payload에 박제). 지금 값이
              아니라고 말해 두지 않으면 오래된 브리프를 열었을 때 거짓말이 된다. */}
          <p className="text-[10px] text-fg-tertiary">
            과거 실측 단가 기반 추정 · 한도는 이 설계를 만든 시점 기준
          </p>
        </dl>
      ) : null}
      {short ? (
        <p className="flex items-start gap-1.5 text-[11px] leading-snug text-fg-warning">
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />
          예상 비용 상단(${expected})보다 남은 한도가 적습니다 - 진행하면 도중에 한도에 걸려 멈출 수
          있습니다.
        </p>
      ) : null}
      {todo.length > 0 ? (
        <div className="flex flex-col gap-0.5 border-t border-border pt-2">
          <p className="px-1 pb-0.5 text-[10px] text-fg-tertiary">살펴볼 것 (그대로 둬도 진행)</p>
          {todo.map((c) => (
            <button
              key={c.id}
              type="button"
              onClick={() => jump(c.id)}
              className="flex items-center justify-between gap-2 rounded px-1 py-1 text-left text-xs hover:bg-bg"
            >
              <span
                className={cn(
                  "flex items-center gap-1.5",
                  c.danger ? "text-fg-danger" : "text-fg-secondary",
                )}
              >
                {c.danger ? (
                  <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden />
                ) : (
                  <Check className="h-3 w-3 shrink-0 text-fg-tertiary" aria-hidden />
                )}
                {c.label}
              </span>
              <span className="font-mono text-fg-secondary">{c.count}</span>
            </button>
          ))}
        </div>
      ) : null}
      {done.length > 0 ? (
        // 이미 처리된 것 - 개수가 아니라 '적용됨'이라 쓴다. 숫자를 그대로 두면
        // 살펴볼 것과 같은 무게로 읽혀 "5건 남았다"로 오해된다.
        <div className="flex flex-col gap-0.5 border-t border-border pt-2">
          <p className="px-1 pb-0.5 text-[10px] text-fg-tertiary">자동으로 끝난 것</p>
          {done.map((c) => (
            <button
              key={c.id}
              type="button"
              onClick={() => jump(c.id)}
              className="flex items-center justify-between gap-2 rounded px-1 py-1 text-left text-xs hover:bg-bg"
            >
              <span className="flex items-center gap-1.5 text-fg-secondary">
                <Check className="h-3 w-3 shrink-0 text-fg-success" aria-hidden />
                {c.label} {c.count}건
              </span>
              <span className="text-[10px] text-fg-tertiary">적용됨</span>
            </button>
          ))}
        </div>
      ) : null}
      {gateOpen ? (
        <div className="flex flex-col gap-1.5 border-t border-border pt-3">
          <Button size="sm" onClick={onApprove} disabled={submitting}>
            {submitting ? (
              <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
            ) : (
              <ArrowRight className="mr-1 h-3.5 w-3.5" />
            )}
            이대로 자료 수집 시작
          </Button>
          <Button size="sm" variant="outline" onClick={onEdit} disabled={submitting}>
            <Pencil className="mr-1 h-3.5 w-3.5" />
            목차 고치기
          </Button>
          <Button size="sm" variant="ghost" onClick={onReplan} disabled={submitting}>
            <RefreshCw className="mr-1 h-3.5 w-3.5" />
            계획 다시 계산
          </Button>
        </div>
      ) : resolvedNote ? (
        <p className="border-t border-border pt-2 text-[11px] leading-snug text-fg-tertiary">
          {resolvedNote}
        </p>
      ) : null}
    </div>
  );
}

/** 특허 집계 계획 - 수집 **전에** 절별로 무엇을 검색할지 예고한다.

    일반 검색 질의(절의 검색:)는 이미 이 화면에서 사전 공개되는데 특허만 사후에
    보여주면 "무엇이 검색될지 미리 본다"는 이 게이트의 약속이 특허에서만 깨진다.

    검색어는 **읽기 전용**이다 - 정본은 목차의 절별 입력이고, 여기서도 고치게 하면
    정본이 둘이 되어 어긋난다. 표의 수치는 전부 DB 집계값이라 AI가 만들지 않는다. */
function PatentPlanCard({
  plan,
  editable,
  value,
  onChange,
}: {
  plan: PatentPlan;
  editable: boolean;
  value: PatentEdits;
  onChange: (next: PatentEdits) => void;
}) {
  const yearFrom = value.year_from ?? plan.year_from;
  const yearTo = value.year_to ?? plan.year_to;
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-bg-secondary p-4">
      <div className="flex items-start gap-2">
        <Search className="mt-0.5 h-4 w-4 shrink-0 text-fg-secondary" />
        <div className="flex flex-col gap-1">
          <p className="text-sm font-medium text-fg">특허 데이터 수집 계획</p>
          <p className="text-xs text-fg-secondary">
            아래 절은 특허 통계가 있어야 쓸 수 있습니다. 검색어는 목차 화면에서 절마다 정합니다 -
            고치려면 목차를 수정한 뒤 계획을 다시 계산하세요.
          </p>
        </div>
      </div>
      <ul className="flex flex-col gap-1">
        {plan.sections.map((s) => (
          <li key={s.label} className="rounded-md bg-bg px-3 py-2 text-xs">
            <span className="text-fg">{s.label}</span>
            <span className="text-fg-tertiary"> - 검색어 </span>
            <code className="font-mono text-fg-secondary">{s.keyword || "(없음)"}</code>
            {s.from_user ? null : (
              <span className="ml-1 text-[11px] text-fg-tertiary">(절 제목에서 자동)</span>
            )}
            <span className="text-fg-tertiary"> · 해외 </span>
            {s.keyword_en ? (
              <code className="font-mono text-fg-secondary">{s.keyword_en}</code>
            ) : (
              <span className="text-[11px] text-fg-tertiary">(국문에서 번역)</span>
            )}
          </li>
        ))}
      </ul>
      <div className="grid gap-3 sm:grid-cols-2">
        <label htmlFor="patent-year-from" className="flex flex-col gap-1">
          <span className="text-[11px] text-fg-tertiary">출원연도 시작</span>
          <Input
            id="patent-year-from"
            type="number"
            value={yearFrom || ""}
            disabled={!editable}
            onChange={(e) => onChange({ ...value, year_from: Number(e.target.value) || 0 })}
          />
        </label>
        <label htmlFor="patent-year-to" className="flex flex-col gap-1">
          <span className="text-[11px] text-fg-tertiary">출원연도 끝</span>
          <Input
            id="patent-year-to"
            type="number"
            value={yearTo || ""}
            disabled={!editable}
            onChange={(e) => onChange({ ...value, year_to: Number(e.target.value) || 0 })}
          />
        </label>
      </div>
      <p className="text-[11px] text-fg-tertiary">조회 대상: {plan.databases.join(" · ")}</p>
      <p className="text-[11px] text-fg-tertiary">{plan.note}</p>
    </div>
  );
}

/** 같은 질의를 쓰는 절이 있으면 그 사실을 먼저 알린다 - 겹치는 걸 지적하는 편이
    있는 걸 검토하라는 것보다 잘 걸린다. AI가 갈래 질의를 제안했으면 함께 보여준다. */
function DuplicateWarning({ brief }: { brief: DesignBriefPayload }) {
  if (brief.duplicate_queries.length === 0) return null;
  const splits = new Map(
    (brief.ai_plan?.query_splits ?? []).map((q) => [q.section, q.query] as const),
  );
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-fg-danger/40 bg-bg-danger p-4">
      <div className="flex items-start gap-2">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-fg-danger" />
        <div className="flex flex-col gap-1">
          <p className="text-sm font-medium text-fg-danger">
            {brief.warnings.duplicate_query_sections}개 절이 똑같은 검색 질의를 씁니다
          </p>
          <p className="text-xs text-fg-secondary">
            검색은 질의가 같으면 같은 결과를 돌려줍니다. 이대로 두면 아래 절들이 같은 자료를
            인용하고, 장이 달라도 서로 구별되지 않는 글이 나옵니다. 장 제목이나 절 제목을 서로
            다르게 하면 갈라집니다.
          </p>
        </div>
      </div>
      <ul className="flex flex-col gap-2">
        {brief.duplicate_queries.map((group) => (
          <li key={group.query} className="rounded-md bg-bg p-3 text-xs">
            <code className="break-all font-mono text-fg">{group.query || "(빈 질의)"}</code>
            <p className="mt-1 text-fg-secondary">
              {group.sections.map((s) => s.label).join(" · ")}
            </p>
            {group.sections.some((s) => splits.has(s.label)) ? (
              <div className="mt-2 flex flex-col gap-0.5 border-t border-border pt-2">
                <p className="text-[11px] text-fg-tertiary">AI 제안 - 목차를 고칠 때 참고:</p>
                {group.sections.map((s) => {
                  const suggested = splits.get(s.label);
                  return suggested ? (
                    <p key={s.label} className="text-[11px] text-fg-secondary">
                      {s.label} → <code className="font-mono">{suggested}</code>
                    </p>
                  ) : null;
                })}
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function OutlineOverlaps({ brief }: { brief: DesignBriefPayload }) {
  const overlaps = brief.ai_plan?.outline_overlaps ?? [];
  if (overlaps.length === 0) return null;
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-fg-danger/40 bg-bg-danger p-4">
      {/* 두 카드가 무엇이 다른지 사람이 헷갈렸다(2026-08-27 지적) - 위는 **진단**이고
          아래는 **이미 적용된 처방**이다. 배지 한 줄로 성격을 먼저 못 박고, 문구도
          "사람이 정할 것 / 자동으로 끝난 것"으로 갈라 쓴다. */}
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-sm font-medium text-fg-danger">목차 소재 겹침</p>
        <span className="rounded-full border border-fg-danger/40 px-2 py-0.5 text-[10px] text-fg-danger">
          구조 경고
        </span>
        <HelpTip title="겹침과 분담은 어떻게 다른가요?">
          <p>
            <b>겹침</b>은 진단입니다. 두 절의 제목·방향이 같은 소재를 요구한다는 뜻으로, 목차
            구조에서 비롯됩니다.
          </p>
          <p>
            <b>분담</b>은 그 진단에 대한 자동 처방입니다. 절들은 서로 무엇을 쓰는지 모른 채 동시에
            작성되므로, 소재마다 정본으로 쓸 절 하나를 정해 작성 지시에 실어 둡니다.
          </p>
          <p>
            그래서 분담이 반복은 눌러 주지만 <b>구조는 그대로</b>입니다. 겹친 두 절이 계속 비슷한
            자리를 다투는 게 싫다면 목차에서 역할을 갈라 두는 편이 낫고, 그대로 두셔도 진행에는
            문제가 없습니다.
          </p>
        </HelpTip>
      </div>
      <p className="text-xs text-fg-secondary">
        아래 절 쌍은 <b>목차 구조 자체가</b> 같은 소재를 요구합니다. 두 절이 같은 내용을 되풀이할
        소지가 있다는 뜻입니다.
      </p>
      <p className="text-xs text-fg-secondary">
        아래 <b>소재 분담이 반복은 눌러 뒀습니다</b>(절마다 정본을 정해 작성 지시에 실음). 다만 그건
        완화책이고 <b>목차 구조는 그대로</b>입니다 - 그대로 진행해도 되고, 절의 역할을 아예 갈라
        두고 싶으면 목차 편집에서 방향을 고치시면 됩니다.
      </p>
      <ul className="flex flex-col gap-1.5">
        {overlaps.map((o) => (
          <li key={o.sections.join("-")} className="text-xs">
            <span className="font-mono text-fg-primary">{o.sections.join(" ↔ ")}</span>
            <span className="text-fg-secondary"> {o.material}</span>
            {o.proposal ? (
              <span className="block pl-1 text-[11px] text-fg-secondary">→ {o.proposal}</span>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

// 그래프 색 - ChartBlock과 같은 CSS 변수 규약(미정의 시 폴백 hex).
function TopicOwnership({ brief }: { brief: DesignBriefPayload }) {
  const topics = brief.ai_plan?.topic_ownership ?? [];
  if (topics.length === 0) return null;
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border bg-bg-secondary p-4">
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-sm font-medium text-fg-primary">소재 분담</p>
        <span className="rounded-full border border-fg-success/40 bg-bg-success px-2 py-0.5 text-[10px] text-fg-success">
          적용됨 · 손댈 것 없습니다
        </span>
        <HelpTip title="분담은 무엇을 바꾸나요?">
          <p>
            목차를 고치지는 <b>않습니다</b>. 절마다 내려가는 <b>작성 지시</b>에 한 줄이 더해집니다 -
            "이 절이 정본으로 서술할 토픽: …, 개요·수치·맥락을 여기서 완결하라", 그리고 나머지
            절에는 "…는 N절 소관, 참조 한 문장으로 대체하라".
          </p>
          <p>
            근거는 실측입니다. 담당을 안 정하고 병렬로 쓰게 했더니 절 간 중복이 463문장, 한 장이 앞
            장을 통째로 다시 쓰는 일까지 있었습니다.
          </p>
        </HelpTip>
      </div>
      <p className="text-xs text-fg-secondary">
        절들은 <b>서로 무엇을 쓰는지 모른 채 동시에</b> 작성됩니다. 그래서 되풀이될 위험이 있는
        소재마다 <b>정본으로 쓸 절 하나</b>를 정해 작성 지시에 실었습니다 - 담당 절은 개요·수치·
        맥락을 여기서 완결하고, 나머지 절은 참조 한 문장으로 대체합니다.
      </p>
      <p className="text-[11px] text-fg-tertiary">
        자료 단위 담당(어느 자료를 어느 절이 정본으로 쓸지)은 자료 검토가 끝난 뒤 작성 직전에 따로
        정합니다 - 지금 정하면 나중에 제외될 자료를 가리킬 수 있습니다.
      </p>
      <ul className="flex flex-col gap-1">
        {topics.map((t) => (
          <li key={`${t.owner}-${t.topic}`} className="flex items-baseline gap-2 text-xs">
            <span className="shrink-0 font-mono text-fg-secondary">{t.owner}</span>
            <span className="text-fg-primary">{t.topic}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// 폴백은 tokens.css의 토큰 값과 같게 - 한 파일 안에서 --chart-ink 폴백이 두 값으로
// 갈라져 있었다(#a3a19c/#52514e). 이제 토큰이 정의돼 폴백은 비상용일 뿐이다.
const FLOW_EDGE = "var(--chart-ink, #52514e)";
const FLOW_CROSS = "var(--chart-accent, #c26d3f)";
const FLOW_GRID = "var(--chart-grid, #d6d5d2)";
const FLOW_INK = "var(--chart-ink, #52514e)";

/** 절 간 흐름 그래프 - 행=장, 열=절, 화살표=산출을 받아 쓰는 관계.
 *
 * 22건을 텍스트 목록으로 늘어놓으면 훑을 수 없다(2026-08-14 지적). 그림에서는
 * "장마다 같은 사슬 + 장을 건너는 점선 몇 개"라는 구조가 한눈에 잡힌다.
 * 무엇을 받는지(carries)는 선 툴팁과 각 절 카드의 '← 받는 입력' 줄이 담당한다.
 */
function FlowGraph({ brief }: { brief: DesignBriefPayload }) {
  const plan = brief.ai_plan;
  const flows = plan?.flows ?? [];
  if (!plan || (flows.length === 0 && plan.orphans.length === 0)) return null;

  const PAD = 14;
  const CELL_W = 88;
  const CELL_H = 58;
  const NODE_W = 48;
  const NODE_H = 26;
  const chapters = [...new Set(brief.sections.map((s) => s.chapter_number))].sort((a, b) => a - b);
  const rowOf = new Map(chapters.map((c, i) => [c, i] as const));
  const maxCol = Math.max(1, ...brief.sections.map((s) => s.section_number));
  const width = PAD * 2 + (maxCol - 1) * CELL_W + NODE_W;
  const height = PAD * 2 + (chapters.length - 1) * CELL_H + NODE_H;
  const orphanSet = new Set(plan.orphans);

  const pos = (label: string) => {
    const [c, s] = label.split(".").map(Number);
    const row = rowOf.get(c);
    if (row === undefined || !s) return null;
    const x = PAD + (s - 1) * CELL_W;
    const y = PAD + row * CELL_H;
    return { x, y, xc: x + NODE_W / 2, yc: y + NODE_H / 2 };
  };

  const jump = (label: string) =>
    document
      .getElementById(`brief-sec-${label}`)
      ?.scrollIntoView({ behavior: "smooth", block: "center" });

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border p-4">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <p className="text-xs font-medium text-fg">절 간 흐름 (AI 판단)</p>
        {/* 범례는 견본으로 - 설명 문단은 읽히지 않는다(2026-08-14 지적). 전달 내용은
            선 툴팁과 각 절의 "←" 줄이 담당하므로 여기서 말로 안내하지 않는다. */}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-fg-tertiary">
          <span className="inline-flex items-center gap-1.5">
            <svg width="26" height="8" aria-hidden="true">
              <line x1="0" y1="4" x2="19" y2="4" stroke={FLOW_EDGE} strokeWidth="1.4" />
              <path d="M 19 0.5 L 26 4 L 19 7.5 z" fill={FLOW_EDGE} />
            </svg>
            산출을 받음
          </span>
          <span className="inline-flex items-center gap-1.5">
            <svg width="26" height="8" aria-hidden="true">
              <line
                x1="0"
                y1="4"
                x2="19"
                y2="4"
                stroke={FLOW_CROSS}
                strokeWidth="1.4"
                strokeDasharray="4 3"
              />
              <path d="M 19 0.5 L 26 4 L 19 7.5 z" fill={FLOW_CROSS} />
            </svg>
            다른 장으로 전달
          </span>
          <span className="inline-flex items-center gap-1.5">
            <svg width="18" height="12" aria-hidden="true">
              <rect
                x="1"
                y="1"
                width="16"
                height="10"
                rx="3"
                fill="var(--chart-node, #ffffff)"
                stroke={FLOW_CROSS}
                strokeDasharray="3 2"
              />
            </svg>
            연결 없음
          </span>
        </div>
      </div>
      <div className="overflow-x-auto">
        <svg width={width} height={height} role="img" aria-label="절 간 흐름 그래프">
          <defs>
            <marker
              id="flow-arrow"
              viewBox="0 0 8 8"
              refX="7"
              refY="4"
              markerWidth="7"
              markerHeight="7"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 8 4 L 0 8 z" fill={FLOW_EDGE} />
            </marker>
            <marker
              id="flow-arrow-cross"
              viewBox="0 0 8 8"
              refX="7"
              refY="4"
              markerWidth="7"
              markerHeight="7"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 8 4 L 0 8 z" fill={FLOW_CROSS} />
            </marker>
          </defs>
          {flows.map((f) => {
            const a = pos(f.from);
            const b = pos(f.to);
            if (!a || !b) return null;
            const cross = f.from.split(".")[0] !== f.to.split(".")[0];
            const sameRow = a.y === b.y;
            let d: string;
            if (sameRow && Math.abs(b.xc - a.xc) <= CELL_W + 1) {
              // 이웃 절 - 곧은 화살표
              d = `M ${a.x + NODE_W} ${a.yc} L ${b.x - 2} ${b.yc}`;
            } else if (sameRow) {
              // 같은 장에서 절을 건너뜀 - 행 위로 아치
              d = `M ${a.xc + NODE_W / 4} ${a.y} Q ${(a.xc + b.xc) / 2} ${a.y - 26} ${
                b.xc - NODE_W / 4
              } ${b.y - 2}`;
            } else {
              // 장을 건너는 관계 - 아래(위)로 완만한 곡선
              d = `M ${a.xc} ${a.y + NODE_H} C ${a.xc} ${a.y + NODE_H + 30} ${b.xc} ${
                b.y - 30
              } ${b.xc} ${b.y - 2}`;
            }
            const tip = `${f.from} → ${f.to}${f.carries ? ` : ${f.carries}` : ""}`;
            return (
              <g key={`${f.from}-${f.to}-${f.carries}`}>
                <path
                  d={d}
                  fill="none"
                  stroke={cross ? FLOW_CROSS : FLOW_EDGE}
                  strokeWidth={1.4}
                  strokeDasharray={cross ? "4 3" : undefined}
                  markerEnd={cross ? "url(#flow-arrow-cross)" : "url(#flow-arrow)"}
                />
                {/* 얇은 곡선은 툴팁을 잡기 어렵다 - 투명한 굵은 히트 영역을 겹친다 */}
                <path d={d} fill="none" stroke="transparent" strokeWidth={10}>
                  <title>{tip}</title>
                </path>
              </g>
            );
          })}
          {brief.sections.map((s) => {
            const label = `${s.chapter_number}.${s.section_number}`;
            const p = pos(label);
            if (!p) return null;
            const orphan = orphanSet.has(label);
            return (
              <a
                key={label}
                href={`#brief-sec-${label}`}
                aria-label={`${label} ${s.title} 절로 이동`}
                onClick={(e) => {
                  e.preventDefault();
                  jump(label);
                }}
                className="cursor-pointer"
              >
                <rect
                  x={p.x}
                  y={p.y}
                  width={NODE_W}
                  height={NODE_H}
                  rx={6}
                  fill="var(--chart-node, #ffffff)"
                  stroke={orphan ? FLOW_CROSS : FLOW_GRID}
                  strokeDasharray={orphan ? "3 2" : undefined}
                />
                <text
                  x={p.xc}
                  y={p.yc + 4}
                  textAnchor="middle"
                  fontSize={11}
                  fontFamily="monospace"
                  fill={FLOW_INK}
                >
                  {label}
                </text>
                <title>
                  {label} {s.title}
                </title>
              </a>
            );
          })}
        </svg>
      </div>
      {plan.orphans.length > 0 ? (
        <p className="text-[11px] text-fg-tertiary">
          앞 절 산출을 쓰지 않는 절(점선 상자): {plan.orphans.join(" · ")} - 독립적이어도 정상일 수
          있지만, 받아야 할 절이 빠진 것일 수도 있습니다.
        </p>
      ) : null}
    </div>
  );
}

/** 사람이 고친 특허 검색식(빈 필드는 원안 유지) */
type PatentEdits = Partial<Pick<PatentPlan, "year_from" | "year_to">>;

interface PlanFields {
  goal: string;
  source_strategy: string;
  writing_plan: string;
}

const PLAN_FIELD_LABEL: Record<keyof PlanFields, string> = {
  goal: "목표",
  source_strategy: "자료",
  writing_plan: "구성",
};

function SectionRow({
  section,
  duplicated,
  plan,
  edited,
  onPlanChange,
  incoming,
  planQueries,
}: {
  section: BriefSection;
  duplicated: boolean;
  plan?: PlanFields;
  /** 사람이 이 절의 계획을 고쳤는가 - 표시(수정됨 배지)용 */
  edited?: boolean;
  /** 계획 편집 콜백 - 승인 시 수정본이 AI 원안 대신 작성 계약으로 커밋된다 */
  onPlanChange?: (label: string, fields: PlanFields) => void;
  /** 이 절이 앞 절들에서 받는 입력(AI 판단 flows의 수신측) */
  incoming?: { from: string; carries: string }[];
  /** 계획이 만든 이 절의 추가 검색 질의 - 실제 검색에 그대로 쓰인다 */
  planQueries?: string[];
}) {
  const [editingPlan, setEditingPlan] = useState(false);
  const label = `${section.chapter_number}.${section.section_number}`;
  return (
    <li
      id={`brief-sec-${section.chapter_number}.${section.section_number}`}
      className="flex flex-col gap-1.5 border-b border-border px-4 py-3 last:border-b-0"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium text-fg">
          {section.chapter_number}.{section.section_number} {section.title}
        </span>
        {section.analysts.map((a) => (
          <Badge key={a} variant="secondary">
            {a}
          </Badge>
        ))}
        {section.volume ? (
          <span className="text-xs text-fg-tertiary">
            목표 {section.volume.min_chars.toLocaleString()}~
            {section.volume.max_chars.toLocaleString()}자
          </span>
        ) : null}
      </div>
      {section.direction ? <p className="text-xs text-fg-secondary">{section.direction}</p> : null}
      <div className="flex items-start gap-1.5">
        <Search className="mt-0.5 h-3 w-3 shrink-0 text-fg-tertiary" />
        <code
          className={
            duplicated
              ? "break-all font-mono text-xs text-fg-danger"
              : "break-all font-mono text-xs text-fg-secondary"
          }
        >
          {section.search_query || "(빈 질의)"}
        </code>
      </div>
      {planQueries?.length ? (
        // 계획이 만든 추가 질의 - 실제로 이 질의들로도 자료를 찾는다(장식 아님).
        // 절 제목이 장마다 반복되는 목차에서 장 안의 절들을 갈라 주는 몫이다.
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 pl-1">
          <span className="text-[11px] text-fg-tertiary">계획 질의:</span>
          {planQueries.map((q) => (
            <code key={q} className="break-all font-mono text-xs text-fg-secondary">
              {q}
            </code>
          ))}
        </div>
      ) : null}
      {incoming?.length ? (
        <div className="flex flex-col gap-0.5">
          {incoming.map((f) => (
            <p key={f.from} className="text-[11px] text-fg-tertiary">
              <span className="font-mono text-fg-secondary">← {f.from}</span>
              {f.carries ? ` ${f.carries}` : ""}
            </p>
          ))}
        </div>
      ) : null}
      {plan ? (
        // 승인하면 이 계획이 작성 프롬프트에 실린다(config._design_plan) - 장식이 아니라 계약.
        // 그래서 사람이 여기서 직접 고칠 수 있어야 한다(연필) - 고치면 수정본이 커밋된다.
        <div className="mt-1 flex flex-col gap-1 rounded-md bg-bg-secondary px-3 py-2">
          <div className="flex items-center gap-2">
            <span className="text-[11px] font-medium text-fg">실행 계획</span>
            {edited ? (
              <Badge variant="secondary" className="text-[10px]">
                수정됨
              </Badge>
            ) : null}
            {onPlanChange ? (
              <button
                type="button"
                className="ml-auto text-fg-tertiary hover:text-fg"
                aria-label={`${label} 실행 계획 ${editingPlan ? "닫기" : "고치기"}`}
                onClick={() => setEditingPlan((v) => !v)}
              >
                {editingPlan ? <Check className="h-3.5 w-3.5" /> : <Pencil className="h-3 w-3" />}
              </button>
            ) : null}
          </div>
          {editingPlan && onPlanChange ? (
            <div className="flex flex-col gap-1.5">
              {(Object.keys(PLAN_FIELD_LABEL) as (keyof PlanFields)[]).map((key) => (
                <label key={key} htmlFor={`plan-${label}-${key}`} className="flex flex-col gap-0.5">
                  <span className="text-[10px] text-fg-tertiary">{PLAN_FIELD_LABEL[key]}</span>
                  <Textarea
                    id={`plan-${label}-${key}`}
                    value={plan[key]}
                    rows={2}
                    className="bg-bg text-xs"
                    onChange={(e) => onPlanChange(label, { ...plan, [key]: e.target.value })}
                  />
                </label>
              ))}
            </div>
          ) : (
            (Object.keys(PLAN_FIELD_LABEL) as (keyof PlanFields)[]).map((key) =>
              plan[key] ? (
                <p key={key} className="text-[11px] text-fg-secondary">
                  <span className="font-medium text-fg">{PLAN_FIELD_LABEL[key]}</span> {plan[key]}
                </p>
              ) : null,
            )
          )}
        </div>
      ) : null}
    </li>
  );
}

export default function BriefPage() {
  const { id: projectId = "" } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { user, logout } = useAuth();

  const projectQuery = useProject(projectId);
  const snapshot = useProgressSnapshot(projectId, true, { refetchInterval: POLL_PAGE_MS });
  const gate = snapshot.data?.pending_gate;
  const open = gate?.gate === "design_brief";
  const pendingBrief = useMemo(
    () => (open ? parseDesignBriefPayload(gate?.payload) : null),
    [open, gate?.payload],
  );
  // 게이트가 닫힌 뒤의 사후 열람 - 최신 브리프 기록(확정본)을 읽기 전용으로 보여준다.
  // 승인하고 나면 progress에서 payload가 사라져 이 화면이 빈 화면이 됐다(2026-08-15 지적).
  const recordQuery = useQuery({
    queryKey: ["design-brief", projectId],
    queryFn: () => getDesignBrief(projectId),
    enabled: !snapshot.isLoading && !open,
  });
  const resolvedBrief = useMemo(() => {
    const record = recordQuery.data;
    if (open || !record || record.status !== "resolved") return null;
    const parsed = parseDesignBriefPayload(record.payload);
    if (!parsed) return null;
    // 커밋된 계약과 같은 모습으로 - 사람 수정본(decision.ai_plan)이 AI 원안보다 우선
    const rawOverride = (record.decision as { ai_plan?: unknown } | null)?.ai_plan;
    const override = AiPlanSchema.safeParse(rawOverride ?? {});
    if (parsed.ai_plan && override.success && override.data.sections.length > 0) {
      const byLabel = new Map(
        override.data.sections.map((p) => [`${p.chapter}.${p.section}`, p] as const),
      );
      return {
        ...parsed,
        ai_plan: {
          ...parsed.ai_plan,
          sections: parsed.ai_plan.sections.map(
            (p) => byLabel.get(`${p.chapter}.${p.section}`) ?? p,
          ),
        },
      };
    }
    return parsed;
  }, [open, recordQuery.data]);
  const brief = pendingBrief ?? resolvedBrief;
  // 결정 가능(게이트 열림) vs 사후 열람(읽기 전용)의 단일 분기
  const gateOpen = open && pendingBrief != null;
  const resolvedAt = recordQuery.data?.resolved_at
    ? new Date(recordQuery.data.resolved_at).toLocaleString()
    : null;
  // 마지막 결정이 재계산이면 새 게이트가 열릴 때까지의 대기 상태다(확정 아님).
  const replanning =
    !gateOpen &&
    recordQuery.data?.status === "resolved" &&
    (recordQuery.data.decision as { action?: string } | null)?.action === "replan";

  const [editing, setEditing] = useState(false);
  const [chapters, setChapters] = useState<DraftChapter[]>([]);
  const [submitting, setSubmitting] = useState(false);
  // 절별 계획 수정본(label → fields) - 승인 시 AI 원안 대신 이것이 작성 계약으로 커밋된다.
  const [planEdits, setPlanEdits] = useState<Record<string, PlanFields>>({});
  const [patentEdits, setPatentEdits] = useState<PatentEdits>({});
  const reviewId = gate?.review_point_id;
  // 재계산으로 게이트가 갈리면 수정본은 옛 계획 기준이라 버린다.
  // biome-ignore lint/correctness/useExhaustiveDependencies: reviewId 변경만 감지
  useEffect(() => {
    setPlanEdits({});
  }, [reviewId]);

  const duplicatedLabels = useMemo(() => {
    const set = new Set<string>();
    for (const group of brief?.duplicate_queries ?? []) {
      for (const s of group.sections) set.add(`${s.chapter_number}.${s.section_number}`);
    }
    return set;
  }, [brief]);

  // AI 계획을 절·장 좌표로 빠르게 찾기 위한 인덱스
  const sectionPlans = useMemo(
    () =>
      new Map(
        (brief?.ai_plan?.sections ?? []).map((p) => [`${p.chapter}.${p.section}`, p] as const),
      ),
    [brief],
  );
  const chapterGoals = useMemo(
    () => new Map((brief?.ai_plan?.chapters ?? []).map((c) => [c.chapter, c.goal] as const)),
    [brief],
  );
  // 절별 수신 흐름 - 흐름은 각 관계를 받는 쪽에 한 번씩 붙여 보여준다(전달 내용의 자리).
  const incomingFlows = useMemo(() => {
    const map = new Map<string, { from: string; carries: string }[]>();
    for (const f of brief?.ai_plan?.flows ?? []) {
      const bucket = map.get(f.to);
      if (bucket) bucket.push(f);
      else map.set(f.to, [f]);
    }
    return map;
  }, [brief]);
  // 장 단위 그룹 - 절을 장 번호로 묶고 수집 질의(brief.chapters)를 헤더에 결합한다.
  const chapterGroups = useMemo(() => {
    const collect = new Map((brief?.chapters ?? []).map((c) => [c.chapter_number, c] as const));
    const groups = new Map<
      number,
      { chapter_number: number; title: string; collection_query: string; sections: BriefSection[] }
    >();
    for (const s of brief?.sections ?? []) {
      let group = groups.get(s.chapter_number);
      if (!group) {
        const info = collect.get(s.chapter_number);
        group = {
          chapter_number: s.chapter_number,
          title: info?.title || s.chapter_title,
          collection_query: info?.collection_query ?? "",
          sections: [],
        };
        groups.set(s.chapter_number, group);
      }
      group.sections.push(s);
    }
    return [...groups.values()].sort((a, b) => a.chapter_number - b.chapter_number);
  }, [brief]);

  // 경고가 걸린 절(겹침·중복 질의) - 장 아코디언의 기본 펼침과 ⚠ 배지의 근거.
  const warnSectionLabels = useMemo(() => {
    const set = new Set<string>(duplicatedLabels);
    for (const o of brief?.ai_plan?.outline_overlaps ?? []) {
      for (const label of o.sections) set.add(label);
    }
    for (const o of brief?.pack_overlaps ?? []) {
      for (const label of o.sections) set.add(label);
    }
    return set;
  }, [brief, duplicatedLabels]);
  // ⚠ 배지 상세 - 숫자(경고 걸린 절 수)만으론 무엇이 문제인지 알 수 없다는 지적
  // (2026-09-02). 배지에 마우스를 대면 절 좌표와 사유를 그대로 보여준다.
  const warnDetailsByChapter = useMemo(() => {
    const map = new Map<number, string[]>();
    const push = (ch: number, line: string) => {
      const arr = map.get(ch) ?? [];
      if (!arr.includes(line)) arr.push(line);
      map.set(ch, arr);
    };
    for (const g of brief?.duplicate_queries ?? []) {
      const labels = g.sections.map((s) => `${s.chapter_number}.${s.section_number}`);
      const line = `${labels.join("·")} - 같은 검색 질의 "${g.query}" (같은 자료를 인용하게 됨)`;
      for (const s of g.sections) push(s.chapter_number, line);
    }
    for (const o of brief?.ai_plan?.outline_overlaps ?? []) {
      const line = `${o.sections.join("·")} - 소재 겹침: ${o.material}${
        o.proposal ? ` (${o.proposal})` : ""
      }`;
      for (const label of o.sections) push(Number(label.split(".")[0]), line);
    }
    for (const o of brief?.pack_overlaps ?? []) {
      const shared = o.shared_sources.length ? ` (같은 자료: ${o.shared_sources.join(", ")})` : "";
      const line = `${o.sections.join("·")} - 근거팩 겹침 ${Math.round(o.jaccard * 100)}% 실측${shared} - 두 절이 같은 자료로 쓰이면 재탕이 됩니다`;
      for (const label of o.sections) push(Number(label.split(".")[0]), line);
    }
    return map;
  }, [brief]);
  // 장별 실행 계획은 기본 접힘 - 20절 목차가 통째로 펼쳐져 경고를 지나치던 것의 처방.
  // 경고가 걸린 장만 처음부터 열어 둔다(사용자가 토글하면 그 선택이 우선).
  const defaultOpenChapters = useMemo(() => {
    const set = new Set<number>();
    for (const label of warnSectionLabels) set.add(Number(label.split(".")[0]));
    return set;
  }, [warnSectionLabels]);
  const [openChaptersState, setOpenChaptersState] = useState<Set<number> | null>(null);
  const openChapters = openChaptersState ?? defaultOpenChapters;
  const toggleChapter = (n: number) =>
    setOpenChaptersState((prev) => {
      const next = new Set(prev ?? defaultOpenChapters);
      if (next.has(n)) next.delete(n);
      else next.add(n);
      return next;
    });

  const startEditing = () => {
    // config.outline이 정본 - 서버 발급 절 id가 실려 있어, 여기서 고쳐 보내도
    // 절 정체성(계획·리허설·본문 행)이 보존된다. 게이트 payload 재구성은 id가
    // 없는 옛 프로젝트 폴백(그 경우 서버가 재발급 - 종전 동작과 동일).
    const outline = projectQuery.data?.config.outline;
    setChapters(
      outline && outline.chapters.length > 0
        ? fromOutline(outline)
        : toDraftChapters(brief?.sections ?? []),
    );
    setEditing(true);
  };

  // 수정본이 하나라도 있으면 전체 절 계획을 결정에 실어 보낸다(부분 병합은 서버가 안 한다).
  const planOverride = useMemo(() => {
    if (!brief?.ai_plan || Object.keys(planEdits).length === 0) return undefined;
    return {
      sections: brief.ai_plan.sections.map((p) => {
        const edit = planEdits[`${p.chapter}.${p.section}`];
        return edit ? { ...p, ...edit } : p;
      }),
    };
  }, [brief, planEdits]);

  const submit = async (outline?: Outline, action?: "approve" | "replan") => {
    setSubmitting(true);
    try {
      await decideDesignBrief({
        projectId,
        outline,
        action,
        aiPlan: action === "replan" ? undefined : planOverride,
        // 특허 검색식은 사람 수정본이 원안을 덮는다 - 안 고쳤으면 원안 그대로 보낸다
        // (커밋이 있어야 수집이 그 값을 쓴다. 안 보내면 화면과 실행이 갈라진다).
        patentPlan:
          action === "replan" || !brief?.patent_plan
            ? undefined
            : {
                year_from: patentEdits.year_from ?? brief.patent_plan.year_from,
                year_to: patentEdits.year_to ?? brief.patent_plan.year_to,
              },
      });
      // 재조회는 기다리지 않는다 - 결정 직후 서버가 다음 단계를 여는 동안 응답이 몇 초
      // 늦을 수 있고(모델 로드 등), 그동안 화면이 멈춘 것처럼 보였다(2026-08-15 지적).
      void queryClient.invalidateQueries({ queryKey: progressKeys.snapshot(projectId) });
      void queryClient.invalidateQueries({ queryKey: ["design-brief", projectId] });
      if (action === "replan") {
        // 게이트가 새 브리프로 다시 열린다 - 이 화면에 머물며 폴링이 따라잡는다.
        toast.success("고친 목차로 계획을 다시 계산합니다.", {
          description: "잠시 후 새 계획이 이 화면에 표시됩니다.",
        });
        setEditing(false);
      } else {
        toast.success("설계를 확정했습니다.", { description: "자료 수집을 시작합니다." });
        navigate(`/projects/${projectId}/overview`);
      }
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : "확정에 실패했습니다.";
      toast.error("확정 실패", { description: msg });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AppShell
      user={user ? { name: user.name, role: user.role } : null}
      onLogout={() => void logout()}
    >
      <div className="flex flex-col gap-6">
        <Button
          variant="ghost"
          size="sm"
          className="w-fit text-fg-secondary"
          onClick={() => navigate(`/projects/${projectId}/overview`)}
        >
          <ArrowLeft className="mr-1 h-4 w-4" />
          프로젝트 개요
        </Button>

        <div className="flex flex-col gap-1">
          <h1 className="text-xl font-semibold text-fg">설계 검토</h1>
          <p className="text-sm text-fg-secondary">
            {projectQuery.data?.title ?? ""}
            {brief?.message ? ` - ${brief.message}` : ""}
          </p>
        </div>

        {snapshot.isLoading || (!open && recordQuery.isLoading) ? (
          <LoadingSkeleton />
        ) : !brief ? (
          <EmptyState
            title="검토할 설계가 없습니다"
            description="실행을 시작하면 설계 브리프가 만들어집니다."
            action={
              <Button variant="outline" onClick={() => navigate(`/projects/${projectId}/overview`)}>
                개요로
              </Button>
            }
          />
        ) : editing ? (
          <div className="flex flex-col gap-4">
            <OutlineEditor
              chapters={chapters}
              onChange={setChapters}
              headerInfo={
                <span className="text-xs text-fg-secondary">
                  장 제목이 검색 질의에 함께 들어갑니다 - 장마다 다르게 쓰면 절 제목이 같아도 서로
                  다른 자료를 찾습니다.
                </span>
              }
            />
            <div className="flex items-center gap-2">
              {/* 고친 목차는 곧장 수집으로 가지 않는다 - 새 계획·경고를 다시 본 뒤 확정
                  (replan 라운드). 옛 계획으로 새 목차를 실행하는 어긋남을 막는 절차다. */}
              <Button
                onClick={() => void submit(toOutline(chapters), "replan")}
                disabled={submitting || !toOutline(chapters)}
              >
                {submitting ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                고친 목차로 계획 다시 계산
              </Button>
              <Button variant="ghost" onClick={() => setEditing(false)} disabled={submitting}>
                취소
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-4 lg:grid lg:grid-cols-[280px_minmax(0,1fr)] lg:items-start">
            <ReviewSummary
              brief={brief}
              gateOpen={gateOpen}
              submitting={submitting}
              onApprove={() => void submit()}
              onEdit={startEditing}
              onReplan={() => void submit(undefined, "replan")}
              resolvedNote={
                replanning
                  ? "계획을 다시 계산하는 중입니다."
                  : `${resolvedAt ? `${resolvedAt}에 ` : ""}확정된 설계입니다.`
              }
            />
            <div className="flex min-w-0 flex-col gap-4">
              <div id="check-dupq" className="scroll-mt-4">
                {brief.patent_plan ? (
                  <PatentPlanCard
                    plan={brief.patent_plan}
                    editable={gateOpen}
                    value={patentEdits}
                    onChange={setPatentEdits}
                  />
                ) : null}
                <DuplicateWarning brief={brief} />
              </div>
              <div id="check-overlaps" className="scroll-mt-4">
                <OutlineOverlaps brief={brief} />
              </div>
              <div id="check-ownership" className="scroll-mt-4">
                <TopicOwnership brief={brief} />
              </div>
              {!gateOpen ? (
                <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-info px-4 py-3">
                  {replanning ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-fg-tertiary" />
                  ) : null}
                  <p className="text-xs text-fg-secondary">
                    {replanning
                      ? "계획을 다시 계산하는 중입니다 - 잠시 후 새 계획이 이 화면에 표시됩니다."
                      : `${resolvedAt ? `${resolvedAt}에 확정된` : "확정된"} 설계입니다 - 자료 수집과 본문 작성이 아래 절별 계획대로 진행됩니다.`}
                  </p>
                </div>
              ) : null}
              {gateOpen && !brief.ai_plan ? (
                <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-bg-secondary px-4 py-3">
                  <p className="text-xs text-fg-secondary">
                    AI 실행 계획을 만들지 못했습니다 - 결정적 항목(질의·분량·비용)만으로 검토하거나
                    다시 계산할 수 있습니다.
                  </p>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => void submit(undefined, "replan")}
                    disabled={submitting}
                  >
                    {submitting ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : null}
                    계획 다시 계산
                  </Button>
                </div>
              ) : null}
              <FlowGraph brief={brief} />
              {brief.warnings.sections_without_analyst.length > 0 ? (
                <p id="check-noagent" className="scroll-mt-4 text-xs text-fg-tertiary">
                  담당 에이전트가 없는 절: {brief.warnings.sections_without_analyst.join(" · ")}
                </p>
              ) : null}

              {/* 장 단위 그룹 - 장 헤더(목표+수집 질의) 아래 그 장의 절들이 붙는다.
                수집(장마다 1회)과 절 검색이 한 위계로 보여야 20절짜리 목차가 읽힌다. */}
              <div className="rounded-lg border border-border">
                <div className="border-b border-border px-4 py-2">
                  <p className="text-xs font-medium text-fg">장별 실행 계획</p>
                  <p className="text-[11px] text-fg-tertiary">
                    수집 질의(장마다 1회)는 주제란 문장이 쓰이는 유일한 자리입니다. 절의 검색:은
                    모은 자료 안에서 근거를 찾는 실제 문자열입니다.
                  </p>
                </div>
                {chapterGroups.map((group) => {
                  const isOpen = openChapters.has(group.chapter_number);
                  const warnCount = group.sections.filter((s) =>
                    warnSectionLabels.has(`${s.chapter_number}.${s.section_number}`),
                  ).length;
                  return (
                    <div
                      key={group.chapter_number}
                      className="border-b border-border last:border-b-0"
                    >
                      <button
                        type="button"
                        onClick={() => toggleChapter(group.chapter_number)}
                        className="flex w-full flex-col gap-1 bg-bg-secondary px-4 py-2.5 text-left hover:bg-bg-secondary/70"
                      >
                        <span className="flex items-center gap-1.5 text-sm font-semibold text-fg">
                          {isOpen ? (
                            <ChevronDown
                              className="h-3.5 w-3.5 shrink-0 text-fg-tertiary"
                              aria-hidden
                            />
                          ) : (
                            <ChevronRight
                              className="h-3.5 w-3.5 shrink-0 text-fg-tertiary"
                              aria-hidden
                            />
                          )}
                          {group.chapter_number}장 {group.title || "(제목 없음)"}
                          <span className="text-xs font-normal text-fg-tertiary">
                            ({group.sections.length}절)
                          </span>
                          {warnCount > 0 ? (
                            <TooltipProvider delayDuration={150}>
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  <span className="flex items-center gap-0.5 rounded-sm border border-fg-danger/30 bg-bg-danger px-1 py-0.5 text-[10px] font-medium text-fg-danger">
                                    <AlertTriangle className="h-2.5 w-2.5" aria-hidden />
                                    {warnCount}
                                  </span>
                                </TooltipTrigger>
                                <TooltipContent className="max-w-sm">
                                  <p className="mb-1 font-medium">경고가 걸린 절 {warnCount}개</p>
                                  <ul className="space-y-1 text-xs">
                                    {(warnDetailsByChapter.get(group.chapter_number) ?? []).map(
                                      (line) => (
                                        <li key={line}>{line}</li>
                                      ),
                                    )}
                                  </ul>
                                </TooltipContent>
                              </Tooltip>
                            </TooltipProvider>
                          ) : null}
                        </span>
                        {isOpen && chapterGoals.get(group.chapter_number) ? (
                          <p className="text-xs font-normal text-fg-secondary">
                            {chapterGoals.get(group.chapter_number)}
                          </p>
                        ) : null}
                        {isOpen && group.collection_query ? (
                          <p className="text-[11px] font-normal text-fg-tertiary">
                            수집:{" "}
                            <code className="break-all font-mono text-fg-secondary">
                              {group.collection_query}
                            </code>
                          </p>
                        ) : null}
                      </button>
                      {isOpen ? (
                        <ul>
                          {group.sections.map((s) => (
                            <SectionRow
                              key={s.section_id}
                              section={s}
                              duplicated={duplicatedLabels.has(
                                `${s.chapter_number}.${s.section_number}`,
                              )}
                              plan={
                                planEdits[`${s.chapter_number}.${s.section_number}`] ??
                                sectionPlans.get(`${s.chapter_number}.${s.section_number}`)
                              }
                              edited={
                                gateOpen && `${s.chapter_number}.${s.section_number}` in planEdits
                              }
                              onPlanChange={
                                gateOpen
                                  ? (label, fields) =>
                                      setPlanEdits((prev) => ({ ...prev, [label]: fields }))
                                  : undefined
                              }
                              incoming={incomingFlows.get(
                                `${s.chapter_number}.${s.section_number}`,
                              )}
                              planQueries={
                                sectionPlans.get(`${s.chapter_number}.${s.section_number}`)
                                  ?.search_queries
                              }
                            />
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        )}
      </div>
    </AppShell>
  );
}
