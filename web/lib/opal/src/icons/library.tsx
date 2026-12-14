import type { IconProps } from "@opal/types";

const SvgLibrary = ({ size, ...props }: IconProps) => (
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
      d="M2.5 13.25L5 2.75M8 2.75V13.25M10.75 2.75V13.25M13.5 2.75V13.25"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgLibrary;
