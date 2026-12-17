<script lang="ts">
  // The progress of an install, try, update or restart: a gauge with the overall progress and
  // the time left, the steps with the current one animated, and a line about what happens now.
  // The estimate is lib/progress.ts: measured where it can be, "estimating" where it can't.
  import { onDestroy } from "svelte";
  import { app } from "#web/app.svelte.ts";
  import { STEPS, estimate, formatRemaining } from "#web/progress.ts";
  import Icon from "./Icon.svelte";

  /** compact: in the overview (restart, applying settings); slim: a small box while the final
   *  health check of an install runs behind the overview */
  let { compact = false, slim = false }: { compact?: boolean; slim?: boolean } = $props();
  let now = $state(Date.now());
  const tick = setInterval(() => (now = Date.now()), 250);
  onDestroy(() => clearInterval(tick));

  const tl = $derived(app.progress);
  const est = $derived(tl ? estimate(tl, now) : null);
  // the ring never runs backwards when an estimate grows
  let shown = 0;
  const fraction = $derived.by(() => { const f = Math.max(shown, est?.fraction ?? 0); shown = f; return f; });
  const steps = $derived(tl ? STEPS.filter((s) => tl.steps.includes(s.key)) : []);
  const left = $derived(formatRemaining(est?.remainingS ?? null));
  // the gauge: segments along a 270 degree arc, open at the bottom, lit up to the progress
  const SEG = 36;
  const segs = Array.from({ length: SEG }, (_, i) => {
    const a = ((135 + (i * 270) / (SEG - 1)) * Math.PI) / 180, c = Math.cos(a), si = Math.sin(a);
    return { x1: 60 + 45 * c, y1: 60 + 45 * si, x2: 60 + 56 * c, y2: 60 + 56 * si };
  });
  const lit = $derived(Math.round(fraction * SEG));
  let showLog = $state(false);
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
    <span class="spin"></span>
    <strong>Making sure the mods stay up</strong>
    <span class="time" bind:this={time}>{left ? `about ${left} left` : "estimating…"}</span>
    <span class="bar-s"><span style="width: {Math.round(fraction * 100)}%"></span></span>
    <span class="why">The buttons unlock when this is done. If a mod crashes before then, {app.op?.kind === "update" || app.op?.kind === "downgrade" ? "the previous version comes back by itself" : "the goggles go back to their normal menu"}.</span>
  </div>
{:else if tl && est}
  <div class="working card" class:hud={!compact} class:compact aria-busy="true" bind:this={card}>
    <div class="ring" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(fraction * 100)} aria-label="Progress">
      <svg viewBox="0 0 120 120" width="100%" height="100%" aria-hidden="true">
        {#each segs as g, i (i)}
          <line x1={g.x1} y1={g.y1} x2={g.x2} y2={g.y2} class="seg" class:on={i < lit} class:next={i === lit} />
        {/each}
      </svg>
      <div class="center">
        <span class="pct">{Math.round(fraction * 100)}<small>%</small></span>
        <span class="left">{left ? `about ${left} left` : "estimating…"}</span>
      </div>
    </div>

    <div class="side">
      <div class="stack tight">
        <span class="eyebrow">{verb}</span>
        <h2>{app.op?.title ?? app.busy ?? "Working"}…</h2>
        {#if !compact}<p class="muted small">Keep the goggles plugged in. Their screen goes dark for a moment while the menu restarts.</p>{/if}
      </div>
      <ol class="steps">
        {#each steps as s (s.key)}
          {@const st = est.states[s.key]}
          <li class={st}>
            <span class="mark">
              {#if st === "done"}<Icon name="check" size={14} />{:else if st === "now"}<span class="spin"></span>{/if}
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
        <div>
          <button class="link small" onclick={() => (showLog = !showLog)} aria-expanded={showLog}>{showLog ? "Hide" : "Show"} details</button>
        </div>
        {#if showLog}<pre class="log">{app.lines.slice(-30).join("\n")}</pre>{/if}
      {/if}
    </div>
  </div>
{/if}

<style>
  .working { grid-template-columns: 220px 1fr; gap: 40px; align-items: center; padding: 34px; max-width: 860px; margin-inline: auto; width: 100%; }
  .ring { position: relative; width: 220px; aspect-ratio: 1; }
  .ring svg { display: block; overflow: visible; }
  .seg { stroke: var(--surface-2); stroke-width: 3.4; stroke-linecap: butt; transition: stroke 0.3s; }
  .seg.on { stroke: var(--accent); filter: drop-shadow(0 0 2px color-mix(in srgb, var(--accent) 55%, transparent)); }
  /* the next segment blinks: the work goes on even when a step takes a while */
  .seg.next { animation: next 1.2s ease-in-out infinite; }
  @keyframes next { 50% { stroke: color-mix(in srgb, var(--accent) 55%, var(--surface-2)); } }
  .center { position: absolute; inset: 0; display: grid; place-content: center; text-align: center; gap: 4px; }
  .pct { font: 600 50px/1 var(--f-display); font-stretch: 112%; font-variant-numeric: tabular-nums; }
  .pct small { font-size: 20px; color: var(--muted); font-weight: 650; margin-left: 2px; }
  .left { font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .side { display: grid; gap: 18px; min-width: 0; }
  .tight { gap: 6px; }
  .steps { list-style: none; margin: 0; padding: 0; display: grid; border-top: 1px solid var(--line); }
  .steps li { display: flex; gap: 12px; align-items: flex-start; padding: 9px 0; color: var(--muted); border-bottom: 1px solid var(--line); }
  .mark { width: 24px; height: 24px; border-radius: var(--r-tag); border: 2px solid var(--line-strong); display: inline-grid; place-items: center; flex: none; background: var(--surface); position: relative; z-index: 1; }
  .done { color: var(--ink); }
  .done .mark { background: var(--ok); border-color: var(--ok); color: var(--surface); }
  .now { color: var(--ink); font-weight: 650; }
  .now .mark { border-color: var(--accent); box-shadow: 0 0 0 4px var(--accent-soft); }
  .spin { width: 12px; height: 12px; border-radius: 2px; border: 2px solid var(--accent); border-right-color: transparent; animation: spin 0.8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .label { display: grid; gap: 4px; padding-top: 1px; min-width: 0; }
  .detail { display: flex; align-items: center; gap: 10px; min-height: 1lh; font-weight: 450; font-size: 13.5px; color: var(--muted); }
  .dtext { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .mini { display: block; flex: 1 0 60px; height: 5px; border-radius: 2px; background: var(--surface-2); overflow: hidden; max-width: 200px; }
  .mini span { display: block; height: 100%; background: var(--accent) var(--grad); border-radius: inherit; transition: width 0.3s; }
  .compact { grid-template-columns: 112px 1fr; gap: 24px; padding: 22px; max-width: none; }
  .compact .ring { width: 112px; }
  .compact .pct { font-size: 26px; }
  .compact .pct small { font-size: 13px; }
  .compact .left { font-size: 11px; }
  .compact .steps li { padding: 5px 0; }
  .slim { display: grid; grid-template-columns: auto 1fr; gap: 6px 8px; align-items: center; font-size: 14px; padding: 9px 12px 10px;
    border-radius: var(--r-sm); background: var(--surface-2); border: 1px solid color-mix(in srgb, var(--accent) 25%, var(--line)); }
  .slim .time { grid-column: 2; justify-self: start; font-size: 13.5px; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; padding: 1px 6px; margin: -1px -6px; border-radius: 6px; }
  .slim .bar-s { grid-column: 1 / -1; height: 4px; border-radius: 2px; background: var(--line); overflow: hidden; }
  .slim .why { grid-column: 1 / -1; font-size: 12.5px; color: var(--muted); }
  .slim .bar-s span { display: block; height: 100%; background: var(--accent) var(--grad); transition: width 0.6s; }
  @media (max-width: 700px) {
    .working { grid-template-columns: 1fr; justify-items: center; gap: 22px; padding: 22px 18px; }
    .side { width: 100%; }
    .ring { width: 180px; }
    .compact { grid-template-columns: 92px 1fr; justify-items: stretch; align-items: start; }
    .compact .ring { width: 92px; }
    .compact .pct { font-size: 21px; }
    .compact .left { display: none; }
  }
  @media (prefers-reduced-motion: reduce) { .spin { border-right-color: var(--accent); } }
</style>
