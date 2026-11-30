import type { IconProps } from "@opal/types";

/** Two speech bubbles: a list of chats. */
const SvgMessages = ({ size, ...props }: IconProps) => (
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
      d="M9.33 6C9.33 6.74 8.74 7.33 8 7.33H4L1.33 10V2.67C1.33 1.93 1.93 1.33 2.67 1.33H8C8.74 1.33 9.33 1.93 9.33 2.67V6Z"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
    <path
      d="M12 6H13.33C14.07 6 14.67 6.6 14.67 7.33V14.67L12 12H8C7.26 12 6.67 11.4 6.67 10.67V10"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgMessages;
