import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { TYPE_META } from "./tags";
import { useUnreadReleases } from "./useUnreadReleases";

// 안내에 넣는 줄 수 - 여기서 다 읽히려는 게 아니라 "뭔가 달라졌다"만 알린다.
const MAX_LINES = 4;

/** 사용법이 달라진 배포(highlight)를 한 번만 알린다.
 *
 * 배포마다 띄우면 사람들은 내용을 안 보고 닫는 버릇부터 든다. 그래서 노트에서
 * highlight를 켠 배포에만, 계정마다 한 번만 뜬다. 닫아도 사이드바 배지는 남는다.
 */
export function WhatsNewDialog() {
  const navigate = useNavigate();
  const { highlightRelease, dismissHighlight } = useUnreadReleases();

  if (!highlightRelease) return null;

  const entries = [...highlightRelease.entries]
    .sort((a, b) => TYPE_META[a.type].order - TYPE_META[b.type].order)
    .slice(0, MAX_LINES);
  const rest = highlightRelease.entries.length - entries.length;

  const close = () => dismissHighlight();

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) close();
      }}
    >
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>이번에 바뀐 것</DialogTitle>
          <DialogDescription>
            {highlightRelease.version} · {highlightRelease.title}
          </DialogDescription>
        </DialogHeader>

        <ul className="flex flex-col gap-2">
          {entries.map((entry) => (
            <li key={`${entry.type}:${entry.title}`} className="flex items-start gap-2">
              <span
                className={cn(
                  "mt-0.5 shrink-0 rounded-sm px-1.5 py-0.5 text-[11px] font-semibold",
                  TYPE_META[entry.type].badge,
                )}
              >
                {TYPE_META[entry.type].label}
              </span>
              <span className="text-sm text-fg">{entry.title}</span>
            </li>
          ))}
          {rest > 0 ? <li className="pl-1 text-xs text-fg-tertiary">외 {rest}건</li> : null}
        </ul>

        <DialogFooter>
          <Button variant="secondary" onClick={close}>
            나중에 보기
          </Button>
          <Button
            onClick={() => {
              close();
              navigate("/updates");
            }}
          >
            자세히 보기
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
