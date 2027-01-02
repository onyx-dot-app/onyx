import type { IconProps } from "@opal/types";
const SvgStamp = ({ size, ...props }: IconProps) => (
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
      d="M6.74998 8.5H9.24998M6.74998 8.5L3.27095 9.3186C2.81923 9.42488 2.49998 9.82796 2.49998 10.292V11C2.49998 11.5523 2.9477 12 3.49998 12L12.5 12C13.0523 12 13.5 11.5523 13.5 11L13.5 10.292C13.5 9.82798 13.1808 9.42489 12.7291 9.3186L9.24998 8.5M6.74998 8.5L6.02314 3.80533C6.00789 3.70578 5.99998 3.60381 5.99998 3.5C5.99998 2.39543 6.89542 1.5 7.99998 1.5C9.10455 1.5 9.99998 2.39543 9.99998 3.5C9.99998 3.60381 9.99207 3.70578 9.97683 3.80533L9.24998 8.5M3 14.5H13"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgStamp;
