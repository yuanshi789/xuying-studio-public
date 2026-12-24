/** Resolve explicit event references without treating an event's ID as an episode. */
export function resolveEventEpisodes(
  text: string,
  availableEpisodes: readonly number[],
): number[] {
  const available = new Set(availableEpisodes);
  const normalized = text.trim().replace(/[第集\s]/gu, "");
  if (!normalized) throw new Error("核心事件缺少涉及集数");
  const resolved = new Set<number>();
  for (const token of normalized.split(/[,，、;；]/u)) {
    const match = token.match(/^(\d+)(?:[-—–~～至到](\d+))?$/u);
    if (!match)
      throw new Error(
        `核心事件集数“${text}”无法识别，请使用“第1集、第3集”或“第1至3集”`,
      );
    const start = Number(match[1]),
      end = match[2] ? Number(match[2]) : start;
    if (
      !Number.isSafeInteger(start) ||
      !Number.isSafeInteger(end) ||
      start <= 0 ||
      end < start
    ) {
      throw new Error(`核心事件集数“${text}”包含无效范围`);
    }
    // Check the range size before expanding; malformed model output must not allocate unbounded arrays.
    if (end - start + 1 > available.size)
      throw new Error(`核心事件“${text}”引用了本次范围以外的集数`);
    for (let episode = start; episode <= end; episode++) {
      if (!available.has(episode))
        throw new Error(`核心事件引用第${episode}集，但该集不在本次结果范围内`);
      resolved.add(episode);
    }
  }
  return [...resolved].sort((a, b) => a - b);
}
