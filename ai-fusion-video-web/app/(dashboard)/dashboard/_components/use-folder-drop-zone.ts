"use client";

import { useEffect, useRef, useState, type DragEvent } from "react";

function containsFiles(dataTransfer: DataTransfer) {
  return Array.from(dataTransfer.types).includes("Files");
}

export function useFolderDropZone({
  disabled,
  onDrop,
}: {
  disabled: boolean;
  onDrop: (dataTransfer: DataTransfer) => void;
}) {
  const [dragging, setDragging] = useState(false);
  const depth = useRef(0);

  useEffect(() => {
    // A missed drop must not navigate away from an unfinished upload.
    const preventFileNavigation = (event: globalThis.DragEvent) => {
      if (!event.dataTransfer || !containsFiles(event.dataTransfer)) return;
      const handled = event.defaultPrevented;
      event.preventDefault();
      if (event.type === "drop") {
        depth.current = 0;
        setDragging(false);
      } else if (!handled) {
        event.dataTransfer.dropEffect = "none";
      }
    };
    window.addEventListener("dragover", preventFileNavigation);
    window.addEventListener("drop", preventFileNavigation);
    return () => {
      window.removeEventListener("dragover", preventFileNavigation);
      window.removeEventListener("drop", preventFileNavigation);
    };
  }, []);

  return {
    dragging: dragging && !disabled,
    handlers: {
      onDragEnter(event: DragEvent<HTMLDivElement>) {
        if (!containsFiles(event.dataTransfer)) return;
        event.preventDefault();
        depth.current += 1;
        if (!disabled) setDragging(true);
      },
      onDragOver(event: DragEvent<HTMLDivElement>) {
        if (!containsFiles(event.dataTransfer)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = disabled ? "none" : "copy";
      },
      onDragLeave(event: DragEvent<HTMLDivElement>) {
        if (!containsFiles(event.dataTransfer)) return;
        event.preventDefault();
        depth.current = Math.max(0, depth.current - 1);
        if (!depth.current) setDragging(false);
      },
      onDrop(event: DragEvent<HTMLDivElement>) {
        if (!containsFiles(event.dataTransfer)) return;
        event.preventDefault();
        depth.current = 0;
        setDragging(false);
        if (!disabled) onDrop(event.dataTransfer);
      },
    },
  };
}
