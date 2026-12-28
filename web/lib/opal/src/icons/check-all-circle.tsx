import type { IconProps } from "@opal/types";
const SvgCheckAllCircle = ({ size, ...props }: IconProps) => (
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
      d="M14.4933 9.50673C14.2856 10.3994 13.8948 11.2451 13.3396 11.9878C12.4788 13.1393 11.2689 13.9816 9.89023 14.3892C8.51162 14.7968 7.03817 14.7479 5.68964 14.2497C4.34112 13.7515 3.18976 12.8307 2.4073 11.6247C1.62484 10.4186 1.25319 8.99199 1.34778 7.55749C1.44237 6.12299 1.99813 4.7575 2.93218 3.66467C3.86623 2.57183 5.12852 1.81021 6.53079 1.49338C7.64805 1.24095 8.80649 1.28166 9.89541 1.60459M14.6667 1.32996L8 8.00329L6 6.00329M14.6667 4.83333L8 11.5067L6 9.50666"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgCheckAllCircle;
