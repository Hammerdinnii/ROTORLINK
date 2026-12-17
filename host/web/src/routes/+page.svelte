<script lang="ts">
  import { asset, resolve } from "$app/paths";
  import Icon, { type IconName } from "#web/components/Icon.svelte";
  import { REPO_URL } from "#web/site.ts";
  import firmware from "../../../../contract/firmware.json";

  const facts = [
    { k: "Setup", v: "a browser tab" },
    { k: "Account", v: "not needed" },
    { k: "Removal", v: "one click" },
    { k: "Code", v: "free software" },
  ];
  const features: { icon: IconName; title: string; text: string }[] = [
    { icon: "monitor", title: "PC Display", text: "Your computer's screen in the goggles, with head tracking." },
    { icon: "image", title: "Your own home screen", text: "A picture of your choice, or one of the built-in looks, behind the goggles' menu." },
    { icon: "sparkle", title: "Room for more", text: "Every mod gets its own entry in the goggles' menu, with its settings right there." },
  ];
  const safety: { title: string; text: string }[] = [
    { title: "DJI's files stay as they are", text: "ROTORLINK keeps its own files beside DJI's software and edits none of DJI's." },
    { title: "A crash falls back", text: "If a mod crashes, the goggles drop back to their normal menu and the app names the mod." },
    { title: "You choose what starts", text: "Mods run until you power off. Starting them at power-on is a switch of its own, and it turns itself off when something looks wrong." },
    { title: "Off again in one click", text: "Uninstall leaves the goggles as they were. Your settings can stay for next time." },
  ];
  const steps = [
    { title: "Plug in", text: "Turn the goggles on and connect them to this computer with a USB-C cable." },
    { title: "Pick and install", text: "Tick the mods you want (the recommended ones start ticked) and click Install. About a minute." },
    { title: "Fly", text: "The mods are in the goggles' menu. One switch has them start at every power-on too." },
  ];
</script>

<svelte:head>
  <title>ROTORLINK — mods for DJI Goggles 3</title>
  <meta name="description" content="Install and manage mods on DJI Goggles 3 from the browser: PC Display, custom backgrounds and more." />
</svelte:head>

<section class="hero">
  <div class="wrap hero-in">
    <div class="pitch">
      <span class="eyebrow">For DJI Goggles 3 · firmware {firmware.latest}</span>
      <h1>Mod your goggles<br /><span class="grad-text">from a browser tab.</span></h1>
      <p class="lede">
        Connect over USB-C, pick what you want, and ROTORLINK adds it to the goggles' own menu. Nothing
        to download, no account, and one click takes it all off again.
      </p>
      <div class="row cta">
        <a class="btn primary big" href={resolve("/app")}><Icon name="plug" /> Open the app</a>
        <a class="btn big" href={resolve("/mods")}>See the mods</a>
      </div>
      <p class="small muted">Works in Chrome or Edge on a computer, and in Chrome on Android.</p>
    </div>
    <!-- the goggles of docs/assets (tools/brand_assets.py) on a scope, with readouts under them -->
    <div class="scope plate">
      <div class="view" aria-hidden="true"><img src={asset("hero.png")} alt="" width="440" height="257" /></div>
      <dl class="readout">
        {#each facts as f (f.k)}<div><dt>{f.k}</dt><dd>{f.v}</dd></div>{/each}
      </dl>
    </div>
  </div>
</section>

<section class="wrap block">
  <header class="sec"><span class="eyebrow">Flight plan</span><h2>From the cable to the menu in about a minute</h2></header>
  <ol class="plan">
    {#each steps as s, i (s.title)}
      <li><span class="node plate">0{i + 1}</span><h3>{s.title}</h3><p class="muted">{s.text}</p></li>
    {/each}
  </ol>
</section>

<section class="wrap block">
  <header class="sec head-row">
    <div class="sec">
      <span class="eyebrow">Mods</span>
      <h2>What goes on the goggles</h2>
      <p class="muted">Each mod is a small module beside the goggles' own software. Take the ones you want and change your mind any time.</p>
    </div>
    <a class="more" href={resolve("/mods")}>All the mods <Icon name="chevron" size={16} /></a>
  </header>
  <ul class="features">
    {#each features as f (f.title)}
      <li class="plate"><span class="ico"><Icon name={f.icon} size={22} /></span><h3>{f.title}</h3><p class="muted">{f.text}</p></li>
    {/each}
  </ul>
</section>

<section class="wrap block">
  <div class="plate safety">
    <header class="sec">
      <span class="eyebrow"><Icon name="shield" size={14} /> Fail-safes</span>
      <h2>Made to fail safe</h2>
    </header>
    <ol class="checks">
      {#each safety as f, i (f.title)}
        <li><span class="code">FS-0{i + 1}</span><h3>{f.title}</h3><p class="muted">{f.text}</p></li>
      {/each}
    </ol>
  </div>
</section>

<section class="wrap block split">
  <header class="sec"><span class="eyebrow">Checklist</span><h2>Before you start</h2></header>
  <dl class="spec">
    <div><dt>Goggles</dt><dd>DJI Goggles 3</dd></div>
    <div><dt>Firmware</dt><dd>{firmware.latest} (update with DJI Fly first)</dd></div>
    <div><dt>Browser</dt><dd>Chrome or Edge on a computer, or Chrome on Android. iPhone and iPad can't connect (iOS has no WebUSB).</dd></div>
    <div><dt>Cable</dt><dd>USB-C</dd></div>
    <div><dt>Windows</dt><dd>The WinUSB driver for the goggles' <b>BULK Interface (Interface 4)</b>, once (<a href="https://zadig.akeo.ie">Zadig</a>)</dd></div>
  </dl>
</section>

<section class="wrap block">
  <div class="band plate">
    <div>
      <h2>Found a bug, or have an idea?</h2>
      <p class="muted">Open an issue on GitHub. For a bug, add your firmware version and the log.</p>
    </div>
    <a class="btn primary big" href="{REPO_URL}/issues"><Icon name="github" /> GitHub issues</a>
  </div>
  <p class="small muted fine">
    Enabling ADB is an unauthorized modification of your own device. It may void your warranty, and
    DJI's terms may allow them to act on your account. Use it only on goggles you own. The software
    comes without warranty.
  </p>
</section>

<style>
  .hero { position: relative; overflow: hidden; border-bottom: 1px solid var(--line);
    background: radial-gradient(50% 80% at 78% 40%, var(--hero-glow), transparent 70%), var(--bg); }
  .hero-in { position: relative; display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 0.95fr); gap: 32px 48px;
    align-items: center; padding-block: 56px 52px; }
  .pitch { display: grid; gap: 18px; justify-items: start; }
  h1 { max-width: 16ch; }
  .lede { font-size: 18px; color: var(--muted); line-height: 1.55; max-width: 52ch; margin: 0; }
  .cta { gap: 12px; margin-top: 4px; }

  /* the scope: a grid with a crosshair behind the goggles, readouts in a strip under them */
  .scope { --cut: 26px; --fill: color-mix(in srgb, var(--surface) 82%, transparent); padding: 0; display: grid; }
  .view { position: relative; display: grid; place-items: center; padding: 34px 24px 26px;
    background:
      linear-gradient(var(--grid) 0 0) 50% 0 / 1px 100% no-repeat, linear-gradient(var(--grid) 0 0) 0 50% / 100% 1px no-repeat,
      repeating-linear-gradient(0deg, transparent 0 31px, var(--grid) 31px 32px), repeating-linear-gradient(90deg, transparent 0 31px, var(--grid) 31px 32px); }
  .view img { display: block; width: min(380px, 70vw); height: auto; filter: drop-shadow(0 18px 34px var(--hero-glow)); }
  .readout { margin: 0; display: grid; grid-template-columns: repeat(2, 1fr); border-top: 1px solid var(--line); }
  .readout > div { padding: 12px 20px 14px; display: grid; gap: 2px; }
  .readout > div:nth-child(even) { border-left: 1px solid var(--line); }
  .readout > div:nth-child(n + 3) { border-top: 1px solid var(--line); }
  dt { font: 600 11.5px/1.3 var(--f-display); font-stretch: 118%; letter-spacing: 0.14em; text-transform: uppercase; color: var(--muted); }
  .readout dd { margin: 0; font: 500 15.5px/1.3 var(--f-display); font-stretch: 110%; }

  .block { padding-top: 72px; display: grid; gap: 24px; }
  .sec { display: grid; gap: 10px; align-content: start; }
  .head-row { grid-template-columns: minmax(0, 1fr) auto; align-items: end; gap: 12px 32px; }
  .head-row p { max-width: 60ch; }
  .split { grid-template-columns: minmax(0, 0.8fr) minmax(0, 1.2fr); gap: 24px 56px; }
  .more { display: inline-flex; align-items: center; gap: 4px; font-weight: 600; text-decoration: none; white-space: nowrap; }
  .more:hover { text-decoration: underline; }

  /* the flight plan: waypoints on one line, each a cut square with its number */
  .plan { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, 1fr); gap: 28px; }
  .plan li { position: relative; display: grid; gap: 6px; align-content: start; }
  .plan li:not(:last-child)::after { content: ""; position: absolute; top: 27px; left: 70px; right: -14px; height: 2px;
    background: repeating-linear-gradient(90deg, var(--accent) 0 10px, transparent 10px 16px); opacity: 0.55; }
  .node { --cut: 12px; --edge: var(--accent); --fill: var(--accent-soft); display: grid; place-items: center; width: 56px; height: 56px;
    padding: 0; align-content: center; justify-content: center; margin-bottom: 10px; color: var(--accent); font: 400 26px/1 var(--f-display); font-stretch: 120%; }

  .features { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
  .features li { display: grid; gap: 6px; align-content: start; padding: 22px; }
  .ico { display: inline-grid; place-items: center; width: 44px; height: 44px; margin-bottom: 8px; background: var(--accent-soft); color: var(--accent);
    clip-path: polygon(9px 0, 100% 0, 100% calc(100% - 9px), calc(100% - 9px) 100%, 0 100%, 0 9px); }

  .safety { --cut: 26px; --lit: var(--ok); display: grid; gap: 26px; padding: 32px; }
  .checks { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 22px 0; }
  .checks li { display: grid; gap: 6px; align-content: start; padding: 0 22px; border-left: 1px solid var(--line); }
  .checks li:first-child { padding-left: 0; border-left: none; }
  .code { font: 600 12px/1 var(--f-mono); letter-spacing: 0.08em; color: var(--ok); margin-bottom: 4px; }

  .spec { margin: 0; border-top: 1px solid var(--line); }
  .spec > div { display: grid; grid-template-columns: 130px 1fr; gap: 16px; padding: 14px 0; border-bottom: 1px solid var(--line); }
  .spec dt { padding-top: 3px; display: flex; gap: 10px; align-items: baseline; }
  /* a box ticked on a checklist */
  .spec dt::before { content: ""; width: 8px; height: 8px; border: 1.5px solid var(--accent); flex: none; transform: translateY(-1px); }
  .spec dd { margin: 0; }

  .band { --cut: 22px; --edge: color-mix(in srgb, var(--accent) 35%, var(--line)); --fill: linear-gradient(90deg, var(--accent-soft), var(--surface) 70%);
    display: flex; flex-wrap: wrap; gap: 20px 32px; align-items: center; justify-content: space-between; padding: 28px 32px; }
  .band > div { flex: 1 1 380px; display: grid; gap: 8px; }
  .fine { padding-top: 8px; }

  @media (max-width: 980px) {
    .checks { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .checks li:nth-child(3) { padding-left: 0; border-left: none; }
  }
  @media (max-width: 900px) {
    .hero-in { grid-template-columns: 1fr; padding-block: 36px 32px; }
    .features { grid-template-columns: 1fr; }
  }
  @media (max-width: 860px) { .split { grid-template-columns: 1fr; } }
  @media (max-width: 700px) {
    .block { padding-top: 52px; }
    .head-row { grid-template-columns: 1fr; }
    .plan { grid-template-columns: 1fr; gap: 18px; }
    .plan li { grid-template-columns: 56px 1fr; column-gap: 16px; }
    .plan li .node { grid-row: span 2; margin-bottom: 0; }
    .plan li:not(:last-child)::after { top: 64px; bottom: -14px; left: 27px; right: auto; width: 2px; height: auto;
      background: repeating-linear-gradient(180deg, var(--accent) 0 10px, transparent 10px 16px); }
    .safety, .band { padding: 22px 20px; }
    .spec > div { grid-template-columns: 1fr; gap: 4px; }
  }
  @media (max-width: 600px) {
    .checks { grid-template-columns: 1fr; }
    .checks li { padding: 16px 0 0; border-left: none; border-top: 1px solid var(--line); }
    .checks li:first-child { padding-top: 0; border-top: none; }
  }
</style>
