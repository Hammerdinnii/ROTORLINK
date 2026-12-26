<script lang="ts">
  import { onMount } from "svelte";
  import { afterNavigate } from "$app/navigation";
  import { resolve } from "$app/paths";
  import { app } from "#web/app.svelte.ts";
  import UsbClaimNote from "#web/components/UsbClaimNote.svelte";
  import Connect from "#web/components/Connect.svelte";
  import DeviceDialog from "#web/components/DeviceDialog.svelte";
  import FirmwareDialog from "#web/components/FirmwareDialog.svelte";
  import RiskDialog from "#web/components/RiskDialog.svelte";
  import Icon from "#web/components/Icon.svelte";
  import Install from "#web/components/Install.svelte";
  import MarketplaceInstall from "#web/components/MarketplaceInstall.svelte";
  import Message from "#web/components/Message.svelte";
  import Overview from "#web/components/Overview.svelte";
  import UpdateRequired from "#web/components/UpdateRequired.svelte";
  import Working from "#web/components/Working.svelte";
  import ReportButtons from "#web/components/ReportButtons.svelte";
  import ErrorNote from "#web/components/ErrorNote.svelte";
  import { WRITE_UNKNOWN } from "#web/app.svelte.ts";

  onMount(() => {
    app.appOpen = true;
    return () => { app.appOpen = false; };
  });

  const ua = typeof navigator !== "undefined" ? navigator.userAgent : "";
  const webusb = typeof navigator !== "undefined" && "usb" in navigator && window.isSecureContext;
  // every iOS browser is Safari underneath (iPadOS also says "Macintosh", but has touch)
  const ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);

  // a press on a control an operation disabled points at its progress, so the wait does not look
  // like a dead button (Chromium sends pointer events to disabled controls, no clicks)
  const blockedPress = (e: PointerEvent) => {
    if (app.busy && e.target instanceof Element && e.target.closest("button:disabled, input:disabled")) app.nudges++;
  };

  const demo = import.meta.env.DEV && typeof location !== "undefined" && location.search.includes("demo=");
  if (demo)
    void import("#web/demo.ts").then((m) => m.demo(new URLSearchParams(location.search).get("demo") ?? ""));

  afterNavigate((nav) => {
    if (!demo && nav.to?.route.id === "/app" && app.status?.installed &&
        (app.screen === "install" || app.screen === "marketplace")) {
      app.screen = "overview";
    }
  });
</script>

<svelte:head><title>ROTORLINK — app</title></svelte:head>

<svelte:document onpointerdowncapture={blockedPress} />

<section class="wrap stack page">
  {#if app.writeUnknown}
    <ErrorNote title="The goggles may still be writing" text={WRITE_UNKNOWN}>
      <div class="row"><button onclick={() => void app.checkWrite()}><Icon name="refresh" size={16} /> Check status</button></div>
      {#if app.writeCheckError}<p role="alert" style="color: var(--bad)">{app.writeCheckError}</p>{/if}
    </ErrorNote>
  {/if}
  <!-- the marketplace page shows it beside its buttons -->
  <!-- the N3 needs that interface for every install and start, not only to connect (Connect shows its own) -->
  {#if app.claimError !== null && app.screen === "overview"}<UsbClaimNote scroll />{/if}
  {#if app.error && app.screen !== "working" && app.screen !== "marketplace"}
    <div class="note bad" role="alert">
      <Icon name="alert" />
      <strong>Something went wrong</strong>
      <Message text={app.error} />
      <div class="row"><button class="link" onclick={() => (app.error = null)}>Dismiss</button> <ReportButtons /> <a class="small" href={resolve("/app/diagnostics")}>Diagnostics</a></div>
    </div>
  {/if}

  {#if !webusb && !app.g}
    <div class="stack unsupported">
      <span class="ico bad"><Icon name="unlink" size={24} /></span>
      {#if ios}
        <h1>iPhone and iPad can't connect to the goggles</h1>
        <p class="lead">Apple lets no browser on iOS or iPadOS talk to USB devices (WebUSB), not even Chrome or Edge there.</p>
      {:else if typeof window !== "undefined" && !window.isSecureContext}
        <h1>Open this page over https</h1>
        <p class="lead">Browsers allow USB access only on secure pages (https, or localhost).</p>
      {:else}
        <h1>This browser can't talk to USB devices</h1>
        <p class="lead">ROTORLINK connects to the goggles over USB from the page, and that needs WebUSB. Only Chromium-based
          browsers have it; Firefox and Safari don't.</p>
      {/if}

      <h2>Easiest: another browser</h2>
      <p class="muted">Open this page in <strong>Chrome</strong>, <strong>Edge</strong>, Brave or Opera on a Windows, macOS or Linux
        computer, or in Chrome on an Android phone, plug in the goggles and click Connect. Nothing needs installing.</p>

      <h2>No such browser? Install with the command line</h2>
      <p class="muted">The same install is available as a command, <code>rl</code>, from
        <a href="https://www.npmjs.com/package/rotorlink">npm</a>. You need <a href="https://nodejs.org">Node.js</a> 24 or newer
        and Android's <code>adb</code> on a computer:</p>
      <pre class="cmd">npm i -g ROTORLINK
rl doctor     # checks this computer's tools and the goggles
rl adb        # turns on ADB over USB (the goggles on, plugged in)
rl install    # installs the published release with its default mods</pre>
      <p class="small muted"><code>rl status</code> shows what is
        installed, and <code>rl logs -f</code> follows the goggles' log. The CLI installs, updates and removes ROTORLINK,
        starts and stops the mods and sets their options (<code>rl config</code>); the app in the browser stays the nicer way to
        manage and set up mods. Details: <a href="https://github.com/Hammerdinnii/ROTORLINK/blob/main/docs/dev.md">docs/dev.md</a>.</p>
    </div>
  {:else if app.screen === "start" || app.screen === "connecting"}
    <Connect />
  {:else if app.screen === "working"}
    <Working />
  {:else if app.outdated}
    <UpdateRequired />
  {:else if app.screen === "install"}
    <Install />
  {:else if app.screen === "marketplace"}
    <MarketplaceInstall />
  {:else}
    <Overview />
  {/if}
</section>

{#if app.riskQuestion}<RiskDialog />{/if}
{#if app.deviceQuestion}<DeviceDialog />{/if}
{#if app.fwQuestion}<FirmwareDialog />{/if}

<style>
  .page { padding-block: 28px 40px; }
  .unsupported { max-width: 720px; width: 100%; margin-inline: auto; gap: 14px; padding: 36px; border-radius: 28px; background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow); }
  .unsupported h1 { font-size: clamp(26px, 3.4vw, 34px); }
  .lead { font-size: 1.05rem; margin: 0; }
  .unsupported h2 { margin: 14px 0 0; font-size: 1.1rem; }
  .unsupported p { margin: 0; }
  .cmd { margin: 0; padding: 16px 18px; border: 0; border-radius: 16px; background: var(--surface-2); overflow-x: auto; font-size: 0.9rem; line-height: 1.6; }
  .ico { display: inline-grid; place-items: center; width: 60px; height: 60px; border-radius: 50%; }
  .ico.bad { background: var(--bad-soft); color: var(--bad); }
  @media (max-width: 600px) { .unsupported { padding: 24px 20px; border-radius: var(--r); } }
</style>
