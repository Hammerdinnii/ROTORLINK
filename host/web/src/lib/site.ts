// What this build of the site is, fixed at build time: where it comes from (CI sets the VITE_RL_*
// variables) and which mod bundle belongs to it (vite.config.ts hashes static/bundle/).
import type { Source } from "#core/bundle.ts";

/** package.json's version plus the build's suffix, as the mod bundle gets it (vite.config.ts) */
export const VERSION: string = import.meta.env.VITE_RL_VERSION;

/** "official" on the production site, "preview" on PR and main development builds. */
export const SOURCE: Source = import.meta.env.VITE_RL_SOURCE === "preview" ? "preview" : "official";
export const IS_DEV = SOURCE === "preview" && import.meta.env.VITE_RL_DEV === "1";
export const PREVIEW_PR: string | undefined = import.meta.env.VITE_RL_PR || undefined;
/** the pull request's title when the preview was built (shown in the preview banner) */
export const PREVIEW_TITLE: string | undefined = import.meta.env.VITE_RL_PR_TITLE?.trim() || undefined;
/** this site's source repository (CI sets it) */
export const SOURCE_URL: string | undefined = import.meta.env.VITE_RL_REPO || undefined;
/** the pull request a preview was built from */
export const PREVIEW_URL: string | undefined = PREVIEW_PR && SOURCE_URL ? `${SOURCE_URL}/pull/${PREVIEW_PR}` : undefined;

/** the mod bundle, relative to the base path (copied into static/ by `rl web` and CI) */
export const BUNDLE_PATH = "bundle/rotorlink.zip";
/** A mod marketplace (a mod proxy) this build was pointed at. Without one, which is ROTORLINK's
 *  default, the mods come in the site's own bundle and are installed with the classic screen. */
export const MARKETPLACE: boolean = !!import.meta.env?.VITE_RL_MOD_PROXY;
/** sha256 of the bundle this build was made with; null when it was built without one */
export const BUNDLE_SHA256: string | null = import.meta.env.VITE_RL_BUNDLE_SHA256 || null;

/** the project's main site and GitHub home (linked, never embedded: no third-party requests) */
export const SITE_URL = "https://hammerdinnii.github.io/ROTORLINK";
export const REPO_URL = "https://github.com/Hammerdinnii/ROTORLINK";
