/** Keep the drama title while removing characters that cannot form a filename. */
export function outlineDownloadName(title: string): string {
  const name = title.trim().replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_").replace(/[. ]+$/, "");
  return `${name}.xlsx`;
}
