"use client";

import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import {
  Button,
  CopyButton,
  Divider,
  InputCheckbox,
  InputTextArea,
  Popover,
  ShadowDiv,
  Tag,
  Text,
} from "@opal/components";
import { SvgArrowRight, SvgClipboard } from "@opal/icons";
import { Section } from "@opal/layouts";
import {
  readTaskBoxes,
  sameTaskBoxes,
  type TaskBox,
} from "@/lib/richInputMarks";
import {
  AGENT_AVATAR_HOST_ATTR,
  getPasteTilePreview,
  type PasteTile,
} from "@/lib/richInputTile";
import { useAgents } from "@/lib/agents/hooks";
import type { ComposedMention } from "@/lib/chat/types";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";

/** How long the pointer rests on a tile before its text opens, and how long
 * it can be off the tile and the popover before the text closes, in ms. */
const HOVER_OPEN_MS = 200;
const HOVER_CLOSE_MS = 150;

interface TaskBoxesProps {
  /** The task boxes of the input, as `useContentEditable` lists them. */
  boxes: TaskBox[];
  /** Checks or clears a box. Without it, the check boxes only show. */
  onToggle?: (box: TaskBox) => void;
  /** The input is locked (e.g. while it submits): a box does not change. */
  disabled?: boolean;
}

/** Draws a check box over each task box. Render it in the positioned
 * element that gave the places of the boxes. The text of a box stays in the
 * page. */
export function TaskBoxes({
  boxes,
  onToggle,
  disabled = false,
}: TaskBoxesProps) {
  const t = useTranslations("chat.input");
  return boxes.map((box, index) => (
    <div
      key={index}
      inert={!onToggle || disabled}
      // No line height, so the check box sets the height of its line.
      className="absolute leading-[0]"
      style={{ top: box.top, left: box.left }}
      role="presentation"
      // The input keeps the focus and its caret.
      onMouseDown={(event) => event.preventDefault()}
    >
      <InputCheckbox
        checked={box.done}
        onCheckedChange={() => onToggle?.(box)}
        // A box in selected text shows as selected.
        interaction={box.selected ? "hover" : "rest"}
        aria-label={t("richTile.taskBox.ariaLabel", { text: box.label })}
      />
    </div>
  ));
}

interface SentTaskBoxesProps {
  /** The element that holds the sent text. It must be positioned. */
  root: HTMLElement | null;
  /** The sent text. A change of it can move a task box. */
  text: string;
}

/** Draws a check box over each task box of sent text. Render it in `root`. */
export function SentTaskBoxes({ root, text }: SentTaskBoxesProps) {
  const [boxes, setBoxes] = useState<TaskBox[]>([]);
  useLayoutEffect(() => {
    if (!root) return;
    const measure = () => {
      const next = readTaskBoxes(root, root);
      setBoxes((current) => (sameTaskBoxes(current, next) ? current : next));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(root);
    return () => observer.disconnect();
  }, [root, text]);
  return <TaskBoxes boxes={boxes} />;
}

/** Renders each agent tile's avatar into its icon host
 * (`AGENT_AVATAR_HOST_ATTR`), which the input owns. */
export function AgentTileAvatars({
  rootRef,
  mentions,
}: {
  rootRef: RefObject<HTMLElement | null>;
  mentions: readonly ComposedMention[];
}) {
  const { agents } = useAgents();
  const [hosts, setHosts] = useState<HTMLElement[]>([]);
  useLayoutEffect(() => {
    const root = rootRef.current;
    if (!root) {
      setHosts([]);
      return;
    }
    const read = () => {
      const next = Array.from(
        root.querySelectorAll<HTMLElement>(`[${AGENT_AVATAR_HOST_ATTR}]`)
      );
      // The avatars' own nodes change the input too: an equal list keeps
      // its identity, so they cause no render.
      setHosts((previous) =>
        previous.length === next.length &&
        previous.every((host, index) => host === next[index])
          ? previous
          : next
      );
    };
    read();
    // Code that replaces the input's nodes, such as a transcript, keeps the
    // same mentions: the hosts are read again when the nodes change.
    const observer = new MutationObserver(read);
    observer.observe(root, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [rootRef, mentions]);
  return hosts.map((host) => {
    const id = Number(host.getAttribute(AGENT_AVATAR_HOST_ATTR));
    const agent = agents.find((each) => each.id === id);
    if (!agent) return null;
    return createPortal(
      <span className="rich-input-tile-avatar">
        <AgentAvatar agent={agent} size={14} />
      </span>,
      host,
      `agent-avatar-${tileKey(host)}`
    );
  });
}

interface PasteTilesProps {
  /** The paste tiles in the input, as `useContentEditable` lists them. */
  tiles: PasteTile[];
  /** The tile that the keyboard opened, if any. */
  openTile: HTMLElement | null;
  onRemove: (tile: HTMLElement) => void;
  onTextChange: (tile: HTMLElement, text: string) => void;
  onExpand: (tile: HTMLElement) => void;
  /** Closes the tile that the keyboard opened and returns to the input. */
  onDismiss: () => void;
  /** The input is locked (e.g. while it submits): a tile does not open, and
   *  its text and the tile itself cannot change. */
  disabled?: boolean;
}

// A paste tile is a DOM node that the input owns, because React does not
// render the children of a contentEditable. Each tile gets a stable key so
// that its popover keeps its state while the input changes around it.
const tileKeys = new WeakMap<HTMLElement, string>();
let nextTileKey = 0;

function tileKey(element: HTMLElement): string {
  let key = tileKeys.get(element);
  if (!key) {
    key = `paste-tile-${nextTileKey++}`;
    tileKeys.set(element, key);
  }
  return key;
}

/** Renders each paste tile of the input into its own DOM node. */
export function PasteTiles({ tiles, ...props }: PasteTilesProps) {
  return tiles.map((tile) =>
    createPortal(
      <PasteTileView tile={tile} {...props} />,
      tile.element,
      tileKey(tile.element)
    )
  );
}

interface PasteTileViewProps extends Omit<PasteTilesProps, "tiles"> {
  tile: PasteTile;
}

function PasteTileView({
  tile,
  openTile,
  onRemove,
  onTextChange,
  onExpand,
  onDismiss,
  disabled = false,
}: PasteTileViewProps) {
  const t = useTranslations("chat.input");
  const [hovered, setHovered] = useState(false);
  // Held open by a click or by focus in the popover, where the pointer can
  // leave while the user edits the text.
  const [pinned, setPinned] = useState(false);
  const timerRef = useRef<number | null>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const fromKeyboard = openTile === tile.element;
  const open = !disabled && (fromKeyboard || hovered || pinned);
  // The popover takes focus only when it opens. Text that is already open
  // under the pointer stays open when the keyboard opens the tile, so the
  // text area gets focus here.
  useEffect(() => {
    if (fromKeyboard) contentRef.current?.querySelector("textarea")?.focus();
  }, [fromKeyboard]);

  const setHoveredAfter = useCallback((next: boolean, delay: number) => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      setHovered(next);
    }, delay);
  }, []);
  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    },
    []
  );

  // The input marks a selected tile with a class on the tile's DOM node.
  const [selected, setSelected] = useState(false);
  useEffect(() => {
    const host = tile.element;
    const read = () =>
      setSelected(
        host.classList.contains("rich-input-tile-selected") ||
          host.classList.contains("rich-input-tile-in-selection")
      );
    read();
    const observer = new MutationObserver(read);
    observer.observe(host, { attributes: true, attributeFilter: ["class"] });
    const enter = () => setHoveredAfter(true, HOVER_OPEN_MS);
    const leave = () => setHoveredAfter(false, HOVER_CLOSE_MS);
    host.addEventListener("pointerenter", enter);
    host.addEventListener("pointerleave", leave);
    return () => {
      observer.disconnect();
      host.removeEventListener("pointerenter", enter);
      host.removeEventListener("pointerleave", leave);
    };
  }, [tile.element]);

  const close = () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    timerRef.current = null;
    setHovered(false);
    setPinned(false);
    // Focus goes back to the input when the popover or the tile had it: a
    // click on the tile puts focus on its button.
    const focused = document.activeElement;
    if (
      fromKeyboard ||
      contentRef.current?.contains(focused) ||
      tile.element.contains(focused)
    ) {
      onDismiss();
    }
  };

  const lines = tile.text.split("\n").length;

  return (
    <Popover open={open} onOpenChange={(next) => !next && close()}>
      <Popover.Anchor asChild>
        <Tag
          icon={SvgClipboard}
          title={getPasteTilePreview(tile.text)}
          truncate
          // The tag shows its hover look while its text is open and while
          // the keyboard has the tile selected.
          aria-haspopup="dialog"
          data-state={open || selected ? "open" : "closed"}
          tabIndex={-1}
          onClick={() => !disabled && setPinned(true)}
          onRemove={() => !disabled && onRemove(tile.element)}
          removeInTabOrder={false}
        />
      </Popover.Anchor>
      <Popover.Content
        ref={contentRef}
        align="start"
        width={120}
        padding={0}
        aria-label={t("pasteTilePopover.dialog.ariaLabel")}
        data-testid="paste-tile-popover"
        onPointerEnter={() => setHoveredAfter(true, 0)}
        onPointerLeave={() => setHoveredAfter(false, HOVER_CLOSE_MS)}
        onFocus={() => setPinned(true)}
        // A tile that opens under the pointer must not take the caret out
        // of the input.
        onOpenAutoFocus={(event) => {
          if (!fromKeyboard) event.preventDefault();
        }}
        onCloseAutoFocus={(event) => event.preventDefault()}
      >
        {/* The text area holds the padding, so the text scrolls to the
            edges of the popover. */}
        <ShadowDiv
          variant={{ top: "shadow", bottom: "mask" }}
          className="max-h-72"
        >
          <InputTextArea
            variant="internal"
            mono
            autoResize
            rows={2}
            defaultValue={tile.text}
            onChange={(event) => onTextChange(tile.element, event.target.value)}
          />
        </ShadowDiv>
        <Divider paddingParallel={0} paddingPerpendicular={0} />
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          padding={[1, 1, 1, 2]}
        >
          <Text font="secondary-body" color="text-03">
            {lines > 1
              ? t("pasteTilePopover.size.lines", { count: lines })
              : t("pasteTilePopover.size.characters", {
                  count: tile.text.length,
                })}
          </Text>
          <Section flexDirection="row" width="fit" gap={1}>
            <CopyButton
              getCopyText={() => tile.text}
              prominence="tertiary"
              size="sm"
            />
            <Button
              prominence="tertiary"
              size="sm"
              rightIcon={SvgArrowRight}
              onClick={() => onExpand(tile.element)}
              tooltip={t("pasteTilePopover.expandButton.tooltip")}
              tooltipSide="end"
            >
              {t("pasteTilePopover.expandButton.label")}
            </Button>
          </Section>
        </Section>
      </Popover.Content>
    </Popover>
  );
}
