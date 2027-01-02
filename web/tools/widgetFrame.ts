import { BASE_STYLE, PAGE_STYLE } from "@/lib/widgets/baseStyle";
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

// Emit the existing bridge as executable JavaScript, without eval in the frame.
process.stdout.write(`
window.onyxFrame = function(init) {
  const style = document.createElement("style");
  style.textContent = init.diagram === undefined ? ${JSON.stringify(BASE_STYLE)} :
    "body { margin: 0 } body > svg { display:block; width:100%; height:auto }";
  if (init.page) style.textContent += ${JSON.stringify(PAGE_STYLE)};
  if (init.native) style.textContent += "html { -webkit-text-size-adjust: 100%; overflow-x:hidden } body { overflow-x:auto }";
  document.head.appendChild(style);
  (${WIDGET_BRIDGE_SCRIPT})(init);
};
`);
