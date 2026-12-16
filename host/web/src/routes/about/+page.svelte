<script lang="ts">
  import { REPO_URL, SOURCE_URL, VERSION } from "#web/site.ts";
</script>

<svelte:head><title>ROTORLINK — about</title></svelte:head>

<header class="page-head">
  <div class="wrap">
    <span class="eyebrow">About · {VERSION}</span>
    <h1>About ROTORLINK</h1>
    <p>
      A mod platform for the DJI Goggles 3: it installs small modules next to the stock software,
      starts them, and gives the goggles back their stock state when asked.
    </p>
  </div>
</header>

<div class="wrap doc">
  <section>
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

  <section>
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

  <section>
    <h2>Source code</h2>
    <div class="body">
      <p>{#if SOURCE_URL}<a href={SOURCE_URL}>{SOURCE_URL}</a>{:else}Published with every release of this site{/if}.</p>
      <p class="small muted">Questions and bug reports: <a href="{REPO_URL}/issues">GitHub issues</a>.</p>
    </div>
  </section>

  <section>
    <h2>Trademarks</h2>
    <div class="body">
      <p class="muted">Not affiliated with, authorized, or endorsed by DJI. DJI, Goggles 3, and related
        product names are trademarks of SZ DJI Technology Co., Ltd.</p>
    </div>
  </section>
</div>

<style>
  /* each section a row: its name on the left, as a label, the text on the right */
  .doc { display: grid; padding-top: 12px; }
  section { display: grid; grid-template-columns: 200px minmax(0, 1fr); gap: 12px 40px; padding-block: 28px; border-bottom: 1px solid var(--line); }
  section h2 { font-size: 13px; font-weight: 600; font-stretch: 118%; letter-spacing: 0.14em; text-transform: uppercase; color: var(--muted); padding-top: 4px; }
  .body { display: grid; gap: 12px; max-width: 70ch; }
  @media (max-width: 700px) {
    section { grid-template-columns: 1fr; padding-block: 22px; }
  }
</style>
