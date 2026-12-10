import { afterEach, expect, it, vi } from "{{TEST_IMPORT}}";
import { loadAssets } from "./systemlink";
import { getSystemLinkLanguage } from "./systemlink-locale";

afterEach(() => vi.unstubAllGlobals());

function mockServer(body: unknown, status = 200): ReturnType<typeof vi.fn> {
  vi.stubGlobal("window", {
    location: { origin: "https://systemlink.invalid" },
    sessionStorage: { getItem: () => "test-only-key" },
  });
  const fetch = vi.fn().mockResolvedValue(
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    }),
  );
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

it("queries the current origin with the selected auth and maps asset records", async () => {
  const fetch = mockServer({
    assets: [{ id: "asset-1", name: "Scope", modelName: "PXI", serialNumber: "123" }],
  });
  const signal = new AbortController().signal;
  await expect(loadAssets(signal)).resolves.toEqual([
    { id: "asset-1", name: "Scope", model: "PXI", serialNumber: "123" },
  ]);
  const request = fetch.mock.calls[0]?.[0];
  expect(request).toBeInstanceOf(Request);
  expect(request.url).toBe("https://systemlink.invalid/niapm/v1/query-assets");
  expect(await request.json()).toEqual({ take: 25 });
  const authMode: string = "{{AUTH_MODE}}";
  expect(request.credentials).toBe(authMode === "same-origin" ? "include" : "omit");
  expect(request.headers.get("x-ni-api-key")).toBe(authMode === "api-key" ? "test-only-key" : null);
});

it("surfaces HTTP failures instead of showing an empty table", async () => {
  mockServer({ message: "Access denied" }, 403);
  await expect(loadAssets(new AbortController().signal)).rejects.toThrow("HTTP 403");
});

it("surfaces network failures instead of showing an empty table", async () => {
  const fetch = mockServer({});
  fetch.mockRejectedValue(new TypeError("Network unavailable"));
  await expect(loadAssets(new AbortController().signal)).rejects.toThrow("Could not reach");
});

it("requires a session key in API-key mode before making a request", async () => {
  const fetch = mockServer({ assets: [] });
  vi.stubGlobal("window", {
    location: { origin: "https://systemlink.invalid" },
    sessionStorage: { getItem: () => null },
  });
  const authMode: string = "{{AUTH_MODE}}";
  if (authMode === "api-key") {
    await expect(loadAssets(new AbortController().signal)).rejects.toThrow("sessionStorage");
    expect(fetch).not.toHaveBeenCalled();
  } else {
    await expect(loadAssets(new AbortController().signal)).resolves.toEqual([]);
  }
});

it("distinguishes empty assets from malformed responses", async () => {
  mockServer({ assets: [] });
  await expect(loadAssets(new AbortController().signal)).resolves.toEqual([]);
  mockServer({});
  await expect(loadAssets(new AbortController().signal)).rejects.toThrow(
    "expected an assets array",
  );
  mockServer({ assets: [{}] });
  await expect(loadAssets(new AbortController().signal)).rejects.toThrow("without an ID");
});

it("uses the SystemLink language preference before browser language", () => {
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => (key === "language" ? "de-DE" : null),
  });
  vi.stubGlobal("navigator", { languages: ["fr-FR"] });
  expect(getSystemLinkLanguage()).toBe("de");
});
