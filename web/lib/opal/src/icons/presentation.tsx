import type { IconProps } from "@opal/types";

const SvgPresentation = ({ size, ...props }: IconProps) => (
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
      d="M6.5 8.75V7.5M9.5 8.75V5.9M8 3.25V1.5M5.75 11.25L4.25 14.25M10.25 11.25L11.75 14.25M2.75 3.25H13.25C13.80228 3.25 14.25 3.69772 14.25 4.25V10.25C14.25 10.80228 13.80228 11.25 13.25 11.25H2.75C2.19772 11.25 1.75 10.80228 1.75 10.25V4.25C1.75 3.69772 2.19772 3.25 2.75 3.25Z"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);

export default SvgPresentation;
