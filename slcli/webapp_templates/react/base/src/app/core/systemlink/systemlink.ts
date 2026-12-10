import { createClient } from "@ni/systemlink-clients-ts/asset-management/client";
import { queryAssets } from "@ni/systemlink-clients-ts/asset-management";

export type AssetRow = {
  id: string;
  name: string;
  model: string;
  serialNumber: string;
};

export async function loadAssets(signal: AbortSignal): Promise<AssetRow[]> {
  const authMode: string = "{{AUTH_MODE}}";
  const headers = new Headers();
  if (authMode === "api-key") {
    const apiKey = window.sessionStorage.getItem("slcli.webapp.apiKey");
    if (!apiKey) {
      throw new Error("Set slcli.webapp.apiKey in sessionStorage before loading assets.");
    }
    headers.set("x-ni-api-key", apiKey);
  }
  const client = createClient({
    baseUrl: window.location.origin,
    credentials: authMode === "same-origin" ? "include" : "omit",
    headers,
  });
  const { data, response, error } = await queryAssets({
    client,
    body: { take: 25 },
    signal,
  });
  if (!response) {
    throw new Error("Could not reach the asset service. Check your connection or API proxy.", {
      cause: error,
    });
  }
  if (!response.ok) {
    throw new Error(
      `Asset query failed (HTTP ${response.status}). Check server access and asset permissions.`,
    );
  }
  if (!data || !Array.isArray(data.assets)) {
    throw new Error("The asset service returned an invalid response: expected an assets array.");
  }
  return data.assets.map((asset) => {
    if (!asset.id) {
      throw new Error("The asset service returned an asset without an ID.");
    }
    return {
      id: asset.id,
      name: asset.name ?? asset.id,
      model: asset.modelName ?? "",
      serialNumber: asset.serialNumber ?? "",
    };
  });
}
