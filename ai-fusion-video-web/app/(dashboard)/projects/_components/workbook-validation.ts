export function workbookIssue(file: Pick<File, "name" | "size">): string | null {
  if (!/\.xlsx$/i.test(file.name)) return "请选择 .xlsx 格式的 Excel 工作簿。";
  if (file.size === 0) return "工作簿是空文件，请检查后重新上传。";
  if (file.size > 10 * 1024 * 1024) return "工作簿不能超过 10 MB。";
  return null;
}
