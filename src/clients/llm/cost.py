from decimal import Decimal

from src.clients.llm.models import MODELS

# 모델별 1M 토큰당 USD 단가. 카탈로그(models.py)에서 파생 — 단가 미책정 모델은 제외된다.
PRICING: dict[str, dict[str, Decimal]] = {
    m.id: {
        "input": m.pricing.input,
        "output": m.pricing.output,
        "cached_input": m.pricing.cached_input,
    }
    for m in MODELS
    if m.pricing is not None
}

# 프롬프트 길이로 단가표가 갈리는 모델 — {id: (임계 토큰, 초과 시 단가)}.
LONG_CONTEXT_PRICING: dict[str, tuple[int, dict[str, Decimal]]] = {
    m.id: (
        m.pricing.long_context_threshold,
        {
            "input": m.pricing.long_context.input,
            "output": m.pricing.long_context.output,
            "cached_input": m.pricing.long_context.cached_input,
        },
    )
    for m in MODELS
    if m.pricing is not None
    and m.pricing.long_context is not None
    and m.pricing.long_context_threshold is not None
}

PER_MILLION = Decimal("1000000")
COST_QUANTUM = Decimal("0.000001")

# 캐시 쓰기 프리미엄 — Anthropic 5분 TTL 기준 입력 단가의 1.25배.
# 캐시 쓰기 토큰을 보고하는 provider는 현재 Anthropic뿐(타 어댑터는 0으로 옴).
CACHE_WRITE_MULTIPLIER = Decimal("1.25")


def _resolve_id(model: str) -> str | None:
    """단가 조회 — 정확 일치 우선, 없으면 접두사 매칭.

    provider API는 응답에 날짜 붙은 전체 ID를 돌려줄 수 있다(예: 요청은
    claude-haiku-4-5, 응답 model은 claude-haiku-4-5-20251001). 접두사 매칭이
    없으면 이런 호출이 전부 비용 0으로 기록된다(2026-07-22 스모크에서 실측).
    """
    if model in PRICING:
        return model
    candidates = [catalog_id for catalog_id in PRICING if model.startswith(catalog_id)]
    if not candidates:
        return None
    return max(candidates, key=len)


class CostCalculator:
    @staticmethod
    def calculate(
        model: str,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
        cache_write_input_tokens: int = 0,
    ) -> Decimal:
        """요청 **한 번**의 비용. 다중 턴 호출은 턴별로 불러 합산해야 단가표가 맞다."""
        catalog_id = _resolve_id(model)
        if catalog_id is None:
            raise ValueError(f"Unknown model: {model}")
        prices = PRICING[catalog_id]
        long_tier = LONG_CONTEXT_PRICING.get(catalog_id)
        if long_tier is not None:
            threshold, long_prices = long_tier
            prompt_tokens = input_tokens + cached_input_tokens + cache_write_input_tokens
            if prompt_tokens > threshold:
                prices = long_prices
        cost = (
            (Decimal(input_tokens) * prices["input"])
            + (Decimal(cached_input_tokens) * prices["cached_input"])
            + (Decimal(cache_write_input_tokens) * prices["input"] * CACHE_WRITE_MULTIPLIER)
            + (Decimal(output_tokens) * prices["output"])
        ) / PER_MILLION
        return cost.quantize(COST_QUANTUM)
