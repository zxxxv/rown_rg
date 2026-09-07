import { useCallback, useSyncExternalStore } from "react";
import { compareVersions, type Release, useChangelog } from "@/api/changelog";
import { useAuth } from "@/hooks/useAuth";

// 마지막으로 본 버전은 사람마다 다르다 - 공용 PC에서 남의 '읽음'을 물려받지 않게
// 키에 계정을 넣는다. 서버에 두면 기기를 바꿔도 유지되지만 그건 컬럼이 필요해서
// 나중 일이고, 못 읽어도(사생활 모드) 배지가 안 꺼질 뿐 화면은 멀쩡하다.
const PREFIX = "rown.updates.seen.";
// 안내를 띄운 버전은 따로 적는다 - 안내를 닫았다고 배지까지 끄면, 한 번 닫은
// 사람은 소식 화면을 영영 안 열게 된다(닫기는 '봤다'가 아니라 '나중에'다).
const PROMPTED_PREFIX = "rown.updates.prompted.";

const listeners = new Set<() => void>();

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
}

function readSeen(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeSeen(key: string, version: string): void {
  try {
    localStorage.setItem(key, version);
  } catch {
    // 저장을 못 해도 흐름은 그대로 - 다음에 또 안 읽음으로 뜬다.
  }
  // 사이드바 배지와 페이지가 같은 값을 본다 - 한쪽만 갱신되면 "읽었는데 배지가 남는다".
  for (const l of listeners) l();
}

export interface UnreadReleases {
  unreadCount: number;
  latestVersion: string | null;
  /** 아직 안내하지 않은 highlight 릴리스 - 없으면 null */
  highlightRelease: Release | null;
  /** 안내를 닫았다(배지는 그대로 둔다) */
  dismissHighlight: () => void;
  /** 요청 접수 시트 주소 - 서버 설정이 비면 null(사이드바 링크도 사라진다) */
  requestSheetUrl: string | null;
  /** 페이지를 실제로 열었을 때만 부른다 */
  markAllSeen: () => void;
}

export function useUnreadReleases(): UnreadReleases {
  const { user } = useAuth();
  const key = `${PREFIX}${user?.id ?? "anon"}`;
  const { data } = useChangelog();
  const releases = data?.releases ?? [];
  const seen = useSyncExternalStore(
    subscribe,
    () => readSeen(key),
    () => null,
  );

  const unreadCount =
    seen === null
      ? releases.length
      : releases.filter((r) => compareVersions(r.version, seen) > 0).length;

  const latestVersion = releases[0]?.version ?? null;

  const promptedKey = `${PROMPTED_PREFIX}${user?.id ?? "anon"}`;
  const prompted = useSyncExternalStore(
    subscribe,
    () => readSeen(promptedKey),
    () => null,
  );
  // 여러 배포가 밀려 있어도 안내는 가장 최근 것 하나만 - 창을 연달아 띄우지 않는다.
  const highlightRelease =
    releases.find(
      (r) =>
        r.highlight &&
        (seen === null || compareVersions(r.version, seen) > 0) &&
        (prompted === null || compareVersions(r.version, prompted) > 0),
    ) ?? null;

  const markAllSeen = useCallback(() => {
    if (latestVersion) writeSeen(key, latestVersion);
  }, [key, latestVersion]);

  const dismissHighlight = useCallback(() => {
    if (highlightRelease) writeSeen(promptedKey, highlightRelease.version);
  }, [promptedKey, highlightRelease]);

  return {
    unreadCount,
    latestVersion,
    highlightRelease,
    dismissHighlight,
    requestSheetUrl: data?.request_sheet_url ?? null,
    markAllSeen,
  };
}
