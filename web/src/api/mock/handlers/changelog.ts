import { HttpResponse, http } from "msw";
import { env } from "@/env";

function url(path: string): string {
  const base = env.VITE_API_BASE_URL.replace(/\/$/, "");
  return `${base}/${path.replace(/^\//, "")}`;
}

// 실계약 미러(GET /changelog) - src/api/routers/changelog.py ChangelogResponse와 1:1.
// 태그 6종·요청자 배지·요청 번호·화면 링크·상세 접기가 한 번에 보이는 최소 표본.
export const changelogHandlers = [
  http.get(url("changelog"), () => {
    return HttpResponse.json({
      data: {
        request_sheet_url: "https://docs.google.com/spreadsheets/d/mock-request-sheet/edit",
        releases: [
          {
            version: "2026.09.05",
            date: "2026-09-05",
            title: "서술 구성 통계 개편, 그래프 출처 번호와 표 숫자 검산",
            highlight: true,
            entries: [
              {
                type: "improve",
                areas: ["보고서 작성"],
                title: "서술 구성 통계를 한 번에 하나씩 크게 보도록 바꿨습니다",
                body: "파이 그래프 6개를 늘어놓던 화면을 걷어냈습니다. 장과 절을 드롭다운으로 고르면 그 절의 구성만 크게 보이고, 오른쪽에 칸별 문장 수·비율·막대를 함께 적습니다.",
                credit: "홍길동",
                refs: [7],
              },
              {
                type: "fix",
                areas: ["보고서 작성", "한글 출력"],
                title: "그래프 아래 출처 번호가 참고문헌과 어긋나던 문제를 고쳤습니다",
                body: "표를 그래프로 바꿀 때 물려받은 내부 번호가 최종 문서에 그대로 나갔습니다.",
                link: "/projects",
                refs: [],
              },
              {
                type: "quality",
                areas: ["보고서 작성"],
                title: "표의 숫자가 본문 주장과 어긋나면 검증 카드에 표시됩니다",
                body: "열 합계·합계 행·본문 총계 주장이 서로 맞는지 검산합니다.",
                refs: [],
              },
            ],
          },
          {
            version: "2026.09.02",
            date: "2026-09-02",
            title: "절끼리 겹칠 조짐을 미리 알림",
            highlight: false,
            entries: [
              {
                type: "change",
                areas: ["라이브러리"],
                title: "자료 폴더 기본 정렬이 최근 올린 순으로 바뀝니다",
                body: "이름순을 쓰던 분은 정렬 버튼에서 다시 고를 수 있습니다.",
                link: "/library",
                refs: [],
              },
              {
                type: "remove",
                areas: ["관리자"],
                title: "쓰이지 않던 시사점 요약 칸을 없앴습니다",
                refs: [],
              },
            ],
          },
        ],
      },
    });
  }),
];
