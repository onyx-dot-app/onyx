import type { IconProps } from "@opal/types";
function SvgServiceNow({ size, ...props }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      {...props}
    >
      <rect width="64" height="64" rx="12" fill="#032D42" />
      <path
        fill="#62D84E"
        fillRule="evenodd"
        d="M32 12c-11.046 0-20 8.954-20 20 0 5.44 2.172 10.373 5.697 13.978a3.6 3.6 0 0 0 4.701.35A15.9 15.9 0 0 1 32 43.2a15.9 15.9 0 0 1 9.602 3.128 3.6 3.6 0 0 0 4.701-.35A19.94 19.94 0 0 0 52 32c0-11.046-8.954-20-20-20Zm0 30.4c-5.744 0-10-4.6-10-10.4s4.256-10.4 10-10.4 10 4.6 10 10.4-4.256 10.4-10 10.4Z"
        clipRule="evenodd"
      />
    </svg>
  );
}
export default SvgServiceNow;
