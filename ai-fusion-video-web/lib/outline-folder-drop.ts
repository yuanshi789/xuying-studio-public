import {
  isIgnoredOutlinePath,
  type OutlineSourceFile,
} from "./outline-video-files";

type DroppedRoot = FileSystemEntry | OutlineSourceFile;

export interface DroppedOutlineFiles {
  files: OutlineSourceFile[];
  ignoredPaths: string[];
}

function plainFile(file: File | null): OutlineSourceFile {
  // Without the entry API, an untyped empty File may actually be a directory.
  if (
    !file ||
    (file.size === 0 && !file.type && !isIgnoredOutlinePath(file.name))
  ) {
    throw new Error(
      "当前浏览器无法读取拖入的文件夹，请点击“上传视频文件夹”选择，或使用最新版 Chrome、Edge 浏览器。",
    );
  }
  return { file, relativePath: file.webkitRelativePath || file.name };
}

function captureRoots(dataTransfer: DataTransfer): DroppedRoot[] {
  const items = Array.from(dataTransfer.items);
  if (items.length === 0) {
    return Array.from(dataTransfer.files, plainFile);
  }
  return items
    .filter((item) => item.kind === "file")
    .map((item) => {
      if (typeof item.webkitGetAsEntry !== "function") {
        return plainFile(item.getAsFile());
      }
      const entry = item.webkitGetAsEntry();
      if (!entry) {
        throw new Error(
          "无法读取拖入的文件或文件夹，请从本机文件管理器重新拖入，或点击“上传视频文件夹”选择。",
        );
      }
      return entry;
    });
}

async function readEntry(
  entry: FileSystemEntry,
  relativePath: string,
  result: DroppedOutlineFiles,
): Promise<void> {
  if (isIgnoredOutlinePath(relativePath, entry.isDirectory)) {
    result.ignoredPaths.push(`${relativePath}${entry.isDirectory ? "/" : ""}`);
    return;
  }
  if (entry.isFile) {
    try {
      const file = await new Promise<File>((resolve, reject) => {
        (entry as FileSystemFileEntry).file(resolve, reject);
      });
      result.files.push({ file, relativePath });
      return;
    } catch (cause) {
      throw new Error(
        `无法读取文件“${relativePath}”，请检查文件是否可访问后重试。`,
        { cause },
      );
    }
  }
  if (!entry.isDirectory) {
    throw new Error(`无法识别“${relativePath}”，请重新选择视频文件夹。`);
  }

  let reader: FileSystemDirectoryReader;
  try {
    reader = (entry as FileSystemDirectoryEntry).createReader();
  } catch (cause) {
    throw new Error(`无法打开文件夹“${relativePath}”，请检查访问权限后重试。`, {
      cause,
    });
  }

  while (true) {
    let children: FileSystemEntry[];
    try {
      children = await new Promise<FileSystemEntry[]>((resolve, reject) => {
        reader.readEntries(resolve, reject);
      });
    } catch (cause) {
      throw new Error(
        `无法完整读取文件夹“${relativePath}”，请检查访问权限后重试。`,
        { cause },
      );
    }
    // Chromium may return only 100 entries per batch. Empty means finished.
    if (children.length === 0) return;
    for (const child of children) {
      await readEntry(child, `${relativePath}/${child.name}`, result);
    }
  }
}

/** Capture browser entries during the drop event, before its data store closes. */
export async function readDroppedFiles(
  dataTransfer: DataTransfer,
): Promise<DroppedOutlineFiles> {
  const roots = captureRoots(dataTransfer);
  if (roots.length === 0) {
    throw new Error("请拖入本机的视频文件夹或视频文件。");
  }
  const result: DroppedOutlineFiles = { files: [], ignoredPaths: [] };
  for (const root of roots) {
    if ("relativePath" in root) {
      if (isIgnoredOutlinePath(root.relativePath)) {
        result.ignoredPaths.push(root.relativePath);
      } else {
        result.files.push(root);
      }
    } else {
      await readEntry(root, root.name, result);
    }
  }
  if (result.files.length === 0 && result.ignoredPaths.length === 0) {
    throw new Error("拖入的文件夹中没有文件，请选择包含视频的文件夹。");
  }
  return result;
}
