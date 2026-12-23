import { zodResolver } from "@hookform/resolvers/zod";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Controller, FormProvider, useForm, useFormContext } from "react-hook-form";
import { useBlocker } from "react-router-dom";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { HelpTip } from "@/components/ui/help-tip";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { mergeKeepDirty } from "./_merge";
import { ModelModePicker } from "./ModelModePicker";
import { OutlineDesigner } from "./OutlineDesigner";
import type { OutlineFocusTarget } from "./OutlineEditor";
import { PresetSelect } from "./PresetSelect";
import { defaultsForPreset, presetLabel } from "./presets";
import { ReadinessPanel } from "./ReadinessPanel";
import { RulePicker } from "./RulePicker";
import { RunFlowGuide } from "./RunFlowGuide";
import { ProjectFormSchema, type ProjectFormValues } from "./schema";
import { clearProjectDraft, readProjectDraft, useProjectDraft } from "./useFormDraft";
import { collectFormIssues, type FormIssue, foldIssues, LIMITS } from "./validation";

export type ProjectConfigFormMode = "create" | "edit";

export interface ProjectConfigFormProps {
  mode: ProjectConfigFormMode;
  /** 완료·보관된 보고서 - 읽기 전용. 저장할 '다음 단계'가 없고, 목차를 바꾸면 절
   * 재작성이 배열 위치로 계획을 되살리므로 다른 절의 계획이 섞인다(서버도 거부한다). */
  frozen?: boolean;
  defaultValues?: Partial<ProjectFormValues>;
  onSubmit?: (values: ProjectFormValues) => void | Promise<void>;
  /** 저장하지 않은 변경 여부를 부모에게 알린다 - 개요가 이 값으로 패널 접기를 막는다. */
  onDirtyChange?: (dirty: boolean) => void;
  onCancel?: () => void;
  submitting?: boolean;
}

const MODEL_MODE_LABEL: Record<string, string> = {
  economy: "절약(Haiku + GPT-mini)",
  standard: "표준(Haiku 수집 + Sonnet 작성)",
  premium: "고급(Haiku 수집 + Opus 5 작성)",
};

const EMPTY_DEFAULTS: ProjectFormValues = {
  title: "",
  topic: "",
  // 기본 프리셋은 백엔드 카탈로그 id 기준(생성 시 그대로 전송 가능한 값)
  config: defaultsForPreset("예비타당성조사"),
};

export function ProjectConfigForm({
  mode,
  frozen = false,
  defaultValues,
  onSubmit,
  onDirtyChange,
  onCancel,
  submitting,
}: ProjectConfigFormProps) {
  const isEdit = mode === "edit";
  // 초안은 **폼의 초기값**으로 들어가야 한다 - effect로 나중에 넣으면 목차 편집기가
  // 먼저 마운트돼(자식 effect가 먼저 돈다) "목차 없음"으로 보고 프리셋 골격을
  // 예약하고, 그 골격이 도착해 복원된 목차를 덮어썼다(2026-08-25 관통에서 실측:
  // 제목·주제만 살고 장·절은 프리셋 원본으로 되돌아갔다).
  const [initialDraft] = useState(() => (mode === "edit" ? null : readProjectDraft()));
  const form = useForm<ProjectFormValues>({
    resolver: zodResolver(ProjectFormSchema),
    defaultValues: initialDraft?.values ?? { ...EMPTY_DEFAULTS, ...defaultValues },
    mode: "onSubmit",
  });
  const {
    handleSubmit,
    getValues,
    reset,
    watch,
    formState: { dirtyFields, isDirty, isSubmitting },
  } = form;
  // 생성 폼은 순수 메모리 상태라 잠깐 다른 화면에 다녀오거나 새로고침만 해도
  // 목차 편집이 통째로 날아갔다 - 브라우저에 초안을 남긴다(수정 모드는 서버가 진실).
  const draft = useProjectDraft(form, !isEdit, initialDraft);

  // ─── 저장하지 않은 변경 ───
  // 목차를 고쳐 놓고 저장을 안 누르면 그대로 사라진다 - 패널이 접히거나(아코디언은
  // 접을 때 내용을 통째로 버린다) 다른 화면으로 가면 끝이다. 생성 폼은 브라우저에
  // 자동 저장되므로 이 경고가 필요 없다(2026-09-08 사용자 요청).
  const dirty = isEdit && !frozen && isDirty;
  const dirtyChangeRef = useRef(onDirtyChange);
  dirtyChangeRef.current = onDirtyChange;
  useEffect(() => {
    dirtyChangeRef.current?.(dirty);
  }, [dirty]);
  // 사라질 때는 '변경 없음'으로 돌려놓는다 - 부모에 켜진 채로 남으면 그 뒤로 패널이
  // 안 접힌다(버리고 닫기로 언마운트되는 경로).
  useEffect(() => () => dirtyChangeRef.current?.(false), []);
  // 새로고침·창 닫기
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  // 앱 안에서 다른 화면으로 - 라우터가 멈춰 세우고 물어본다.
  const blocker = useBlocker(dirty);

  const onPresetChange = (preset: string | null) => {
    const current = getValues();
    const nextConfig = defaultsForPreset(preset);
    const dirtyConfig = (dirtyFields as { config?: unknown }).config;
    const merged = mergeKeepDirty(current.config, nextConfig, dirtyConfig);
    reset(
      { ...current, config: { ...merged, preset } },
      { keepDirty: true, keepDirtyValues: true },
    );
  };

  const watchedConfig = watch("config");
  const watchedTitle = watch("title");
  const watchedTopic = watch("topic");

  // ─── 생성 준비 상태 - 타이핑하는 동안 "무엇이 빠졌는지"를 계속 갱신한다 ───
  // 종전에는 제출을 눌러야 알았고, 목차 쪽 사유(없는 절 참조·절 수 초과·제목 없는
  // 절)는 서버 422 문구가 전부였다(2026-08-25 사용자 지적). 목차 문제는 편집기가
  // 계산해 올려 준다 - config.outline은 이미 정리된 값이라 사라진 줄이 안 보인다.
  const [outlineIssues, setOutlineIssues] = useState<FormIssue[]>([]);
  const [focusTarget, setFocusTarget] = useState<OutlineFocusTarget | null>(null);
  // 편집기의 useEffect 의존성에 들어가므로 신원이 고정돼야 한다(무한 렌더 방지).
  const handleOutlineIssues = useCallback((next: FormIssue[]) => setOutlineIssues(next), []);
  const handleFocusHandled = useCallback(() => setFocusTarget(null), []);

  const issues = useMemo(
    () =>
      collectFormIssues({
        title: watchedTitle ?? "",
        topic: watchedTopic ?? "",
        rules: watchedConfig.rules,
        outlineIssues,
      }),
    [watchedTitle, watchedTopic, watchedConfig.rules, outlineIssues],
  );
  const blockers = useMemo(() => issues.filter((i) => i.level === "blocker"), [issues]);
  const foldedIssues = useMemo(() => foldIssues(issues), [issues]);

  /** 문제 한 줄에서 그 칸으로 - 목차 안이면 장을 펼치는 일까지 편집기가 한다. */
  const jumpTo = useCallback((issue: FormIssue) => {
    if (issue.target.kind === "field") {
      const el = document.getElementById(issue.target.elementId);
      el?.scrollIntoView({ behavior: "smooth", block: "center" });
      if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
        el.focus({ preventScroll: true });
      }
      return;
    }
    const { chapterIndex, sectionIndex, field } = issue.target;
    // nonce: 같은 자리를 다시 눌러도 편집기가 다시 이동해야 한다.
    setFocusTarget({ chapterIndex, sectionIndex, field, nonce: performance.now() });
  }, []);

  const submitValues = handleSubmit(async (values) => {
    await onSubmit?.(values);
    if (!isEdit)
      clearProjectDraft(); // 저장됐으면 초안은 역할이 끝났다
    // 저장된 값이 새 기준이다 - 안 하면 저장한 뒤에도 '저장하지 않은 변경'이 남는다.
    // 실패하면 위에서 던져 여기 못 오므로, 못 저장한 변경은 그대로 표시된다.
    else reset(values);
  });

  const onClickSubmit = async () => {
    // 막는 사유가 있으면 제출하지 않고 첫 사유로 데려간다 - 사유는 사이드바
    // 체크리스트에 이미 떠 있으므로 토스트는 "몇 개"와 "어디"만 말한다.
    if (blockers.length > 0) {
      const first = blockers[0];
      toast.error(`${first.where} - ${first.message}`, {
        description:
          blockers.length > 1
            ? `고쳐야 할 것이 ${blockers.length}가지입니다. 오른쪽 '생성 준비' 목록을 보세요.`
            : undefined,
        duration: 8000,
      });
      jumpTo(first);
      return;
    }
    // 저장 실패는 호출부가 토스트로 알린다 - 여기서는 삼켜 '변경 있음'을 유지한다.
    try {
      await submitValues();
    } catch {
      /* 위에서 알렸다 */
    }
  };

  return (
    <FormProvider {...form}>
      {/* 저장 유도 띠 - 고친 것이 있는 동안만 화면 아래에 떠 있는다. 저장 단추는
          긴 목차 맨 아래에 있어 스크롤하지 않으면 보이지 않는다. */}
      {dirty ? (
        <div className="pointer-events-none fixed inset-x-0 bottom-4 z-30 flex justify-center px-4">
          <div className="pointer-events-auto flex items-center gap-3 rounded-full border border-fg-warning/50 bg-bg px-4 py-2 shadow-lg">
            <span className="h-2 w-2 shrink-0 rounded-full bg-fg-warning" aria-hidden />
            <span className="text-xs text-fg">저장하지 않은 변경이 있습니다</span>
            <Button
              type="button"
              size="sm"
              onClick={() => void onClickSubmit()}
              disabled={submitting || isSubmitting}
            >
              {submitting || isSubmitting ? "저장 중…" : "저장"}
            </Button>
          </div>
        </div>
      ) : null}
      <Dialog
        open={blocker.state === "blocked"}
        onOpenChange={(open) => {
          if (!open) blocker.reset?.();
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>저장하지 않은 변경이 있습니다</DialogTitle>
            <DialogDescription>
              지금 나가면 고친 목차·옵션이 사라집니다. 남아서 저장을 누르면 반영됩니다.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => blocker.proceed?.()}>
              버리고 나가기
            </Button>
            <Button type="button" onClick={() => blocker.reset?.()}>
              남아서 저장하기
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {/* 생성 = 2컬럼(본문+고정 요약 사이드바). 수정(edit)은 개요 아코디언 같은
          좁은 컨테이너에 임베드되므로 단일 컬럼 + 하단 액션 바로 그린다 -
          320px 고정 사이드바가 좁은 폭에서 본문을 짓누르는 문제 방지. */}
      <div
        className={cn("grid grid-cols-1 gap-6", !isEdit && "lg:grid-cols-[minmax(0,1fr)_320px]")}
      >
        <div className="flex flex-col gap-8">
          {draft.restored ? (
            <div className="flex flex-wrap items-center gap-2 rounded border border-accent/40 bg-bg-info px-3 py-2">
              <p className="text-xs text-fg-secondary">
                작성하던 내용을 <span className="font-medium text-fg">목차까지 그대로</span>{" "}
                복원했습니다
                {draft.savedAt ? ` (마지막 저장 ${formatSavedAt(draft.savedAt)})` : ""}. 새로
                시작하려면 초안을 비우세요.
              </p>
              <Button type="button" variant="ghost" size="sm" onClick={draft.discard}>
                초안 비우기
              </Button>
            </div>
          ) : !isEdit ? (
            // 자동 저장은 조용히 돌아서 있는 줄 모른다(2026-08-12 QA: 중간저장 요청).
            // 한 줄로 알려 안심하고 이탈·새로고침할 수 있게 한다.
            <p className="text-xs text-fg-tertiary">
              작성 중인 내용은 제목·주제부터 목차 편집까지 이 브라우저에 자동 저장됩니다. 화면을
              나갔다 오거나 새로고침해도 이어서 쓸 수 있습니다.
            </p>
          ) : null}
          {frozen ? (
            <p className="rounded border border-border bg-bg-secondary px-3 py-2 text-xs text-fg-secondary">
              이미 완성된 보고서라 설정은 볼 수만 있습니다. 여기서 목차를 바꾸면 이미 쓰인 본문과
              어긋나기 때문입니다. 다른 구성으로 쓰려면 새 프로젝트를 만드세요.
            </p>
          ) : null}
          <Section
            number={1}
            title="기본 정보"
            required
            hint="표지에 실릴 제목과, 보고서의 배경·의도를 AI에게 설명하는 글을 적습니다."
            badge={isEdit ? "수정 불가" : undefined}
            badgeHelp={
              <>
                <p>
                  제목과 설명문은 <b>만들 때 정한 값으로 고정</b>됩니다. 나머지 설정(목차·규칙·검색
                  옵션 등)은 여기서 계속 고칠 수 있습니다.
                </p>
                <p>
                  제목은 자료를 찾는 범위 기준이고 설명문은 조사 계획의 근거라, 중간에 바꾸면 이미
                  모아 둔 자료·계획과 어긋납니다.
                </p>
                <p>바꿔야 한다면 같은 목차로 새 프로젝트를 만드세요.</p>
              </>
            }
          >
            <BasicInfo readOnly={isEdit} />
          </Section>
          <Section
            number={2}
            title="보고서 유형"
            hint="유형을 고르면 그 유형의 목차가 아래 3번에 채워집니다. 채워지는 값은 어느 사업에나 쓰는 일반 문구이니, 3번에서 내 주제의 말로 바꿔야 합니다."
            helpTitle="보고서 유형은 어떻게 고르나요?"
            help={
              <>
                <p>
                  유형은 <b>목차의 밑그림</b>입니다. 고르면 그 유형에서 흔히 쓰는 장·절 구성이 아래
                  3번에 그대로 들어오고, 절마다 작성 방향·핵심 포인트·담당 에이전트까지 미리
                  채워집니다.
                </p>
                <p>
                  다만 채워지는 문구는 <b>어느 사업에나 맞게 적어 둔 일반론</b>입니다("동 사업",
                  "상위 계획 연계"처럼). 이 말이 그대로 검색어가 되고 그대로 작성 지시문이 되므로,
                  손대지 않으면 내 사업 이름도 우리 수치도 없는 보고서가 나옵니다.{" "}
                  <b>고쳐도 되는 것이 아니라 고쳐야 하는 값입니다.</b>
                </p>
                <p>
                  절을 지우거나 더해도 되고, 순서를 바꿔도 됩니다. 처음 상태로 되돌리려면 목차
                  위쪽의 '프리셋 골격으로 리셋'을 누르세요.
                </p>
                <p>
                  맞는 유형이 없으면 <b>자유 주제</b>를 고르세요. 빈 목차에서 시작해 장·절을 직접
                  만듭니다. 직접 만든 구성은 '내 프리셋으로 저장'해 두면 다음 프로젝트부터 이 목록에
                  나타납니다.
                </p>
              </>
            }
          >
            <PresetSelect onPresetChange={onPresetChange} disabled={isEdit} />
          </Section>
          <Section
            number={3}
            title="목차 설계"
            required
            hint="절 하나가 본문 한 꼭지입니다. 여기 적은 순서 그대로 자료를 모으고 글을 씁니다. 프리셋 문구는 내 주제의 말로 바꿔야 합니다."
            helpTitle="목차가 왜 중요한가요?"
            help={
              <>
                <p>
                  이 목차가 보고서의 뼈대이자 <b>실행 계획</b>입니다. AI가 목차를 대신 짜지 않고,
                  여기서 확정한 그대로 진행합니다.
                </p>
                <p>
                  그래서 <b>프리셋을 그대로 두고 만들면 안 됩니다.</b> 절마다 적힌 작성 방향·핵심
                  포인트는 그 유형의 아무 사업에나 맞는 문구라, 그대로 두면 그 문구로 자료를 찾고 그
                  문구대로 글을 씁니다. 결과는 어느 사업 보고서에 붙여도 어색하지 않은, 그래서 내
                  사업 보고서로는 쓸 수 없는 글입니다.
                </p>
                <p>
                  <b>장</b>은 자료를 모으는 단위입니다. 장마다 웹 검색을 하고, 그 장 제목은 그 안에
                  든 절들의 검색어에도 함께 들어갑니다.
                </p>
                <p>
                  <b>절</b>은 글을 쓰는 단위입니다. 절을 펼치면 그 절에만 적용할 작성 방향·핵심
                  포인트·담당 에이전트를 정할 수 있습니다.
                </p>
                <p>절은 최대 {LIMITS.sections}개까지 만들 수 있습니다.</p>
              </>
            }
          >
            <OutlineDesigner
              focusTarget={focusTarget}
              onFocusHandled={handleFocusHandled}
              onIssuesChange={handleOutlineIssues}
            />
          </Section>
          <Section
            number={4}
            title="작성 규칙"
            hint="아무것도 안 고르면 회사 표준 3종(출처·시각자료·문체)이 그대로 적용됩니다."
            helpTitle="작성 규칙이란?"
            help={
              <>
                <p>
                  출처를 어떻게 표기할지, 표·그림을 어떻게 넣을지, 어떤 문체로 쓸지를 정하는
                  규칙입니다. 보고서 <b>전체</b>에 똑같이 적용되며, 절마다 다르게 줄 수는 없습니다.
                </p>
                <p>
                  아무것도 고르지 않으면 회사 표준 3종이 쓰입니다. 내가 만든 규칙을 고르면 같은
                  종류의 표준 규칙을 대신하고(예: 내 출처 규칙 → 표준 출처 규칙), 세 종류 중
                  어디에도 속하지 않으면 표준 3종에 더해집니다.
                </p>
                <p>규칙은 '프롬프트' 화면에서 직접 만들 수 있습니다.</p>
              </>
            }
          >
            <div id="pf-rules">
              <RulePicker disabled={isEdit} />
            </div>
          </Section>
          <Section
            number={5}
            title="모델 품질"
            hint="품질이 높을수록 사람이 고칠 일은 줄고, 비용은 올라갑니다."
            helpTitle="어느 것을 고를까요?"
            help={
              <>
                <p>
                  <b>고급</b>을 권합니다. 근거를 가장 많이 인용하고 확인되지 않은 내용을 단정해 쓰는
                  일이 적어, 사람이 손볼 곳이 가장 적습니다. 대신 비용이 가장 높습니다. 납품용이라면
                  이쪽을 고르세요.
                </p>
                <p>
                  <b>표준</b>은 쓸 만한 초안이 나옵니다. 사람이 한 번 훑으면서 수치와 표를
                  확인한다는 전제로 쓰세요.
                </p>
                <p>
                  <b>절약</b>은 구조와 흐름만 확인하는 시험용입니다. 사실 확인을 전부 사람이 한다는
                  전제로만 쓰세요.
                </p>
                <p>
                  실행이 시작되면 바꿀 수 없습니다. 시작한 시점의 선택이 그 보고서에 그대로
                  고정됩니다.
                </p>
              </>
            }
            badge={isEdit ? "수정 불가" : undefined}
            badgeHelp={
              <>
                <p>실행이 시작된 뒤에는 품질 등급을 바꿀 수 없습니다.</p>
                <p>
                  설정 변경은 <b>다음 단계부터</b> 반영되고 이미 지나간 단계는 다시 실행되지
                  않습니다. 중간에 바꾸면 먼저 쓰인 절과 나중에 쓰인 절의 품질이 갈립니다.
                </p>
                <p>다른 등급으로 받아 보려면 같은 목차로 새 프로젝트를 만드세요.</p>
              </>
            }
          >
            {/* 작성 깊이 UI는 제거 - 분할 생성 배선 이후 깊이는 항상 full_report(2026-08-07) */}
            <ModelModePicker disabled={isEdit} />
          </Section>
          <Section
            number={6}
            title="알림"
            hint="켜 두면 보고서가 다 됐을 때, 사람 검토가 필요할 때, 실패했을 때 알려 줍니다."
            helpTitle="알림은 누구에게 어떻게 오나요?"
            help={
              <>
                <p>
                  <b>이 프로젝트를 만든 사람에게만</b> 갑니다. 같이 보는 사람이나 관리자에게는 가지
                  않습니다.
                </p>
                <p>
                  네이버 웍스 봇이 <b>로그인 계정 이메일로 1:1 메시지</b>를 보냅니다. 메시지에는
                  해당 화면으로 바로 가는 단추가 붙습니다.
                </p>
                <p>
                  오는 때는 세 가지입니다. 보고서가 <b>완료</b>됐을 때, 설계 검토·자료 검토처럼
                  <b>사람이 확인할 차례</b>가 됐을 때, 그리고 <b>실패</b>했을 때입니다.
                </p>
                <p>
                  알림이 안 가더라도 보고서 작성은 그대로 진행됩니다. 프로젝트마다 따로 켜고 끄며,
                  기본은 켜져 있습니다.
                </p>
              </>
            }
          >
            <NotificationChannels />
          </Section>
          <Section
            number={7}
            title="검색 옵션"
            hint="웹에서 자료를 어느 지역까지 찾을지 정합니다."
            helpTitle="국내·해외 어디를 켤까요?"
            help={
              <>
                <p>
                  국내 제도·통계·정책이 주된 내용이라면 <b>국내만</b> 켜세요. 해외 자료가 섞이면
                  제도 설명이 흐려집니다.
                </p>
                <p>
                  해외 기술 동향이나 글로벌 시장이 주된 내용이라면 <b>해외</b>도 함께 켜세요. 둘 다
                  켜면 국내와 해외를 모두 찾습니다.
                </p>
                <p>직접 올린 자료와 라이브러리 자료는 이 설정과 상관없이 항상 함께 씁니다.</p>
              </>
            }
          >
            <SearchScopePicker />
          </Section>

          {/* '고급 옵션'은 제거됨(2026-08-20). 남아 있던 유일한 스위치가 HyDE였는데,
              리허설 단계가 근거 부족 절을 판정해 **그 절에만** HyDE를 자동으로 한 번
              돌리게 되면서(3fbd817) 전역 토글이 할 일이 없어졌다. 오히려 해롭다 -
              켜면 모든 절의 모든 질의에 HyDE가 붙는데, 질의 분화(fff9e98)로 절당 질의가
              1개에서 5~6개가 됐으므로 콜이 절당 6배가 된다. 전역 기본 off는 그대로이고
              실험용 오버라이드는 settings.hyde_enabled로 남는다. */}
        </div>

        {isEdit ? (
          <div className="flex flex-col gap-3 border-t border-border pt-4">
            {frozen || foldedIssues.length === 0 ? null : (
              <ReadinessPanel issues={foldedIssues} onJump={jumpTo} compact />
            )}
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-1.5">
                {dirty ? (
                  <span className="mr-1 inline-flex items-center gap-1.5 text-xs text-fg-warning">
                    <span className="h-2 w-2 rounded-full bg-fg-warning" aria-hidden />
                    저장하지 않은 변경
                  </span>
                ) : null}
                <Badge variant="secondary">프리셋 · {presetLabel(watchedConfig.preset)}</Badge>
                <Badge variant="secondary">
                  모델 · {MODEL_MODE_LABEL[watchedConfig.model_mode] ?? watchedConfig.model_mode}
                </Badge>
              </div>
              <div className="flex items-center gap-2">
                {onCancel ? (
                  <Button type="button" variant="ghost" onClick={onCancel} disabled={submitting}>
                    취소
                  </Button>
                ) : null}
                {frozen ? null : (
                  // 바뀐 것이 없으면 눌러도 할 일이 없다 - 흐리게 두어 '지금은 저장할
                  // 것이 없다'를 말한다(고치면 위 띠와 함께 살아난다).
                  <Button
                    type="button"
                    variant={dirty ? "default" : "outline"}
                    onClick={() => void onClickSubmit()}
                    disabled={submitting || isSubmitting || !dirty}
                    title={dirty ? undefined : "바뀐 내용이 없습니다"}
                  >
                    {submitting || isSubmitting ? "처리 중…" : "저장"}
                  </Button>
                )}
              </div>
            </div>
          </div>
        ) : (
          <aside className="flex flex-col gap-4 lg:sticky lg:top-6 lg:self-start">
            {/* 무엇이 빠져서 생성이 안 되는지 - 스크롤을 따라다니며 계속 답한다 */}
            <ReadinessPanel issues={foldedIssues} onJump={jumpTo} />
            {/* 누르면 무슨 일이 일어나는지 - 생성 단추 바로 옆이 가장 궁금한 자리다 */}
            <RunFlowGuide />
            <div className="flex flex-col gap-2 rounded border border-border bg-bg p-4">
              <p className="text-xs font-medium text-fg-secondary">선택 옵션 요약</p>
              <div className="flex flex-wrap gap-1.5">
                <Badge variant="secondary">프리셋 · {presetLabel(watchedConfig.preset)}</Badge>
                <Badge variant="secondary">
                  목차 ·{" "}
                  {watchedConfig.outline
                    ? `${watchedConfig.outline.chapters.reduce((n, c) => n + c.sections.length, 0)}절 확정`
                    : "미구성 (필수)"}
                </Badge>
                <Badge variant="secondary">
                  모델 · {MODEL_MODE_LABEL[watchedConfig.model_mode] ?? watchedConfig.model_mode}
                </Badge>
              </div>
            </div>
            <div className="flex flex-col gap-2">
              <Button
                type="button"
                size="lg"
                className="w-full"
                onClick={() => void onClickSubmit()}
                disabled={submitting || isSubmitting}
              >
                {submitting || isSubmitting ? "처리 중…" : "프로젝트 생성"}
              </Button>
              {/* 버튼은 잠그지 않는다 - 잠긴 버튼은 이유를 말하지 않는다. 누르면
                  첫 사유로 데려간다(위 목록과 같은 순서). */}
              {blockers.length > 0 ? (
                <p className="text-center text-[11px] text-fg-danger">
                  아직 {blockers.length}가지가 빠졌습니다. 누르면 그 자리로 이동합니다
                </p>
              ) : null}
              {onCancel ? (
                <Button
                  type="button"
                  variant="ghost"
                  className="w-full"
                  onClick={onCancel}
                  disabled={submitting}
                >
                  취소
                </Button>
              ) : null}
            </div>
          </aside>
        )}
      </div>
    </FormProvider>
  );
}

function Section({
  number,
  title,
  badge,
  badgeHelp,
  hint,
  help,
  helpTitle,
  required,
  children,
}: {
  number: number;
  title: string;
  badge?: string;
  /** 배지가 붙은 이유 - "수정 불가" 옆 물음표로 뜬다 */
  badgeHelp?: ReactNode;
  /** 이 영역이 결과에서 무슨 일을 하는지 한 줄 - 칸만 있고 설명이 없으면 무엇을 적는 자리인지 알 수 없다 */
  hint?: string;
  /** 자세한 설명 - 물음표를 눌렀을 때만 뜬다(화면은 한 줄로 유지) */
  help?: ReactNode;
  /** 도움말 팝업 머리 - 없으면 영역 제목을 쓴다 */
  helpTitle?: string;
  /** 비우면 생성이 막히는 영역 */
  required?: boolean;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-3">
      <header className="flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-sm bg-bg-tertiary font-mono text-xs text-fg-secondary">
            {number}
          </span>
          <h2 className="text-base font-semibold text-fg">{title}</h2>
          {required ? (
            <span className="rounded-sm bg-bg-danger px-1.5 py-0.5 text-xs font-medium text-fg-danger">
              필수
            </span>
          ) : (
            <span className="rounded-sm bg-bg-secondary px-1.5 py-0.5 text-xs text-fg-tertiary">
              선택
            </span>
          )}
          {badge ? (
            <span className="rounded-sm border border-border bg-bg-secondary px-1.5 py-0.5 text-xs text-fg-tertiary">
              {badge}
            </span>
          ) : null}
          {/* 배지 사유는 배지 옆에 - "수정 불가"만 붙여 두면 왜 못 고치는지 물을 곳이
              없다(2026-08-28 지적). 영역 도움말과는 다른 질문이라 따로 연다. */}
          {badge && badgeHelp ? (
            <HelpTip title="왜 수정할 수 없나요?" size="sm">
              {badgeHelp}
            </HelpTip>
          ) : null}
          {help ? (
            <HelpTip title={helpTitle ?? title} size="sm">
              {help}
            </HelpTip>
          ) : null}
        </div>
        {hint ? <p className="text-xs leading-relaxed text-fg-secondary">{hint}</p> : null}
      </header>
      {children}
    </section>
  );
}

/** 완료 알림 채널 - 켜면 보고서 완료·검토대기·실패 시 소유자에게 네이버웍스 봇 알림(기본 off). */
function NotificationChannels() {
  const { control } = useFormContext<ProjectFormValues>();
  return (
    <Controller
      name="config.notification_channels"
      control={control}
      render={({ field }) => {
        const checked = (field.value ?? []).includes("naver_works");
        return (
          <label
            htmlFor="notify-naver-works"
            className="flex w-full cursor-pointer items-center gap-3 rounded border border-border bg-bg p-3 transition-colors hover:bg-bg-secondary sm:max-w-md"
          >
            <Checkbox
              id="notify-naver-works"
              checked={checked}
              onCheckedChange={(v) => field.onChange(v === true ? ["naver_works"] : [])}
            />
            <div className="flex flex-col gap-0.5">
              <Label
                htmlFor="notify-naver-works"
                className="cursor-pointer text-sm font-medium text-fg"
              >
                네이버 웍스
              </Label>
              <span className="text-xs text-fg-tertiary">
                보고서 완료·검토 대기·실패 시 네이버 웍스 메시지로 알려 줍니다.
              </span>
            </div>
          </label>
        );
      }}
    />
  );
}

// 국내 제도·통계가 본질인 보고서와 해외 기술 동향이 본질인 보고서는 정답이 다르다 -
// 한쪽으로 고정하지 않고 프로젝트마다 고르게 한다(2026-08-11).
// 체크박스 다중 선택(2026-08-13 사용자 결정): 국내만/해외만/둘 다. '반반' 프리셋은
// 폐지 - 비율 지시보다 '둘 다 본다'가 실사용 의도였다. 기본은 국내.
const SCOPE_REGIONS = [
  { key: "domestic" as const, label: "국내", hint: "정부·공공기관·국책연구기관·주요 언론" },
  { key: "global" as const, label: "해외", hint: "주요국 기관·국제기구·해외 학술지" },
];

function SearchScopePicker() {
  const { control } = useFormContext<ProjectFormValues>();
  return (
    <Controller
      name="config.search_scope"
      control={control}
      render={({ field }) => {
        const value = field.value ?? "domestic";
        const both = value === "all" || value === "balanced"; // balanced=개편 전 저장값
        const checked = {
          domestic: both || value === "domestic",
          global: both || value === "global",
        };
        const toggle = (key: "domestic" | "global", on: boolean) => {
          const next = { ...checked, [key]: on };
          if (!next.domestic && !next.global) return; // 최소 하나는 남긴다
          field.onChange(
            next.domestic && next.global ? "all" : next.domestic ? "domestic" : "global",
          );
        };
        return (
          <div className="flex flex-wrap gap-2">
            {SCOPE_REGIONS.map((opt) => (
              <label
                key={opt.key}
                htmlFor={`search-scope-${opt.key}`}
                className={cn(
                  "flex cursor-pointer items-start gap-3 rounded border px-3 py-2 transition-colors",
                  checked[opt.key]
                    ? "border-accent bg-bg-info"
                    : "border-border bg-bg hover:border-fg-tertiary",
                )}
              >
                <Checkbox
                  id={`search-scope-${opt.key}`}
                  checked={checked[opt.key]}
                  onCheckedChange={(v) => toggle(opt.key, v === true)}
                  className="mt-0.5"
                />
                <div className="flex flex-col gap-0.5">
                  <span className="text-sm font-medium text-fg">{opt.label}</span>
                  <span className="text-xs text-fg-tertiary">{opt.hint}</span>
                </div>
              </label>
            ))}
          </div>
        );
      }}
    />
  );
}

function BasicInfo({ readOnly }: { readOnly?: boolean }) {
  const {
    register,
    watch,
    formState: { errors, touchedFields, isSubmitted },
  } = useFormContext<ProjectFormValues>();
  const ro = cn(readOnly && "bg-bg-secondary text-fg-secondary");
  // 비었는지·상한을 넘겼는지를 그 자리에서 빨갛게 - 제출을 눌러야 아는 건 늦다.
  const titleLen = (watch("title") ?? "").length;
  const topicLen = (watch("topic") ?? "").length;
  // 손대기 전에는 빨갛게 하지 않는다 - 새 프로젝트 화면을 열자마자 빈 칸이 붉으면
  // 안내가 아니라 지적으로 읽힌다(2026-08-25 전수 조사). 못 채운 사실 자체는 오른쪽
  // '생성 준비' 목록이 처음부터 말하고 있다.
  const titleBad = !readOnly && titleLen === 0 && (touchedFields.title === true || isSubmitted);
  const topicBad = !readOnly && topicLen === 0 && (touchedFields.topic === true || isSubmitted);
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor="pf-title">
            보고서 제목
            {readOnly ? null : <span className="ml-1 text-fg-danger">*</span>}
          </Label>
          <CharCount value={titleLen} max={LIMITS.title} hidden={readOnly} />
        </div>
        <Input
          id="pf-title"
          placeholder="예: 2026년 국내 이차전지 산업 동향과 대응 전략"
          maxLength={LIMITS.title}
          {...register("title")}
          readOnly={readOnly}
          aria-invalid={errors.title || titleBad ? "true" : undefined}
          className={cn(ro, titleBad && "border-fg-danger focus-visible:ring-fg-danger")}
        />
        {!readOnly ? (
          <p className="text-xs text-fg-tertiary">
            보고서 표지에 그대로 실리는 제목입니다. 프로젝트 목록에도 이 이름으로 보입니다.
          </p>
        ) : null}
        {titleBad ? (
          <p className="text-xs text-fg-danger">채워야 프로젝트를 만들 수 있습니다.</p>
        ) : null}
        {errors.title ? <p className="text-xs text-fg-danger">{errors.title.message}</p> : null}
      </div>
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor="pf-topic" className="flex items-center gap-1">
            설명문
            {readOnly ? null : <span className="text-fg-danger">*</span>}
            <HelpTip title="설명문은 어디에 쓰이나요?">
              <p>
                보고서의 <b>배경·의도·맥락을 AI에게 설명</b>하는 칸입니다. AI가 절마다 조사 계획과
                검색 질의를 짤 때 읽습니다. 배경을 풍부하게 적을수록 계획이 좋아집니다.
              </p>
              <p>
                <b>검색어로 직접 쓰이지 않고, 목차를 바꾸지도 않습니다.</b> 웹 검색은 보고서
                제목·장·절 제목·핵심 포인트로 돕니다. 보고서에 반드시 들어갈 내용은 여기가 아니라
                아래 목차의 절과 핵심 포인트에 적으세요 - 여기에만 적으면 본문에 반영되지 않습니다.
              </p>
            </HelpTip>
          </Label>
          <CharCount value={topicLen} max={LIMITS.topic} hidden={readOnly} />
        </div>
        <Textarea
          id="pf-topic"
          rows={3}
          placeholder="예: 국내 이차전지 공급망 리스크를 진단하는 보고서. 완성차·소재 업계의 의사결정 근거로 쓰이며, 수치 기반 진단과 향후 5년 대응 전략 도출이 목적"
          maxLength={LIMITS.topic}
          {...register("topic")}
          readOnly={readOnly}
          aria-invalid={errors.topic || topicBad ? "true" : undefined}
          className={cn(ro, topicBad && "border-fg-danger focus-visible:ring-fg-danger")}
        />
        {!readOnly ? (
          <p className="text-xs text-fg-tertiary">
            무엇을 다루는 보고서이고 왜 만드는지, 배경과 의도를 적으세요. 반드시 들어갈 내용은
            목차·핵심 포인트에 적어야 본문에 반영됩니다.
          </p>
        ) : null}
        {topicBad ? (
          <p className="text-xs text-fg-danger">
            무엇을 어떤 관점으로 볼지 적어야 자료를 찾을 수 있습니다.
          </p>
        ) : null}
        {errors.topic ? <p className="text-xs text-fg-danger">{errors.topic.message}</p> : null}
      </div>
    </div>
  );
}

/** 초안 저장 시각 - 저장은 UTC(ISO), 보이는 것은 이 브라우저의 지역 시간.
 * 오늘이면 시각만, 아니면 날짜까지(어제 것을 오늘 것으로 착각하면 안 된다). */
function formatSavedAt(iso: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const sameDay = at.toDateString() === new Date().toDateString();
  return at.toLocaleString("ko-KR", {
    hour: "2-digit",
    minute: "2-digit",
    ...(sameDay ? {} : { month: "numeric", day: "numeric" }),
  });
}

/** 글자 수 - 상한이 가까워질 때만 나타난다(평소엔 숫자가 시야를 어지럽힌다). */
function CharCount({ value, max, hidden }: { value: number; max: number; hidden?: boolean }) {
  if (hidden || value < max * 0.8) return null;
  return (
    <span className={cn("font-mono text-xs", value >= max ? "text-fg-danger" : "text-fg-tertiary")}>
      {value}/{max}
    </span>
  );
}
