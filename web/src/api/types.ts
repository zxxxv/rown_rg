import { z } from "zod";

export const UserRoleSchema = z.enum(["viewer", "worker", "admin", "super_admin"]);
export type UserRoleType = z.infer<typeof UserRoleSchema>;

export const UserSchema = z.object({
  id: z.string(),
  // 형식 검사는 하지 않는다 - 서버가 출력에서 이메일 검증을 일부러 건너뛴다(옛 주소
  // 호환, src/api/schemas/user.py). 여기서만 엄격하면 그 사용자는 /auth/me 해석이
  // 실패해 화면에 아예 못 들어온다.
  email: z.string(),
  // 이메일 대신 로그인에 쓸 수 있는 아이디(없는 계정도 있음)
  username: z.string().nullish(),
  name: z.string(),
  role: UserRoleSchema,
  // 프로필(마이페이지)용 - /auth/me 만 채워줌. 로그인 응답 등에선 생략될 수 있어 optional.
  is_active: z.boolean().optional(),
  has_password: z.boolean().optional(),
  last_login_at: z.string().nullish(),
  password_changed_at: z.string().nullish(),
  created_at: z.string().optional(),
});
export type User = z.infer<typeof UserSchema>;

// 로컬 기본값 카탈로그(features/project-config/presets.ts)용 레거시 키.
// 실제 프리셋 카탈로그는 백엔드 GET /presets 가 단일 진실이며 id/name 문자열을 쓴다.
export const PresetSchema = z.enum([
  "preliminary_feasibility",
  "business_review",
  "policy_research",
  "blank",
]);
export type Preset = z.infer<typeof PresetSchema>;

export const DepthModeSchema = z.enum(["outline_only", "standard", "full_report", "deep_dive"]);
export type DepthMode = z.infer<typeof DepthModeSchema>;

// 백엔드 ProjectStage(core/types.py)와 동일한 어휘 - failed 없음, 검토 대기는 reviewing.
export const ProjectStatusSchema = z.enum([
  "created",
  "planning",
  "researching",
  "indexing",
  "writing",
  "reviewing",
  "completed",
  "archived",
  "cancelled",
]);
export type ProjectStatus = z.infer<typeof ProjectStatusSchema>;

export const AnalyzerSchema = z.enum([
  "STEEP",
  "SWOT",
  "FIVE_FORCES",
  "PESTLE",
  "RISK",
  "COST_BENEFIT",
]);
export type Analyzer = z.infer<typeof AnalyzerSchema>;

// 사용자 확정 목차(config.outline) - 있으면 백엔드 planner가 LLM 없이 그대로 실행한다.
/** 해외특허 조회 관청 - 백엔드 core/types.PATENT_COUNTRY_LABELS의 거울.
 *  순서가 곧 체크박스·표시 순서다. 사용자가 지정한 네 관청(2026-09-14). */
export const PATENT_COUNTRY_OPTIONS = [
  { code: "US", label: "미국" },
  { code: "EP", label: "유럽" },
  { code: "JP", label: "일본" },
  { code: "CN", label: "중국" },
] as const;
export const DEFAULT_PATENT_COUNTRIES: string[] = PATENT_COUNTRY_OPTIONS.map((c) => c.code);

export function patentCountryLabel(code: string): string {
  return PATENT_COUNTRY_OPTIONS.find((c) => c.code === code)?.label ?? code;
}

/** 체크 결과를 표시 순서로 정렬해 돌려준다 - 누른 순서가 저장 순서가 되면 안 된다. */
export function togglePatentCountry(current: string[], code: string, on: boolean): string[] {
  const next = new Set(current);
  if (on) next.add(code);
  else next.delete(code);
  return PATENT_COUNTRY_OPTIONS.filter((c) => next.has(c.code)).map((c) => c.code);
}

// 장·절 번호는 배열 위치에서 파생되므로 클라이언트는 번호를 보내지 않는다.
// 주의: .default()를 쓰면 zod input/output 타입이 갈라져 zodResolver와 어긋난다 -
// 전 필드 필수(서버는 항상 전 필드 직렬화, 편집기도 항상 채움).
export const OutlineSectionSchema = z.object({
  // 절 안정 식별자(서버 발급) - 편집기는 받은 id를 그대로 돌려보내야 목차 편집이
  // 절 정체성(계획·리허설 캐시·본문 행)을 보존한다. zod는 미지 키를 버리므로
  // 이 필드가 스키마에 없으면 id가 왕복에서 소실돼 전 절이 재발급된다.
  id: z.string().optional(),
  title: z.string(),
  direction: z.string(),
  key_points: z.array(z.string()),
  // 분석 에이전트 name 참조 - 배정된 관점을 모두 반영한다(분량 목표는 최댓값)
  // catch([]): 프리셋 와이어(agents)를 변환 없이 주입한 config가 실존했다(2026-08-21
  // v6 하네스 사고) - required면 파싱 실패가 config.catch(DEFAULT)로 번져 모델
  // 라벨까지 통째로 둔갑한다. builds_on catch와 같은 규약.
  analysts: z.array(z.string()).catch([]),
  // 의존 계약 - 저작·표시는 번호("4.1"|"4.1(지표)"|"4.*"), 서버 저장은 id 토큰
  // ("s:<uuid>"|"c:<uuid>"). 편집기 로드 시 토큰을 현재 번호로 표시 변환한다.
  // catch([]): 이 필드 이전에 만든 프로젝트의 config.outline에는 이 키가 없다 -
  // required로 두면 파싱 실패가 ProjectSchema의 config.catch(DEFAULT)로 번져
  // **기존 프로젝트의 설정 화면이 통째로 기본값으로 둔갑**한다(조용한 열화).
  builds_on: z.array(z.string()).catch([]),
  // 특허 검색어(KIPRIS 자유검색) - 특허 관점이 배정된 절에서만 의미가 있다.
  // catch(""): 이 필드 이전 프로젝트의 config.outline에는 키가 없다. required면
  // 파싱 실패가 config.catch(DEFAULT)로 번져 설정 화면이 통째로 기본값이 된다
  // (builds_on catch와 같은 규약).
  patent_keyword: z.string().catch(""),
  // 해외특허 조회 관청(US·EP·JP·CN 중 고른 것). 빈 배열은 '해외 안 함'이고, 키가 없는
  // 옛 프로젝트는 기본 4개국 - 서버 로더(section_plan.load_section_plan)와 같은 규칙.
  // 영문 검색식 칸은 없다 - 사람은 국문만 적고 서버가 번역한다(2026-09-14).
  patent_countries: z.array(z.string()).catch([...DEFAULT_PATENT_COUNTRIES]),
});
export type OutlineSection = z.infer<typeof OutlineSectionSchema>;

export const OutlineChapterSchema = z.object({
  id: z.string().optional(),
  title: z.string(),
  sections: z.array(OutlineSectionSchema),
});
export type OutlineChapter = z.infer<typeof OutlineChapterSchema>;

export const OutlineSchema = z.object({
  chapters: z.array(OutlineChapterSchema),
});
export type Outline = z.infer<typeof OutlineSchema>;

// 기능 토글(enable_*)·자료 선택(sources)·알림(notification_channels)은 폼에서 제거됨
// (2026-08-04): 백엔드가 읽지 않는 장식 스위치였다. 출처 태깅·약어집은 파이프라인
// 기본 동작, 웹 검색은 항상 실행, 라이브러리·업로드는 자료 검토 단계의 행위로 붙는다.
// zod 객체는 미지 키를 버리므로 옛 프로젝트 config에 남은 키들은 무해하다.
export const ProjectConfigSchema = z.object({
  // 백엔드 계약: 프리셋은 카탈로그 id/name 문자열 또는 null(자유 주제).
  // catch(null): API로 만든 프로젝트 config에 이 키가 없을 수 있다 - required면
  // 파싱 실패가 config.catch(DEFAULT)로 번져 화면 전체가 기본값으로 둔갑한다
  // (2026-08-20 실사고: premium 런이 "표준"으로 표시). builds_on catch와 같은 규약.
  preset: z.string().nullable().catch(null),
  // 생성 화면에서 직접 확정한 목차 - 백엔드 필수(OUTLINE_REQUIRED), 편집 중엔 미완성일 수 있어 optional.
  // catch(undefined): 목차 파싱 실패는 "목차 미구성" 표시로 국소화한다 - required
  // 실패 하나가 config.catch(DEFAULT)로 번지면 모델·깊이까지 전부 둔갑한다(2026-08-21).
  outline: OutlineSchema.optional().catch(undefined),
  // 품질 모드 - 역할별로 모델이 갈린다(백엔드 stages._models_for):
  //   economy  = 수집·검증 Haiku 5.5 + 본문 GPT-5.4-mini
  //   standard = 전역 설정 모델(기본 Sonnet 5.5)
  //   premium  = 수집 Haiku 5.5·검증 Sonnet 5.5 + 본문·파트 계획 Opus 5.5(그 외 모드는 계획만 Sonnet 5.5).
  model_mode: z.enum(["economy", "standard", "premium"]),
  // 실행 시점 역할별 모델 스냅샷(research/write 등) - 러너가 런 시작 때 기록.
  // 모드 라벨은 코드 매핑이 바뀌면 과거 프로젝트 표시도 따라 바뀌므로, 이 값이
  // 있으면 라벨을 여기서 만든다. optional: 스냅샷 도입 전 프로젝트 호환.
  models: z.record(z.string(), z.string()).optional(),
  // 이 보고서에 적용할 개인 작성 규칙 id 목록(백엔드 stages._selected_rule_ids 소비).
  // optional: 이 필드 도입 전 config가 catch로 통째 초기화되지 않게 한다.
  rules: z.array(z.string()).optional(),
  // 자료 검색 범위 - 국내/해외 체크박스(국내만=domestic, 해외만=global, 둘 다=all).
  // balanced는 체크박스 개편(2026-08-13) 전 값 - 읽기 호환용, 저장 시 all로 바뀐다.
  search_scope: z.enum(["domestic", "balanced", "global", "all"]).optional(),
  // HyDE 검색 확장 - 백엔드 stages._hyde_enabled_for 소비(없으면 전역 기본 off).
  // optional: 이 필드 도입 전 프로젝트 config가 catch로 통째 초기화되지 않게 한다.
  hyde_enabled: z.boolean().optional(),
  // 완료 알림 채널 - 발송 기능은 준비 중이지만 선택은 저장해 둔다(구현 시 소급 적용).
  notification_channels: z.array(z.enum(["email", "naver_works"])).optional(),
  // 분석 배정은 목차 설계로 일원화 - 레거시(항상 빈 값), 기존 config 호환용.
  // 아래 셋도 catch: preset과 같은 이유 - API로 만든 config에 키가 빠질 수 있고,
  // required 하나가 실패하면 config.catch(DEFAULT)로 화면 전체가 둔갑한다(2026-08-20).
  enabled_analyzers: z.array(AnalyzerSchema).catch([]),
  depth_mode: DepthModeSchema.catch("full_report"),
  output_formats: z.array(z.enum(["hwpx", "markdown"])).catch(["hwpx"]),
});
export type ProjectConfig = z.infer<typeof ProjectConfigSchema>;

// 백엔드 config는 dict[str, Any] - 빈/부분 config가 와도 UI가 죽지 않게 기본값으로 흡수한다.
export const DEFAULT_PROJECT_CONFIG: ProjectConfig = {
  preset: null,
  model_mode: "standard",
  search_scope: "domestic",
  rules: [],
  hyde_enabled: false,
  notification_channels: [],
  enabled_analyzers: [],
  depth_mode: "full_report",
  output_formats: ["hwpx"],
};

// 백엔드 ProjectRead(schemas/project.py)와 1:1 - progress만 프론트 전용 초과 필드(optional).
export const ProjectSchema = z.object({
  id: z.string(),
  title: z.string(),
  topic: z.string(),
  preset: z.string().nullable(),
  // 개인 프리셋(u:<uuid>)의 표시 이름 - 서버가 해석. 없으면 배지는 "개인 프리셋" 폴백.
  preset_name: z.string().nullish().catch(null),
  config: ProjectConfigSchema.catch(DEFAULT_PROJECT_CONFIG),
  status: ProjectStatusSchema,
  depth_mode: DepthModeSchema,
  owner_id: z.string(),
  // 표시용 소유자 이름(owner eager-load 시에만 채워짐) - 없으면 owner_id로 폴백
  owner_name: z.string().nullish(),
  /** 저장된 본문 총 글자 수 - 상세 조회에서만 온다(목록엔 없다) */
  total_chars: z.number().int().nullish(),
  created_at: z.string(),
  updated_at: z.string(),
  /** 납품 확정 선언 시각 - completed여도 null이면 "검토 중"(완성 선언 분리, 0045) */
  finalized_at: z.string().nullish(),
  progress: z.number().min(0).max(100).optional(),
});
export type Project = z.infer<typeof ProjectSchema>;

// 실백엔드 GET /projects - 페이지네이션 봉투 없이 배열을 반환한다(limit/offset 쿼리).
export const ProjectListSchema = z.array(ProjectSchema);

export const ProjectSortSchema = z.enum(["created_desc", "title_asc"]);
export type ProjectSort = z.infer<typeof ProjectSortSchema>;

export const SourceKindSchema = z.enum([
  "gov",
  "academic",
  "media",
  "library",
  "upload",
  "web_search",
  // 특허 커넥터의 KIPRIS API 집계(백엔드 0053). 백엔드 VALID_SOURCE_KINDS의 거울이다.
  "patent",
]);
export type SourceKind = z.infer<typeof SourceKindSchema>;

/** 자료 역할(백엔드 core/source_roles) - 1차 자료 / 이전 판 보고서 / 검토 의견서 */
export const SourceRoleSchema = z.enum(["primary", "prior_draft", "review_memo"]);
export type SourceRole = z.infer<typeof SourceRoleSchema>;
export const SOURCE_ROLE_LABELS: Record<SourceRole, string> = {
  primary: "1차 자료",
  prior_draft: "이전 판 보고서",
  review_memo: "검토 의견서",
};

export const SourceSchema = z.object({
  id: z.string(),
  project_id: z.string(),
  title: z.string(),
  source: z.string(),
  source_kind: SourceKindSchema,
  url: z.string().optional(),
  published_at: z.string().optional(),
  pages: z.number().int().nonnegative().optional(),
  reliability: z.number().min(0).max(1),
  summary: z.string(),
  is_included: z.boolean().nullable(),
  quotes: z.array(z.string()).optional(),
  preview: z.string().optional(),
  /** 이 출처가 매칭된 목차 절 제목들(수집 LLM 판정) - 검토 화면 '관련 목차' 표시용 */
  matched_sections: z.array(z.string()).optional(),
  library_file_id: z.string().optional(),
  /** 색인이 뒤에서 도는 중(업로드 직후) - 목록 폴링·'색인 중' 배지의 근거 */
  indexing: z.boolean().optional(),
  index_deferred: z.boolean().optional(),
  index_error: z.string().optional(),
  /** 파일 자료의 실물 신호(용량·쪽수·조각 수). 조각 0이면 파일은 올라갔는데 본문을
   * 못 뽑은 것이다 - 목록이 파일명만 보여주던 시절엔 정상과 구분이 안 됐다. */
  size_bytes: z.number().int().optional(),
  page_count: z.number().int().optional(),
  n_chunks: z.number().int().optional(),
  /** 본문이 회수됐는가(웹은 정리 후 분량, 파일은 조각 유무). 본문은 있는데 n_chunks가 0이면
   * '색인 안 됨' - 작성기가 본 적 없는 자료다(2026-09-16 전수 조사 35건). */
  has_content: z.boolean().optional(),
  /** 자료 역할 - 이전 판 보고서는 비중 캡·라벨, 검토 의견서는 근거가 아니라 지시로만 쓰인다 */
  role: SourceRoleSchema.optional(),
  role_auto: z.boolean().optional(),
});
export type Source = z.infer<typeof SourceSchema>;

export const SourceListResponseSchema = z.object({
  items: z.array(SourceSchema),
  total: z.number().int().nonnegative(),
});
export type SourceListResponse = z.infer<typeof SourceListResponseSchema>;

// Contradiction* 스키마는 모순 사전 검증 페이지(reconcile)와 함께 제거됨(2026-08-04)
// - 백엔드 실체가 없던 mock 계약이었다. 문서 횡단 검증은 PM 검증(verify)이 담당.

export const SectionStatusSchema = z.enum(["pending", "writing", "completed", "failed"]);
export type SectionStatus = z.infer<typeof SectionStatusSchema>;

export const SectionNodeSchema = z.object({
  id: z.string(),
  title: z.string(),
  level: z.number().int().min(1).max(4),
  status: SectionStatusSchema,
  parent_id: z.string(),
  /** 작성 시 근거가 부족해 분량 목표를 내린 절 - 본문 대신 여기로 알린다 */
  evidence_scarce: z.boolean().default(false),
});
export type SectionNode = z.infer<typeof SectionNodeSchema>;

export const ChapterNodeSchema = z.object({
  id: z.string(),
  title: z.string(),
  level: z.literal(1),
  status: SectionStatusSchema,
  children: z.array(SectionNodeSchema),
});
export type ChapterNode = z.infer<typeof ChapterNodeSchema>;

export const SectionTreeResponseSchema = z.object({
  tree: z.array(ChapterNodeSchema),
});
export type SectionTreeResponse = z.infer<typeof SectionTreeResponseSchema>;

/** 본문 [N] 인용 번호 ↔ 원본 자료. 편집으로 번호가 어긋난 출처는 number=null. */
export const SectionCitationSchema = z.object({
  number: z.number().int().nullable(),
  title: z.string(),
  url: z.string().nullable(),
  source_id: z.string().nullable(),
  reliability: z.string().nullable(),
});
export type SectionCitation = z.infer<typeof SectionCitationSchema>;

/** 절이 쓸 수 있었던 근거의 양 - 작성 시점 기록(옛 절은 count=null) */
export const EvidenceInfoSchema = z.object({
  count: z.number().int().nonnegative().nullable().default(null),
  scarce: z.boolean().default(false),
  /** 분할 계획이 무너져 단일 호출로 쓴 절 - 짧고 인용이 얇다(재작성 권장 신호) */
  plan_failed: z.boolean().default(false),
  /** 배정 에이전트의 필수 산출물 중 보강 뒤에도 본문에 없는 것 - 핵심 포인트 명시·재작성 근거 */
  outputs_missing: z.array(z.string()).default([]),
});

/** 작성 뒤 결정층이 이 절에 한 일 - 지운 것은 실물까지 보여 준다(조용한 삭제 금지) */
export const ProcessingInfoSchema = z.object({
  /** 앞 절 전문을 받아 순차로 쓴 절(누적 문맥) */
  cumulative: z.boolean().default(false),
  /** 전문으로 실린 앞 절 수(누적 문맥이 아니면 null) */
  stacked: z.number().int().nonnegative().nullable().default(null),
  /** 창 예산 때문에 전문 대신 요지만 실린 앞 절 라벨 */
  folded: z.array(z.string()).default([]),
  /** 본문에서 지운 회피 메모 실물 */
  memo_scrubbed: z.array(z.string()).default([]),
  /** 앞 절과 겹쳐 걷어낸 문장 */
  cross_dedup_removed: z.array(z.string()).default([]),
  /** 지시어가 끊겨 되살린 문장 */
  antecedent_restored: z.array(z.string()).default([]),
  /** 앞 절 표와 같아 참조로 접은 표 */
  table_dedup_removed: z.array(z.string()).default([]),
  /** 다듬은 접속사 수(이중 접속·표 셀 선두) */
  conjunctions_tidied: z.number().int().nonnegative().default(0),
  /** 걷어낸 파트 번호 잔재 수(### 헤딩·유령 소절 참조) */
  part_artifacts_scrubbed: z.number().int().nonnegative().default(0),
  /** 교정층이 옮기거나 지운 출처 표기 수 */
  citation_repairs: z.number().int().nonnegative().default(0),
});
export type ProcessingInfo = z.infer<typeof ProcessingInfoSchema>;

/** 이 절에 들어갈 그림 자리표시자 - 조립 단계 산물이라 본문에는 없다 */
export const FigurePlaceholderSchema = z.object({
  caption: z.string(),
  description: z.string(),
  /** 원본 그림을 찾아갈 자료 - "제목 (URL)" 꼴 */
  source_hints: z.array(z.string()).default([]),
});
export type FigurePlaceholder = z.infer<typeof FigurePlaceholderSchema>;

export const SectionContentResponseSchema = z.object({
  id: z.string(),
  title: z.string(),
  content: z.string(),
  source_ids: z.array(z.string()),
  qa_status: z.enum(["passed", "failed", "pending"]),
  level: z.number().int().min(1).max(4),
  citations: z.array(SectionCitationSchema).default([]),
  /** 근거 부족으로 분량 목표를 내린 절인지 - 본문에는 쓰지 않고 화면에서만 표시 */
  evidence: EvidenceInfoSchema.default({
    count: null,
    scarce: false,
    plan_failed: false,
    outputs_missing: [],
  }),
  /** 작성 뒤 결정층 처리 내역 - 옛 절은 기록이 없어 전부 빈 값 */
  processing: ProcessingInfoSchema.default({
    cumulative: false,
    stacked: null,
    folded: [],
    memo_scrubbed: [],
    cross_dedup_removed: [],
    antecedent_restored: [],
    table_dedup_removed: [],
    conjunctions_tidied: 0,
    part_artifacts_scrubbed: 0,
    citation_repairs: 0,
  }),
  /** 한글 산출물에 들어갈 그림 자리 - 화면에서도 알려 원본을 미리 찾아보게 한다 */
  figures: z.array(FigurePlaceholderSchema).default([]),
  /** 잠근 절 - AI 재작성(절·블록·묶음)이 막힌다. 사람의 직접 편집은 그대로 */
  locked: z.boolean().default(false),
  /** 자료를 빼면서 근거 표기를 잃은 문단들 - 그 블록만 고치면 되므로 값이 십수 배 싸다 */
  evidence_lost: z
    .array(z.object({ text: z.string(), n_markers: z.number().int().default(0) }))
    .default([]),
});
export type SectionContentResponse = z.infer<typeof SectionContentResponseSchema>;

/** 본문 [n]이 가리킨 근거 조각 - 모델이 프롬프트로 받은 원문 그대로 */
export const EvidenceChunkSchema = z.object({
  number: z.number().int().nullable().default(null),
  chunk_id: z.string(),
  content: z.string(),
  cited: z.boolean().default(true),
  source_id: z.string().nullable().default(null),
  source_title: z.string().nullable().default(null),
  url: z.string().nullable().default(null),
  reliability: z.string().nullable().default(null),
  header_path: z.array(z.string()).default([]),
  chunk_index: z.number().int().nullable().default(null),
  /** PDF 원본에서의 시작 페이지(1-기반) - PDF 외 자료는 null */
  page: z.number().int().nullable().default(null),
});
export type EvidenceChunk = z.infer<typeof EvidenceChunkSchema>;

/** 본문 수치 하나가 근거 원문에서 발견된 자리 - 청크 문자 오프셋으로 점프한다 */
export const GroundedNumberSchema = z.object({
  token: z.string(),
  chunk_id: z.string(),
  start: z.number().int(),
  end: z.number().int(),
  text: z.string().default(""),
});
export type GroundedNumber = z.infer<typeof GroundedNumberSchema>;

/** 본문 문장 하나 ↔ 그 문장이 나온 원문 대목(청크 안의 줄) */
/** 확정 못 한 문장에 내놓는 후보 대목 - 기계는 좁히고 사람이 고른다. */
export const SpanCandidateSchema = z.object({
  chunk_id: z.string(),
  start: z.number().int(),
  end: z.number().int(),
  text: z.string(),
  /** 어휘 겹침(한글 대 한글) */
  score: z.number().default(0),
  /** 다국어 임베딩 코사인(교차언어) - 어휘가 0점인 구간의 유일한 순위 */
  dense_score: z.number().nullable().default(null),
});
export type SpanCandidate = z.infer<typeof SpanCandidateSchema>;

export const ClaimAlignmentSchema = z.object({
  claim: z.string(),
  numbers: z.array(z.number().int()).default([]),
  /** aligned=대목 특정, weak=겹침 약함(추정), unmatched=근거에서 못 찾음,
      uncited=표기 없음, crosslingual=근거가 외국어라 겹침으로는 판정 불가 */
  status: z.enum(["aligned", "weak", "unmatched", "uncited", "crosslingual"]),
  chunk_id: z.string().nullable().default(null),
  span_start: z.number().int().nullable().default(null),
  span_end: z.number().int().nullable().default(null),
  span_text: z.string().nullable().default(null),
  score: z.number().default(0),
  ungrounded: z.array(z.string()).default([]),
  /** 무근거 수치 중 절의 다른 근거에는 있는 것 - "출처 n에 있음" 오귀속 교정 제안 */
  relocations: z
    .array(z.object({ token: z.string(), number: z.number().int(), chunk_id: z.string() }))
    .default([]),
  /** 연도 명시 수치의 주입 의심 - located_title 있으면 시점 불일치, null이면 소재 불명 */
  injections: z
    .array(z.object({ token: z.string(), located_title: z.string().nullable().default(null) }))
    .default([]),
  /** 절이 인용하지 않은 자료에서 발견된 무근거 수치 - 제목·원문 위치로 사람이 판단 */
  elsewhere: z
    .array(
      z.object({
        token: z.string(),
        source_id: z.string(),
        source_title: z.string(),
        chunk_id: z.string(),
        start: z.number().int(),
        end: z.number().int(),
      }),
    )
    .default([]),
  grounded: z.array(GroundedNumberSchema).default([]),
  candidates: z.array(SpanCandidateSchema).default([]),
});
export type ClaimAlignment = z.infer<typeof ClaimAlignmentSchema>;

/** 절 하나의 근거 추적 - 인용된 근거, 실렸는데 안 쓰인 근거, 근거 표기 없는 주장 */
export const SectionEvidenceSchema = z.object({
  section_id: z.string(),
  items: z.array(EvidenceChunkSchema).default([]),
  claims: z.array(ClaimAlignmentSchema).default([]),
  aligned_count: z.number().int().nonnegative().default(0),
  weak_count: z.number().int().nonnegative().default(0),
  unmatched_count: z.number().int().nonnegative().default(0),
  pool_size: z.number().int().nonnegative().default(0),
  cited_count: z.number().int().nonnegative().default(0),
  unused_count: z.number().int().nonnegative().default(0),
  uncited_count: z.number().int().nonnegative().default(0),
  uncited_samples: z.array(z.string()).default([]),
  /** 주장 단위로 안 잡혀 어떤 검사도 못 본 줄 - 명사 종결 + 수치 없는 개조식 줄이 대부분 */
  uncovered: z.array(z.string()).default([]),
  /** 본문 줄 회계 - 분모를 보여주려면 필요하다("86개 중 2개"의 86이 무엇인가) */
  body_lines: z.number().int().default(0),
  counted_lines: z.number().int().default(0),
  traceable: z.boolean().default(true),
});
export type SectionEvidence = z.infer<typeof SectionEvidenceSchema>;

/** 원문 뷰어의 문서 조각 - 색인 청크를 원문 순서 그대로 */
export const SourceChunkSchema = z.object({
  chunk_id: z.string(),
  content: z.string(),
  chunk_index: z.number().int().nullable().default(null),
  header_path: z.array(z.string()).default([]),
  /** PDF 원본에서의 시작 페이지(1-기반) - PDF 외 자료는 null */
  page: z.number().int().nullable().default(null),
});
export type SourceChunk = z.infer<typeof SourceChunkSchema>;

/** 자료 하나의 색인 본문 전체 - 근거 패널의 '원문에서 위치 보기'가 읽는다 */
export const SourceDocumentSchema = z.object({
  source_id: z.string(),
  title: z.string().nullable().default(null),
  url: z.string().nullable().default(null),
  source_type: z.string().default(""),
  chunks: z.array(SourceChunkSchema).default([]),
});
export type SourceDocument = z.infer<typeof SourceDocumentSchema>;

export const LibraryFileMetaSchema = z.object({
  size_bytes: z.number().int().nonnegative(),
  registered_at: z.string(),
  registered_by: z.string(),
  source_kind: SourceKindSchema,
  page_count: z.number().int().nonnegative().optional(),
  visible_to_roles: z.array(UserRoleSchema),
  project_id: z.string().optional(),
});
export type LibraryFileMeta = z.infer<typeof LibraryFileMetaSchema>;

// 업로드·폴더생성 대상 컨텍스트. parent_id=null은 최상위(개인/회사 공유 루트 바로 아래).
// writable이 없으면 쓰기 불가(가상 컨테이너: 프로젝트/프롬프트 등).
export const WritableTargetSchema = z.object({
  parent_id: z.string().nullish(),
  scope: z.enum(["personal", "company"]),
});
export type WritableTarget = z.infer<typeof WritableTargetSchema>;

// 프롬프트 파일 노드 마커 - 있으면 상세 패널이 프롬프트 에디터/뷰어를 연다.
export const PromptRefSchema = z.object({
  // shared = 남이 공개한 개인 자산. 읽기 전용이되 '내 것으로 가져오기'가 된다.
  scope: z.enum(["personal", "system", "shared"]),
  kind: z.enum(["agent", "rule", "preset"]),
  ref: z.string(),
  editable: z.boolean(),
  owner_name: z.string().nullish(),
  importable: z.boolean().default(false),
});
export type PromptRef = z.infer<typeof PromptRefSchema>;

// virtual: 합성 노드(개인 루트·프로젝트·완성본·소스 등) - 삭제/권한변경 불가.
// download_url: 가상 파일의 다운로드 경로(API base 상대경로 또는 절대 URL). 실파일은 없음.
export type LibraryNode =
  | {
      id: string;
      name: string;
      type: "folder";
      children: LibraryNode[];
      virtual?: boolean;
      writable?: WritableTarget | null;
      // 폴더의 등록자(소유자) - 파일은 file_meta.registered_by, 폴더는 이 필드.
      owner_name?: string | null;
    }
  | {
      id: string;
      name: string;
      type: "file";
      file_meta: LibraryFileMeta;
      virtual?: boolean;
      download_url?: string | null;
      // 수집 본문 인라인 뷰어 경로(AI 수집 자료 전용). 있으면 클릭 시 원문을 라이브러리 안에서 표시.
      content_url?: string | null;
      prompt?: PromptRef | null;
    };

export const LibraryNodeSchema: z.ZodType<LibraryNode> = z.lazy(() =>
  z.union([
    z.object({
      id: z.string(),
      name: z.string(),
      type: z.literal("folder"),
      children: z.array(LibraryNodeSchema),
      virtual: z.boolean().optional(),
      writable: WritableTargetSchema.nullish(),
      owner_name: z.string().nullish(),
    }),
    z.object({
      id: z.string(),
      name: z.string(),
      type: z.literal("file"),
      file_meta: LibraryFileMetaSchema,
      virtual: z.boolean().optional(),
      download_url: z.string().nullish(),
      content_url: z.string().nullish(),
      prompt: PromptRefSchema.nullish(),
    }),
  ]),
);

export const LibraryTreeResponseSchema = z.object({
  tree: z.array(LibraryNodeSchema),
});
export type LibraryTreeResponse = z.infer<typeof LibraryTreeResponseSchema>;

// AI 수집 자료의 수집 원문(라이브러리 인라인 뷰어용). 백엔드 SourceContentResponse와 1:1.
export const SourceContentSchema = z.object({
  title: z.string().nullish(),
  url: z.string().nullish(),
  reliability: z.string().nullish(),
  content_md: z.string(),
  char_count: z.number().int().nonnegative(),
  byte_count: z.number().int().nonnegative(),
});
export type SourceContent = z.infer<typeof SourceContentSchema>;

export const LoginInputSchema = z.object({
  login_id: z.string().min(1, "이메일 또는 아이디를 입력하세요"),
  password: z.string().min(8, "비밀번호는 8자 이상이어야 합니다"),
});
export type LoginInput = z.infer<typeof LoginInputSchema>;

export const LoginResponseSchema = z.object({
  user: UserSchema,
});
export type LoginResponse = z.infer<typeof LoginResponseSchema>;

export const MeResponseSchema = UserSchema;
export type MeResponse = z.infer<typeof MeResponseSchema>;

// 마이페이지 - 내 토큰 사용량 (cost_usd 는 백엔드가 Decimal→문자열로 줄 수 있어 coerce)
export const TokenUsageDailyPointSchema = z.object({
  date: z.string(),
  input_tokens: z.number().int().nonnegative(),
  output_tokens: z.number().int().nonnegative(),
  cost_usd: z.coerce.number().nonnegative(),
});
export type TokenUsageDailyPoint = z.infer<typeof TokenUsageDailyPointSchema>;

export const TokenUsageByModelSchema = z.object({
  model: z.string(),
  input_tokens: z.number().int().nonnegative(),
  output_tokens: z.number().int().nonnegative(),
  cost_usd: z.coerce.number().nonnegative(),
  request_count: z.number().int().nonnegative(),
});
export type TokenUsageByModel = z.infer<typeof TokenUsageByModelSchema>;

export const MyTokenUsageSchema = z.object({
  period_start: z.string(),
  period_end: z.string(),
  total_input_tokens: z.number().int().nonnegative(),
  total_output_tokens: z.number().int().nonnegative(),
  total_cost_usd: z.coerce.number().nonnegative(),
  request_count: z.number().int().nonnegative(),
  /** 실제로 집행되는 한도는 비용(달러)이다 - 토큰 수로 막지 않는다 */
  cost_limit_usd: z.coerce.number().nonnegative().nullable().default(null),
  daily: z.array(TokenUsageDailyPointSchema),
  by_model: z.array(TokenUsageByModelSchema),
});
export type MyTokenUsage = z.infer<typeof MyTokenUsageSchema>;

// 마이페이지 - 비밀번호 변경
/** 비밀번호 규칙 - 백엔드 password_handler와 같은 값이어야 한다.
 * (프론트 8자 / 백엔드 12자로 어긋나 있어 통과시켜 놓고 서버가 거절했다) */
export const PASSWORD_RULES: { label: string; test: (v: string) => boolean }[] = [
  { label: "12자 이상", test: (v) => v.length >= 12 },
  { label: "대문자", test: (v) => /[A-Z]/.test(v) },
  { label: "소문자", test: (v) => /[a-z]/.test(v) },
  { label: "숫자", test: (v) => /[0-9]/.test(v) },
  { label: "특수문자(!@#$%^&* 등)", test: (v) => /[!@#$%^&*(),.?":{}|<>]/.test(v) },
];

export const ChangePasswordInputSchema = z
  .object({
    current_password: z.string().min(1, "현재 비밀번호를 입력하세요"),
    new_password: z.string().superRefine((v, ctx) => {
      // 첫 위반만 알리면 고칠 때마다 다음 규칙이 튀어나온다 - 한 번에 다 말한다.
      const missing = PASSWORD_RULES.filter((r) => !r.test(v)).map((r) => r.label);
      if (missing.length > 0) {
        ctx.addIssue({ code: "custom", message: `부족한 항목: ${missing.join(", ")}` });
      }
    }),
    confirm_password: z.string().min(1, "새 비밀번호를 한 번 더 입력하세요"),
  })
  .refine((v) => v.new_password === v.confirm_password, {
    message: "새 비밀번호가 일치하지 않습니다",
    path: ["confirm_password"],
  })
  .refine((v) => v.new_password !== v.current_password, {
    message: "현재 비밀번호와 다른 비밀번호를 사용하세요",
    path: ["new_password"],
  });
export type ChangePasswordInput = z.infer<typeof ChangePasswordInputSchema>;
