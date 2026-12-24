"use client";

import { useConfirm } from "@/components/ui/confirm-dialog";
import { useExtractionUploadState } from "@/components/outline-workflow/extraction-upload-provider";
import { useAuthStore } from "@/lib/store/auth-store";

export function useStudioLogout() {
  const logout = useAuthStore((state) => state.logout);
  const { hasUploads } = useExtractionUploadState();
  const { confirm } = useConfirm();
  return async () => {
    if (hasUploads && !await confirm({
      title: "仍有视频正在上传",
      description: "退出后上传会中断。下次登录需要重新选择视频文件夹。",
      confirmText: "退出登录",
    })) return;
    await logout();
    document.cookie = "auth-token=; path=/; max-age=0";
    window.location.replace("/login");
  };
}
