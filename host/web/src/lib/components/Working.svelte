<script lang="ts">
  // The progress of an install, try, update or restart: the overall progress as a number over a
  // line that fills, the time left, the steps with the current one animated, and a line about
  // what happens now.
  // The estimate is lib/progress.ts: measured where it can be, "estimating" where it can't.
  import { onDestroy } from "svelte";
  import { app } from "#web/app.svelte.ts";
  import { STEPS, estimate, formatRemaining } from "#web/progress.ts";
  import Icon from "./Icon.svelte";
  import ReportButtons from "./ReportButtons.svelte";

  /** compact: in the overview (restart, applying settings); slim: a small box while the final
   *  health check of an install runs behind the overview */
  let { compact = false, slim = false }: { compact?: boolean; slim?: boolean } = $props();
  let now = $state(Date.now());
  const tick = setInterval(() => (now = Date.now()), 250);
  onDestroy(() => clearInterval(tick));

  const tl = $derived(app.progress);
  const est = $derived(tl ? estimate(tl, now) : null);
  // the line never runs backwards when an estimate grows
  let shown = 0;
  const fraction = $derived.by(() => { const f = Math.max(shown, est?.fraction ?? 0); shown = f; return f; });
  const steps = $derived(tl ? STEPS.filter((s) => tl.steps.includes(s.key)) : []);
  const left = $derived(formatRemaining(est?.remainingS ?? null));
  let showLog = $state(false);
  /** the write warning sits in the line that is always there: the card keeps its height */
  const WRITE_WARN = "Do not unplug them or switch them off until this step ends.";
  const verb = $derived(({ try: "Trying", update: "Updating", downgrade: "Downgrading", install: "Installing", restart: "Restarting", save: "Applying" } as const)[app.op?.kind ?? "install"]);

  // a press on a control this operation disabled (app.nudges): the progress and its time left
  // flash twice
  let card = $state<HTMLElement>(), box = $state<HTMLElement>(), time = $state<HTMLElement>();
  let nudged = app.nudges;
  $effect(() => {
    if (app.nudges === nudged) return;
    nudged = app.nudges;
    const twice = { duration: 450, iterations: 2, easing: "ease-in-out" };
    const glow = "0 0 0 6px color-mix(in srgb, var(--accent) 35%, transparent)";
    card?.animate([{}, { boxShadow: glow }, {}], twice);
    box?.animate([{}, { boxShadow: glow, borderColor: "var(--accent)" }, {}], twice);
    time?.animate([{}, { backgroundColor: "color-mix(in srgb, var(--accent) 22%, transparent)", color: "var(--ink)" }, {}], twice);
  });
</script>

{#if tl && est && slim}
  <div class="slim" role="status" bind:this={box}>
    <span class="rotor"></span>
    <strong>Making sure the mods stay up</strong>
    <span class="time" bind:this={time}>{left ? `about ${left} left` : "estimating…"}</span>
    <span class="bar-s"><span style="width: {Math.round(fraction * 100)}%"></span></span>
    <span class="why">The buttons unlock when this is done. If a mod crashes before then, {app.op?.kind === "update" || app.op?.kind === "downgrade" ? "the previous version comes back by itself" : "the goggles go back to their normal menu"}.</span>
  </div>
{:else if tl && est}
  <div class="working card" class:compact aria-busy="true" bind:this={card}>
    <div class="stack tight">
      <span class="eyebrow">{verb}</span>
      <h2>{app.op?.title ?? app.busy ?? "Working"}…</h2>
      {#if !compact}
        <!-- the one dangerous write, in the line the caution always has: nothing appears to
             push the steps down (the compact card has no such line, so it gets a note) -->
        <p class="small caution" class:warn={est.writing} role={est.writing ? "status" : undefined}>
          {#if est.writing}<strong>Writing to the goggles now.</strong> {WRITE_WARN}{:else}<span class="muted">Keep the goggles plugged in. Their screen goes dark for a moment while the menu restarts.</span>{/if}
        </p>
      {/if}
    </div>
    {#if est.writing && compact}
      <p class="note warn small" role="status"><strong>Writing to the goggles now.</strong> {WRITE_WARN}</p>
    {/if}
    {#if est.slow}
      <p class="note small" role="status">{est.slow}. It goes on by itself; the details below say what the goggles do.</p>
    {/if}

    <div class="meter" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(fraction * 100)} aria-label="Progress">
      <span class="pct">{Math.round(fraction * 100)}<small>%</small></span>
      <span class="left">{left ? `about ${left} left` : "estimating…"}</span>
      <span class="track"><span class="fill" style="width: {Math.round(fraction * 100)}%"></span></span>
    </div>

    <ol class="steps">
      {#each steps as s (s.key)}
        {@const st = est.states[s.key]}
        <li class={st}>
          <span class="mark">
            {#if st === "done"}<Icon name="check" size={14} />{:else if st === "now"}<span class="rotor"></span>{/if}
          </span>
          <span class="label">
            {s.label}
            <!-- one line under the current step, also while it has nothing to say: the card keeps its height -->
            {#if st === "now"}
              <span class="detail">
                <span class="dtext">{est.detail ?? ""}</span>
                {#if s.key === "upload" && tl.upload.total}
                  <span class="mini"><span style="width: {Math.round((tl.upload.done / tl.upload.total) * 100)}%"></span></span>
                {/if}
              </span>
            {/if}
          </span>
        </li>
      {/each}
    </ol>
    {#if !compact}
      <div class="row">
        <button class="link small" onclick={() => (showLog = !showLog)} aria-expanded={showLog}>{showLog ? "Hide" : "Show"} details</button>
        <ReportButtons />
      </div>
      {#if showLog}<pre class="log">{app.lines.slice(-30).join("\n")}</pre>{/if}
    {/if}
  </div>
{/if}

<style>
  .working { gap: 26px; padding: 36px; max-width: 700px; margin-inline: auto; width: 100%; border-radius: 28px; }
  .tight { gap: 8px; justify-items: start; }
  /* the progress: the number and the time left over a line that fills, a light running along
     what is done (the work goes on even when a step takes a while) */
  .meter { display: grid; grid-template-columns: 1fr auto; align-items: end; gap: 12px 16px; }
  .pct { font: 800 68px/0.9 var(--f-display); letter-spacing: -0.045em; }
  .pct small { font-size: 0.38em; color: var(--muted); font-weight: 700; margin-left: 3px; letter-spacing: 0; }
  .left { font-size: 14px; color: var(--muted); font-variant-numeric: tabular-nums; padding-bottom: 4px; }
  .track { grid-column: 1 / -1; display: block; height: 12px; border-radius: var(--r-pill); background: var(--surface-2); overflow: hidden; }
  .fill { display: block; height: 100%; min-width: 12px; border-radius: inherit; background: var(--accent) var(--grad); position: relative; overflow: hidden; transition: width 0.4s ease-out; }
  .fill::after { content: ""; position: absolute; inset: 0; background: linear-gradient(90deg, transparent, rgb(255 255 255 / 0.5), transparent); transform: translateX(-100%); animation: run 1.6s ease-in-out infinite; }
  @keyframes run { to { transform: translateX(100%); } }
  /* the steps hang on one line: a disc each, green when done, the rotor in the current one */
  /* inline: the caution line changes its words and colour, never the layout */
  .caution { margin: 0; }
  .caution.warn { color: var(--warn); }
  .steps { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; min-width: 0; position: relative; }
  .steps::before { content: ""; position: absolute; left: 13px; top: 18px; bottom: 18px; width: 2px; border-radius: 1px; background: var(--line); }
  .steps li { display: flex; min-width: 0; gap: 14px; align-items: flex-start; padding: 7px 0; color: var(--muted); }
  .mark { width: 28px; height: 28px; border-radius: 50%; border: 2px solid var(--line-strong); display: inline-grid; place-items: center; flex: none; background: var(--surface); position: relative; z-index: 1; }
  .done { color: var(--ink); }
  .done .mark { background: var(--ok); border-color: var(--ok); color: var(--surface); }
  .now { color: var(--ink); font-weight: 650; }
  .now .mark { border-color: var(--accent); background: var(--accent); color: var(--accent-ink); box-shadow: 0 0 0 5px var(--accent-soft); }
  .label { display: grid; gap: 4px; padding-top: 3px; min-width: 0; flex: 1; }
  .detail { display: flex; align-items: center; gap: 10px; min-height: 1lh; min-width: 0; font-weight: 450; font-size: 13.5px; color: var(--muted); }
  .dtext { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .mini { display: block; flex: 1 0 60px; height: 6px; border-radius: var(--r-pill); background: var(--surface-2); overflow: hidden; max-width: 200px; }
  .mini span { display: block; height: 100%; background: var(--accent) var(--grad); border-radius: inherit; transition: width 0.3s; }
  .compact { gap: 16px; padding: 22px 24px; max-width: none; border-radius: var(--r); }
  .compact .pct { font-size: 40px; }
  .compact .left { font-size: 13px; padding-bottom: 1px; }
  .compact .track { height: 8px; }
  .compact .steps li { padding: 4px 0; }
  .compact .mark { width: 24px; height: 24px; }
  .compact .steps::before { left: 11px; }
  .compact .label { padding-top: 1px; }
  .slim { display: grid; grid-template-columns: auto 1fr; gap: 6px 10px; align-items: center; font-size: 14px; padding: 12px 14px 13px;
    border-radius: 16px; background: var(--accent-soft); border: 1px solid color-mix(in srgb, var(--accent) 25%, transparent); }
  .slim .rotor { color: var(--accent); }
  .slim .time { grid-column: 2; justify-self: start; font-size: 13.5px; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; padding: 1px 6px; margin: -1px -6px; border-radius: 6px; }
  .slim .bar-s { grid-column: 1 / -1; height: 6px; border-radius: var(--r-pill); background: color-mix(in srgb, var(--accent) 18%, var(--surface)); overflow: hidden; }
  .slim .why { grid-column: 1 / -1; font-size: 12.5px; color: var(--muted); }
  .slim .bar-s span { display: block; height: 100%; border-radius: inherit; background: var(--accent) var(--grad); transition: width 0.6s; }
  @media (max-width: 700px) {
    .working { gap: 20px; padding: 24px 20px; border-radius: var(--r); }
    .pct { font-size: 54px; }
    .compact .pct { font-size: 34px; }
  }
  @media (prefers-reduced-motion: reduce) { .fill::after { display: none; } }
</style>
