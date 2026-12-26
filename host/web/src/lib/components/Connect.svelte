<script lang="ts">
  // Start: connect the goggles. One button; the stages show while it works, and a second
  // click is asked for only when the browser needs a fresh permission for the ADB device.
  import { app, type ConnectStage } from "#web/app.svelte.ts";
  import { resolve } from "$app/paths";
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

<!-- one column: the night panel with the link (the goggles, the cable, this device) and the
     button, and under it the checklist, or the stages while connecting -->
<div class="connect">
  <div class="link-panel night" class:busy={connecting} class:ask={app.needClick}>
    <div class="art" aria-hidden="true">
      <span class="end"><Icon name="goggles" size={34} /></span>
      <span class="cable" class:run={connecting}></span>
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
          power-on and every setting are as they were. Other programs (adb, rl, the Companion) can use the connection now.
          Connect again any time.</span>
      </div>
    {/if}

    {#if app.noneChosen && !connecting}
      <div class="note info" role="status">
        <Icon name="info" />
        <strong>No device chosen</strong>
        <span>Goggles not in the list? Check that they are switched on and the USB cable is plugged in, then try again.</span>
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
            <span class="mark">{#if i < at}<Icon name="check" size={14} />{:else if i === at}<span class="rotor"></span>{/if}</span>{label}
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
        <p class="small muted">Trouble connecting, or want to check the goggles for other mods?
          <a href={resolve("/app/diagnostics")}>Run diagnostics</a></p>
      </div>
    {/if}
  </div>
</div>

<style>
  .connect { display: grid; gap: 18px; max-width: 680px; margin-inline: auto; width: 100%; }
  .link-panel { display: grid; gap: 22px; padding: 34px; border-radius: 32px; min-width: 0; }
  .sequence { padding: 28px 30px; gap: 16px; border-radius: 28px; }
  .tight { gap: 8px; justify-items: start; }
  .link-panel h2 { font-size: clamp(26px, 4vw, 36px); }
  .link-panel .row .big { min-width: 220px; }
  /* the link: both ends as lit discs, the cable between them; light runs down it while
     connecting, and it turns amber when a click is needed */
  .art { display: grid; grid-template-columns: auto 1fr auto; align-items: center; gap: 0; padding: 14px 6px 6px; }
  .end { display: inline-grid; place-items: center; width: 76px; height: 76px; border-radius: 50%; color: var(--accent);
    background: var(--accent-soft); box-shadow: 0 0 0 6px color-mix(in srgb, var(--accent) 12%, transparent), 0 0 34px color-mix(in srgb, var(--accent) 30%, transparent); }
  .art .cable { margin-inline: -2px; }
  .ask .cable { background: var(--warn); }
  .ask .end:last-child { color: var(--warn); background: var(--warn-soft);
    box-shadow: 0 0 0 6px color-mix(in srgb, var(--warn) 14%, transparent); }
  /* the checklist: a row each behind its number on a disc */
  .how { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; counter-reset: step; }
  .how li { counter-increment: step; display: grid; grid-template-columns: 36px 1fr; gap: 14px; align-items: center; }
  .how li::before { content: counter(step); display: grid; place-items: center; width: 36px; height: 36px; border-radius: 50%;
    font: 750 15px/1 var(--f-display); background: var(--accent-soft); color: var(--accent); }
  .stages { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; color: var(--muted); }
  .stages li { display: flex; gap: 14px; align-items: center; }
  .mark { width: 36px; height: 36px; border-radius: 50%; background: var(--surface-2); display: inline-grid; place-items: center; flex: none; }
  .done { color: var(--ink); }
  .done .mark { background: var(--ok); color: var(--surface); }
  .now { color: var(--ink); font-weight: 620; }
  .now .mark { background: var(--accent-soft); color: var(--accent); }
  .ask-text { margin: 0; }
  .help { display: grid; gap: 8px; padding-top: 4px; }
  /* each answer in a soft box of its own */
  .help details { padding: 12px 16px; border-radius: 16px; background: var(--surface-2); }
  .help summary { font-size: 14.5px; }
  .live { display: grid; gap: 8px; }
  .live .log { max-height: 240px; }
  .live .link { justify-self: start; }
  .help p { padding: 8px 0 2px; }
  .cmd { margin: 6px 0 2px; padding: 10px 12px; border: 1px solid var(--line); border-radius: var(--r-sm); background: var(--surface); font-size: 12px; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; max-width: 100%; }
  @media (max-width: 600px) {
    .link-panel { padding: 24px 20px; border-radius: 26px; }
    .sequence { padding: 22px 20px; }
    .connect .big { width: 100%; }
    .end { width: 62px; height: 62px; }
    .help details { padding: 4px 14px; }
  }
</style>
