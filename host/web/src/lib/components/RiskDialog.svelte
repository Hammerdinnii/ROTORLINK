<script lang="ts">
  // The risks, accepted once per browser before ADB is first enabled over DUML.
  import { onMount } from "svelte";
  import { asset } from "$app/paths";
  import { app } from "#web/app.svelte.ts";
  import { SITE_URL, SOURCE } from "#web/site.ts";

  type Item = { mark: string; warn: boolean; label: string; detail: string };
  const risks: Item[] = [
    { mark: "!", warn: true, label: "No guarantees",
      detail: "ROTORLINK is free software, provided as is, without warranty of any kind (AGPL-3.0). It has been tried on very few pairs of goggles." },
    { mark: "!", warn: true, label: "May affect DJI's warranty",
      detail: "DJI may refuse warranty or repair for goggles that were modified. Uninstalling removes ROTORLINK from the goggles." },
    { mark: "!", warn: true, label: "Can brick goggles",
      detail: "Unlikely: ROTORLINK keeps to its own files, falls back to the stock menu when something fails, and tapping BACK repeatedly from power-on (until about 25 s in) starts the goggles stock. Still, we cannot rule out a failure that stops them from starting." },
  ];
  const steps: Item[] = [
    { mark: "1", warn: false, label: "Uninstall other mods",
      detail: "Other mods and modification tools can conflict with ROTORLINK. Remove them with their own uninstallers first, so the goggles start from their stock state." },
    { mark: "2", warn: false, label: "Test on the ground",
      detail: "Try ROTORLINK and every new mod on the bench before you fly with them. A problem on the ground is harmless; in the air it is not." },
  ];
  let open = $state.raw<Item | null>(null);
  let dlg = $state<HTMLDialogElement>();
  // showModal() contains focus, makes the page inert and restores focus on close; leaving the page cancels
  onMount(() => {
    dlg?.showModal();
    return () => app.answerRisks(false);
  });
</script>

{#snippet list(items: Item[])}
  <ul class="items">
    {#each items as item (item.label)}
      <li>
        <button class="item" class:on={open === item} aria-expanded={open === item} aria-controls="risk-detail"
          onclick={() => { open = open === item ? null : item; }}>
          <span class="i" class:warn={item.warn} aria-hidden={item.warn}>{item.mark}</span><span class="label">{item.label}</span>
        </button>
      </li>
    {/each}
  </ul>
{/snippet}

<dialog bind:this={dlg} class="card dialog" role="alertdialog" aria-labelledby="risk-title" aria-describedby="risk-body" data-testid="risk-dialog"
  oncancel={(e) => { e.preventDefault(); app.answerRisks(false); }}>
    <header>
      <img class="mark" src={asset("logo.png")} alt="" width="122" height="72" />
      <h2 id="risk-title">Before you continue</h2>
      <p class="muted">ROTORLINK is free, open-source software that modifies your goggles.</p>
    </header>
    <div id="risk-body" class="lists">
      {@render list(risks)}
      {@render list(steps)}
    </div>
    {#if open}<p id="risk-detail" class="detail small" class:warn={open.warn}>{open.detail}</p>{/if}
    {#if SOURCE === "preview"}
      <p class="note warn small dev"><span>This is a development build. Not a developer? Please use the tested release on <a href={SITE_URL}>rotorlink.dev</a>.</span></p>
    {/if}
    <p class="small muted foot">Continuing enables developer access and a temporary helper until the goggles restart. Nothing is installed yet.</p>
    <div class="row actions">
      <button class="primary" onclick={() => app.answerRisks(true)}>I understand, continue</button>
      <button onclick={() => app.answerRisks(false)}>Cancel</button>
    </div>
</dialog>

<style>
  dialog::backdrop { background: color-mix(in srgb, var(--bg) 60%, rgb(0 0 0 / 0.35)); backdrop-filter: blur(3px); }
  .dialog { margin: auto; width: min(520px, calc(100% - 32px)); max-height: calc(100dvh - 32px); overflow-y: auto; color: inherit; box-shadow: var(--shadow-lg); border-top: 5px solid var(--warn); padding: 28px; gap: 18px; }
  .dialog[open] { display: grid; }
  header { display: grid; justify-items: center; gap: 6px; text-align: center; text-wrap: balance; }
  h2 { margin: 4px 0 0; }
  p { margin: 0; }

  .mark { width: 122px; height: 72px; object-fit: contain; }

  /* the risks and the user's two steps, side by side */
  .lists { display: grid; grid-template-columns: max-content max-content; justify-content: center; gap: 10px 40px; }
  @media (max-width: 520px) { .lists { grid-template-columns: max-content; } }
  .items { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; align-content: start; font-weight: 600; }
  .item { display: inline-flex; align-items: center; gap: 8px; padding: 0; min-height: 0; border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; }
  .item .label { text-decoration: underline dotted color-mix(in srgb, var(--muted) 60%, transparent); text-underline-offset: 4px; }
  .item:hover:not(:disabled) { color: var(--accent); }
  .item.on .label { text-decoration: underline solid; }
  .detail { padding: 10px 14px; border-radius: var(--r-sm); background: var(--accent-soft); }
  .detail.warn { background: var(--warn-soft); }
  .i { display: inline-grid; place-items: center; width: 24px; height: 24px; border-radius: 50%; background: var(--accent-soft); color: var(--accent); font-size: 13px; font-weight: 700; }
  .i.warn { background: var(--warn-soft); color: var(--warn); }
  .foot, .dev { text-align: center; }
  .actions { justify-content: center; }
</style>
