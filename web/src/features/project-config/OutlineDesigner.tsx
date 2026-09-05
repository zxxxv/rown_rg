import { BookmarkPlus, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useFormContext, useWatch } from "react-hook-form";
import { usePresetDetail } from "@/api/presets";
import { LoadingSkeleton } from "@/components/feedback/LoadingSkeleton";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  type DraftChapter,
  emptyChapter,
  fromOutline,
  fromPreset,
  OutlineEditor,
  type OutlineFocusTarget,
  toOutline,
} from "./OutlineEditor";
import { SavePresetDialog } from "./SavePresetDialog";
import type { ProjectFormValues } from "./schema";
import { type FormIssue, LIMITS } from "./validation";

// ─── 목차 설계 - 프리셋 골격을 펼쳐 장·절·에이전트를 직접 확정하는 폼 래퍼 ───
// 목차는 사람이 무조건 만든다(2026-08-03 확정): AI 목차 설계 없음. 확정된
// config.outline이 그대로 실행되고, 그 목차 순서로 자료 조사가 진행된다.
// 편집기 본체는 OutlineEditor(순수) - 내 프리셋 관리 화면과 공유한다.

export interface OutlineDesignerProps {
  /** 체크리스트의 "이동" - 그 장을 펼치고 해당 칸으로 데려간다 */
  focusTarget?: OutlineFocusTarget | null;
  onFocusHandled?: () => void;
  /** 목차에서 찾은 문제를 폼(생성 준비 체크리스트)에 올린다 */
  onIssuesChange?: (issues: FormIssue[]) => void;
}

export function OutlineDesigner({
  focusTarget = null,
  onFocusHandled,
  onIssuesChange,
}: OutlineDesignerProps) {
  const { setValue, getValues } = useFormContext<ProjectFormValues>();
  const preset = useWatch<ProjectFormValues, "config.preset">({ name: "config.preset" });
  const rules = useWatch<ProjectFormValues, "config.rules">({ name: "config.rules" }) ?? [];
  const detailQuery = usePresetDetail(preset ?? null);

  const [chapters, setChapters] = useState<DraftChapter[]>([]);
  // 골격을 통째로 갈아끼울 때 편집기를 리마운트해 펼침 상태를 리셋한다
  // (빈 시작=펼침, 골격 로드=전부 접힘 - 35섹션 프리셋 스크롤 방지).
  const [editorEpoch, setEditorEpoch] = useState(0);
  const [initialExpand, setInitialExpand] = useState<"all" | "none">("none");
  const remount = useCallback((mode: "all" | "none") => {
    setInitialExpand(mode);
    setEditorEpoch((v) => v + 1);
  }, []);

  // 폼과 동기화. 목차는 필수(AI 설계 없음) - 유효한 절이 없으면 undefined가
  // 저장되고 폼 제출 단계에서 차단된다.
  const sync = useCallback(
    (next: DraftChapter[]) => {
      setChapters(next);
      setValue("config.outline", toOutline(next), { shouldDirty: true });
    },
    [setValue],
  );

  // 마운트: 기존 config.outline(수정 모드·재방문) 복원 → 없으면 프리셋 골격
  // (상세 도착 시) 또는 자유 주제 빈 장 1개로 시작. 목차 편집기는 항상 펼쳐진다.
  const mountedRef = useRef(false);
  const prevPresetRef = useRef<string | null | undefined>(undefined);
  const pendingSkeletonRef = useRef<string | null>(null);
  const startBlank = useCallback(() => {
    const blank = emptyChapter();
    sync([blank]);
    remount("all");
  }, [sync, remount]);
  useEffect(() => {
    if (!mountedRef.current) {
      mountedRef.current = true;
      prevPresetRef.current = preset ?? null;
      const existing = getValues("config.outline");
      if (existing && existing.chapters.length > 0) {
        // fromOutline: 서버 발급 id를 _id로 잇는다 - 여기서 id를 새로 찍으면
        // 저장 시 전 절의 정체성(계획·리허설·본문 행)이 리셋된다.
        setChapters(fromOutline(existing));
        return;
      }
      if (preset) pendingSkeletonRef.current = preset;
      else startBlank();
      return;
    }
    if (prevPresetRef.current !== (preset ?? null)) {
      prevPresetRef.current = preset ?? null;
      if (preset) pendingSkeletonRef.current = preset;
      else startBlank();
    }
  }, [preset, getValues, startBlank]);

  // 예약된 골격 로드 - 프리셋 상세가 도착하는 시점에 편집기를 채운다(전부 접힘).
  useEffect(() => {
    if (!preset || !detailQuery.data) return;
    if (pendingSkeletonRef.current !== preset) return;
    pendingSkeletonRef.current = null;
    sync(fromPreset(detailQuery.data));
    remount("none");
  }, [preset, detailQuery.data, sync, remount]);

  const totalSections = chapters.reduce(
    (n, ch) => n + ch.sections.filter((s) => s.title.trim()).length,
    0,
  );
  const untitledCount = chapters.reduce(
    (n, ch) => n + ch.sections.filter((s) => !s.title.trim()).length,
    0,
  );
  const [savingPreset, setSavingPreset] = useState(false);

  // 프리셋 원문 그대로인 절이 몇 개인가 - "고쳐야 한다"는 말은 숫자가 붙어야 움직인다.
  // 제목으로 대응시킨다(위치로 세면 절 하나만 지워도 뒤가 통째로 밀려 엉뚱한 수가 된다).
  // 제목을 고친 절은 대응이 끊겨 '손댔다'로 세는데, 그쪽이 안전하다 - 이 수는 과장되면
  // 안 되고(없는 잔소리를 만든다), 적게 세는 쪽은 사람이 이미 목차를 만지고 있다는 뜻이다.
  const untouchedCount = useMemo(() => {
    const detail = detailQuery.data;
    if (!preset || !detail) return 0;
    const origin = new Map<string, { direction: string; key_points: string[] }>();
    for (const ch of detail.chapters) {
      for (const s of ch.sections) {
        const key = s.title.trim();
        if (key && !origin.has(key))
          origin.set(key, { direction: s.direction, key_points: s.key_points });
      }
    }
    let n = 0;
    for (const ch of chapters) {
      for (const s of ch.sections) {
        const src = origin.get(s.title.trim());
        if (!src) continue;
        const sameDirection = s.direction.trim() === src.direction.trim();
        const samePoints =
          s.key_points.length === src.key_points.length &&
          s.key_points.every((p, i) => p.trim() === src.key_points[i].trim());
        if (sameDirection && samePoints) n += 1;
      }
    }
    return n;
  }, [chapters, detailQuery.data, preset]);

  if (preset && detailQuery.isLoading && chapters.length === 0) {
    return <LoadingSkeleton variant="card" count={2} />;
  }

  return (
    <>
      {preset && detailQuery.data ? (
        <div
          className={cn(
            "mb-3 flex flex-col gap-1 rounded border px-3 py-2",
            untouchedCount > 0
              ? "border-fg-warning/40 bg-bg-warning"
              : "border-border bg-bg-secondary",
          )}
        >
          <p className="text-xs font-medium text-fg">
            {untouchedCount > 0 ? (
              <>
                이 목차는 <b>아직 내 사업 이야기가 아닙니다</b> - 절 {totalSections}개 중{" "}
                <span className="text-fg-warning">{untouchedCount}개</span>가 프리셋 원문
                그대로입니다
              </>
            ) : (
              <>절을 전부 내 주제의 말로 고쳤습니다</>
            )}
          </p>
          <p className="text-[11px] leading-relaxed text-fg-secondary">
            절마다 적힌 <b>작성 방향·핵심 포인트</b>는 그 유형의 아무 사업에나 맞게 적어 둔 일반
            문구입니다. 핵심 포인트는 <b>그대로 검색어가 되고</b>, 작성 방향은{" "}
            <b>그대로 작성 지시문이 됩니다.</b> 손대지 않으면 "상위 계획 연계" 같은 말로 자료를 찾아
            어느 사업에나 붙는 글이 나옵니다. 절을 펼쳐 <b>내 사업 이름·법령 이름·연도·수치</b>가
            들어간 말로 바꾸세요.
          </p>
        </div>
      ) : null}
      <OutlineEditor
        key={editorEpoch}
        chapters={chapters}
        onChange={sync}
        previewRules={rules}
        defaultExpanded={initialExpand}
        focusTarget={focusTarget}
        onFocusHandled={onFocusHandled}
        onIssuesChange={onIssuesChange}
        headerInfo={
          <>
            <span
              className={cn(
                "font-medium",
                totalSections === 0 || totalSections > LIMITS.sections
                  ? "text-fg-danger"
                  : "text-fg",
              )}
            >
              절 {totalSections}개
            </span>{" "}
            (최대 {LIMITS.sections}개)
            {untitledCount > 0 && totalSections > 0 ? (
              // 제목 없는 줄은 저장할 때 사라진다 - 그런 줄이 실제로 있고, 이미 만든 절이
              // 있을 때만 말한다(막 시작한 빈 목차에는 "절 0개"가 이미 같은 말을 한다).
              <span className="text-fg-warning">
                {" "}
                · 제목 없는 줄 {untitledCount}개는 저장되지 않습니다
              </span>
            ) : null}
          </>
        }
        headerActions={
          <>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={totalSections === 0}
              onClick={() => setSavingPreset(true)}
              title="현재 목차 구성을 저장해 다음 프로젝트에서 보고서 유형으로 불러옵니다"
            >
              <BookmarkPlus className="mr-1 h-3.5 w-3.5" aria-hidden />내 프리셋으로 저장
            </Button>
            {preset ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                disabled={!detailQuery.data}
                title="지금까지 고친 목차를 버리고 이 유형의 원래 골격으로 되돌립니다"
                onClick={() => {
                  if (!detailQuery.data) return;
                  sync(fromPreset(detailQuery.data));
                  remount("none");
                }}
              >
                <RotateCcw className="mr-1 h-3.5 w-3.5" aria-hidden />
                프리셋 골격으로 리셋
              </Button>
            ) : null}
          </>
        }
      />
      {savingPreset ? (
        <SavePresetDialog chapters={chapters} onClose={() => setSavingPreset(false)} />
      ) : null}
    </>
  );
}
