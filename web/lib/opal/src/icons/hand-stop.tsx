import type { IconProps } from "@opal/types";
const SvgHandStop = ({ size, ...props }: IconProps) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 16 16"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    stroke="currentColor"
    {...props}
  >
    <path
      d="M10.75 3V9.5H10C8.89543 9.5 8 10.3954 8 11.5M8 1.5V7M5.25 2.5V7M2.5 5V10C2.5 12.4853 4.51472 14.5 7 14.5H9C11.4853 14.5 13.5 12.4853 13.5 10V6.5"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgHandStop;
