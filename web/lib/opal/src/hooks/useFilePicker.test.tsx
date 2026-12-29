import { act, fireEvent, render, waitFor } from "@tests/setup/test-utils";
import { useFilePicker, type UseFilePickerOptions } from "@opal/hooks";

function Target(props: UseFilePickerOptions) {
  const picker = useFilePicker(props);
  return (
    <div data-testid="target" data-drag={picker.drag ?? "none"}>
      <div {...picker.getRootProps({ "data-testid": "root" })}>
        {picker.fileInput}
      </div>
    </div>
  );
}

function dataTransfer(files: File[]) {
  return {
    files,
    items: files.map((file) => ({
      kind: "file",
      type: file.type,
      getAsFile: () => file,
    })),
    types: ["Files"],
  };
}

const csv = new File(["a"], "a.csv", { type: "text/csv" });
const png = new File(["b"], "b.png", { type: "image/png" });

describe("useFilePicker", () => {
  it("hands accepted files to onFiles and refused ones to onRejected", async () => {
    const onFiles = jest.fn();
    const onRejected = jest.fn();
    const { getByTestId } = render(
      <Target
        inputLabel="Upload"
        accept={{ "text/csv": [".csv"] }}
        onFiles={onFiles}
        onRejected={onRejected}
      />
    );
    fireEvent.drop(getByTestId("root"), {
      dataTransfer: dataTransfer([csv, png]),
    });
    await waitFor(() => expect(onFiles).toHaveBeenCalled());
    expect(onFiles.mock.calls[0]?.[0]?.map((f: File) => f.name)).toEqual([
      "a.csv",
    ]);
    expect(onRejected.mock.calls[0]?.[0]?.[0]?.file.name).toBe("b.png");
  });

  it("takes none of a drop with a refused file when allOrNothing", async () => {
    const onFiles = jest.fn();
    const onRejected = jest.fn();
    const { getByTestId } = render(
      <Target
        accept={{ "text/csv": [".csv"] }}
        allOrNothing
        onFiles={onFiles}
        onRejected={onRejected}
      />
    );
    fireEvent.drop(getByTestId("root"), {
      dataTransfer: dataTransfer([csv, png]),
    });
    await waitFor(() => expect(onRejected).toHaveBeenCalled());
    expect(onFiles).not.toHaveBeenCalled();
  });

  it("reports a drag over the page only with trackPageDrag", () => {
    const enter = () => {
      const event = new Event("dragenter");
      Object.defineProperty(event, "dataTransfer", {
        value: { types: ["Files"] },
      });
      act(() => {
        window.dispatchEvent(event);
      });
    };
    const { getByTestId, unmount } = render(<Target onFiles={jest.fn()} />);
    enter();
    expect(getByTestId("target").dataset.drag).toBe("none");
    unmount();

    const tracked = render(<Target onFiles={jest.fn()} trackPageDrag />);
    enter();
    expect(tracked.getByTestId("target").dataset.drag).toBe("page");
    act(() => {
      window.dispatchEvent(new Event("drop"));
    });
    expect(tracked.getByTestId("target").dataset.drag).toBe("none");
  });

  it("ignores a drop that arrives after the control became disabled", async () => {
    jest.useFakeTimers();
    const onFiles = jest.fn();
    const onRejected = jest.fn();
    const props = { onFiles, onRejected, accept: { "text/csv": [".csv"] } };
    const { getByTestId, rerender } = render(<Target {...props} />);
    fireEvent.drop(getByTestId("root"), {
      dataTransfer: dataTransfer([csv, png]),
    });
    rerender(<Target {...props} disabled />);
    await act(() => jest.advanceTimersByTimeAsync(1));
    jest.useRealTimers();
    expect(onFiles).not.toHaveBeenCalled();
    expect(onRejected).not.toHaveBeenCalled();
  });

  it("names the file input with the label, or a default without one", () => {
    const { getByLabelText, rerender } = render(<Target onFiles={jest.fn()} />);
    expect(getByLabelText("file upload")).toHaveAttribute("type", "file");
    rerender(<Target onFiles={jest.fn()} inputLabel="Upload" />);
    expect(getByLabelText("Upload")).toHaveAttribute("type", "file");
  });
});
