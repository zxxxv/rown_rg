"""특허 검색 조건 — 국내·해외 조회가 공유하는 값 하나.

보고서에 **검색식으로 그대로 인쇄되는 값**이라 화면·자료·실행이 같은 객체를 본다.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.core.types import DEFAULT_PATENT_COUNTRIES, PATENT_COUNTRY_LABELS

# 해외 조회 관청의 정본은 core/types(목차 편집기·수집·방법론이 같은 표를 본다).
# 여기 이름은 종전 호출부 호환용이다.
DEFAULT_COUNTRIES = DEFAULT_PATENT_COUNTRIES
COUNTRY_LABELS = PATENT_COUNTRY_LABELS


def country_label(code: str) -> str:
    """표·방법론에 찍는 관청 표기 — '미국(US)'. 모르는 코드는 코드 그대로."""
    name = COUNTRY_LABELS.get(code)
    return f"{name}({code})" if name else code


def countries_phrase(codes: tuple[str, ...] | list[str]) -> str:
    """'미국·유럽·일본·중국' — 데이터베이스 줄·브리프에 쓰는 짧은 나열."""
    return "·".join(COUNTRY_LABELS.get(c, c) for c in codes)


@dataclass(frozen=True)
class PatentQuery:
    """한 절(또는 한 검색어)의 특허 조회 조건.

    ``keyword``는 국내(KIPRIS 자유검색), ``keyword_en``은 해외 조회에 쓴다 — 해외
    DB는 한글 질의에 0건을 준다(2026-09-06 실측, 9/14 재확인). 영문이 비거나
    ``countries``가 비면 해외 조회를 건너뛴다.
    """

    keyword: str
    keyword_en: str = ""
    countries: tuple[str, ...] = DEFAULT_COUNTRIES
    year_from: int = 2015
    year_to: int = 2026

    @property
    def foreign_enabled(self) -> bool:
        return bool(self.keyword_en.strip() and self.countries)

    def describe(self) -> str:
        """사람이 읽는 검색식 한 줄 — 방법론 절에 그대로 싣는다.

        **기간은 국내에만 붙인다.** 해외 조회(freeSearch)에는 출원일 범위 파라미터가
        없어 전 기간이 잡히는데, 기간을 공통으로 적으면 두 표가 같은 창을 본 것처럼
        읽힌다(2026-09-07 발견). 검색식 줄이 실제와 다르면 독자가 국가별 비교와 국내
        추이를 같은 기준으로 놓고 해석하게 된다.
        """
        parts = [f"국내 자유검색 `{self.keyword}` (출원연도 {self.year_from}~{self.year_to})"]
        if self.foreign_enabled:
            parts.append(
                f"해외 자유검색 `{self.keyword_en}` "
                f"({countries_phrase(self.countries)}, 기간 제한 없음)"
            )
        return " / ".join(parts)
