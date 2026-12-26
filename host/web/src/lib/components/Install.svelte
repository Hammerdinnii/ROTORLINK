<script lang="ts">
  // Install (or change the mods): the mods to choose from, already ticked as recommended,
  // one primary action, Install. "Try" (until the goggles restart) is the secondary one; on
  // previews it is also offered over an installed version.
  import { goto } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { app, localModIds } from "#web/app.svelte.ts";
  import { isAlpha, isCore, modMaturity, requiredIds, supportsFirmware, supportsPlatform, type Manifest } from "#core/mod/manifest.ts";
  import { installsEnforcing } from "#core/selinux.ts";
  import { targetPlatform } from "#core/contract.ts";
  import { IS_DEV, MARKETPLACE, PREVIEW_PR, SOURCE } from "#web/site.ts";
  import Icon from "./Icon.svelte";
  import { modIcon } from "#web/mod-icons.ts";
  import InstallSpace from "./InstallSpace.svelte";
  import MarketplaceInstall from "./MarketplaceInstall.svelte";
  import ExperimentalWarning from "./ExperimentalWarning.svelte";

  const preview = SOURCE === "preview";

  const platform = $derived(app.fw?.platform ?? targetPlatform());
  const mods = $derived(
    (app.bundle?.meta.mods ?? []).filter((m) =>
      !isCore(m.manifest.id) && supportsPlatform(m.manifest, platform)
      && (app.devMode || PREVIEW_PR !== undefined || !isAlpha(m.manifest))),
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
  /** Installed mods this version doesn't have: they can't be ticked, and an install removes them */
  const gone = $derived(app.bundle ? (app.status?.mods ?? []).map((m) => m.id)
    .filter((id) => !isCore(id) && !app.bundle!.meta.mods.some((m) => m.manifest.id === id)) : []);
  const blocked = $derived(!!app.busy);
  const enforcing = $derived(installsEnforcing(app.fw));

  function toggle(id: string, on: boolean) {
    chosen = on ? [...new Set([...chosen, id])] : chosen.filter((x) => x !== id);
  }
  const selection = $derived([...new Set([...chosen, ...required.keys()])].filter((id) => !gone.includes(id)));
  const go = (ram: boolean) => app.install(selection, { ram, downgrade: !!app.downgrade });
</script>

{#if localModIds.length || MARKETPLACE && (app.status?.mods?.some((mod) => mod.kind !== "core") ||
    (app.bundle && !app.bundle.meta.mods.some((mod) => !isCore(mod.manifest.id))))}
  <MarketplaceInstall />
{:else}
<div class="stack">
  {#if enforcing}
    <div class="note plain">
      <Icon name="info" />
      <strong>Support for these goggles is experimental.</strong>
      <span>There is no "Try" on them: an install stays until you uninstall it. If the new version does not start, the previous one comes back by itself.</span>
    </div>
  {/if}
  {#if !reinstall}
    <ExperimentalWarning />
  {/if}

  <!-- the mods as cards to tick, and under them, kept at the foot of the screen while the cards
       scroll, what the install takes, with the actions -->
  <div class="loadout">
    <div class="main">
      <div class="stack tight">
        <span class="eyebrow">{reinstall ? "Your mods" : "Ready to install"}</span>
        <h2>{reinstall ? "Choose your mods" : "Install ROTORLINK"} <span class="ver">{app.bundle?.meta.version ?? ""}</span></h2>
      </div>
      <p class="muted intro">
        {#if preview}
          {IS_DEV ? "This development build may be unstable." : "This is a preview of unreviewed code."} "Try" runs it until the goggles restart; nothing stays on them.
        {:else if reinstall}
          The goggles' menu restarts once with the new choice. Your settings stay.
        {:else}
          The mods start right away and appear in the goggles' menu. They run until you switch the goggles off; you can
          make them start by themselves afterwards.
        {/if}
      </p>

      {#if gone.length}
        <div class="note warn" data-testid="gone-mods">
          <Icon name="alert" />
          <strong>Not in this version: {gone.join(", ")}.</strong>
          <span>Installing removes {gone.length === 1 ? "it" : "them"} from the goggles; the settings stay. Cancel to keep {gone.length === 1 ? "it" : "them"}.</span>
        </div>
      {/if}

      <ul class="mods" aria-label="Mods">
        {#each mods as m (m.manifest.id)}
          {@const x = m.manifest}
          {@const needed = required.get(x.id)}
          {@const on = chosen.includes(x.id) || !!needed}
          <li>
            <label class="mod" class:on>
              <input type="checkbox" checked={on} disabled={!!needed} onchange={(e) => toggle(x.id, e.currentTarget.checked)} />
              <span class="mico"><Icon name={modIcon(x.id)} size={22} /></span>
              <span class="body">
                <span class="name"><strong>{x.name}</strong>
                  {#if x.default}<span class="pill accent">Recommended</span>{/if}
                  {#if modMaturity(x) !== "stable"}<span class="pill warn">{modMaturity(x).toUpperCase()}</span>{/if}</span>
                <span class="muted small">{x.summary}</span>
                {#if needed}<span class="small">Required by {needed}: installed with it.</span>{/if}
                {#if x.schema === 3 && (!app.fw?.version || !supportsFirmware(x, platform, app.fw.version))}
                  <span class="small warn">Requires platform / firmware: {Object.entries(x.platforms).map(([p, range]) => `${p} ${range}`).join(", ")}.</span>
                {:else if x.schema === 2 && x.firmware && app.fw?.status === "supported" && app.fw.version && !x.firmware.includes(app.fw.version)}
                  <span class="small warn">Tested on firmware {x.firmware.join(", ")} only.</span>
                {/if}
              </span>
              <span class="tick" aria-hidden="true"><Icon name="check" size={16} /></span>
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

    <aside class="summary" aria-label="Install">
      <div class="take">
        <span class="eyebrow">Loadout</span>
        <div class="count"><strong>{selected}</strong><span class="muted">mod{selected === 1 ? "" : "s"}</span></div>
        {#if picked.length}
          <ul class="picked">{#each picked as m (m.manifest.id)}<li><Icon name={modIcon(m.manifest.id)} size={15} /> {m.manifest.name}</li>{/each}</ul>
        {/if}
      </div>
      <div class="actions">
        <button class="primary big" onclick={() => go(false)} disabled={blocked}>
          <Icon name="download" /> {reinstall ? `Install ${selected} mod${selected === 1 ? "" : "s"}` : "Install"}
        </button>
        <!-- not when installed (outside previews): a try would hide the installed mods until the next restart -->
        {#if (!reinstall || preview) && app.backend.ram}<button class="big ghost" onclick={() => go(true)} disabled={blocked}>Just try it (until restart)</button>{/if}
        {#if reinstall}<button class="ghost" onclick={() => { app.screen = "overview"; void goto(resolve("/app")); }} disabled={!!app.busy}>Cancel</button>{/if}
      </div>
      <div class="foot">
        <InstallSpace mods={selection} />
        <p class="small muted">{selected - hidden} of {mods.length} selected. The display and menu services come with every install.</p>
      </div>
    </aside>
  </div>

  {#if app.lines.length}
    <details class="small"><summary>Connection details</summary><pre class="log">{app.lines.join("\n")}</pre></details>
  {/if}
</div>
{/if}

<style>
  .loadout { display: grid; grid-template-columns: minmax(0, 1fr); gap: 20px; }
  .main { display: grid; gap: 14px; min-width: 0; padding-top: 8px; }
  .tight { gap: 8px; justify-items: start; }
  .ver { color: var(--muted); font-weight: 500; font-size: 0.62em; letter-spacing: 0; white-space: nowrap; }
  .intro { max-width: 78ch; }
  /* a card per mod, two abreast: lit when ticked, its tick on a disc at the right */
  .mods { list-style: none; margin: 6px 0 0; padding: 0; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .mod { display: flex; gap: 14px; align-items: flex-start; height: 100%; padding: 18px; cursor: pointer; position: relative; border-radius: var(--r);
    background: var(--surface); border: 1px solid var(--line); box-shadow: inset 0 0 0 1px transparent;
    transition: background-color 0.15s, border-color 0.15s, box-shadow 0.15s; }
  .mod:hover { border-color: var(--line-strong); }
  .mod.on { background: color-mix(in srgb, var(--accent-soft) 55%, var(--surface)); border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
  .mod input { position: absolute; opacity: 0; width: 1px; height: 1px; }
  .mod:has(input:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
  .mod:has(input:disabled) { cursor: default; }
  .mico { display: inline-grid; place-items: center; width: 44px; height: 44px; border-radius: 50%; color: var(--muted); flex: none; background: var(--surface-2); }
  .on .mico { background: var(--surface); color: var(--accent); }
  .body { display: grid; gap: 4px; flex: 1; min-width: 0; padding-top: 1px; }
  .name { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; font-size: 16px; }
  .tick { width: 26px; height: 26px; border-radius: 50%; border: 2px solid var(--line-strong); display: inline-grid; place-items: center; flex: none; color: transparent;
    transition: background-color 0.15s, border-color 0.15s; }
  .on .tick { background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
  .warn { color: var(--warn); }
  /* the loadout's bar: the count and the chosen mods at the left, the actions at the right */
  .summary { position: sticky; bottom: max(14px, env(safe-area-inset-bottom, 0px)); z-index: 2; display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 10px 24px;
    padding: 16px 16px 14px 26px; border-radius: 28px; border: 1px solid var(--line);
    background: color-mix(in srgb, var(--surface) 92%, transparent); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); box-shadow: var(--shadow-lg); }
  .take { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 18px; min-width: 0; }
  .count { display: flex; align-items: baseline; gap: 7px; }
  .count strong { font: 800 38px/1 var(--f-display); letter-spacing: -0.04em; color: var(--accent); font-variant-numeric: tabular-nums; }
  .picked { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 6px; font-size: 13.5px; font-weight: 600; }
  .picked li { display: flex; gap: 6px; align-items: center; padding: 4px 11px 4px 9px; border-radius: var(--r-pill); background: var(--accent-soft); color: var(--accent); }
  .picked :global(svg) { flex: none; }
  .actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: flex-end; }
  .foot { grid-column: 1 / -1; display: flex; flex-wrap: wrap; justify-content: space-between; gap: 2px 18px; }
  .foot :global(p) { margin: 0; }
  @media (max-width: 860px) {
    .mods { grid-template-columns: 1fr; }
    .summary { grid-template-columns: auto minmax(0, 1fr); padding: 14px 14px 12px 20px; border-radius: 24px; gap: 8px 16px; }
    .picked { display: none; }
    .actions { flex-direction: column; align-items: stretch; flex-wrap: nowrap; gap: 6px; }
    .actions .big { min-height: 44px; padding-block: 8px; font-size: 15px; }
  }
  @media (max-width: 600px) {
    .mod { padding: 14px; gap: 12px; }
    .mico { width: 38px; height: 38px; }
    .summary { bottom: max(8px, env(safe-area-inset-bottom, 0px)); }
    .summary { grid-template-columns: 1fr; padding: 14px 14px 12px; }
    .take { justify-content: space-between; padding-inline: 6px; }
    .actions { flex-direction: row; flex-wrap: wrap; }
    .actions .big { flex: 1 1 auto; white-space: nowrap; padding-inline: 14px; }
    .foot { padding-inline: 6px; }
    .count strong { font-size: 30px; }
    .foot :global(p) { font-size: 12px; }
  }
</style>
