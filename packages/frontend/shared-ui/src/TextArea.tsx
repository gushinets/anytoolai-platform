"use client";

import { forwardRef, useRef, type TextareaHTMLAttributes } from "react";
import styles from "./field.module.css";

export type TextAreaProps = TextareaHTMLAttributes<HTMLTextAreaElement>;

export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea(
  { className, onKeyDown, onKeyUp, onBlur, ...props },
  ref,
) {
  // Focus can arrive from a button while Enter is still down, even on a newly mounted form.
  const enterStartedHere = useRef(false);
  return (
    <textarea
      ref={ref}
      {...props}
      className={[styles.field, className].filter(Boolean).join(" ")}
      onKeyDown={event => {
        if (event.key === "Enter") {
          if (!event.repeat) enterStartedHere.current = true;
          else if (!enterStartedHere.current) event.preventDefault();
        }
        onKeyDown?.(event);
      }}
      onKeyUp={event => {
        if (event.key === "Enter") enterStartedHere.current = false;
        onKeyUp?.(event);
      }}
      onBlur={event => {
        enterStartedHere.current = false;
        onBlur?.(event);
      }}
    />
  );
});
