import { useQuery } from "@tanstack/react-query";
import { z } from "zod";
import { apiClient } from "@/api/client";

/** 변경의 성격 - src/changelog/loader.py EntryType의 거울. */
export const ChangeTypeSchema = z.enum(["feat", "improve", "fix", "quality", "change", "remove"]);
export type ChangeType = z.infer<typeof ChangeTypeSchema>;

export const ChangeEntrySchema = z.object({
  type: ChangeTypeSchema,
  areas: z.array(z.string()).default([]),
  title: z.string(),
  /** 마크다운 - 접었다 펴는 상세 */
  body: z.string().nullish(),
  /** 앱 안 고정 경로. 서버가 파라미터 경로를 막는다 */
  link: z.string().nullish(),
  /** 요청한 사람 - 있으면 '요청 반영' 배지 */
  credit: z.string().nullish(),
  refs: z.array(z.number()).default([]),
});
export type ChangeEntry = z.infer<typeof ChangeEntrySchema>;

export const ReleaseSchema = z.object({
  version: z.string(),
  date: z.string(),
  title: z.string(),
  highlight: z.boolean().default(false),
  entries: z.array(ChangeEntrySchema),
});
export type Release = z.infer<typeof ReleaseSchema>;

export const ChangelogSchema = z.object({
  releases: z.array(ReleaseSchema),
  /** 요청·문의 접수 창구(구글 시트). 서버 설정이 비면 null - 링크를 숨긴다 */
  request_sheet_url: z.string().nullish(),
});
export type Changelog = z.infer<typeof ChangelogSchema>;

export const changelogKeys = {
  all: ["changelog"] as const,
};

/** 배포마다만 바뀌는 정적 자산이라 길게 물고 있는다(사이드바 배지도 이 캐시를 쓴다). */
export function useChangelog() {
  return useQuery({
    queryKey: changelogKeys.all,
    queryFn: async () => {
      const data = await apiClient.get<unknown>("changelog");
      return ChangelogSchema.parse(data);
    },
    staleTime: 10 * 60_000,
  });
}

/** 버전 대소 비교 - 2026.09.05 < 2026.09.05.2 < 2026.09.10.
 *
 * 문자열 비교로도 대개 맞지만 같은 날 10번째 배포에서 어긋난다("10" < "2").
 * 칸별 숫자로 본다.
 */
export function compareVersions(a: string, b: string): number {
  const pa = a.split(".");
  const pb = b.split(".");
  for (let i = 0; i < 4; i += 1) {
    const x = Number(pa[i] ?? 1);
    const y = Number(pb[i] ?? 1);
    if (x !== y) return x - y;
  }
  return 0;
}
