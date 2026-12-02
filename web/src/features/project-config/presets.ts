import type { Preset, ProjectConfig } from "@/api/types";

export const PRESET_LABEL: Record<Preset, string> = {
  preliminary_feasibility: "예비타당성조사",
  business_review: "사업타당성검토",
  policy_research: "정책연구",
  blank: "빈 양식",
};

/** 자유 주제(null)·백엔드 카탈로그 id(한국어)·레거시 키 모두를 표시용 라벨로 변환한다. */
export function presetLabel(preset: string | null | undefined, presetName?: string | null): string {
  if (!preset || preset === "blank") return "자유 주제";
  // 개인 프리셋 키(u:<uuid>)는 서버가 해석한 이름(preset_name)으로만 보여준다.
  // 원시 키를 그대로 내면 카드 배지가 uuid로 도배된다(2026-09-02 실측).
  if (preset.startsWith("u:")) return presetName || "개인 프리셋";
  if (preset in PRESET_LABEL) return PRESET_LABEL[preset as Preset];
  return preset; // 백엔드 카탈로그 id/name은 한국어 그 자체가 라벨
}

/** 백엔드 카탈로그 프리셋 id → 로컬 기본 옵션 매핑(없으면 보수적 기본값). */
const CATALOG_DEFAULT_KEY: Record<string, Preset> = {
  예비타당성조사: "preliminary_feasibility",
  설치운영계획보고서: "preliminary_feasibility",
  특화단지기획보고서: "preliminary_feasibility",
  경영컨설팅보고서: "business_review",
  정책기획보고서: "policy_research",
  산업동향보고서: "policy_research",
  성과분석보고서: "policy_research",
  조사분석보고서: "policy_research",
};

/** 프리셋 선택 시 적용할 로컬 기본 config. preset 필드는 선택값 그대로 유지한다. */
export function defaultsForPreset(preset: string | null): ProjectConfig {
  if (preset === null) return { ...PRESET_DEFAULTS.blank, preset: null };
  const key =
    preset in PRESET_DEFAULTS
      ? (preset as Preset)
      : (CATALOG_DEFAULT_KEY[preset] ?? "preliminary_feasibility");
  return { ...PRESET_DEFAULTS[key], preset };
}

export const PRESET_DESCRIPTION: Record<Preset, string> = {
  preliminary_feasibility:
    "공공사업 예비타당성 보고서 양식. 비용편익·STEEP·리스크 분석 + 검증 도구 풀세트.",
  business_review: "민간·공공 사업타당성 검토 양식. SWOT·5 Forces·비용편익 위주.",
  policy_research: "정책 연구·동향 보고서 양식. STEEP·PESTLE 위주, 출처 추적 강조.",
  blank: "부가 기능을 모두 끈 빈 시작점. 직접 옵션 구성.",
};

// 기능 토글·자료 선택·알림은 폼에서 제거됨(2026-08-04) - 프리셋 차이는 깊이·모델만 남는다.
// 알림은 기본으로 켠다(2026-12-02) - 실행은 설계 검토·자료 검토에서 사람을 기다리며 멈추는데,
// 꺼져 있으면 그 사실을 알 길이 프로젝트 화면을 직접 여는 것뿐이라 이틀씩 멈춰 있었다.
// 발송 실패는 실행에 영향을 주지 않는다.
export const PRESET_DEFAULTS: Record<Preset, ProjectConfig> = {
  preliminary_feasibility: {
    preset: "preliminary_feasibility",
    // 분석 역량은 목차 설계의 섹션별 에이전트 배정으로 일원화 - analyzers는 레거시(항상 빈 값)
    enabled_analyzers: [],
    depth_mode: "full_report",
    model_mode: "premium",
    hyde_enabled: false,
    notification_channels: ["naver_works"],
    output_formats: ["hwpx"],
  },
  business_review: {
    preset: "business_review",
    enabled_analyzers: [],
    depth_mode: "full_report",
    model_mode: "premium",
    hyde_enabled: false,
    notification_channels: ["naver_works"],
    output_formats: ["hwpx"],
  },
  policy_research: {
    preset: "policy_research",
    enabled_analyzers: [],
    depth_mode: "full_report",
    model_mode: "premium",
    hyde_enabled: false,
    notification_channels: ["naver_works"],
    output_formats: ["hwpx"],
  },
  blank: {
    preset: "blank",
    enabled_analyzers: [],
    // 깊이 UI 제거(2026-08-07) - 신규 생성은 항상 full_report(분할 생성이 분량을 감당)
    depth_mode: "full_report",
    // 자유 주제도 고급이 기본이다 - 품질이 가장 좋은 쪽을 기본으로 두고, 값을 아끼려는
    // 사람이 내려서 고르게 한다(2026-08-27 결정). 예전 기본(절약)은 테스트 흔적이었다.
    model_mode: "premium",
    hyde_enabled: false,
    notification_channels: ["naver_works"],
    output_formats: ["hwpx"],
  },
};
