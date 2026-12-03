"use client";

import React, { useState } from "react";
import { useInterval } from "@opal/hooks";
import "./loading.css";
import { cn } from "@opal/utils";

interface LoadingAnimationProps {
  text?: string;
  size?: "text-sm" | "text-md";
}

export const LoadingAnimation: React.FC<LoadingAnimationProps> = ({
  text,
  size,
}) => {
  const [dots, setDots] = useState("...");

  useInterval(() => {
    setDots((prevDots) => {
      switch (prevDots) {
        case ".":
          return "..";
        case "..":
          return "...";
        case "...":
          return ".";
        default:
          return "...";
      }
    });
  }, 500);

  return (
    <span className="loading-animation inline-flex">
      <span className={cn("mx-auto inline-flex", size)}>
        {text === undefined ? "Thinking" : text}
        <span className="dots">{dots}</span>
      </span>
    </span>
  );
};
