interface ConversationSummary {
  category?: string;
  status: string;
  conversationId: string;
}

/** 大纲步骤由项目工作流统一展示，不作为可单独操作的用户任务。 */
export function isInternalOutlineStep(item: { category?: string }): boolean {
  return item.category === "outline-workflow";
}

export function filterNotificationHistory<T extends ConversationSummary>(
  conversations: T[],
  activeConversationIds: ReadonlySet<string>,
): T[] {
  return conversations.filter((conversation) =>
    !isInternalOutlineStep(conversation)
    && conversation.category !== "assistant"
    && conversation.status !== "running"
    && !activeConversationIds.has(conversation.conversationId)
  );
}

/** 分页依据服务端原始记录数，不能用过滤后的可见记录数判断。 */
export function hasMoreNotificationHistory(
  pageNo: number,
  pageSize: number,
  total: number,
): boolean {
  return pageNo * pageSize < total;
}
