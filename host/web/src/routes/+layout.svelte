<script lang="ts">
  import "../app.css";
  import { onMount } from "svelte";
  import { asset, resolve } from "$app/paths";
  import { page } from "$app/state";
  import { app } from "#web/app.svelte.ts";
  import Icon from "#web/components/Icon.svelte";
  import UpdateNotice from "#web/components/UpdateNotice.svelte";
  import { connection } from "#web/connection.svelte.ts";
  import { firmwareWarning } from "#web/firmware.ts";
  import { COLORS, DARK } from "#web/pwa.ts";
  import { IS_DEV, PREVIEW_PR, PREVIEW_TITLE, PREVIEW_URL, REPO_URL, SITE_URL, SOURCE, VERSION } from "#web/site.ts";
  import { nextThemeMode, themeColorFor, themeLabel } from "#web/theme.ts";
  import { theme } from "#web/theme.svelte.ts";
  import { updates } from "#web/update.svelte.ts";
  import firmware from "../../../../contract/firmware.json";
  let { children } = $props();

  onMount(() => {
    const stopTheme = theme.start();
    updates.idle = () => !app.g && !app.busy;   // nothing connected, nothing running: a switch costs nothing
    updates.busy = () => !!app.busy;
    void updates.start();
    return stopTheme;
  });
  // closing the tab mid-operation (install, apply, restart) leaves the goggles half-changed: the
  // browser's own "leave site?" box. Attached only while busy, a handler costs the page its bfcache.
  // Connecting changes nothing worth keeping, and a reload is the way out when it hangs.
  const LEAVABLE = ["Connecting", "Reconnecting"];
  $effect(() => {
    if (!app.busy || LEAVABLE.includes(app.busy)) return;
    const guard = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };   // returnValue: older browsers
    addEventListener("beforeunload", guard);
    return () => removeEventListener("beforeunload", guard);
  });
  // phones: the firmware warning stays on screen, its explanation opens on a tap
  let explain = $state(typeof matchMedia === "undefined" || matchMedia("(min-width: 600px)").matches);
  let fwNoticeOpen = $state(typeof matchMedia === "undefined" || matchMedia("(min-width: 600px)").matches);
  const fwWarn = $derived(firmwareWarning(connection.fw, connection.connected));
  const here = (p: string) => page.url.pathname.endsWith(p) ? "page" : undefined;
  // the app's state is in this bundle anyway (UpdateNotice); the header shows whether the mods run
  const running = $derived(connection.connected && app.running && !app.lost);
</script>

<svelte:head>
  <title>ROTORLINK</title>
  <!-- browser and installed-app title bar: the page background (app.css --bg; previews: --warn-soft) -->
  {#if theme.mode === "system"}
    <meta name="theme-color" media="(prefers-color-scheme: light)" content={SOURCE === "preview" ? COLORS.warnSoft : COLORS.bg} />
    <meta name="theme-color" media="(prefers-color-scheme: dark)" content={SOURCE === "preview" ? DARK.warnSoft : DARK.bg} />
  {:else}
    <meta name="theme-color" content={themeColorFor(theme.mode, SOURCE === "preview")} />
  {/if}
</svelte:head>

<div class="banners">
  {#if SOURCE === "preview"}
    <div class="preview" role="alert">
      <div class="wrap">
        <div class="pv-top"><Icon name="alert" size={18} /><span class="pv-head">
          {#if IS_DEV}
            <strong>Development build: latest main branch, not a release.</strong>
          {:else}
            <strong>Unchecked code: a preview of
              {#if PREVIEW_URL}<a href={PREVIEW_URL} target="_blank" rel="noopener">pull request #{PREVIEW_PR}</a>{:else}a pull request{PREVIEW_PR ? ` (#${PREVIEW_PR})` : ""}{/if}.</strong>
            {#if PREVIEW_TITLE}<span class="pv-title" title={PREVIEW_TITLE}>{PREVIEW_TITLE}</span>{/if}
          {/if}
        </span></div>
        {#if IS_DEV}
          <span class="pv-body">This build may be unstable; use <a href={SITE_URL}>rotorlink.dev</a> for normal use. "Try" runs it until the goggles restart.</span>
        {:else}
          <span class="pv-body">Nobody has reviewed it yet. Use it only if you trust the change. "Try" runs it until the goggles restart.</span>
        {/if}
      </div>
    </div>
  {/if}
  <!-- Temporary notice until firmware 01.00.1700 is supported; remove once verified. -->
  <div class="fw-advisory" role="alert" data-testid="fw-1700-warning">
    <details class="wrap fw-advisory-in" bind:open={fwNoticeOpen}>
      <summary><Icon name="alert" size={20} /><strong>Do not update DJI Goggles 3 to firmware 01.00.1700 yet</strong><span class="why">Why?</span></summary>
      <span class="fw-advisory-body">ROTORLINK is tested on firmware {firmware.platforms.zv902.latest} only. Firmware 01.00.1700 is not supported yet — stay on {firmware.platforms.zv902.latest} and do not update with DJI Fly or DJI Assistant 2 until support is announced.</span>
    </details>
  </div>
  {#if fwWarn}
    <div class="fw" role="alert" data-testid="fw-warning">
      <details class="wrap fw-in" bind:open={explain}>
        <summary><Icon name="alert" size={24} /><strong>{fwWarn.title}: mods may not work</strong><span class="why">Why?</span></summary>
        <span>{fwWarn.body}</span>
      </details>
    </div>
  {/if}
</div>

<header class="top">
  <div class="wrap">
    <!-- one floating bar: the brand, the pages, and the app at the right end -->
    <div class="bar">
      <a class="brand" href={resolve("/")}>
        <!-- the goggles of docs/assets (tools/brand_assets.py), and the wordmark: LINK in the logo's blue -->
        <img src={asset("logo.png")} alt="" width="54" height="32" />
        <span class="word">ROTOR<span class="link">LINK</span></span>
      </a>
      <nav aria-label="Site">
        <a href={resolve("/mods")} aria-current={here("/mods/")}>Mods</a>
        <a href={resolve("/about")} aria-current={here("/about/")}>About</a>
        <a class="hide-sm" href={REPO_URL}>Source</a>
      </nav>
      <button type="button" class="theme-btn ghost" onclick={() => theme.cycle()}
        aria-label={`Theme: ${themeLabel(theme.mode)} (switch to ${themeLabel(nextThemeMode(theme.mode))})`}
        title={`Theme: ${themeLabel(theme.mode)} (switch to ${themeLabel(nextThemeMode(theme.mode))})`}>
        <Icon name={theme.mode === "light" ? "sun" : theme.mode === "dark" ? "moon" : "contrast"} size={18} />
      </button>
      <!-- the app, always at the right end and the same size on every page; a green light on its
           corner says the mods run (out of the layout flow, so the bar never moves) -->
      <a class="app" href={resolve("/app")} aria-current={here("/app/") || here("/app/install/")}>
        <Icon name={connection.connected ? "monitor" : "plug"} size={18} /> App
        {#if running}<span class="dot live" title="The mods are running"></span><span class="sr">(the mods are running)</span>{/if}
      </a>
    </div>
  </div>
</header>

<main>{@render children()}</main>

<footer class="wrap">
  <div class="foot night">
    <div class="foot-top">
      <a class="brand" href={resolve("/")}>
        <img src={asset("logo.png")} alt="" width="40" height="23" />
        <span class="word">ROTOR<span class="link">LINK</span></span>
      </a>
      <nav class="foot-nav" aria-label="More">
        <a href={resolve("/app")}>App</a>
        <a href={resolve("/mods")}>Mods</a>
        <a href={resolve("/about")}>About and licenses</a>
        <a href={REPO_URL}>Source code</a>
        <a class="ext" href="{REPO_URL}/issues"><Icon name="github" size={15} /> Issues</a>
      </nav>
    </div>
    <!-- toolya's attribution must stay in the footer word for word (its AGPL section 7(b) term,
         see NOTICE); the copyright notices are on the About page -->
    <p class="fine muted">
      ROTORLINK {VERSION} · <a class="plain" href="{REPO_URL}/blob/main/LICENSE">free software</a> (AGPL-3.0-or-later),
      with toolya — <a class="plain" href="https://toolya.dev">https://toolya.dev</a> and
      <a class="plain" href="https://github.com/grom-labs/natartos">natartos</a> · not affiliated with DJI · no tracking
    </p>
  </div>
</footer>

<UpdateNotice />

<style>
  /* stay on screen while scrolling, on every page */
  .banners { position: sticky; top: 0; z-index: 10; }
  .preview { background: var(--warn-soft); color: var(--ink); font-size: 15px; padding-block: 8px; border-bottom: 3px solid var(--warn); }
  .preview a { color: inherit; text-decoration: underline; }
  .preview .pv-top { padding-block: 4px; display: flex; gap: 8px; align-items: center; color: var(--ink); }
  .preview .pv-top :global(svg) { color: var(--warn); flex: none; }
  .preview span { display: block; padding-bottom: 4px; }
  /* always shown (the banner does not collapse), lined up with the text next to the icon */
  .preview .pv-body { padding-left: 26px; }
  /* the PR's title on a second line, one line long (the full title on hover and on the PR) */
  .preview .pv-head { display: flex; flex-direction: column; min-width: 0; padding-bottom: 0; }
  .preview .pv-title { padding-bottom: 0; font-size: 0.93em; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .fw { background: var(--warn); color: var(--surface); padding-block: 12px; box-shadow: 0 4px 14px rgb(0 0 0 / 0.15); }
  .fw summary { display: flex; gap: 12px; align-items: center; font-weight: inherit; list-style: none; }
  .fw summary::-webkit-details-marker { display: none; }
  .fw summary :global(svg) { flex: none; }
  .fw .why { margin-left: auto; padding: 0 0 0 8px; font-size: 13.5px; text-decoration: underline; }
  .fw details[open] .why { display: none; }
  .fw strong { font-size: 16.5px; }
  .fw span { display: block; font-size: 14px; max-width: 90ch; padding: 4px 0 2px 36px; }
  .fw-advisory { background: var(--bad-soft); color: var(--ink); font-size: 14.5px; padding-block: 10px; border-bottom: 3px solid var(--bad); }
  .fw-advisory summary { display: flex; gap: 10px; align-items: center; font-weight: inherit; list-style: none; }
  .fw-advisory summary::-webkit-details-marker { display: none; }
  .fw-advisory summary :global(svg) { color: var(--bad); flex: none; }
  .fw-advisory .why { margin-left: auto; padding: 0 0 0 8px; font-size: 13.5px; text-decoration: underline; color: var(--bad); }
  .fw-advisory details[open] .why { display: none; }
  .fw-advisory strong { font-size: 15.5px; }
  .fw-advisory-body { display: block; font-size: 14px; max-width: 90ch; padding: 4px 0 2px 30px; }
  /* the header: a floating bar, round at both ends */
  .top { padding-top: 16px; }
  .bar { display: flex; align-items: center; gap: 6px 22px; padding: 7px 7px 7px 20px; min-height: 60px; border-radius: var(--r-pill);
    background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow); }
  .brand { display: inline-flex; gap: 12px; align-items: center; color: var(--ink); text-decoration: none; flex: none; }
  .brand img { display: block; }
  /* the wordmark as on the logo: wide, light, LINK in the logo's blue */
  .word { font: 450 20px/1 var(--f-brand); font-stretch: 125%; letter-spacing: 0.03em; }
  .word .link { color: var(--accent-2); }
  nav { display: flex; gap: 2px; flex-wrap: nowrap; }
  nav a { color: var(--muted); text-decoration: none; font-weight: 600; font-size: 14.5px; padding: 9px 14px; border-radius: var(--r-pill);
    transition: color 0.15s, background-color 0.15s; }
  nav a:hover { color: var(--ink); background: var(--surface-2); }
  /* the page you are on: its name in ink, on a pill */
  nav a[aria-current="page"] { color: var(--ink); background: var(--surface-2); }
  .theme-btn { margin-left: auto; margin-right: -14px; width: 42px; height: 42px; min-height: 0; padding: 0; flex: none; }
  .app { position: relative; display: inline-flex; align-items: center; gap: 8px; padding: 10px 24px; min-height: 44px; border-radius: var(--r-pill);
    font-weight: 650; font-size: 15px; text-decoration: none; background: var(--ink); color: var(--surface);
    transition: background-color 0.15s, box-shadow 0.15s; }
  .app :global(svg) { color: var(--accent-soft); }
  .app:hover { background: color-mix(in srgb, var(--ink) 84%, var(--accent)); }
  /* in the app: a ring in the bar's colour, then the accent */
  .app[aria-current="page"] { box-shadow: 0 0 0 2px var(--surface), 0 0 0 4px var(--accent); }
  /* running: a bright green light with a rim on the button's corner */
  .app .dot { position: absolute; top: 0; right: 0; color: var(--live-dot); width: 11px; height: 11px; outline: 2px solid var(--surface); }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
  main { min-height: 62vh; }
  /* the footer: a night panel, as the home page's poster */
  footer { margin-top: 72px; padding-bottom: 20px; }
  .foot { padding: 28px 32px; display: grid; gap: 20px; border-radius: 28px; }
  .foot-top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 14px 32px; }
  .foot-top .word { font-size: 16px; }
  .foot-nav { flex-wrap: wrap; gap: 4px; margin-right: -10px; }
  .foot-nav a { padding: 7px 12px; font-size: 14px; }
  .foot-nav .ext { display: inline-flex; align-items: center; gap: 6px; }
  .fine a.plain { color: inherit; text-decoration: none; }
  .fine a.plain:hover { text-decoration: underline; }
  .fine { font-size: 12.5px; padding-top: 18px; border-top: 1px solid var(--line); }
  @media (max-width: 600px) {
    .preview { font-size: 14px; padding-block: 4px; }
    .fw { padding-block: 10px; }
    .fw strong { font-size: 15px; }
    .fw span { font-size: 13.5px; }
    .fw summary { min-height: 44px; }
    .fw-advisory { padding-block: 6px; }
    .fw-advisory strong { font-size: 14.5px; }
    .fw-advisory-body { font-size: 13.5px; }
    .fw-advisory summary { min-height: 44px; }
    .top { padding-top: 10px; }
    .bar { padding: 5px 5px 5px 14px; gap: 4px; min-height: 0; }
    /* touch targets: the brand and the nav links get the full 44 px row; the brand shrinks to its mark */
    .brand, nav a, .app { min-height: 44px; display: inline-flex; align-items: center; }
    .top .word { display: none; }
    nav a { padding-inline: 12px; }
    .theme-btn { width: 44px; height: 44px; margin-right: 0; }
    .app { padding-inline: 18px; }
    .foot { padding: 22px 20px; border-radius: 22px; }
    .foot-nav { margin-right: 0; margin-left: -12px; }
    .foot-nav a { min-height: 44px; display: inline-flex; align-items: center; }
  }
  /* four entries and the mark in one bar: 360 px phones have no room to spare */
  @media (max-width: 420px) { nav a { padding-inline: 9px; } .bar { padding-left: 10px; gap: 2px; } .app { padding-inline: 14px; } }
  @media (max-width: 370px) { nav a { padding-inline: 7px; } .brand img { width: 46px; height: auto; } .app { padding-inline: 12px; } }
  @media (max-width: 720px) { .hide-sm { display: none !important; } }
</style>
