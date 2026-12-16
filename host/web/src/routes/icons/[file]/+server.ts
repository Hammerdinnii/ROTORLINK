// The app icons (lib/icons, rendered from docs/assets by tools/brand_assets.py), prerendered to
// <base>/icons/<file>; a preview build serves its own, on the warning colour.
import { error } from "@sveltejs/kit";
import { iconFile, ICONS } from "#web/pwa.ts";
import { SOURCE } from "#web/site.ts";
import type { EntryGenerator, RequestHandler } from "./$types";

export const prerender = true;
export const entries: EntryGenerator = () => ICONS.map((i) => ({ file: i.file }));

// inlined into the server build only: the client bundle never carries them
const FILES = import.meta.glob("../../../lib/icons/*.png", { query: "?inline", import: "default", eager: true }) as Record<string, string>;

export const GET: RequestHandler = ({ params }) => {
  const icon = ICONS.find((i) => i.file === params.file);
  if (!icon) error(404, "no such icon");
  const data = FILES[`../../../lib/icons/${iconFile(icon, SOURCE === "preview")}`];
  if (!data?.startsWith("data:image/png;base64,")) error(500, "icon missing from the build");
  return new Response(Uint8Array.from(atob(data.slice(data.indexOf(",") + 1)), (c) => c.charCodeAt(0)), { headers: { "content-type": "image/png" } });
};
