<script lang="ts">
  // Start: connect the goggles. One button; the stages show while it works, and a second
  // click is asked for only when the browser needs a fresh permission for the ADB device.
  import { app, type ConnectStage } from "#web/app.svelte.ts";
  import Icon from "./Icon.svelte";
  import UsbClaimNote from "./UsbClaimNote.svelte";

  const ua = typeof navigator !== "undefined" ? navigator.userAgent : "";
  const mobile = /iPhone|iPad|iPod|Android/.test(ua);
  const windows = !mobile && /Windows/.test(ua);
  const tap = mobile ? "tap" : "click";
  const stages: [ConnectStage, string][] = [
    ["usb", "Unlocking the goggles' USB access"],
    ["waiting", "Waiting for the goggles to reconnect"],
    ["reading", "Reading what's on the goggles"],
  ];
  const at = $derived(stages.findIndex(([k]) => k === app.stage));
  const connecting = $derived(app.screen === "connecting");
  // the log while connecting too: a step that waits on the goggles shows which one it is
  const showLog = $derived(app.lines.length > 0 && (connecting || app.needClick || !!app.error || app.claimError !== null));
  let logOpen = $state(false);
  let logPre = $state<HTMLElement>();
  let copied = $state(false);
  $effect(() => { void app.lines; if (logOpen && logPre) logPre.scrollTop = logPre.scrollHeight; });
  async function copyLog() {
    try { await navigator.clipboard.writeText(app.hostLog.join("\n")); copied = true; setTimeout(() => (copied = false), 2000); }
    catch { /* no clipboard permission: the text can still be selected */ }
  }
</script>

<!-- two panels: the link (the goggles, the cable, this device) with the button, and beside it
     the checklist, or the stages while connecting -->
<div class="connect">
  <div class="card hud link-panel" class:busy={connecting} class:ask={app.needClick}>
    <div class="art" aria-hidden="true">
      <span class="end"><Icon name="goggles" size={34} /></span>
      <span class="wire"></span>
      <span class="end"><Icon name="monitor" size={30} /></span>
    </div>
    <div class="stack tight">
      <span class="eyebrow">Get started</span>
      <h2>{app.needClick ? "One more click" : connecting ? "Connecting…" : "Connect your goggles"}</h2>
    </div>

    {#if app.disconnected && !connecting && !app.needClick}
      <div class="note info" role="status">
        <Icon name="unlink" />
        <strong>Disconnected</strong>
        <span>This page let go of the USB connection, nothing else. Nothing on the goggles changed: the mods, start at
          power-on and every setting are as they were. Other programs (adb, ./rl, eyepiece-pc) can use the connection now.
          Connect again any time.</span>
      </div>
    {/if}

    {#if app.needClick}
      <p class="ask-text">The goggles restarted their USB connection in a new mode. {mobile ? "Tap" : "Click"} below and choose them in the list once more
        (they may show up under a different name).</p>
    {/if}

    <div class="row">
      {#if app.needClick}
        <button class="primary big" onclick={app.pickDevice} disabled={!!app.busy}><Icon name="plug" /> Choose the goggles</button>
      {:else}
        <button class="primary big" onclick={app.connect} disabled={!!app.busy}>
          <Icon name="plug" /> {connecting ? "Connecting…" : "Connect"}
        </button>
      {/if}
    </div>

    {#if app.claimError !== null && !connecting}<UsbClaimNote />{/if}

    {#if showLog}
      <details class="live" bind:open={logOpen}>
        <summary>{connecting ? "Live log" : "Log"}</summary>
        <pre class="log" bind:this={logPre} aria-live="off">{app.lines.join("\n")}</pre>
        <button class="link small" onclick={copyLog}>{copied ? "Copied" : "Copy log"}</button>
      </details>
    {/if}
  </div>

  <div class="card sequence">
    <span class="eyebrow">{connecting ? "Progress" : "Pre-flight checklist"}</span>
    {#if connecting}
      <ol class="stages" aria-live="polite">
        {#each stages as [key, label], i (key)}
          <li class:done={i < at} class:now={i === at}>
            <span class="mark">{#if i < at}<Icon name="check" size={14} />{/if}</span>{label}
          </li>
        {/each}
      </ol>
    {:else}
      <ol class="how">
        <li>Switch the goggles on and wait for their menu.</li>
        <li>Plug them into this {mobile ? "phone" : "computer"} with a USB-C cable.</li>
        <li>{mobile ? "Tap" : "Click"} Connect and choose the goggles in the list.</li>
      </ol>
    {/if}

    {#if !connecting}
      <div class="help">
        {#if !mobile && app.claimError === null}
          <!-- without the driver the goggles still show up in the browser's list; Connect then stops at
               "claiming interface 4" (validated on hardware), so on Windows this starts open -->
          <details open={windows}>
            <summary>Windows: install the USB driver once, or Connect stops at "claiming interface 4"</summary>
            <p class="small">The goggles show up in the browser's list without it, but Windows only lets the browser use them once their
              <b>Interface 4</b> has the <b>WinUSB</b> driver, which is part of Windows. Open <a href="https://zadig.akeo.ie">Zadig</a>,
              Options → List All Devices, pick <b>BULK Interface (Interface 4)</b> (the USB ID ends in <b>04</b>: 2CA3 0020 04; leave
              the other interfaces alone), keep WinUSB and click Install Driver (or Replace Driver). Then replug the goggles and reload
              this page.</p>
            <p class="small">Still stuck? Close other programs that use the goggles: the ROTORLINK 0.4 Companion, DJI Assistant 2, a
              running <code>adb</code> (<code>adb kill-server</code>). On Windows only one program can use them at a time.</p>
          </details>
          <details>
            <summary>Linux: permission denied or goggles don't connect</summary>
            <p class="small">Run these two commands, then replug the goggles:</p>
            <pre class="cmd">echo 'SUBSYSTEM=="usb", ATTR&#123;idVendor&#125;=="2ca3", MODE="0660", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/51-dji-goggles.rules
sudo udevadm control --reload</pre>
          </details>
        {/if}
        <details>
          <summary>What does connecting do?</summary>
          <p class="small">It turns on the goggles' developer access over USB (ADB), the way DJI's own tools do, and reads what is
            installed. Nothing on the goggles changes until you {tap} Install. A restart of the goggles turns the access off again.</p>
        </details>
      </div>
    {/if}
  </div>
</div>

<style>
  .connect { display: grid; gap: 20px; max-width: 1000px; margin-inline: auto; width: 100%; align-items: start; }
  @media (min-width: 860px) { .connect { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); } }
  .link-panel { padding: 28px; gap: 20px; box-shadow: var(--shadow-lg); }
  .sequence { padding: 26px; gap: 16px; }
  .tight { gap: 4px; }
  /* the link: both ends in cut-corner tiles on an instrument grid, the cable between them; it
     carries a running light while connecting and turns amber when a click is needed */
  .art { display: grid; grid-template-columns: auto 1fr auto; align-items: center; gap: 14px; padding: 26px 22px; border-radius: var(--r-sm);
    border: 1px solid var(--line); background:
      linear-gradient(var(--line) 1px, transparent 1px) 0 0 / 22px 22px, linear-gradient(90deg, var(--line) 1px, transparent 1px) 0 0 / 22px 22px,
      radial-gradient(90% 120% at 50% 50%, var(--accent-soft), transparent 70%), var(--surface-2); }
  .end { display: inline-grid; place-items: center; width: 68px; height: 68px; color: var(--accent); background: var(--surface);
    border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--line));
    clip-path: polygon(12px 0, calc(100% - 12px) 0, 100% 12px, 100% calc(100% - 12px), calc(100% - 12px) 100%, 12px 100%, 0 calc(100% - 12px), 0 12px); }
  .wire { height: 2px; background: repeating-linear-gradient(90deg, var(--line-strong) 0 8px, transparent 8px 14px); position: relative; overflow: hidden; }
  .busy .wire { background: color-mix(in srgb, var(--accent) 35%, transparent); }
  .busy .wire::after { content: ""; position: absolute; inset: 0 auto 0 0; width: 30%; background: var(--grad); animation: run 1.1s linear infinite; }
  .ask .wire { background: var(--warn); }
  .ask .end:last-child { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 55%, var(--line)); }
  @keyframes run { from { transform: translateX(-100%); } to { transform: translateX(340%); } }
  /* the checklist: a row each, the number large in the display face, split by hairlines */
  .how { list-style: none; margin: 0; padding: 0; display: grid; counter-reset: step; }
  .how li { counter-increment: step; display: grid; grid-template-columns: 46px 1fr; gap: 12px; align-items: center; padding: 12px 0; border-top: 1px solid var(--line); }
  .how li:last-child { border-bottom: 1px solid var(--line); }
  .how li::before { content: counter(step, decimal-leading-zero); font: 600 24px/1 var(--f-display); font-stretch: 118%; color: var(--accent); letter-spacing: 0.02em; }
  .stages { list-style: none; margin: 0; padding: 0; display: grid; color: var(--muted); }
  .stages li { display: flex; gap: 12px; align-items: center; padding: 10px 0; border-top: 1px solid var(--line); }
  .stages li:last-child { border-bottom: 1px solid var(--line); }
  .mark { width: 22px; height: 22px; border-radius: var(--r-tag); border: 2px solid var(--line-strong); display: inline-grid; place-items: center; flex: none; }
  .done { color: var(--ink); }
  .done .mark { background: var(--ok); border-color: var(--ok); color: var(--surface); }
  .now { color: var(--ink); font-weight: 620; }
  .now .mark { border-color: var(--accent); border-top-color: transparent; animation: spin 0.9s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .ask-text { margin: 0; }
  .help { display: grid; gap: 4px; }
  .live { display: grid; gap: 8px; }
  .live .log { max-height: 240px; }
  .live .link { justify-self: start; }
  .help p { padding: 6px 0 4px; }
  .cmd { margin: 6px 0 2px; padding: 8px 10px; border: 1px solid var(--line); border-radius: var(--r-sm); background: var(--surface-2); font-size: 12px; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; max-width: 100%; }
  @media (max-width: 600px) {
    .link-panel, .sequence { padding: 20px; }
    .connect .big { width: 100%; }
    .art { padding: 18px 14px; }
    .end { width: 56px; height: 56px; }
  }
</style>
