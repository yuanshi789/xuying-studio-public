import Image from "next/image";
import { BRAND_NAME, BRAND_LOGO_SRC } from "@/lib/brand";
import { cn } from "@/lib/utils";

export function StudioMark({ compact = false, className }: { compact?: boolean; className?: string }) {
  return (
    <span className={cn("studio-wordmark inline-flex shrink-0 items-center gap-2.5 whitespace-nowrap", className)}>
      <Image src={BRAND_LOGO_SRC} alt={compact ? BRAND_NAME : ""} width={34} height={34} priority unoptimized />
      {!compact && <span>{BRAND_NAME}</span>}
    </span>
  );
}
