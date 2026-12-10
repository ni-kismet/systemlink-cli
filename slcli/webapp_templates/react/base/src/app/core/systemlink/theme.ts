import type { Theme } from "@ni/nimble-react/theme-provider";

function readTheme(value: string | null): Theme | undefined {
  return value === "light" || value === "dark" || value === "color" ? value : undefined;
}

export function observeTheme(onChange: (theme: Theme) => void, autoSync: boolean): () => void {
  let parentProvider: Element | null = null;
  try {
    if (window.parent !== window) {
      parentProvider = window.parent.document.querySelector("nimble-theme-provider");
    }
  } catch (error) {
    console.warn("SystemLink theme is inaccessible; using the standalone theme.", error);
  }
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const update = (): void =>
    onChange(
      readTheme(parentProvider?.getAttribute("theme") ?? null) ??
        readTheme(new URLSearchParams(window.location.search).get("theme")) ??
        (media.matches ? "dark" : "light"),
    );
  update();
  if (!autoSync) {
    return () => {};
  }
  const observer = new MutationObserver(update);
  if (parentProvider) {
    observer.observe(parentProvider, { attributes: true, attributeFilter: ["theme"] });
  }
  media.addEventListener("change", update);
  return () => {
    observer.disconnect();
    media.removeEventListener("change", update);
  };
}
