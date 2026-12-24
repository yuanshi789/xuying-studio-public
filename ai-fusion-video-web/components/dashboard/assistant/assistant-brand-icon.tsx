import Image from "next/image";
import { cn } from "@/lib/utils";
import { BRAND_LOGO_SRC } from "@/lib/brand";

export function AssistantBrandIcon({
  className,
  loading,
}: {
  className?: string;
  loading?: "eager" | "lazy";
}) {
  return (
    <Image
      src={BRAND_LOGO_SRC}
      alt=""
      width={64}
      height={64}
      loading={loading}
      draggable={false}
      className={cn("pointer-events-none shrink-0 select-none rounded-lg object-contain", className)}
    />
  );
}
