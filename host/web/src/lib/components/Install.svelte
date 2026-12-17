<script lang="ts">
  // Install (or change the mods): the mods to choose from, already ticked as recommended,
  // one primary action, Install. "Try" (until the goggles restart) is the secondary one; on
  // previews it is also offered over an installed version.
  import { goto } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { app, localModIds } from "#web/app.svelte.ts";
  import { isAlpha, isCore, modMaturity, requiredIds, supportsFirmware, type Manifest } from "#core/mod/manifest.ts";
  import { device } from "#core/contract.ts";
  import { IS_DEV, MARKETPLACE, PREVIEW_PR, SOURCE } from "#web/site.ts";
  import Icon from "./Icon.svelte";
  import { modIcon } from "#web/mod-icon.ts";
  import MarketplaceInstall from "./MarketplaceInstall.svelte";
  import ExperimentalWarning from "./ExperimentalWarning.svelte";

  const preview = SOURCE === "preview";

  const mods = $derived(
    (app.bundle?.meta.mods ?? []).filter((m) =>
      !isCore(m.manifest.id) && (app.devMode || PREVIEW_PR !== undefined || !isAlpha(m.manifest))),
  );
  let chosen = $state<string[]>(app.selection());
  /** What the chosen mods require (the install adds it whatever its box says): id → the name of a mod that needs it */
  const required = $derived.by(() => {
    const byId = new Map((app.bundle?.meta.mods ?? []).map((m) => [m.manifest.id, m.manifest]));
    const out = new Map<string, string>();
    const add = (m: Manifest | undefined) => {
      for (const r of m ? requiredIds(m) : []) if (!isCore(r) && !out.has(r)) { out.set(r, m!.name); add(byId.get(r)); }
    };
    for (const id of chosen) add(byId.get(id));
    return out;
  });
  /** What the install adds, counted from the whole bundle: a chosen alpha mod stays chosen with Developer mode off */
  const picked = $derived(
    (app.bundle?.meta.mods ?? []).filter((m) => !isCore(m.manifest.id) && (chosen.includes(m.manifest.id) || required.has(m.manifest.id))),
  );
  const selected = $derived(picked.length);
  const hidden = $derived(picked.filter((m) => !mods.some((x) => x.manifest.id === m.manifest.id)).length);
  const reinstall = $derived(!!app.status?.installed);
  const blocked = $derived(!!app.busy);
  const icon = (m: Manifest) => modIcon(m.id);

  function toggle(id: string, on: boolean) {
    chosen = on ? [...new Set([...chosen, id])] : chosen.filter((x) => x !== id);
  }
  const go = (ram: boolean) => app.install([...new Set([...chosen, ...required.keys()])], { ram });
</script>

{#if localModIds.length || MARKETPLACE && (app.status?.mods?.some((mod) => mod.kind !== "core") ||
    (app.bundle && !app.bundle.meta.mods.some((mod) => !isCore(mod.manifest.id))))}
  <MarketplaceInstall />
{:else}
<div class="stack">
  {#if app.legacy?.running}
    <div class="note warn">
      <Icon name="alert" />
      <strong>The older mod framework natartos is running.</strong>
      <span>Restart the goggles (it doesn't start by itself), then connect again.</span>
    </div>
  {:else if app.legacy?.present}
    <div class="note plain">
      <Icon name="info" />
      <strong>natartos{app.legacy.version ? ` ${app.legacy.version}` : ""} is on the goggles.</strong>
      <span>Installing ROTORLINK replaces it. Trying first leaves it alone.</span>
    </div>
  {/if}

  {#if !reinstall}
    <ExperimentalWarning />
  {/if}

  <!-- the loadout: the mods as rows, and beside them (a bar at the foot on narrow screens) what
       the install takes, with the actions -->
  <div class="loadout">
    <div class="card main hud">
      <div class="stack tight">
        <span class="eyebrow">{reinstall ? "Your mods" : "Ready to install"}</span>
        <h2>{reinstall ? "Choose your mods" : "Install ROTORLINK"} <span class="ver">{app.bundle?.meta.version ?? ""}</span></h2>
      </div>
      <p class="muted">
        {#if preview}
          {IS_DEV ? "This development build may be unstable." : "This is a preview of unreviewed code."} "Try" runs it until the goggles restart; nothing stays on them.
        {:else if reinstall}
          The goggles' menu restarts once with the new choice. Your settings stay.
        {:else}
          The mods start right away and appear in the goggles' menu. They run until you switch the goggles off; you can
          make them start by themselves afterwards.
        {/if}
      </p>

      <ul class="mods" aria-label="Mods">
        {#each mods as m (m.manifest.id)}
          {@const x = m.manifest}
          {@const needed = required.get(x.id)}
          {@const on = chosen.includes(x.id) || !!needed}
          <li>
            <label class="mod" class:on>
              <input type="checkbox" checked={on} disabled={!!needed} onchange={(e) => toggle(x.id, e.currentTarget.checked)} />
              <span class="tick" aria-hidden="true"><Icon name="check" size={16} /></span>
              <span class="mico"><Icon name={icon(x)} size={22} /></span>
              <span class="body">
                <span class="name"><strong>{x.name}</strong>
                  {#if x.default}<span class="pill accent">Recommended</span>{/if}
                  {#if modMaturity(x) !== "stable"}<span class="pill warn">{modMaturity(x).toUpperCase()}</span>{/if}</span>
                <span class="muted small">{x.summary}</span>
                {#if needed}<span class="small">Required by {needed}: installed with it.</span>{/if}
                {#if x.schema === 3 && (!app.fw?.version || !supportsFirmware(x, device.platform, app.fw.version))}
                  <span class="small warn">Requires platform / firmware: {Object.entries(x.platforms).map(([platform, range]) => `${platform} ${range}`).join(", ")}.</span>
                {:else if x.schema === 2 && x.firmware && app.fw?.status === "supported" && app.fw.version && !x.firmware.includes(app.fw.version)}
                  <span class="small warn">Tested on firmware {x.firmware.join(", ")} only.</span>
                {/if}
              </span>
            </label>
          </li>
        {/each}
      </ul>

      {#if hidden}
        <p class="muted small" data-testid="hidden-selection">
          {hidden} chosen alpha mod{hidden === 1 ? " is" : "s are"} not listed while Developer mode is off, and
          {hidden === 1 ? "is" : "are"} installed with the rest.
        </p>
      {/if}
    </div>

    <aside class="card summary" aria-label="Install">
      <span class="eyebrow">Loadout</span>
      <div class="count"><strong>{selected}</strong><span class="muted">mod{selected === 1 ? "" : "s"}</span></div>
      {#if picked.length}
        <ul class="picked">{#each picked as m (m.manifest.id)}<li><Icon name={icon(m.manifest)} size={15} /> {m.manifest.name}</li>{/each}</ul>
      {/if}
      <!-- natartos running: nothing can be installed until the goggles restart (see the note above) -->
      {#if !app.legacy?.running}
      <div class="actions">
        <button class="primary big" onclick={() => go(false)} disabled={blocked}>
          <Icon name="download" /> {reinstall ? `Install ${selected} mod${selected === 1 ? "" : "s"}` : "Install"}
        </button>
        <!-- not when installed (outside previews): a try would hide the installed mods until the next restart -->
        {#if !reinstall || preview}<button class="big ghost" onclick={() => go(true)} disabled={blocked}>Just try it (until restart)</button>{/if}
        {#if reinstall}<button class="ghost" onclick={() => { app.screen = "overview"; void goto(resolve("/app")); }} disabled={!!app.busy}>Cancel</button>{/if}
      </div>
      {/if}
      <p class="small muted">{selected - hidden} of {mods.length} selected. The display and menu services come with every install.</p>
    </aside>
  </div>

  {#if app.lines.length}
    <details class="small"><summary>Connection details</summary><pre class="log">{app.lines.join("\n")}</pre></details>
  {/if}
</div>
{/if}

<style>
  .loadout { display: grid; gap: 20px; align-items: start; }
  @media (min-width: 980px) {
    .loadout { grid-template-columns: minmax(0, 1fr) 300px; }
    .summary { position: sticky; top: 16px; }
  }
  .main { padding: 26px; gap: 18px; }
  .tight { gap: 4px; }
  .ver { color: var(--muted); font-weight: 500; font-size: 0.7em; }
  /* one row per mod, split by hairlines: the tick first, as on a checklist */
  .mods { list-style: none; margin: 0; padding: 0; display: grid; border-top: 1px solid var(--line); }
  .mods li { border-bottom: 1px solid var(--line); }
  .mod { display: flex; gap: 14px; align-items: flex-start; padding: 14px 12px; cursor: pointer; min-height: 44px; position: relative;
    transition: background-color 0.15s; }
  .mod:hover { background: color-mix(in srgb, var(--surface-2) 70%, transparent); }
  .mod.on { background: color-mix(in srgb, var(--accent-soft) 45%, transparent); box-shadow: inset 3px 0 var(--accent); }
  .mod input { position: absolute; opacity: 0; width: 1px; height: 1px; }
  .mod:has(input:focus-visible) { outline: 2px solid var(--accent); outline-offset: -2px; }
  .mico { display: inline-grid; place-items: center; width: 40px; height: 40px; color: var(--muted); flex: none; background: var(--surface-2);
    clip-path: polygon(8px 0, calc(100% - 8px) 0, 100% 8px, 100% calc(100% - 8px), calc(100% - 8px) 100%, 8px 100%, 0 calc(100% - 8px), 0 8px); }
  .on .mico { background: var(--accent-soft); color: var(--accent); }
  .body { display: grid; gap: 3px; flex: 1; min-width: 0; }
  .name { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .tick { width: 24px; height: 24px; margin-top: 8px; border-radius: var(--r-tag); border: 1.5px solid var(--line-strong); display: inline-grid; place-items: center; flex: none; color: transparent; }
  .on .tick { background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
  .warn { color: var(--warn); }
  /* the loadout's summary: the count large, the chosen mods, the actions stacked */
  .summary { padding: 22px; gap: 14px; box-shadow: var(--shadow-lg); }
  .count { display: flex; align-items: baseline; gap: 8px; }
  .count strong { font: 600 44px/1 var(--f-display); font-stretch: 112%; color: var(--accent); }
  .picked { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; font-size: 14px; }
  .picked li { display: flex; gap: 8px; align-items: center; }
  .picked :global(svg) { color: var(--accent); flex: none; }
  .actions { display: grid; gap: 8px; }
  .actions button { width: 100%; }
  .summary > p { margin: 0; }
  @media (max-width: 979px) {
    /* a bar at the foot of the screen while the list scrolls: the count and the actions */
    .summary { position: sticky; bottom: 0; z-index: 2; padding: 14px 18px max(14px, env(safe-area-inset-bottom, 0px));
      background: color-mix(in srgb, var(--surface) 94%, transparent); backdrop-filter: blur(6px); }
    .picked, .summary > .eyebrow { display: none; }
    .count strong { font-size: 30px; }
  }
  @media (min-width: 600px) and (max-width: 979px) {
    .summary { grid-template-columns: auto 1fr; align-items: center; column-gap: 20px; }
    .actions { grid-auto-flow: column; grid-auto-columns: 1fr; }
    .summary > p { grid-column: 1 / -1; }
  }
  @media (max-width: 600px) {
    .main { padding: 18px; }
    .mod { padding: 12px 8px; gap: 12px; }
    .mico { width: 34px; height: 34px; }
    .summary { gap: 10px; }
    .actions .big { min-height: 48px; }
  }
</style>
