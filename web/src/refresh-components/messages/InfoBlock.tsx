"use client";

import { Text } from "@opal/components";
import React, { memo } from "react";
import { cn } from "@opal/utils";
import type { IconProps } from "@opal/types";

export interface InfoBlockProps extends React.HTMLAttributes<HTMLDivElement> {
  icon: React.FunctionComponent<IconProps>;
  title: string;
  description?: string;
  iconClassName?: string;
}

const InfoBlockInner = React.forwardRef<HTMLDivElement, InfoBlockProps>(
  function InfoBlockInner(
    { icon: Icon, title, description, iconClassName, className, ...props },
    ref
  ) {
    return (
      <div
        ref={ref}
        className={cn("flex flex-row items-start gap-1", className)}
        {...props}
      >
        {/* Icon Container */}
        <div className="flex items-center justify-center p-0.5 size-5 shrink-0">
          <Icon className={cn("size-4 stroke-text-02", iconClassName)} />
        </div>

        {/* Text Content */}
        <div className="flex flex-col flex-1 items-stretch min-w-0">
          <Text
            maxLines={1}
            overflowTooltip
            as="p"
            textPosition="text-start"
            font="main-ui-action"
            color="text-04"
          >
            {title}
          </Text>
          {description && (
            <Text
              maxLines={1}
              overflowTooltip
              as="p"
              textPosition="text-start"
              font="secondary-body"
              color="text-03"
            >
              {description}
            </Text>
          )}
        </div>
      </div>
    );
  }
);
const InfoBlock = memo(InfoBlockInner);
InfoBlock.displayName = "InfoBlock";

export default InfoBlock;
