// 실행 중 세부 단계 문구를 사용자 말로 바꾼다.
//
// 서버는 내부 용어 그대로 보낸다("청킹·임베딩 5/17", "배경 요약 트리(RAPTOR)"). 개발 로그로는
// 정확하지만 보고서를 쓰는 사람에게는 뜻이 없어 "멈춘 건가?"로 읽혔다(2026-12-02 화면 조사).
// 서버 문구는 로그·테스트가 함께 쓰므로 그대로 두고 화면에서만 옮긴다. 모르는 문구는
// 원문 그대로 보여 준다 - 엉뚱하게 옮기는 것보다 낫다.

const EXACT: Record<string, string> = {
  청킹·임베딩·색인: "자료를 읽고 정리하는 중",
  "배경 요약 트리(RAPTOR)": "자료 전체를 요약해 정리하는 중",
  "설계 브리프 작성": "설계를 만드는 중",
  "AI 실행 계획": "절별 실행 계획을 세우는 중",
  "목차 설계": "목차를 정리하는 중",
  "정본 배정(자료-절 담당)": "절마다 쓸 자료를 나누는 중",
  "절 의존 그래프": "절을 쓸 순서를 정하는 중",
  "통합·교정·HWPX 변환": "한글 파일로 만드는 중",
  "PM 검증 리포트": "최종 점검 중",
  "중복 문단 압축": "겹치는 문단을 정리하는 중",
};

const PATTERNS: [RegExp, string][] = [
  [/^청킹·임베딩 (\d+\/\d+)(.*)$/, "자료 읽는 중 $1$2"],
  [/^파일 색인 (\d+\/\d+)(.*)$/, "올린 파일 읽는 중 $1$2"],
  [/^배경 요약 \d+층(.*)$/, "자료 전체를 요약해 정리하는 중$1"],
];

export function friendlyStepLabel(label: string): string {
  const exact = EXACT[label];
  if (exact) return exact;
  for (const [pattern, replacement] of PATTERNS) {
    if (pattern.test(label)) return label.replace(pattern, replacement).replace("클러스터", "묶음");
  }
  return label;
}
