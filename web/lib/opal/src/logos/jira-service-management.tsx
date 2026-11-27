import type { IconProps } from "@opal/types";
// Paths from @atlaskit/logo (Apache-2.0), scaled from its 24px tile to the
// 46px tile with a 3px margin that SvgJira uses.
const SvgJiraServiceManagement = ({ size, ...props }: IconProps) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 52 52"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    {...props}
  >
    <g transform="translate(3 3) scale(1.9166667)">
      <path
        d="M0 6a6 6 0 0 1 6-6h12a6 6 0 0 1 6 6v12a6 6 0 0 1-6 6H6a6 6 0 0 1-6-6z"
        fill="#FFC716"
      />
      <path
        d="M13.744 10.156h4.578c.688 0 .922.654.503 1.174l-7.16 8.837c-2.314-1.845-2.096-4.763-.402-6.892zm-3.538 3.521H5.63c-.688 0-.923-.654-.504-1.173l7.16-8.837c2.315 1.844 2.063 4.728.386 6.875z"
        fill="#101214"
      />
    </g>
  </svg>
);
export default SvgJiraServiceManagement;
