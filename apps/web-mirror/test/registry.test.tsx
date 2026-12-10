import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { getRegisteredProduct } from "../src/products/registry";
import { TEST_PRODUCT_IDS } from "./fixtures/testProductDefinition";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe("getRegisteredProduct", () => {
  it("returns the enabled Task Finder product", () => {
    expect(getRegisteredProduct("task_finder")?.productId).toBe("task_finder");
  });
  it("returns the enabled ProposalAI product", () => {
    expect(getRegisteredProduct("proposal_ai")?.productId).toBe("proposal_ai");
  });

  it("returns the enabled Client Update Writer product", () => {
    expect(getRegisteredProduct("client_update_writer")?.productId).toBe("client_update_writer");
  });

  it("returns the enabled Brief Decoder product", () => {
    expect(getRegisteredProduct("brief_decoder")?.productId).toBe("brief_decoder");
    expect(getRegisteredProduct("acceptance_builder")?.productId).toBe("acceptance_builder");
  });

  it("registers both Send-Ready scenarios", () => {
    expect(getRegisteredProduct("send_ready")?.scenarioIds).toEqual([
      "send_ready.diagnose_v1", "send_ready.rewrite_v1",
    ]);
  });

  it("allows explicitly enabled Send-Ready", async () => {
    vi.stubEnv("NEXT_PUBLIC_ANYTOOLAI_ENABLED_PRODUCT_IDS", "send_ready");
    vi.resetModules();
    const registry = await import("../src/products/registry");
    expect(registry.getRegisteredProduct("send_ready")?.enabled).toBe(true);
    expect(registry.getRegisteredProduct("proposal_ai")).toBeNull();
  });

  it("returns null for an unknown product id", () => {
    expect(getRegisteredProduct("does_not_exist")).toBeNull();
  });

  it("never registers the test-only product definition as a production product", () => {
    expect(getRegisteredProduct(TEST_PRODUCT_IDS.productId)).toBeNull();
  });

  it("enables every product when the variable is absent", async () => {
    vi.unstubAllEnvs();
    vi.resetModules();
    const registry = await import("../src/products/registry");
    expect(registry.listRegisteredProducts().every((product) => product.enabled)).toBe(true);
  });

  it("keeps the complete list but disables products outside the allowlist", async () => {
    vi.stubEnv("NEXT_PUBLIC_ANYTOOLAI_ENABLED_PRODUCT_IDS", "proposal_ai");
    vi.resetModules();
    const registry = await import("../src/products/registry");
    expect(registry.listRegisteredProducts().map((product) => product.productId)).toEqual(
      expect.arrayContaining(["proposal_ai", "client_update_writer"]),
    );
    expect(registry.getRegisteredProduct("proposal_ai")?.enabled).toBe(true);
    expect(registry.getRegisteredProduct("client_update_writer")).toBeNull();
    expect(registry.getRegisteredProduct("send_ready")).toBeNull();
  });

  it("rejects a live product without a web page", async () => {
    vi.stubEnv("NEXT_PUBLIC_ANYTOOLAI_ENABLED_PRODUCT_IDS", "unregistered_product");
    vi.resetModules();
    await expect(import("../src/products/registry")).rejects.toThrow("unregistered_product");
  });

  it("allows the backend-only kernel demo used by credential-free production smoke", async () => {
    vi.stubEnv("NEXT_PUBLIC_ANYTOOLAI_ENABLED_PRODUCT_IDS", "kernel_demo");
    vi.resetModules();
    const registry = await import("../src/products/registry");
    expect(registry.listRegisteredProducts().every((product) => !product.enabled)).toBe(true);
  });
});

describe("shared runtime boundary", () => {
  // ANY-453: "Common runtime imports no product-specific module or business semantics." The
  // composition layer (registry.ts) is the only place allowed to import products.
  it("ProductRunPage imports no product module", () => {
    // fileURLToPath, not `new URL(..., import.meta.url)`: under the jsdom test environment that
    // global is jsdom's URL class, which Node's fs rejects as "must be of scheme file".
    const here = dirname(fileURLToPath(import.meta.url));
    const source = readFileSync(resolve(here, "../src/products/runtime/ProductRunPage.tsx"), "utf8");
    // `[\s\S]*?` (not `.` with `^$`/`m`), so a genuinely multi-line `import {\n  ...\n} from "...";`
    // (e.g. this file's own ce-kit import) is still captured -- a single-line-anchored regex here
    // previously skipped it silently, so this boundary check never actually inspected that import.
    const imports = source.match(/import[\s\S]*?from "(.*)";/g) ?? [];
    // Self-check that the regex above missed no import statement at all (multi-line or not): every
    // line starting with `import` must belong to exactly one matched import statement. (Not a raw
    // count of `from "` substrings -- a comment can coincidentally contain that text, e.g. this
    // file's own prose quoting a string literal, without being an import.)
    const importStatementCount = (source.match(/^import\b/gm) ?? []).length;
    expect(imports.length).toBe(importStatementCount);
    expect(imports.length).toBeGreaterThan(0);
    for (const line of imports) {
      // From src/products/runtime/, exactly one level up (`../x/...`, not `../../x/...`) is a
      // sibling product directory -- the only way a product module could be reached from here.
      expect(line).not.toMatch(/from "\.\.\/(?!\.\.\/)/);
    }
  });
});
