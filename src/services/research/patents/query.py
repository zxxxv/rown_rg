"""특허 검색 조건 — 국내·해외 조회가 공유하는 값 하나.

보고서에 **검색식으로 그대로 인쇄되는 값**이라 화면·자료·실행이 같은 객체를 본다.
"""

from __future__ import annotations

from dataclasses import dataclass

# 국제 비교의 표준 축. WO(PCT)는 국가가 아니라 국제출원이지만 글로벌 진입 의사를
# 보여 주는 지표라 함께 싣는다.
DEFAULT_COUNTRIES = ("US", "EP", "WO", "JP", "CN")


@dataclass(frozen=True)
class PatentQuery:
    """한 절(또는 한 검색어)의 특허 조회 조건.

    ``keyword``는 국내(KIPRIS 자유검색), ``keyword_en``은 해외 조회에 쓴다 — 해외
    DB는 한글 질의에 0건을 준다(2026-09-06 실측). 영문이 비면 해외 조회를 건너뛴다.
    """

    keyword: str
    keyword_en: str = ""
    countries: tuple[str, ...] = DEFAULT_COUNTRIES
    year_from: int = 2015
    year_to: int = 2026

    def describe(self) -> str:
        """사람이 읽는 검색식 한 줄 — 방법론 절에 그대로 싣는다.

        **기간은 국내에만 붙인다.** 해외 조회(freeSearch)에는 출원일 범위 파라미터가
        없어 전 기간이 잡히는데, 기간을 공통으로 적으면 두 표가 같은 창을 본 것처럼
        읽힌다(2026-09-07 발견). 검색식 줄이 실제와 다르면 독자가 국가별 비교와 국내
        추이를 같은 기준으로 놓고 해석하게 된다.
        """
        parts = [f"국내 자유검색 `{self.keyword}` (출원연도 {self.year_from}~{self.year_to})"]
        if self.keyword_en:
            parts.append(
                f"해외 자유검색 `{self.keyword_en}` ({', '.join(self.countries)}, 기간 제한 없음)"
            )
        return " / ".join(parts)
