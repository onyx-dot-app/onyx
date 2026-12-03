import type { IconProps } from "@opal/types";

const SvgPackage = ({ size, ...props }: IconProps) => (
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
      d="M14 5V11L8 14.5L2 11V5M14 5L8 1.5L2 5M14 5L8 8.5M2 5L8 8.5M8 8.5V14.5M5 3.25L11 6.75"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgPackage;
