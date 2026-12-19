// Installable app: the web app manifest and its icons. Both are prerendered endpoints
// (routes/manifest.webmanifest, routes/icons/[file]), so a preview can say so in its name and
// colour. The icons are files in lib/icons, rendered from docs/assets by tools/brand_assets.py.

/** Tokens from app.css (:root, light scheme) and its dark scheme; a test keeps them equal. */
export const COLORS = {
  bg: "#f3f1ec",
  warn: "#8a5300",
  warnSoft: "#fbefd8",
} as const;
export const DARK = { bg: "#0a0d12", warnSoft: "#33270f" } as const;

/** What Chrome needs to install (a 192 and a 512 px icon) plus a maskable one for Android's
 *  icon shapes. PNG, not SVG: Android's installed apps (WebAPKs) want bitmaps. */
export const ICONS = [
  { file: "icon-192.png", size: 192, purpose: "any" },
  { file: "icon-512.png", size: 512, purpose: "any" },
  { file: "maskable-512.png", size: 512, purpose: "maskable" },
] as const;
export type Icon = (typeof ICONS)[number];

export interface SiteKind {
  preview: boolean;
  pr?: string;
  dev?: boolean;
}

export interface WebManifest {
  name: string;
  short_name: string;
  description: string;
  start_url: string;
  scope: string;
  display: "standalone";
  background_color: string;
  theme_color: string;
  icons: { src: string; sizes: string; type: "image/png"; purpose: Icon["purpose"] }[];
}

/** The manifest. Its URLs are relative to the manifest itself (`<base>/manifest.webmanifest`),
 *  so one file works under any base path (RL_BASE, `rl web --base`). No `id`: it defaults to
 *  start_url, so each base path (and each preview origin) is an app of its own. */
export function webManifest(site: SiteKind): WebManifest {
  const pr = site.pr ? ` #${site.pr}` : "";
  return {
    name: site.preview ? site.dev ? "ROTORLINK development (unstable)" : `ROTORLINK preview${pr} (unchecked code)` : "ROTORLINK",
    short_name: site.preview ? site.dev ? "rl dev" : `rl preview${pr}` : "ROTORLINK",
    description: "Install and manage mods on DJI Goggles 3 over USB.",
    start_url: "app/",
    scope: "./",
    display: "standalone",
    background_color: COLORS.bg,
    theme_color: site.preview ? COLORS.warnSoft : COLORS.bg,
    icons: ICONS.map((i) => ({ src: `icons/${i.file}`, sizes: `${i.size}x${i.size}`, type: "image/png", purpose: i.purpose })),
  };
}

/** The file in lib/icons that holds `icon`: a preview's has the goggles on the warning colour. */
export const iconFile = (icon: Icon, preview = false) => preview ? icon.file.replace(/\.png$/, "-preview.png") : icon.file;
