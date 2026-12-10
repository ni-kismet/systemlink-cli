import { createRoot } from "react-dom/client";
import { RouterProvider } from "@tanstack/react-router";
import { router } from "./app/app";
import { getSystemLinkLanguage } from "./app/core/systemlink/systemlink-locale";
import "./styles.scss";

document.documentElement.lang = getSystemLinkLanguage();
const root = document.getElementById("root");
if (!root) {
  throw new Error("The application root element is missing.");
}
createRoot(root).render(<RouterProvider router={router} />);
