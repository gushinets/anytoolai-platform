import type { ComponentPropsWithRef, KeyboardEvent } from "react";
import { Spinner } from "./Spinner";
import styles from "./Button.module.css";

export type ButtonProps = ComponentPropsWithRef<"button"> & {
  variant?: "primary" | "secondary";
  /** Disables the button and shows a spinner ahead of its label, without changing the label
   * itself -- callers own the phase-specific label text (see `ProductRunPage`). */
  loading?: boolean;
};

// Focus can move to a new action or return after a fast response while Enter is still down.
export function preventRepeatedEnter(event: KeyboardEvent) {
  if (event.key === "Enter" && event.repeat) event.preventDefault();
}

export function Button({ variant = "primary", loading = false, disabled, className, children, onKeyDown, ...props }: ButtonProps) {
  const variantClass = variant === "primary" ? styles.primary : styles.secondary;
  return (
    <button
      type="button"
      {...props}
      onKeyDown={event => {
        preventRepeatedEnter(event);
        onKeyDown?.(event);
      }}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={[styles.button, variantClass, className].filter(Boolean).join(" ")}
    >
      {loading ? <Spinner /> : null}
      {/* Keep React's spinner anchor attached when browser translation replaces label text (ANY-840). */}
      <span className={styles.label}>{children}</span>
    </button>
  );
}
