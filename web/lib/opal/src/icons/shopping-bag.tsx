import type { IconProps } from "@opal/types";
const SvgShoppingBag = ({ size, ...props }: IconProps) => (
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
      d="M14 4.00004V13.3334C14 14.0596 13.3929 14.6667 12.6667 14.6667H3.33333C2.60711 14.6667 2 14.0596 2 13.3334V4.00004L4 1.33337H12L14 4.00004ZM2 4.00004H14M10.6667 6.66671C10.6667 8.11915 9.45245 9.33337 8 9.33337C6.54755 9.33337 5.33333 8.11915 5.33333 6.66671"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);
export default SvgShoppingBag;
