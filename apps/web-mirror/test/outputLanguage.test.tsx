import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LOCALES, LOCALE_NAMES } from "../src/i18n";
import {
  AUTO_LANGUAGE,
  isOutputLanguage,
  OutputLanguageField,
} from "../src/products/shared/OutputLanguageField";
import {
  isExplicitOutputLanguage,
  OUTPUT_LANGUAGE_NAMES,
  OUTPUT_LANGUAGES,
} from "../src/products/shared/outputLanguages";
import { englishForAllLocales, makeRender } from "./support/renderWithI18n";

const render = makeRender(englishForAllLocales({}));

const PRODUCTS_DIR =
  "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products";

const SCHEMA_LANGUAGE_PATTERNS: ReadonlyArray<{ label: string; relativePath: string; read: (schema: Record<string, unknown>) => string | undefined }> = [
  {
    label: "proposal_ai generate_input language",
    relativePath: "proposal_ai/schemas/generate_input.schema.json",
    read: (schema) => (schema.properties as Record<string, { pattern?: string }>).language?.pattern,
  },
  {
    label: "proposal_ai generate_input profile_language",
    relativePath: "proposal_ai/schemas/generate_input.schema.json",
    read: (schema) => (schema.properties as Record<string, { pattern?: string }>).profile_language?.pattern,
  },
  {
    label: "client_update_writer prepaid_request_input constraints.language",
    relativePath: "client_update_writer/schemas/prepaid_request_input.schema.json",
    read: (schema) =>
      ((schema.properties as Record<string, { properties?: Record<string, { pattern?: string }> }>).constraints
        ?.properties?.language?.pattern),
  },
];

function extractIsoCodesFromPattern(pattern: string): string[] {
  const match = /^\^\(\?:([a-z|]+)\)\(-/.exec(pattern);
  if (!match?.[1]) {
    throw new Error(`Unexpected language schema pattern: ${pattern}`);
  }
  return match[1].split("|");
}

afterEach(cleanup);

describe("OUTPUT_LANGUAGES", () => {
  it.each(SCHEMA_LANGUAGE_PATTERNS)("matches the accepted ISO code set of $label", ({ relativePath, read }) => {
    const here = dirname(fileURLToPath(import.meta.url));
    const schema = JSON.parse(readFileSync(resolve(here, PRODUCTS_DIR, relativePath), "utf8")) as Record<string, unknown>;
    const pattern = read(schema);
    expect(pattern).toBeTypeOf("string");
    const backendCodes = extractIsoCodesFromPattern(pattern!);
    expect([...OUTPUT_LANGUAGES].sort()).toEqual([...backendCodes].sort());
  });

  it("includes every UI locale with its canonical endonym while remaining decoupled from UI LOCALES", () => {
    expect(OUTPUT_LANGUAGES.length).toBeGreaterThan(LOCALES.length);
    for (const locale of LOCALES) {
      expect(OUTPUT_LANGUAGE_NAMES[locale]).toBe(LOCALE_NAMES[locale]);
    }
    for (const code of OUTPUT_LANGUAGES) {
      expect(OUTPUT_LANGUAGE_NAMES[code].trim().length).toBeGreaterThan(0);
    }
    // Every visible endonym must be unique so users can distinguish options in the selector.
    expect(new Set(Object.values(OUTPUT_LANGUAGE_NAMES)).size).toBe(OUTPUT_LANGUAGES.length);
  });
});

describe("isOutputLanguage / isExplicitOutputLanguage", () => {
  it("accepts auto for isOutputLanguage and every supported explicit code for both guards", () => {
    expect(isOutputLanguage(AUTO_LANGUAGE)).toBe(true);
    expect(isExplicitOutputLanguage(AUTO_LANGUAGE)).toBe(false);
    for (const code of OUTPUT_LANGUAGES) {
      expect(isOutputLanguage(code)).toBe(true);
      expect(isExplicitOutputLanguage(code)).toBe(true);
    }
  });

  it.each([
    "", "xx", "EN", "NL", "en-US", "nl-NL", " nl", "toString", "__proto__", "constructor", "hasOwnProperty",
    null, undefined, 42, {},
  ])("rejects %j, including unsupported codes, region tags, and prototype keys", (value) => {
    expect(isOutputLanguage(value)).toBe(false);
    expect(isExplicitOutputLanguage(value)).toBe(false);
  });
});

describe("OutputLanguageField", () => {
  it("offers Auto plus every supported explicit output language and selects non-UI codes", () => {
    const onChange = vi.fn();
    render(
      <OutputLanguageField
        id="test-output-language"
        label="Output language"
        autoLabel="Same as source"
        help="Choose a language."
        value={AUTO_LANGUAGE}
        disabled={false}
        onChange={onChange}
        className="group"
        helpClassName="help"
      />,
    );
    const select = screen.getByLabelText("Output language") as HTMLSelectElement;
    const options = within(select).getAllByRole("option") as HTMLOptionElement[];
    expect(options).toHaveLength(OUTPUT_LANGUAGES.length + 1);
    expect(options[0]!.value).toBe(AUTO_LANGUAGE);
    expect(options[0]!.textContent).toBe("Same as source");
    expect(options.slice(1).map((option) => option.value)).toEqual([...OUTPUT_LANGUAGES]);
    expect(options.slice(1).map((option) => option.lang)).toEqual([...OUTPUT_LANGUAGES]);

    for (const code of ["nl", "sv", "tr", "no", "uk", "ja"] as const) {
      fireEvent.change(select, { target: { value: code } });
      expect(onChange).toHaveBeenLastCalledWith(code);
    }
  });
});
