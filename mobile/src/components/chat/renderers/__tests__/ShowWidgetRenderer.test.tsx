import { describe, expect, it, jest } from "@jest/globals";
import { render, screen } from "@testing-library/react-native";
import { Fragment } from "react";

import { makePacket } from "@/chat/__tests__/fixtures";

import { OPEN_ON_WEB_NOTE, ShowWidgetRenderer } from "../ShowWidgetRenderer";
import { RenderType, type RendererOutput } from "../timelineContract";

const start = makePacket({
  type: "show_widget_start",
  title: "sales_by_region",
  widget_code: "<svg></svg>",
  complete: true,
});
const sectionEnd = makePacket({ type: "section_end" });

function renderWidget(
  packets: ReturnType<typeof makePacket>[],
  onComplete: () => void = () => {},
) {
  let captured: RendererOutput = [];
  render(
    <ShowWidgetRenderer
      packets={packets}
      state={{ agent: null }}
      onComplete={onComplete}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={false}
    >
      {(results) => {
        captured = results;
        return (
          <>
            {results.map((result, index) => (
              <Fragment key={index}>{result.content}</Fragment>
            ))}
          </>
        );
      }}
    </ShowWidgetRenderer>,
  );
  return captured;
}

describe("ShowWidgetRenderer", () => {
  it("names the visual and points to the web", () => {
    const results = renderWidget([start, sectionEnd]);
    expect(results).toHaveLength(1);
    expect(results[0]!.status).toBe("sales_by_region");
    expect(screen.getByText(OPEN_ON_WEB_NOTE)).toBeTruthy();
  });

  it("shows the same row for a stopped call", () => {
    const stopped = makePacket({
      type: "show_widget_start",
      title: "sales_by_region",
      widget_code: "<svg",
      complete: false,
    });
    const results = renderWidget([stopped, sectionEnd]);
    expect(results).toHaveLength(1);
    expect(results[0]!.status).toBe("sales_by_region");
    expect(screen.getByText(OPEN_ON_WEB_NOTE)).toBeTruthy();
  });

  it("shows only the note before the title arrives", () => {
    const untitled = makePacket({
      type: "show_widget_start",
      title: "",
      widget_code: "",
      complete: false,
    });
    const results = renderWidget([untitled, sectionEnd]);
    expect(results[0]!.status).toBeNull();
    expect(screen.getByText(OPEN_ON_WEB_NOTE)).toBeTruthy();
  });

  it("completes the step once its section ends", () => {
    const onComplete = jest.fn();
    renderWidget([start], onComplete);
    expect(onComplete).not.toHaveBeenCalled();
    renderWidget([start, sectionEnd], onComplete);
    expect(onComplete).toHaveBeenCalledTimes(1);
  });
});
