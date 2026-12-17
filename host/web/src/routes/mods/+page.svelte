<script lang="ts">
  import { onMount } from "svelte";
  import { resolve } from "$app/paths";
  import { app, localModIds, localMods } from "#web/app.svelte.ts";
  import Icon from "#web/components/Icon.svelte";
  import ModCatalog from "#web/components/ModCatalog.svelte";
  import { modIcon } from "#web/mod-icon.ts";
  import { isCore, modMaturity } from "#core/mod/manifest.ts";
  import { maturityLabel } from "#web/mod-catalog.ts";
  import { MARKETPLACE } from "#web/site.ts";

  let localError = $state("");
  const locals = $derived(
    localMods.map(({ id, directory }) => ({
      id,
      directory,
      manifest: app.bundle?.meta.mods.find((mod) => mod.manifest.id === id)
        ?.manifest,
    })),
  );
  // without a marketplace the mods are the ones in ROTORLINK's own bundle
  const bundled = $derived(
    (app.bundle?.meta.mods ?? []).map((mod) => mod.manifest).filter((m) => !isCore(m.id)),
  );

  async function loadLocalMods() {
    localError = "";
    try {
      await app.loadBundle();
    } catch (e) {
      localError = e instanceof Error ? e.message : String(e);
    }
  }
  onMount(() => {
    if (localModIds.length || !MARKETPLACE) void loadLocalMods();
  });
</script>

<svelte:head><title>ROTORLINK — mods</title></svelte:head>

<header class="page-head">
  <div class="wrap">
    <span class="eyebrow">Mods</span>
    <h1>The mods</h1>
    {#if !MARKETPLACE}
      <p>
        These come with ROTORLINK {app.bundle?.meta.version ?? ""}. Choose the ones you want when you
        install from <a href={resolve("/app")}>the app</a>; "Add or remove mods" changes the choice later.
      </p>
    {/if}
  </div>
</header>

<section class="wrap stack page">
  {#if localError}<div>
      <p role="alert">{MARKETPLACE ? "Local mod details" : "The mods of this version"}: {localError}</p>
      <button onclick={loadLocalMods}>Retry</button>
    </div>{/if}
  {#if MARKETPLACE}
    <ModCatalog {locals} browseAllWhenDisconnected />
  {:else}
    {#if !app.bundle && !localError}<p class="muted">Reading the mods…</p>{/if}
    <!-- a spec sheet: one row per mod, its name and version at the left, what it does beside -->
    <ul class="bundled">
      {#each bundled as m (m.id)}
        <li class="spec">
          <div class="id">
            <span class="tile"><Icon name={modIcon(m.id)} size={26} /></span>
            <div class="head">
              <h2>{m.name}</h2>
              <div class="tags">
                <span class="pill idle">{m.version}</span>
                {#if modMaturity(m) !== "stable"}<span class="pill warn">{maturityLabel(modMaturity(m))}</span>{/if}
              </div>
            </div>
          </div>
          <div class="text">
            <p class="lead">{m.summary}</p>
            {#if m.description}<p class="small muted">{m.description}</p>{/if}
          </div>
        </li>
      {/each}
    </ul>
  {/if}
</section>

<style>
  .page {
    padding-block: 28px 40px;
  }
  .bundled {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 12px;
  }
  .spec {
    display: grid;
    grid-template-columns: 290px minmax(0, 1fr);
    gap: 14px 28px;
    padding: 22px 24px;
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: var(--r);
    box-shadow: inset 3px 0 var(--accent);
  }
  .id {
    display: flex;
    gap: 14px;
    align-items: flex-start;
    min-width: 0;
  }
  /* the cut-corner tile of the console's icons */
  .tile {
    display: inline-grid;
    place-items: center;
    width: 52px;
    height: 52px;
    flex: none;
    color: var(--accent);
    background: var(--accent-soft);
    clip-path: polygon(10px 0, calc(100% - 10px) 0, 100% 10px, 100% calc(100% - 10px), calc(100% - 10px) 100%, 10px 100%, 0 calc(100% - 10px), 0 10px);
  }
  .head {
    display: grid;
    gap: 8px;
    min-width: 0;
  }
  .head h2 {
    font-size: 21px;
    line-height: 1.2;
  }
  .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .text {
    display: grid;
    gap: 8px;
    align-content: start;
  }
  .lead {
    font-weight: 600;
  }
  @media (max-width: 760px) {
    .spec {
      grid-template-columns: 1fr;
      padding: 18px;
    }
  }
</style>
