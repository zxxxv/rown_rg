import { ArrowLeft, Lock } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { useCreateProject, useRunProject } from "@/api/projects";
import { EmptyState } from "@/components/feedback/EmptyState";
import { AppShell } from "@/components/layout/AppShell";
import { Button } from "@/components/ui/button";
import { ProjectConfigForm } from "@/features/project-config/ProjectConfigForm";
import type { ProjectFormValues } from "@/features/project-config/schema";
import { useAuth } from "@/hooks/useAuth";

export default function NewProjectPage() {
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const createProject = useCreateProject();
  const runProject = useRunProject();

  // 뷰어는 열람 전용 - URL 직접 진입도 폼 대신 사유를 보여준다(백엔드도 403으로 막는다).
  if (user?.role === "viewer") {
    return (
      <AppShell user={{ name: user.name, role: user.role }} onLogout={() => void logout()}>
        <EmptyState
          icon={Lock}
          title="프로젝트 생성 권한이 필요합니다"
          description="지금 계정은 열람 전용(viewer)입니다 - 관리자에게 권한 상향을 문의하세요."
          action={
            <Button variant="outline" onClick={() => navigate("/projects")}>
              프로젝트 목록으로
            </Button>
          }
        />
      </AppShell>
    );
  }

  const handleSubmit = async (values: ProjectFormValues) => {
    try {
      const project = await createProject.mutateAsync(values);
      toast.success("새 프로젝트가 생성됐습니다.", { description: project.title });
      try {
        // 생성 직후 백그라운드 실행 시작 → 진행 화면으로 이동
        await runProject.mutateAsync(project.id);
      } catch (runErr) {
        const msg = runErr instanceof ApiError ? runErr.message : "실행 시작에 실패했습니다.";
        toast.error("실행 시작 실패", {
          description: `${msg} - 개요 화면에서 다시 시작할 수 있습니다.`,
        });
      }
      // 개요의 진행 단계 스테퍼가 실행을 지켜보는 화면이다(진행 페이지는 폐지됨).
      navigate(`/projects/${project.id}/overview`, { replace: true });
    } catch (err) {
      if (err instanceof ApiError) {
        // 사유가 본문이다 - 설명줄에 넣으면 놓친다(2026-08-14 실사용 지적: UNKNOWN_ANALYST
        // 사유가 안 보였음). 백엔드 메시지를 제목으로 올리고, 없을 때만 일반 문구를 쓴다.
        const reason = err.message?.trim();
        if (err.status === 422) {
          toast.error(reason || "입력값을 다시 확인해 주세요.", {
            // 사유가 없을 때 내부 코드(code: ...)를 보여 주던 자리 - 사용자에게는 뜻이 없다.
            description: "입력값을 고친 뒤 다시 시도해 주세요.",
            duration: 10_000,
          });
        } else if (err.status === 429) {
          toast.error("한도 초과 - 프로젝트를 만들 수 없습니다", { description: reason });
        } else {
          toast.error("프로젝트 생성 실패", {
            description: reason || `code: ${err.code}`,
            duration: 10_000,
          });
        }
      } else {
        toast.error("프로젝트 생성 중 알 수 없는 오류가 발생했습니다.");
      }
    }
  };

  return (
    <AppShell
      user={user ? { name: user.name, role: user.role } : null}
      onLogout={() => void logout()}
    >
      <div className="flex flex-col gap-6">
        <header className="flex flex-col gap-2">
          <Button
            variant="ghost"
            size="sm"
            className="w-fit text-fg-secondary"
            onClick={() => navigate("/projects")}
          >
            <ArrowLeft className="mr-1 h-4 w-4" />
            프로젝트 목록
          </Button>
          <h1 className="text-3xl font-semibold text-fg">새 프로젝트</h1>
          <p className="text-sm text-fg-secondary">
            보고서 유형을 고르고 목차(장·절)를 직접 확정하면, 그 목차 순서로 자료 조사가 시작됩니다.
            수집된 자료는 검토 단계에서 확정·제외할 수 있습니다.
          </p>
          {/* 프리셋을 그대로 돌려 버리는 것이 실사용의 가장 큰 실패다 - 유형은 골격일 뿐이고
              절의 문구가 그대로 검색어·작성 지시문이 된다는 사실을 첫 화면에서 못 박는다. */}
          <p className="rounded border border-fg-warning/40 bg-bg-warning px-3 py-2 text-sm text-fg">
            보고서 유형은 <b>빈 골격</b>입니다. 절마다 미리 채워진 작성 방향·핵심 포인트는 어느
            사업에나 맞는 일반 문구이고, 그 문구가 <b>그대로 검색어와 작성 지시문으로 쓰입니다.</b>{" "}
            고치지 않고 만들면 내 사업 이름도 우리 수치도 없는 보고서가 나옵니다 -{" "}
            <b>3번 목차 설계에서 내 주제의 말로 바꾸세요.</b>
          </p>
        </header>

        <ProjectConfigForm
          mode="create"
          onSubmit={handleSubmit}
          onCancel={() => navigate("/projects")}
          submitting={createProject.isPending || runProject.isPending}
        />
      </div>
    </AppShell>
  );
}
