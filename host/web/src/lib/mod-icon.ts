import type { IconName } from "#web/components/Icon.svelte";

// The icon each of ROTORLINK's own mods shows wherever a mod is listed; any other mod has the
// puzzle piece.
const ICONS: Record<string, IconName> = {
  aircraft_list: "filter", analog: "goggles", background: "image", network: "globe", osd_fonts: "file",
  pcdisplay: "monitor", screencast: "play", screenrec: "record", sounds: "bolt",
};

export const modIcon = (id: string): IconName => ICONS[id] ?? "puzzle";
