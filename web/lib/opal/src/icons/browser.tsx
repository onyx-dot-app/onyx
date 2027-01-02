import type { IconProps } from "@opal/types";

const SvgBrowser = ({ size, ...props }: IconProps) => (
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
      d="M14.25 6.75V4.25C14.25 3.42157 13.57843 2.75 12.75 2.75H3.25C2.42157 2.75 1.75 3.42157 1.75 4.25V11.75C1.75 12.57843 2.42157 13.25 3.25 13.25H6.75"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
    <path
      d="M4.75 5.75H4.76M7.25 5.75H7.26"
      strokeWidth={1.7}
      strokeLinecap="round"
    />
    <path
      d="M8.588 7.683L14.49 9.833A0.55 0.55 0 0 1 14.54 10.85L12.11 12.01L10.95 14.44A0.55 0.55 0 0 1 9.93 14.38L7.88 8.378A0.55 0.55 0 0 1 8.588 7.683Z"
      fill="currentColor"
      stroke="none"
    />
  </svg>
);

export default SvgBrowser;
