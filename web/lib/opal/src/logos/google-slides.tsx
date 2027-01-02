import type { IconProps } from "@opal/types";
const SvgGoogleSlides = ({ size, ...props }: IconProps) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 192 192"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    {...props}
  >
    <polygon fill="#F29900" points="116,8 160,52 138,56 116,52 112,32" />
    <path
      d="M116,52V8H44c-6.63,0-12,5.37-12,12v152c0,6.63,5.37,12,12,12h104c6.63,0,12-5.37,12-12V52H116z"
      fill="#FBBC04"
    />
    <path d="M56,76v54h80V76H56z M126,120H66V86h60V120z" fill="#FFFFFF" />
  </svg>
);
export default SvgGoogleSlides;
