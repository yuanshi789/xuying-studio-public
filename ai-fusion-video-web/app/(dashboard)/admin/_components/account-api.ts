import { http } from "@/lib/api/client";
import type { RegisterReqVO, UserRespVO } from "@/lib/api/types";

type Role = { id: number; code: string; status: number };
export type AccountAction = "grant" | "revoke" | "disable" | "enable";

export const accountActions = {
  grant: { label: "设为管理员", effect: "该账号将能管理成员、模型服务和系统设置。" },
  revoke: { label: "撤销管理权限", effect: "该账号仍可使用工作台，不能再进入管理端。" },
  enable: { label: "启用账号", effect: "该成员将可以重新登录工作台。" },
  disable: { label: "停用账号", effect: "该成员将无法登录或继续访问工作台，已有项目会保留。" },
} satisfies Record<AccountAction, { label: string; effect: string }>;

export function createAccount(request: RegisterReqVO) {
  return http.post<never, number>("/api/system/user/create", request);
}

export async function changeAccount(user: UserRespVO, action: AccountAction) {
  if (action === "grant" || action === "revoke") {
    const roles = await http.get<never, Role[]>("/api/system/role/list");
    const admin = roles.find(({ code, status }) => code === "admin" && status === 1);
    if (!admin) throw new Error("找不到启用的管理员角色，请检查角色配置。");
    const path = action === "grant" ? "assign-role" : "remove-role";
    await http.post(`/api/system/user/${path}`, null, { params: { userId: user.id, roleId: admin.id } });
  } else {
    await http.put("/api/system/user/update", null, { params: { id: user.id, status: action === "enable" ? 1 : 0 } });
  }
}
