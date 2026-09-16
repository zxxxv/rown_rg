import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { apiClient } from "@/api/client";
import type { Source, SourceListResponse, SourceRole } from "@/api/types";
import { uploadWithProgress } from "@/api/upload";

// ─── 실계약: /projects/{id}/sources ──────────────────────────────────────
// project_sources 행 + metadata 신호(웹 수집은 indexer가, 파일 소스는 업로드/불러오기가 영속화).
// is_included는 2-상태(bool) - 기본 채택, 사람은 제외만 고른다.
// 자료 추가 3경로: 인터넷 검색(수집) · 직접 업로드(POST /sources/upload) ·
//   라이브러리 불러오기(POST /sources/library). 확정은 진행 게이트의 POST /decide.
export const SourceItemSchema = z.object({
  id: z.string(),
  // "patent" = 특허 커넥터의 KIPRIS API 집계(백엔드 0053). 엄격 enum이라
  // 값을 안 넣으면 파싱이 통째로 실패한다.
  source_type: z.enum(["library", "upload", "web_search", "patent"]),
  title: z.string().nullish(),
  url: z.string().nullish(),
  reliability: z.enum(["high", "medium", "low"]).nullish(),
  is_included: z.boolean(),
  matched_sections: z.array(z.string()),
  page_age: z.string().nullish(),
  preview: z.string().nullish(),
  has_content: z.boolean(),
  // 라이브러리에서 불러온 자료면 원본 노드 id - 트리에서 '추가됨' 표시에 쓴다
  library_node_id: z.string().nullish(),
  /** 색인이 뒤에서 도는 중 - 목록은 이 값이 있는 동안 자동 새로고침한다 */
  indexing: z.boolean().default(false),
  /** 실행 전 업로드는 색인이 런의 색인 단계로 미뤄진다(2026-08-20) - 실패가 아니다 */
  index_deferred: z.boolean().default(false),
  index_error: z.string().nullish(),
  /** 파일 자료의 실물 신호 - 목록에서 "올라갔나·본문이 들어갔나"를 눈으로 가른다.
   * 조각 0이면 파일은 있는데 본문을 못 뽑은 것이다(2026-08-20 동시 색인 사고). */
  size_bytes: z.number().int().nullish(),
  page_count: z.number().int().nullish(),
  n_chunks: z.number().int().nullish(),
  created_at: z.string(),
  /** 자료 발간연도(색인 추출 또는 page_age 파생) - '24년 이후' 기준 판단용, null=미상 */
  published_year: z.number().int().nullish(),
  /** 자료 역할 - 이전 판 보고서·검토 의견서는 1차 자료와 다르게 쓰인다(2026-09-16) */
  role: z.enum(["primary", "prior_draft", "review_memo"]).default("primary"),
  /** 파일명으로 자동 제안된 역할 - 사람이 확인하기 전까지 '자동' 표시 */
  role_auto: z.boolean().default(false),
});
export type SourceItem = z.infer<typeof SourceItemSchema>;

// 기존 화면(SourceCard·필터·상세)이 쓰는 레거시 Source 모양으로 변환.
// 신뢰도는 high/medium/low → 대표 수치 근사(표시용).
const RELIABILITY_NUM: Record<string, number> = { high: 0.9, medium: 0.6, low: 0.3 };

function toLegacySource(projectId: string, s: SourceItem): Source {
  let host = "";
  if (s.url) {
    try {
      host = new URL(s.url).hostname;
    } catch {
      host = s.url;
    }
  }
  return {
    id: s.id,
    project_id: projectId,
    title: s.title ?? s.url ?? "(제목 없음)",
    // 특허 집계는 출처 자리에 성격을 밝힌다 - 웹 글과 달리 검색식이 자료 안에
    // 적혀 있어 재현 가능하고, 사람이 취사선택할 때 그 차이가 판단을 가른다.
    source:
      s.source_type === "patent"
        ? "특허 DB 집계(KIPRIS)"
        : host || (s.source_type === "web_search" ? "웹 검색" : s.source_type),
    source_kind: s.source_type,
    url: s.url ?? undefined,
    // 발간연도가 확정되면 그걸 보여준다 - page_age("3 days ago"류)보다 판단에 유용
    published_at: s.published_year ? `${s.published_year}년 발간` : (s.page_age ?? undefined),
    reliability: s.reliability ? (RELIABILITY_NUM[s.reliability] ?? 0.5) : 0.5,
    summary: s.preview ?? (s.has_content ? "" : "본문 회수 실패 - 검색 근거로 쓰이지 않습니다."),
    is_included: s.is_included,
    preview: s.preview ?? undefined,
    matched_sections: s.matched_sections,
    library_file_id: s.library_node_id ?? undefined,
    indexing: s.indexing,
    index_deferred: s.index_deferred,
    index_error: s.index_error ?? undefined,
    size_bytes: s.size_bytes ?? undefined,
    page_count: s.page_count ?? undefined,
    n_chunks: s.n_chunks ?? undefined,
    has_content: s.has_content,
    role: s.role,
    role_auto: s.role_auto,
  };
}

export const sourceKeys = {
  all: ["sources"] as const,
  list: (projectId: string) => [...sourceKeys.all, "list", projectId] as const,
};

export async function getProjectSources(projectId: string): Promise<SourceListResponse> {
  const data = await apiClient.get<unknown>(`projects/${projectId}/sources`);
  const items = z.array(SourceItemSchema).parse(data);
  return { items: items.map((s) => toLegacySource(projectId, s)), total: items.length };
}

export function useProjectSources(projectId: string, opts?: { refetchInterval?: number | false }) {
  return useQuery({
    queryKey: sourceKeys.list(projectId),
    queryFn: () => getProjectSources(projectId),
    enabled: Boolean(projectId),
    // 추가 검색이 백그라운드에서 도는 동안 목록을 폴링으로 따라잡는 용도.
    // 색인 중인 자료가 있으면(업로드 직후) 끝날 때까지 스스로 따라간다 -
    // "올리고 새로고침하세요"를 사용자에게 시키지 않는다.
    refetchInterval: (query) => {
      const items = query.state.data?.items;
      if (items?.some((s) => s.indexing)) return 4000;
      return opts?.refetchInterval ?? false;
    },
  });
}

export interface PatchSourceInput {
  sid: string;
  /** 채택/제외 - 주지 않으면 그대로 */
  is_included?: boolean;
  /** 자료 역할 - 주지 않으면 그대로. 지정하면 자동 제안 표시가 사라진다 */
  role?: SourceRole;
}

export function usePatchSource(projectId: string) {
  const qc = useQueryClient();
  const key = sourceKeys.list(projectId);
  return useMutation({
    mutationFn: async ({ sid, is_included, role }: PatchSourceInput) => {
      const data = await apiClient.patch<unknown>(`projects/${projectId}/sources/${sid}`, {
        json: {
          ...(is_included === undefined ? {} : { is_included }),
          ...(role === undefined ? {} : { role }),
        },
      });
      return toLegacySource(projectId, SourceItemSchema.parse(data));
    },
    onMutate: async ({ sid, is_included, role }) => {
      await qc.cancelQueries({ queryKey: key });
      const previous = qc.getQueryData<SourceListResponse>(key);
      if (previous) {
        qc.setQueryData<SourceListResponse>(key, {
          ...previous,
          items: previous.items.map((s) =>
            s.id === sid
              ? {
                  ...s,
                  ...(is_included === undefined ? {} : { is_included }),
                  ...(role === undefined ? {} : { role, role_auto: false }),
                }
              : s,
          ),
        });
      }
      return { previous };
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.previous) qc.setQueryData(key, ctx.previous);
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: key });
    },
  });
}

// 파일 자료(업로드·라이브러리) 삭제 - 행과 색인 청크가 함께 제거된다.
// 웹 수집 자료는 제외 토글만 가능(백엔드가 거부), 작성 시작 후에도 백엔드가 잠근다.
export function useDeleteSource(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (sid: string) => {
      await apiClient.delete(`projects/${projectId}/sources/${sid}`);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: sourceKeys.list(projectId) });
    },
  });
}

export interface UploadSourceInput {
  file: File;
  /** 실제 전송 진행률(0~100) - 로딩바가 가짜 50%에 멈춰 보이던 것을 대체. */
  onProgress?: (percent: number) => void;
}

// 직접 업로드 자료 - 파일 저장 + 즉시 색인(백엔드). 성공 시 자료 목록 갱신.
// 색인은 뒤에서 도므로 이 요청은 파일 전송 + 자리 행 생성까지만 기다린다.
export function useUploadProjectSource(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ file, onProgress }: UploadSourceInput) => {
      const fd = new FormData();
      fd.append("file", file);
      const data = await uploadWithProgress<unknown>(`projects/${projectId}/sources/upload`, fd, {
        onProgress,
      });
      return toLegacySource(projectId, SourceItemSchema.parse(data));
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: sourceKeys.list(projectId) });
    },
  });
}

// 라이브러리 파일 불러오기 - 원본 파일을 색인해 근거로 편입. 성공 시 자료 목록 갱신.
export function useAttachLibrarySource(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (libraryNodeId: string) => {
      const data = await apiClient.post<unknown>(`projects/${projectId}/sources/library`, {
        json: { library_node_id: libraryNodeId },
      });
      return toLegacySource(projectId, SourceItemSchema.parse(data));
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: sourceKeys.list(projectId) });
    },
  });
}

// ─── 자료 더 모으기 ───
// 게이트와 무관하게 언제든 누를 수 있다. 예전엔 이 요청이 게이트 결정 API(/decide)를
// 통해 나가서, 게이트가 없으면 버튼이 사라지고 누르면 검토 상태가 함께 소비됐다
// (2026-08-26 행동·게이트 분리).

export interface CollectMoreInput {
  /** 겨냥할 절 id - 미반영 카드의 '자료 더 찾기'가 근거 부족 절을 넘긴다. 비우면 자동. */
  sectionIds?: string[];
}

export function useCollectMore(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: [...sourceKeys.list(projectId), "collect-more"],
    mutationFn: (input?: CollectMoreInput) =>
      apiClient.post<{ started: boolean; running: boolean; n_focus?: number }>(
        `projects/${projectId}/collect-more`,
        { json: { section_ids: input?.sectionIds ?? [] } },
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: sourceKeys.list(projectId) });
    },
  });
}

// ─── 색인 안 된 자료 다시 색인 ───
// 회수는 됐는데 청크가 0인 자료는 작성기가 본 적이 없다(2026-09-16 운영 전수 조사: 세
// 프로젝트 35건). '다시 열기' 없이 색인만 채운다 - 리허설·작성·재조립은 안 돈다.

export const ReindexStatusSchema = z.object({
  running: z.boolean(),
  total: z.number().int().default(0),
  done: z.number().int().default(0),
  current: z.string().default(""),
  failures: z.record(z.string(), z.string()).default({}),
});
export type ReindexStatus = z.infer<typeof ReindexStatusSchema>;

export function useReindexSources(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: [...sourceKeys.list(projectId), "reindex"],
    mutationFn: () =>
      apiClient.post<{ started: boolean; running: boolean }>(
        `projects/${projectId}/sources/reindex`,
        {
          json: {},
        },
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [...sourceKeys.list(projectId), "reindex-status"] });
    },
  });
}

export function useReindexStatus(projectId: string, enabled: boolean, pollMs: number) {
  return useQuery({
    queryKey: [...sourceKeys.list(projectId), "reindex-status"],
    queryFn: async () =>
      ReindexStatusSchema.parse(
        await apiClient.get<unknown>(`projects/${projectId}/sources/reindex`),
      ),
    enabled: enabled && Boolean(projectId),
    refetchInterval: (query) => (query.state.data?.running ? pollMs : false),
  });
}

// ─── 제외 영향 미리보기 ───
// 자료 제외는 조용한 파괴다. 누르는 순간 인용이 다시 매겨지고 그 자료를 근거로 쓴 절은
// 근거를 잃는다. 되돌리려면 다시 채택하고 그 절들을 다시 써야 하는데, 절당 실측
// $0.4~$1.3짜리 되돌리기다. 그래서 누르기 전에 무엇이 걸려 있는지 보여준다.

export const ImpactedSectionSchema = z.object({
  section_id: z.string(),
  label: z.string(),
  n_citations: z.number().int().default(0),
  /** 이 자료를 빼면 이 절의 근거가 0이 된다 - 가장 아픈 경우 */
  sole: z.boolean().default(false),
  locked: z.boolean().default(false),
});

export const SourceImpactSchema = z.object({
  n_sections: z.number().int().default(0),
  n_citations: z.number().int().default(0),
  n_sole: z.number().int().default(0),
  sections: z.array(ImpactedSectionSchema).default([]),
});
export type SourceImpact = z.infer<typeof SourceImpactSchema>;

const impactQuery = (projectId: string, sourceId: string) => ({
  queryKey: [...sourceKeys.list(projectId), "impact", sourceId],
  queryFn: async () => {
    const data = await apiClient.get<unknown>(`projects/${projectId}/sources/${sourceId}/impact`);
    return SourceImpactSchema.parse(data);
  },
  staleTime: 30_000,
});

export function useSourceImpact(projectId: string, sourceId: string | null) {
  return useQuery({
    ...impactQuery(projectId, sourceId ?? ""),
    enabled: Boolean(projectId) && Boolean(sourceId),
  });
}

/** 제외를 누른 **순간** 영향을 확인한다 - 걸린 절이 없으면 확인창 없이 그냥 뺀다.
 *
 *  아무것도 안 걸린 제외까지 창을 띄우면 창이 소음이 되고, 소음이 된 확인창은 읽지 않고
 *  눌린다. 같은 쿼리 키를 쓰므로 이어 열리는 창은 캐시를 그대로 읽는다. */
export function fetchSourceImpact(
  qc: ReturnType<typeof useQueryClient>,
  projectId: string,
  sourceId: string,
): Promise<SourceImpact> {
  return qc.fetchQuery(impactQuery(projectId, sourceId));
}
