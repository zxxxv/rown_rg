"""특허 커넥터 자격증명 확인 — KIPRIS 국내·해외에 최소 호출로 실연결 검증.

check_connections와 같은 성격이다: 키가 없으면 '미설정'으로만 표시하고 실호출을
건너뛴다(무의미한 401 회피). 국내와 해외는 **같은 키를 쓰지만 호출 규격이 다른 두
계열**이라 각각 확인해야 한다 — 국내는 `ServiceKey`, 해외는 `accessKey`이고 정상
응답의 `resultCode`도 서로 반대다(국내 "00" / 해외 빈 값).

콜 예산: 국내 1콜 + 해외 1콜.

사용: `python -m scripts.check_patent_keys`
"""

from __future__ import annotations

import asyncio

from src.core.config import settings
from src.services.research.patents.foreign import ForeignPatentClient
from src.services.research.patents.kipris import KiprisClient


def _mask(value: str) -> str:
    if not value:
        return "(미설정)"
    return f"{value[:4]}…{value[-4:]} ({len(value)}자)" if len(value) > 10 else "(짧음)"


async def check_domestic() -> None:
    print("\n[KIPRIS 국내] 특허·실용 서지")
    client = KiprisClient()
    if not client.available:
        print("  ✗ 사용 불가 — KIPRIS_SERVICE_KEY 미설정")
        return
    records = await client.sample_records("반도체", limit=1)
    if records:
        print(f"  ✓ 연결 OK — {records[0].title[:40]} / {records[0].applicant[:20]}")
    else:
        print("  ✗ 문헌 0건 — 아래를 순서대로 확인:")
        print("    1) 데이터 신청에서 '특허·실용 공개·등록공보'를 승인받았는가")
        print("    2) 키가 맞는가(로그에 patents.kipris.service_error가 찍혔는지)")
        print("    3) 월 호출 한도를 넘지 않았는가")


async def check_foreign() -> None:
    print("\n[KIPRIS 해외] 해외특허(US·EP·WO·JP·CN)")
    client = ForeignPatentClient()
    if not client.available:
        print("  ✗ 사용 불가 — KIPRIS_SERVICE_KEY 미설정")
        return
    stats = await client.country_stats("hydrogen reduction ironmaking", ("US",))
    us = stats.countries[0] if stats.countries else None
    if us and us.total:
        print(f"  ✓ 연결 OK — US 표본 질의 {us.total:,}건")
    else:
        print("  ✗ 0건 — 아래를 순서대로 확인:")
        print("    1) 데이터 신청에서 **해외특허**를 승인받았는가(국내와 별개 신청이다)")
        print("    2) 로그의 patents.foreign.service_error resultCode")
        print("       (30 = Invalid AccessKey — 키 자체 문제)")


async def main() -> None:
    print("특허 커넥터 자격증명 확인")
    print(f"커넥터 활성화: {settings.patent_connector_enabled}")
    print(f"서비스키: {_mask(settings.kipris_service_key)}")
    await check_domestic()
    await check_foreign()
    print("\n둘 다 ✗면 커넥터는 조용히 비활성이고 수집은 평소대로 진행됩니다.")


if __name__ == "__main__":
    asyncio.run(main())
