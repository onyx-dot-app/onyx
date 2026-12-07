import type * as React from "react";
import type { SvgProps } from "react-native-svg";

export interface IconProps extends SvgProps {
  className?: string;
  size?: number;
  title?: string;
}

export type IconFunctionComponent = React.FunctionComponent<IconProps>;
