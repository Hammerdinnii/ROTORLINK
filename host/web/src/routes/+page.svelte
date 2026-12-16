<script lang="ts">
  import { asset, resolve } from "$app/paths";
  import Icon, { type IconName } from "#web/components/Icon.svelte";
  import { REPO_URL } from "#web/site.ts";
  import firmware from "../../../../contract/firmware.json";

  const facts = [
    { k: "Install", v: "from the browser" },
    { k: "Account", v: "none needed" },
    { k: "Undo", v: "one click" },
    { k: "License", v: "free software" },
  ];
  const features: { icon: IconName; title: string; text: string }[] = [
    { icon: "monitor", title: "PC Display", text: "Use the goggles as a monitor for your computer, with head tracking." },
    { icon: "image", title: "Your own home screen", text: "Put a picture of your choice, or one of the built-in looks, behind the menu." },
    { icon: "sparkle", title: "More to come", text: "Each mod adds an entry to the goggles' own menus. Settings live on the goggles." },
  ];
  const safety: { title: string; text: string }[] = [
    { title: "Never touches the system", text: "ROTORLINK adds its own files next to DJI's software and changes none of DJI's." },
    { title: "Falls back by itself", text: "If a mod crashes, the goggles return to their normal menu and the app tells you which mod it was." },
    { title: "You decide what stays", text: "Mods run until you power off. Starting them automatically is a separate switch, and it turns itself off when something looks wrong." },
    { title: "Removable in one click", text: "Uninstall puts the goggles back as they were. Your settings can be kept for later." },
  ];
  const steps = [
    { title: "Connect", text: "Switch the goggles on and plug them in with a USB-C cable." },
    { title: "Install", text: "Pick your mods (the good ones are already ticked) and click Install. It takes about a minute." },
    { title: "Use", text: "The mods are in the goggles' menu. Want them after every power-on too? One switch." },
  ];
</script>

<svelte:head>
  <title>ROTORLINK — mods for DJI Goggles 3</title>
  <meta name="description" content="Install and manage mods on DJI Goggles 3 from the browser: PC Display, custom backgrounds and more." />
</svelte:head>

<section class="hero">
  <div class="wrap hero-in">
    <!-- the goggles of docs/assets (tools/brand_assets.py) in a sight frame, with the link's rings behind -->
    <div class="frame" aria-hidden="true">
      <img src={asset("hero.png")} alt="" width="440" height="257" />
    </div>
    <span class="eyebrow">DJI Goggles 3 · firmware {firmware.latest}</span>
    <h1>Mods for your goggles,<br /><span class="grad-text">installed from the browser.</span></h1>
    <p class="lede">
      Plug the goggles in, click Install, and find new entries in their menu. Nothing to download,
      no account, and everything can be removed again.
    </p>
    <div class="row cta">
      <a class="btn primary big" href={resolve("/app")}><Icon name="plug" /> Open the app</a>
      <a class="btn big" href={resolve("/mods")}>See the mods</a>
    </div>
    <p class="small muted">Chrome or Edge on a computer, or Chrome on Android.</p>
  </div>
  <div class="wrap">
    <dl class="facts">
      {#each facts as f (f.k)}<div><dt>{f.k}</dt><dd>{f.v}</dd></div>{/each}
    </dl>
  </div>
</section>

<section class="wrap block">
  <header class="sec"><span class="eyebrow">How it works</span><h2>Three steps, about a minute</h2></header>
  <ol class="steps">
    {#each steps as s, i (s.title)}
      <li><span class="n">0{i + 1}</span><h3>{s.title}</h3><p class="muted">{s.text}</p></li>
    {/each}
  </ol>
</section>

<section class="wrap block split">
  <header class="sec">
    <span class="eyebrow">Mods</span>
    <h2>What you get</h2>
    <p class="muted">Each mod is a small module next to the goggles' own software. Pick the ones you want; change the choice any time.</p>
    <a class="more" href={resolve("/mods")}>All the mods <Icon name="chevron" size={16} /></a>
  </header>
  <ul class="features">
    {#each features as f (f.title)}
      <li><span class="ico"><Icon name={f.icon} size={22} /></span><div><h3>{f.title}</h3><p class="muted">{f.text}</p></div></li>
    {/each}
  </ul>
</section>

<section class="wrap block">
  <div class="card safety">
    <header class="sec">
      <span class="eyebrow"><Icon name="shield" size={14} /> Safety</span>
      <h2>Built to be safe</h2>
    </header>
    <ul class="checks">
      {#each safety as f (f.title)}
        <li><span class="tick"><Icon name="check" size={16} /></span><div><h3>{f.title}</h3><p class="muted">{f.text}</p></div></li>
      {/each}
    </ul>
  </div>
</section>

<section class="wrap block split">
  <header class="sec"><span class="eyebrow">Requirements</span><h2>What you need</h2></header>
  <dl class="spec">
    <div><dt>Goggles</dt><dd>DJI Goggles 3</dd></div>
    <div><dt>Firmware</dt><dd>{firmware.latest} (update with DJI Fly first)</dd></div>
    <div><dt>Browser</dt><dd>Chrome or Edge on a computer, or Chrome on Android. iPhone and iPad can't connect (iOS has no WebUSB).</dd></div>
    <div><dt>Cable</dt><dd>USB-C</dd></div>
    <div><dt>Windows</dt><dd>The WinUSB driver for the goggles' <b>BULK Interface (Interface 4)</b>, once (<a href="https://zadig.akeo.ie">Zadig</a>)</dd></div>
  </dl>
</section>

<section class="wrap block">
  <div class="band">
    <div>
      <h2>Questions, ideas or a bug?</h2>
      <p class="muted">Open an issue on GitHub. For a bug, your firmware version and the log help a lot.</p>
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
    background: radial-gradient(60% 70% at 50% 18%, var(--hero-glow), transparent 70%), var(--bg); }
  /* the link's rings, spreading from the goggles and fading out */
  .hero::before { content: ""; position: absolute; inset: 0; pointer-events: none;
    background: repeating-radial-gradient(circle at 50% 150px, transparent 0 55px, var(--grid) 55px 56px);
    -webkit-mask-image: radial-gradient(48% 60% at 50% 150px, #000 30%, transparent 100%); mask-image: radial-gradient(48% 60% at 50% 150px, #000 30%, transparent 100%); }
  .hero-in { position: relative; display: grid; justify-items: center; text-align: center; gap: 18px; padding-block: 40px 36px; }
  /* a sight frame: four corner brackets in the accent */
  .frame { --c: var(--accent); --l: 22px; padding: 20px 34px; margin-bottom: 6px;
    background:
      linear-gradient(var(--c), var(--c)) top left / var(--l) 2px, linear-gradient(var(--c), var(--c)) top left / 2px var(--l),
      linear-gradient(var(--c), var(--c)) top right / var(--l) 2px, linear-gradient(var(--c), var(--c)) top right / 2px var(--l),
      linear-gradient(var(--c), var(--c)) bottom left / var(--l) 2px, linear-gradient(var(--c), var(--c)) bottom left / 2px var(--l),
      linear-gradient(var(--c), var(--c)) bottom right / var(--l) 2px, linear-gradient(var(--c), var(--c)) bottom right / 2px var(--l);
    background-repeat: no-repeat; }
  .frame img { display: block; width: min(360px, 62vw); height: auto; filter: drop-shadow(0 18px 34px var(--hero-glow)); }
  h1 { max-width: 18ch; }
  .lede { font-size: 18px; color: var(--muted); line-height: 1.55; max-width: 58ch; }
  .cta { gap: 12px; justify-content: center; margin-top: 4px; }
  /* a readout under the hero: four short facts between hairlines */
  .facts { position: relative; margin: 0 0 28px; display: grid; grid-template-columns: repeat(4, 1fr); border: 1px solid var(--line); border-radius: var(--r);
    background: color-mix(in srgb, var(--surface) 70%, transparent); }
  .facts > div { padding: 14px 18px; display: grid; gap: 2px; }
  .facts > div + div { border-left: 1px solid var(--line); }
  dt { font: 600 11.5px/1.3 var(--f-display); font-stretch: 118%; letter-spacing: 0.14em; text-transform: uppercase; color: var(--muted); }
  .facts dd { margin: 0; font: 500 17px/1.3 var(--f-display); font-stretch: 110%; }

  .block { padding-top: 72px; display: grid; gap: 24px; }
  .sec { display: grid; gap: 10px; align-content: start; }
  .split { grid-template-columns: minmax(0, 0.8fr) minmax(0, 1.2fr); gap: 24px 56px; }
  .more { display: inline-flex; align-items: center; gap: 4px; font-weight: 600; text-decoration: none; }
  .more:hover { text-decoration: underline; }

  .steps { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, 1fr); gap: 0; border-top: 1px solid var(--line-strong); }
  .steps li { padding: 20px 24px 0 0; display: grid; gap: 6px; align-content: start; position: relative; }
  /* a tick on the line above each step, as on a scale */
  .steps li::before { content: ""; position: absolute; top: -1px; left: 0; width: 44px; height: 3px; background: var(--accent); }
  .n { font: 300 40px/1 var(--f-display); font-stretch: 125%; color: var(--accent); margin-bottom: 6px; }

  .features { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--line); }
  .features li { display: flex; gap: 16px; align-items: flex-start; padding: 18px 0; border-bottom: 1px solid var(--line); }
  .features h3 { margin-bottom: 2px; }
  .ico { display: inline-grid; place-items: center; width: 44px; height: 44px; border-radius: var(--r-sm); background: var(--accent-soft); color: var(--accent); flex: none; }

  .safety { gap: 26px; padding: 32px; }
  .checks { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 22px 28px; }
  .checks li { display: flex; gap: 12px; align-items: flex-start; }
  .checks h3 { margin-bottom: 2px; }
  .tick { display: inline-grid; place-items: center; width: 24px; height: 24px; border-radius: var(--r-tag); background: var(--ok-soft); color: var(--ok); flex: none; margin-top: 1px; }

  .spec { margin: 0; border-top: 1px solid var(--line); }
  .spec > div { display: grid; grid-template-columns: 130px 1fr; gap: 16px; padding: 14px 0; border-bottom: 1px solid var(--line); }
  .spec dt { padding-top: 3px; }
  .spec dd { margin: 0; }

  .band { display: flex; flex-wrap: wrap; gap: 20px 32px; align-items: center; justify-content: space-between; padding: 28px 32px;
    border: 1px solid color-mix(in srgb, var(--accent) 35%, var(--line)); border-left: 3px solid var(--accent); border-radius: var(--r);
    background: linear-gradient(90deg, var(--accent-soft), var(--surface) 70%); }
  .band > div { flex: 1 1 380px; display: grid; gap: 8px; }
  .fine { padding-top: 8px; }

  @media (max-width: 980px) { .checks { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 860px) { .split { grid-template-columns: 1fr; } }
  @media (max-width: 600px) { .checks { grid-template-columns: 1fr; } }
  @media (max-width: 700px) {
    .hero-in { padding-block: 28px 26px; gap: 14px; }
    .frame { padding: 14px 22px; }
    .facts { grid-template-columns: repeat(2, 1fr); }
    .facts > div:nth-child(3) { border-left: none; }
    .facts > div:nth-child(n + 3) { border-top: 1px solid var(--line); }
    .block { padding-top: 52px; }
    .steps { grid-template-columns: 1fr; border-top: none; gap: 18px; }
    .steps li { padding: 16px 0 0; border-top: 1px solid var(--line-strong); }
    .safety, .band { padding: 22px 20px; }
    .spec > div { grid-template-columns: 1fr; gap: 4px; }
  }
</style>
