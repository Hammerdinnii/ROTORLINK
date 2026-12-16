<script lang="ts">
  import { onMount } from "svelte";
  import { resolve } from "$app/paths";
  import { app, localModIds, localMods } from "#web/app.svelte.ts";
  import ModCatalog from "#web/components/ModCatalog.svelte";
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
    <ul class="bundled">
      {#each bundled as m (m.id)}
        <li class="card">
          <div class="head">
            <h2>{m.name}</h2>
            <span class="pill idle">{m.version}</span>
            {#if modMaturity(m) !== "stable"}<span class="pill warn">{maturityLabel(modMaturity(m))}</span>{/if}
          </div>
          <p>{m.summary}</p>
          {#if m.description}<p class="small muted">{m.description}</p>{/if}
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
    grid-template-columns: repeat(auto-fill, minmax(min(420px, 100%), 1fr));
    gap: 16px;
  }
  .bundled .card {
    gap: 10px;
    border-top: 2px solid var(--accent);
  }
  .head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 10px;
  }
  .head h2 {
    font-size: 20px;
    margin-right: auto;
  }
</style>
