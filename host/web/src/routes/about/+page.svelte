<script lang="ts">
  import { BUNDLES, REPO_URL, SOURCE_URL, VERSION } from "#web/site.ts";
</script>

<svelte:head><title>ROTORLINK — about</title></svelte:head>

<header class="page-head">
  <div class="wrap">
    <span class="eyebrow">About · {VERSION}</span>
    <h1>About ROTORLINK</h1>
    <p>
      Mods for DJI Goggles 3{#if BUNDLES.zv300} (and, experimentally, the Goggles N3){/if}: ROTORLINK installs small modules
      beside the stock software, starts them, and puts the goggles back to stock whenever you ask.
    </p>
  </div>
</header>

<div class="wrap doc">
  <section class="card wide">
    <h2>Copyright</h2>
    <div class="body">
      <p>Copyright (C) 2026 Hammerdinnii and ROTORLINK contributors.</p>
      <!-- toolya's attribution must stay here word for word (its AGPL section 7(b) term, see NOTICE) -->
      <p>
        ROTORLINK's platform (this app, the CLI, the runtime on the goggles and its mods) is a
        modified version of earlier free software. Portions Copyright (c) 2026 Zuim, and
        Copyright (c) 2026 grom-labs: toolya — <a href="https://toolya.dev">https://toolya.dev</a> and
        <a href="https://github.com/grom-labs/natartos">natartos</a> (AGPL-3.0).
      </p>
      <p class="small muted">The NOTICE file that comes with the source names that work and keeps its
        notices. The libraries and fonts ROTORLINK ships are listed with their licenses in THIRD-PARTY-NOTICES.</p>
    </div>
  </section>

  <section class="card">
    <h2>License</h2>
    <div class="body">
      <p>
        ROTORLINK is free software: you can redistribute it and/or modify it under the terms of the GNU
        Affero General Public License, version 3 or (at your option) any later version.
        It comes with <strong>no warranty</strong>, to the extent permitted by law; see the
        <a href="https://www.gnu.org/licenses/agpl-3.0.html">GNU AGPL</a> for details.
      </p>
    </div>
  </section>

  <section class="card">
    <h2>Source code</h2>
    <div class="body">
      <p>{#if SOURCE_URL}<a href={SOURCE_URL}>{SOURCE_URL}</a>{:else}Published with every release of this site{/if}.</p>
      <p class="small muted">Questions and bug reports: <a href="{REPO_URL}/issues">GitHub issues</a>.</p>
    </div>
  </section>

  <section class="card wide quiet">
    <h2>Trademarks</h2>
    <div class="body">
      <p class="muted">Not affiliated with, authorized, or endorsed by DJI. DJI, Goggles 3, and related
        product names are trademarks of SZ DJI Technology Co., Ltd.</p>
    </div>
  </section>
</div>

<style>
  /* four cards: the copyright across, license and source side by side, the trademarks on paper */
  .doc { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-top: 32px; }
  section { padding: 30px 32px; gap: 14px; border-radius: 24px; }
  .wide { grid-column: 1 / -1; }
  .quiet { background: var(--surface-2); border-color: transparent; box-shadow: none; }
  section h2 { font-size: 21px; }
  .body { display: grid; gap: 12px; max-width: 76ch; }
  @media (max-width: 760px) {
    .doc { grid-template-columns: 1fr; margin-top: 22px; }
    section { padding: 22px 20px; }
  }
</style>
