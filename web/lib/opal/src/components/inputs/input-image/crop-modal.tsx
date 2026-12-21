"use client";

import { useEffect, useState } from "react";
import Cropper, { type Area, type Point } from "react-easy-crop";
import { Button } from "@opal/components/buttons/button/components";
import { InputSlider } from "@opal/components/inputs/numbers/input-slider/components";
import { BasicModalFooter, Modal } from "@opal/components/modal/components";
import { Section } from "@opal/layouts";
import { toast } from "@opal/layouts/toast/store";
import { SvgMinus, SvgPlus } from "@opal/icons";
import { useOpalStrings } from "@opal/strings";

const MIN_ZOOM = 1;
const MAX_ZOOM = 3;
const SLIDER_ZOOM_STEP = 0.05;
const BUTTON_ZOOM_STEP = 0.25;
/** Side of the saved square, in pixels. */
const OUTPUT_SIZE_PX = 512;
const INITIAL_CROP: Point = { x: 0, y: 0 };

interface InputImageCropModalProps {
  /** The image to crop. */
  file: File;
  onCancel: () => void;
  /** Receives the cropped square as a PNG. */
  onSave: (image: File) => void;
}

/** The crop dialog of `InputImage`: move and zoom an image in a round frame. */
export default function InputImageCropModal({
  file,
  onCancel,
  onSave,
}: InputImageCropModalProps) {
  const strings = useOpalStrings();
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [crop, setCrop] = useState<Point>(INITIAL_CROP);
  const [zoom, setZoom] = useState(MIN_ZOOM);
  const [cropPixels, setCropPixels] = useState<Area | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  useEffect(() => {
    const url = URL.createObjectURL(file);
    setImageUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  async function handleSave() {
    if (!imageUrl || !cropPixels) return;
    setIsSaving(true);
    try {
      const image = new Image();
      image.src = imageUrl;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = OUTPUT_SIZE_PX;
      canvas.height = OUTPUT_SIZE_PX;
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Canvas 2D context is not available");
      context.imageSmoothingQuality = "high";
      context.drawImage(
        image,
        cropPixels.x,
        cropPixels.y,
        cropPixels.width,
        cropPixels.height,
        0,
        0,
        OUTPUT_SIZE_PX,
        OUTPUT_SIZE_PX
      );
      const blob = await new Promise<Blob | null>((resolve) =>
        canvas.toBlob(resolve, "image/png")
      );
      if (!blob) throw new Error("Could not encode the cropped image");
      onSave(new File([blob], "image.png", { type: "image/png" }));
    } catch (error) {
      console.error(error);
      toast.error(strings.imageSaveFailed);
      setIsSaving(false);
    }
  }

  return (
    <Modal open onOpenChange={(open) => !open && !isSaving && onCancel()}>
      <Modal.Content width="sm">
        <Modal.Header
          title={strings.imageCropTitle}
          description={strings.imageCropDescription}
          // A running save would still upload after the dialog closed.
          onClose={isSaving ? undefined : onCancel}
        />
        <Modal.Body>
          <Section gap={1}>
            <div className="relative h-72 w-full overflow-hidden rounded-12">
              {imageUrl && (
                <Cropper
                  image={imageUrl}
                  crop={crop}
                  zoom={zoom}
                  minZoom={MIN_ZOOM}
                  maxZoom={MAX_ZOOM}
                  aspect={1}
                  cropShape="round"
                  showGrid={false}
                  onCropChange={setCrop}
                  onZoomChange={setZoom}
                  // Fires for every crop change, including Reset. The
                  // crop-complete event misses a crop-only update.
                  onCropAreaChange={(_area, areaPixels) =>
                    setCropPixels(areaPixels)
                  }
                  mediaProps={{
                    alt: "",
                    onError: () => {
                      toast.error(strings.imageInvalidType);
                      onCancel();
                    },
                  }}
                  cropperProps={{
                    role: "group",
                    "aria-label": strings.imageCropArea,
                  }}
                />
              )}
            </div>
            <Section flexDirection="row" gap={0.5} height="auto">
              <Button
                icon={SvgMinus}
                prominence="tertiary"
                size="sm"
                aria-label={strings.imageZoomOut}
                disabled={zoom <= MIN_ZOOM}
                onClick={() =>
                  setZoom(Math.max(MIN_ZOOM, zoom - BUTTON_ZOOM_STEP))
                }
              />
              <InputSlider
                value={zoom}
                min={MIN_ZOOM}
                max={MAX_ZOOM}
                step={SLIDER_ZOOM_STEP}
                hideLabels
                aria-label={strings.imageZoom}
                onValueChange={setZoom}
              />
              <Button
                icon={SvgPlus}
                prominence="tertiary"
                size="sm"
                aria-label={strings.imageZoomIn}
                disabled={zoom >= MAX_ZOOM}
                onClick={() =>
                  setZoom(Math.min(MAX_ZOOM, zoom + BUTTON_ZOOM_STEP))
                }
              />
            </Section>
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            left={
              <Button
                prominence="tertiary"
                onClick={() => {
                  setCrop(INITIAL_CROP);
                  setZoom(MIN_ZOOM);
                }}
              >
                {strings.imageCropReset}
              </Button>
            }
            cancel={
              <Button
                prominence="secondary"
                onClick={onCancel}
                disabled={isSaving}
              >
                {strings.imageCropCancel}
              </Button>
            }
            submit={
              <Button
                disabled={isSaving || !cropPixels}
                onClick={() => void handleSave()}
              >
                {strings.imageCropSave}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
