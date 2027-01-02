import { fireEvent, render, screen } from "@testing-library/react";
import InputImage from "@opal/components/inputs/input-image/components";

it("shows the placeholder when the image does not load", () => {
  const { container } = render(
    <InputImage
      src="/missing.png"
      placeholder={<span>AB</span>}
      onChange={jest.fn()}
    />
  );
  const image = container.querySelector("img");
  if (!image) throw new Error("The image is not rendered.");
  expect(screen.queryByText("AB")).toBeNull();

  fireEvent.error(image);

  expect(container.querySelector("img")).toBeNull();
  expect(screen.getByText("AB")).toBeInTheDocument();
});
