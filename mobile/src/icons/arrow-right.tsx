import Svg, { Path } from "react-native-svg";

import type { IconProps } from "@/icons/types";

const SvgArrowRight = ({ size = 16, ...props }: IconProps) => (
  <Svg
    width={size}
    height={size}
    viewBox="0 0 16 16"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.5}
    {...props}
  >
    <Path
      d="M4 8H12M12 8L8 4M12 8L8 12"
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </Svg>
);

export default SvgArrowRight;
