import type { IconProps } from "@opal/types";
const SvgBubbleQuestion = ({ size, ...props }: IconProps) => (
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
      d="M6.11333 6.33331C6.27007 5.88776 6.57943 5.51205 6.98663 5.27274C7.39384 5.03342 7.87259 4.94594 8.33812 5.02579C8.80364 5.10564 9.22588 5.34766 9.53005 5.709C9.83422 6.07033 10.0007 6.52766 10 6.99998C10 8.33331 8 8.99998 8 8.99998M8 11.3333H8.00666M5.5 2.5H10.5C12.7091 2.5 14.5 4.29086 14.5 6.5V9.5C14.5 11.7091 12.7091 13.5 10.5 13.5H1.5V6.5C1.5 4.29086 3.29086 2.5 5.5 2.5Z"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgBubbleQuestion;
