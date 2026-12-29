// `suppressed` keeps the trigger mounted and shows nothing on hover. The
// trigger must also forget the hover, so that lifting the suppression later
// does not reveal a tooltip for a pointer that has moved on.
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { useState } from "react";
import {
  act,
  render,
  screen,
  userEvent,
  waitFor,
} from "@tests/setup/test-utils";
import { Modal, Tooltip } from "@opal/components";

/** Opens on the first hover, so tests do not wait out the default delay. */
function Harness({ suppressed }: { suppressed: boolean }) {
  return (
    <TooltipPrimitive.Provider delayDuration={0}>
      <Tooltip tooltip="Rename" suppressed={suppressed}>
        <button>Trigger</button>
      </Tooltip>
    </TooltipPrimitive.Provider>
  );
}

it("shows the tooltip on hover", async () => {
  const user = userEvent.setup();
  render(<Harness suppressed={false} />);

  await user.hover(screen.getByRole("button", { name: "Trigger" }));

  await waitFor(() => {
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });
});

it("shows nothing on hover while suppressed", async () => {
  const user = userEvent.setup();
  render(<Harness suppressed />);

  await user.hover(screen.getByRole("button", { name: "Trigger" }));

  await waitFor(() => {
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  });
});

it("keeps an enclosing tooltip open while hovering a suppressed one", async () => {
  const user = userEvent.setup();
  render(
    <TooltipPrimitive.Provider delayDuration={0}>
      <Tooltip tooltip="Outer">
        <div>
          <span>Edge</span>
          <Tooltip tooltip="Inner" suppressed>
            <span>Label</span>
          </Tooltip>
        </div>
      </Tooltip>
    </TooltipPrimitive.Provider>
  );

  await user.hover(screen.getByText("Edge"));
  await screen.findByRole("tooltip");
  await user.hover(screen.getByText("Label"));

  await waitFor(() => {
    expect(screen.getByRole("tooltip")).toHaveTextContent("Outer");
  });
});

it("keeps another tooltip open when focus moves into a suppressed one", async () => {
  const user = userEvent.setup();
  render(
    <TooltipPrimitive.Provider delayDuration={0}>
      <Tooltip tooltip="Other">
        <span>Other</span>
      </Tooltip>
      <Tooltip tooltip="Inner" suppressed>
        <div>
          <button>Inside</button>
        </div>
      </Tooltip>
    </TooltipPrimitive.Provider>
  );

  await user.hover(screen.getByText("Other"));
  await screen.findByRole("tooltip");
  act(() => screen.getByRole("button", { name: "Inside" }).focus());

  await waitFor(() => {
    expect(screen.getByRole("tooltip")).toHaveTextContent("Other");
  });
});

it("uses the current theme for neutral tooltips", async () => {
  const user = userEvent.setup();
  render(
    <TooltipPrimitive.Provider delayDuration={0}>
      <Tooltip tooltip="Status" tone="neutral">
        <button>Trigger</button>
      </Tooltip>
    </TooltipPrimitive.Provider>
  );
  await user.hover(screen.getByRole("button", { name: "Trigger" }));
  const tooltip = await screen.findByRole("tooltip");
  const surface = tooltip.closest(".opal-tooltip");
  expect(surface).toHaveAttribute("data-tone", "neutral");
  expect(surface).not.toHaveClass("dark");
});

it("does not reveal a hover the pointer already left when suppression lifts", async () => {
  const user = userEvent.setup();

  function ToggleHarness() {
    const [suppressed, setSuppressed] = useState(true);
    return (
      <>
        <Harness suppressed={suppressed} />
        <button onClick={() => setSuppressed(false)}>Unsuppress</button>
      </>
    );
  }

  render(<ToggleHarness />);

  const trigger = screen.getByRole("button", { name: "Trigger" });
  await user.hover(trigger);
  await user.unhover(trigger);

  await user.click(screen.getByRole("button", { name: "Unsuppress" }));

  await waitFor(() => {
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  });
});

it('keeps showing and tracking the pointer with align="follow"', async () => {
  const user = userEvent.setup();
  render(
    <TooltipPrimitive.Provider delayDuration={0}>
      <Tooltip tooltip="Locked" align="follow">
        <div>Block</div>
      </Tooltip>
    </TooltipPrimitive.Provider>
  );
  const block = screen.getByText("Block");

  await user.hover(block);
  await user.pointer({ target: block, coords: { clientX: 4, clientY: 40 } });

  await waitFor(() => {
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });
});

it("Escape closes a modal while a tooltip in it fades out", async () => {
  const user = userEvent.setup();
  function ModalHarness() {
    const [open, setOpen] = useState(true);
    return (
      <TooltipPrimitive.Provider delayDuration={0} disableHoverableContent>
        {/* jsdom loads no stylesheet, and only an exit animation keeps a
            closed tooltip mounted. */}
        <style>
          {`.opal-tooltip { animation-name: enter; }
            .opal-tooltip[data-state="closed"] { animation-name: exit; }`}
        </style>
        <Modal open={open} onOpenChange={setOpen}>
          <Modal.Content>
            <Modal.Header title="Diagram" />
            <Tooltip tooltip="Zoom in">
              <button>Zoom</button>
            </Tooltip>
            <button>Download</button>
          </Modal.Content>
        </Modal>
      </TooltipPrimitive.Provider>
    );
  }
  render(<ModalHarness />);
  await user.hover(screen.getByRole("button", { name: "Zoom" }));
  await screen.findByRole("tooltip");
  await user.hover(screen.getByRole("button", { name: "Download" }));
  const closing = document.querySelector(".opal-tooltip");
  expect(closing).toHaveAttribute("data-state", "closed");

  await user.keyboard("{Escape}");

  await waitFor(() => {
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
