import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Input } from "../src/Input";
import { Select } from "../src/Select";
import { TextArea } from "../src/TextArea";

afterEach(() => {
  cleanup();
});

describe("field components", () => {
  it("TextArea forwards id, disabled, and aria-invalid so label association and validation still work", () => {
    render(
      <>
        <label htmlFor="task">Task</label>
        <TextArea id="task" disabled aria-invalid />
      </>,
    );
    const field = screen.getByLabelText("Task") as HTMLTextAreaElement;
    expect(field.disabled).toBe(true);
    expect(field.getAttribute("aria-invalid")).toBe("true");
  });

  it("TextArea accepts Enter repeats only during a press that started in this field", () => {
    const onKeyDown = vi.fn();
    const onKeyUp = vi.fn();
    const onBlur = vi.fn();
    render(<TextArea onKeyDown={onKeyDown} onKeyUp={onKeyUp} onBlur={onBlur} />);
    const field = screen.getByRole("textbox");
    const repeat = () => fireEvent.keyDown(field, { key: "Enter", repeat: true });
    field.focus();
    expect(repeat()).toBe(false);
    expect(fireEvent.keyDown(field, { key: "Enter" })).toBe(true);
    fireEvent.keyUp(field, { key: "Shift" });
    expect(repeat()).toBe(true);
    fireEvent.keyUp(field, { key: "Enter" });
    expect(repeat()).toBe(false);
    expect(fireEvent.keyDown(field, { key: "ArrowDown", repeat: true })).toBe(true);
    expect(onKeyDown).toHaveBeenCalledTimes(5);
    expect(onKeyUp).toHaveBeenCalledTimes(2);

    fireEvent.keyDown(field, { key: "Enter" });
    field.blur();
    field.focus();
    expect(repeat()).toBe(false);
    expect(onBlur).toHaveBeenCalledOnce();
  });

  it("TextArea keeps a local Enter press across renders and forgets it on remount", () => {
    const { rerender } = render(<TextArea key="first" />);
    const first = screen.getByRole("textbox");
    first.focus();
    fireEvent.keyDown(first, { key: "Enter" });
    rerender(<TextArea key="first" rows={5} />);
    expect(fireEvent.keyDown(first, { key: "Enter", repeat: true })).toBe(true);
    rerender(<TextArea key="next" />);
    const next = screen.getByRole("textbox");
    next.focus();
    expect(fireEvent.keyDown(next, { key: "Enter", repeat: true })).toBe(false);
  });

  it("Input forwards standard props", () => {
    render(
      <>
        <label htmlFor="lang">Language</label>
        <Input id="lang" value="en" onChange={() => {}} />
      </>,
    );
    expect((screen.getByLabelText("Language") as HTMLInputElement).value).toBe("en");
  });

  it("Select renders its options and forwards value/disabled", () => {
    render(
      <>
        <label htmlFor="tone">Tone</label>
        <Select id="tone" value="warm" disabled onChange={() => {}}>
          <option value="warm">warm</option>
        </Select>
      </>,
    );
    const field = screen.getByLabelText("Tone") as HTMLSelectElement;
    expect(field.value).toBe("warm");
    expect(field.disabled).toBe(true);
  });
});

describe("field minimum height", () => {
  it("keeps the 44px minimum at zero specificity so a product class can override it in any CSS order", async () => {
    const { readFileSync } = await import("node:fs");
    const { resolve } = await import("node:path");
    const css = readFileSync(resolve(process.cwd(), "src/field.module.css"), "utf8");

    expect(css).toMatch(/:where\(\.field\)\s*\{[^}]*min-height:\s*44px/);
    expect(css.match(/\.field\s*\{[^}]*\}/)?.[0]).not.toMatch(/min-height/);
  });
});
