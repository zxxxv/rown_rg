// 점검 정보 표시 여부 - 개발·품질 점검용 진단을 평소에는 숨긴다.
//
// 검토 화면에는 작성 과정의 내부 기록(자동 정리 내역, 검사 축 목록, 검사 제외 수 등)이
// 본문과 같은 무게로 보였다. 보고서를 쓰는 사람에게는 읽을 것이 아닌데 화면을 채워
// "어렵다"는 평의 한 원인이었다(2026-12-02 화면 조사). 지우지 않고 스위치 뒤로 옮긴다 -
// 품질을 추적하는 사람은 켜 두면 예전과 같은 화면을 본다. 선택은 브라우저에 남는다.
import { useSyncExternalStore } from "react";

const KEY = "rown.showDiagnostics";
const listeners = new Set<() => void>();

function read(): boolean {
  try {
    return window.localStorage.getItem(KEY) === "1";
  } catch {
    return false; // 저장소를 못 쓰는 환경 - 기본(숨김)으로 둔다
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

export function setShowDiagnostics(on: boolean): void {
  try {
    window.localStorage.setItem(KEY, on ? "1" : "0");
  } catch {
    // 저장 실패는 무시 - 이번 화면에서만 적용된다
  }
  for (const listener of listeners) listener();
}

/** 점검 정보를 보일지. 기본은 숨김이고 화면의 스위치로 바꾼다. */
export function useShowDiagnostics(): boolean {
  return useSyncExternalStore(subscribe, read, () => false);
}
