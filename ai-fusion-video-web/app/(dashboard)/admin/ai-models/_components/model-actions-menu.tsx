import { Menu } from "@base-ui/react/menu";
import { ChevronDown, Ellipsis } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

type Action = {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  destructive?: boolean;
};

export function ModelActionsMenu({ label, actions, compact = false }: {
  label: string;
  actions: Action[];
  compact?: boolean;
}) {
  return (
    <Menu.Root>
      <Menu.Trigger render={<Button variant="ghost" size={compact ? "icon" : "default"} aria-label={label} />}>
        {compact ? <Ellipsis aria-hidden="true" /> : <>更多<ChevronDown aria-hidden="true" /></>}
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Positioner align="end" sideOffset={4} className="z-[70]">
          <Menu.Popup aria-label={label} className="min-w-36 rounded-xl border border-border/40 bg-popover p-1 text-popover-foreground shadow-sm outline-none">
            {actions.map((action) => (
              <Menu.Item key={action.label} disabled={action.disabled} onClick={action.onClick}
                className={cn(
                  "flex min-h-10 cursor-pointer items-center rounded-lg px-3 text-sm outline-none data-disabled:cursor-default data-disabled:opacity-50",
                  action.destructive ? "text-destructive data-highlighted:bg-destructive/10" : "data-highlighted:bg-muted",
                )}>
                {action.label}
              </Menu.Item>
            ))}
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}
