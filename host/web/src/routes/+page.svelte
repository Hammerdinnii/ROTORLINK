<script lang="ts">
  import { asset, resolve } from "$app/paths";
  import Icon, { type IconName } from "#web/components/Icon.svelte";
  import { BUNDLES, REPO_URL } from "#web/site.ts";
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
  const steps: { icon: IconName; title: string; text: string }[] = [
    { icon: "plug", title: "Plug in", text: "Turn the goggles on and connect them to this computer with a USB-C cable." },
    { icon: "puzzle", title: "Pick and install", text: "Tick the mods you want (the recommended ones start ticked) and click Install. About a minute." },
    { icon: "goggles", title: "Fly", text: "The mods are in the goggles' menu. One switch has them start at every power-on too." },
  ];
</script>

<svelte:head>
  <title>ROTORLINK — mods for DJI Goggles 3</title>
  <meta name="description" content="Install and manage mods on DJI Goggles 3 from the browser: PC Display, custom backgrounds and more." />
</svelte:head>

<!-- the poster: the night panel with everything on its middle axis, the goggles of docs/assets
     (tools/brand_assets.py) lighting its foot, the four facts at their sides -->
<section class="wrap">
  <div class="hero night">
    <span class="eyebrow">For DJI Goggles 3 · firmware {firmware.platforms.zv902.latest}</span>
    <h1>Mod your goggles<br /><span class="hl">from a browser tab.</span></h1>
    <p class="lede">
      Connect over USB-C, pick what you want, and ROTORLINK adds it to the goggles' own menu. Nothing
      to download, no account, and one click takes it all off again.
    </p>
    <div class="row cta">
      <a class="btn primary big" href={resolve("/app")}><Icon name="plug" /> Open the app</a>
      <a class="btn big" href={resolve("/mods")}>See the mods</a>
    </div>
    <p class="small muted">Works in Chrome or Edge on a computer, and in Chrome on Android.</p>
    <div class="art">
      <img src={asset("hero.png")} alt="" width="440" height="257" />
      <dl class="facts">
        {#each facts as f (f.k)}<div><dt>{f.k}</dt><dd>{f.v}</dd></div>{/each}
      </dl>
    </div>
  </div>
</section>

<section class="wrap block">
  <header class="sec"><span class="eyebrow">Flight plan</span><h2>From the cable to the menu in about a minute</h2></header>
  <!-- three cards on one cable -->
  <ol class="plan">
    {#each steps as s, i (s.title)}
      <li><span class="n" aria-hidden="true">{i + 1}</span><span class="ico"><Icon name={s.icon} size={24} /></span><h3>{s.title}</h3><p class="muted">{s.text}</p></li>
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
    <a class="btn more" href={resolve("/mods")}>All the mods <Icon name="chevron" size={16} /></a>
  </header>
  <ul class="features">
    {#each features as f, i (f.title)}
      <li class:night={i === 0}><span class="ico"><Icon name={f.icon} size={26} /></span><h3>{f.title}</h3><p class="muted">{f.text}</p></li>
    {/each}
  </ul>
</section>

<section class="wrap block">
  <div class="safety">
    <header class="sec">
      <span class="eyebrow"><Icon name="shield" size={14} /> Fail-safes</span>
      <h2>Made to fail safe</h2>
      <span class="mark" aria-hidden="true"><Icon name="shield" size={112} /></span>
    </header>
    <ol class="checks">
      {#each safety as f (f.title)}
        <li><span class="tick"><Icon name="check" size={16} /></span><h3>{f.title}</h3><p class="muted">{f.text}</p></li>
      {/each}
    </ol>
  </div>
</section>

<section class="wrap block">
  <header class="sec"><span class="eyebrow">Checklist</span><h2>Before you start</h2></header>
  <dl class="spec">
    <div><dt>Goggles</dt><dd>DJI Goggles 3</dd></div>
    <div><dt>Firmware</dt><dd>{firmware.platforms.zv902.latest} (not 01.00.1700 yet){#if BUNDLES.zv300}. Goggles N3: experimental, {firmware.platforms.zv300.latest} only{/if}</dd></div>
    <div><dt>Browser</dt><dd>Chrome or Edge on a computer, or Chrome on Android. iPhone and iPad can't connect (iOS has no WebUSB).</dd></div>
    <div><dt>Cable</dt><dd>USB-C</dd></div>
    <div><dt>Windows</dt><dd>The WinUSB driver for the goggles' <b>BULK Interface (Interface 4)</b>, once (<a href="https://zadig.akeo.ie">Zadig</a>)</dd></div>
  </dl>
</section>

<section class="wrap block">
  <div class="band">
    <div>
      <h2>Found a bug, or have an idea?</h2>
      <p>Open an issue on GitHub. For a bug, add your firmware version and the log.</p>
    </div>
    <a class="btn big" href="{REPO_URL}/issues"><Icon name="github" /> GitHub issues</a>
  </div>
  <p class="small muted fine">
    Enabling ADB is an unauthorized modification of your own device. It may void your warranty, and
    DJI's terms may allow them to act on your account. Use it only on goggles you own. The software
    comes without warranty.
  </p>
</section>

<style>
  .hero { position: relative; overflow: hidden; margin-top: 16px; border-radius: 36px; padding: 64px 40px 0;
    display: grid; justify-items: center; text-align: center; gap: 24px; }
  /* the label as a glass capsule */
  .hero > .eyebrow { padding: 8px 16px 8px 12px; border-radius: var(--r-pill); background: rgb(255 255 255 / 0.06); border: 1px solid rgb(255 255 255 / 0.14); }
  .hero h1 { font-size: clamp(40px, 7.6vw, 92px); line-height: 0.98; letter-spacing: -0.045em; }
  /* the second line stands on a light bar, as the one on the goggles' brow */
  .hl { display: inline-block; position: relative; }
  .hl::after { content: ""; position: absolute; left: 0.03em; right: 0.03em; bottom: -0.16em; height: 0.085em; border-radius: var(--r-pill);
    background: var(--grad); box-shadow: 0 0 26px rgb(76 184 255 / 0.75); }
  .lede { font-size: 19px; color: var(--muted); line-height: 1.55; max-width: 58ch; margin-top: 14px; }
  .cta { gap: 12px; justify-content: center; }
  /* on the poster the second button is glass */
  .cta .btn:not(.primary) { background: rgb(255 255 255 / 0.06); border-color: rgb(255 255 255 / 0.22); }
  .cta .btn:not(.primary):hover { background: rgb(255 255 255 / 0.12); border-color: rgb(255 255 255 / 0.5); }

  /* the goggles on their own light at the poster's foot, two facts as glass tags at either side */
  .art { position: relative; display: grid; place-items: center; width: min(940px, 100%); margin-top: 6px; padding: 26px 0 54px; min-width: 0; }
  .art::before { content: ""; position: absolute; inset: 0 20% 4%; border-radius: 50%; filter: blur(46px);
    background: radial-gradient(closest-side, rgb(70 176 255 / 0.7), rgb(58 142 255 / 0.24) 58%, transparent); }
  .art img { position: relative; display: block; width: min(500px, 54%); height: auto;
    filter: brightness(1.12) drop-shadow(0 26px 30px rgb(0 0 0 / 0.5)); }
  .facts { margin: 0; position: absolute; inset: 0; pointer-events: none; text-align: left; }
  .facts > div { position: absolute; display: grid; gap: 1px; padding: 10px 16px 11px; border-radius: 16px; pointer-events: auto;
    background: rgb(20 28 40 / 0.62); border: 1px solid rgb(255 255 255 / 0.14); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); }
  .facts > div:nth-child(1) { top: 24%; left: 2%; }
  .facts > div:nth-child(2) { top: 20%; right: 3%; }
  .facts > div:nth-child(3) { bottom: 24%; left: 8%; }
  .facts > div:nth-child(4) { bottom: 20%; right: 7%; }
  .facts dt { font-size: 12px; font-weight: 600; color: var(--muted); line-height: 1.3; }
  .facts dd { margin: 0; font-size: 15px; font-weight: 700; line-height: 1.3; letter-spacing: -0.01em; }

  .block { padding-top: 84px; display: grid; gap: 28px; }
  .sec { display: grid; gap: 12px; align-content: start; justify-items: start; }
  .head-row { grid-template-columns: minmax(0, 1fr) auto; align-items: end; gap: 12px 32px; }
  .head-row p { max-width: 60ch; }
  .more { white-space: nowrap; gap: 4px; }

  /* the flight plan: three cards plugged into one another */
  .plan { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 30px; }
  .plan li { position: relative; display: grid; gap: 8px; align-content: start; padding: 26px; border-radius: 24px;
    background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow); }
  /* the cable to the next card, ending in its plug */
  .plan li:not(:last-child)::after { content: ""; position: absolute; top: 49px; left: 100%; width: 30px; height: 10px;
    background: radial-gradient(circle at calc(100% - 5px) 50%, var(--accent) 4.4px, transparent 5px),
      linear-gradient(var(--accent) 0 0) 0 50% / calc(100% - 8px) 4px no-repeat; }
  .plan .ico { display: inline-grid; place-items: center; width: 54px; height: 54px; border-radius: 50%; margin-bottom: 14px;
    background: var(--accent-soft); color: var(--accent); }
  .n { position: absolute; top: 12px; right: 24px; font: 800 76px/1 var(--f-display); letter-spacing: -0.05em; color: var(--surface-2); }
  .plan h3, .features h3 { font-size: 19px; }

  /* three tiles, each in its own tone: night (the tall one), the lenses' blue, paper */
  .features { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 16px; }
  .features li { position: relative; overflow: hidden; display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px 20px; align-content: center; align-items: center;
    padding: 30px; border-radius: 24px; background: var(--surface-2); }
  .features li:nth-child(2) { background: var(--accent-soft); }
  .features .ico { position: relative; grid-row: span 2; display: inline-grid; place-items: center; width: 60px; height: 60px; border-radius: 50%; flex: none;
    background: var(--surface); color: var(--accent); }
  .features h3 { align-self: end; }
  .features p { align-self: start; }
  .features li.night { grid-row: span 2; display: flex; flex-direction: column; align-items: flex-start; gap: 10px; min-height: 340px; padding: 34px; }
  .features li.night h3, .features li.night p { align-self: auto; }
  .features li.night::before { content: ""; position: absolute; width: 420px; height: 320px; top: -110px; right: -110px; border-radius: 50%; filter: blur(40px);
    background: radial-gradient(closest-side, rgb(58 160 255 / 0.5), transparent); }
  .features li.night .ico { margin-bottom: auto; width: 72px; height: 72px; background: var(--grad); color: var(--accent-ink); box-shadow: var(--glow); }
  .features li.night .ico :global(svg) { width: 32px; height: 32px; }
  .features li.night h3 { font-size: 28px; letter-spacing: -0.02em; }
  .features li.night p { font-size: 17px; max-width: 32ch; }
  .features li > :not(.ico) { position: relative; }

  /* the fail-safes on green: the name at the left, the four as a ticked list beside it */
  .safety { position: relative; overflow: hidden; display: grid; grid-template-columns: minmax(0, 0.8fr) minmax(0, 1.2fr); gap: 28px 48px;
    padding: 44px; border-radius: 32px; background: var(--ok-soft); }
  .safety .eyebrow { color: var(--ok); }
  .mark { position: absolute; left: 34px; bottom: -34px; color: var(--ok); opacity: 0.16; pointer-events: none; }
  .mark :global(svg) { width: 190px; height: 190px; }
  .checks { list-style: none; margin: 0; padding: 0; display: grid; }
  .checks li { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 2px 16px; padding: 18px 0; }
  .checks li + li { border-top: 1px solid color-mix(in srgb, var(--ok) 20%, transparent); }
  .checks li:first-child { padding-top: 0; }
  .checks li:last-child { padding-bottom: 0; }
  .tick { grid-row: span 2; display: inline-grid; place-items: center; width: 30px; height: 30px; border-radius: 50%; background: var(--ok); color: var(--surface); }
  .checks h3 { align-self: center; }
  .checks p { grid-column: 2; }

  /* the checklist: a row each, a ring to tick off before its name */
  .spec { margin: 0; padding: 6px 28px; border-radius: 24px; background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow); }
  .spec > div { display: grid; grid-template-columns: 170px 1fr; gap: 16px; padding: 17px 0; }
  .spec > div + div { border-top: 1px solid var(--line); }
  .spec dt { display: flex; gap: 12px; align-items: center; align-self: start; font-weight: 700; }
  .spec dt::before { content: ""; width: 16px; height: 16px; border-radius: 50%; border: 2px solid var(--accent); flex: none; }
  .spec dd { margin: 0; }

  .band { display: flex; flex-wrap: wrap; gap: 20px 32px; align-items: center; justify-content: space-between; padding: 38px 44px; border-radius: 32px;
    background: var(--accent) var(--grad); color: var(--accent-ink); }
  .band > div { flex: 1 1 380px; display: grid; gap: 8px; }
  .band .btn { background: var(--accent-ink); color: var(--accent); border-color: transparent; }
  .band .btn:hover { box-shadow: 0 8px 24px rgb(0 0 0 / 0.25); }
  .fine { padding: 0 8px; max-width: 110ch; }

  @media (max-width: 980px) {
    .safety { grid-template-columns: 1fr; }
    .mark { left: auto; right: 10px; bottom: auto; top: -30px; }
    .mark :global(svg) { width: 150px; height: 150px; }
  }
  @media (max-width: 900px) {
    .hero { padding: 48px 28px 0; border-radius: 30px; }
    .features { grid-template-columns: 1fr; }
    .features li.night { min-height: 0; }
    .features li.night .ico { margin-bottom: 18px; }
    .plan { grid-template-columns: 1fr; gap: 26px; }
    .plan li:not(:last-child)::after { top: 100%; left: 49px; width: 10px; height: 26px;
      background: radial-gradient(circle at 50% calc(100% - 5px), var(--accent) 4.4px, transparent 5px),
        linear-gradient(var(--accent) 0 0) 50% 0 / 4px calc(100% - 8px) no-repeat; }
  }
  /* the facts leave the goggles' sides for two rows under them */
  @media (max-width: 820px) {
    .art { padding: 6px 0 28px; gap: 22px; }
    .art::before { inset: 0 6% 42%; }
    .art img { width: min(360px, 84%); }
    .facts { position: static; width: min(460px, 100%); display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .facts > div { position: static; }
  }
  @media (max-width: 700px) {
    .block { padding-top: 60px; }
    .head-row { grid-template-columns: 1fr; }
    .safety { padding: 28px 22px; border-radius: 26px; }
    .band { padding: 28px 24px; border-radius: 26px; }
    .spec { padding: 4px 20px; }
    .spec > div { grid-template-columns: 1fr; gap: 4px; }
  }
  @media (max-width: 600px) {
    .hero { padding: 36px 20px 0; border-radius: 26px; margin-top: 10px; gap: 20px; }
    .hero > .eyebrow { font-size: 12px; gap: 6px; padding: 7px 13px 7px 9px; white-space: nowrap; }
    .hero > .eyebrow::before { width: 16px; height: 16px; }
    .lede { font-size: 17px; }
    .cta { width: 100%; }
    .cta .btn { flex: 1 1 auto; }
    .features li { padding: 22px; gap: 4px 16px; }
    .features li.night { padding: 24px; }
    .features .ico { width: 52px; height: 52px; }
  }
</style>
