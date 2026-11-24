# CR-circuits-1: link records (proposed text for anvil's CONTRACT.md)

From anvil-circuits-13, via manager-18-c4, 2026-11-24. The section below is
written to be pasted into `anvil/docs/CONTRACT.md` as a new section. The
section number is the merger's choice; it is written as **40** here.

---

## 40. Links to external services (CR-circuits-1)

A **link** records that some parts and parameters in the project were
generated from a document another service owns. The first such service is
anvil-circuits (a KiCad board becomes parts; component power becomes
parameters). The engine does not know what a PCB is: it stores the
record, enforces ownership, and propagates staleness. The external service
is an ordinary API client and writes geometry and parameters with the
existing ops.

**Project document.** A new top-level list, `links`:

```json
"links": [{
  "id": "blinky",
  "service": "anvil-circuits",
  "kind": "pcb",
  "source": {"file": "electronics/blinky/blinky.kicad_pcb",
             "hash": "sha256:3f1c...", "label": "blinky rev B"},
  "parts": ["blinky.pcb", "blinky.U1", "blinky.D1"],
  "parameters": ["P_blinky_U1", "P_blinky_D1"],
  "basis": {"P_blinky_U1": "estimate", "P_blinky_D1": "spice"},
  "status": "fresh",
  "updated": "2026-11-24T02:30:00Z"
}]
```

- `id` is unique in the project. Part ids and parameter names a link owns
  should be prefixed with the link id, which is the service's job, not
  something the engine enforces.
- `source.file` is relative to the project file's directory. `source.hash`
  is the service's hash of the source document at the last update. The
  engine never reads the file itself.
- `basis` is free text per parameter, stating how the value was obtained
  (`spice`, `run`, `estimate`, ...). The UI shows it next to the value.
- `status` is `fresh | stale | broken`:
  - `fresh`: the owned items match the source as of `updated`.
  - `stale`: the source changed since; the owned items are the old ones.
  - `broken`: the source is missing, or the service reported it cannot
    produce the items (with `status_detail`).

**Ownership.** Each owned part and owned project parameter carries
`"origin": {"link": "<link id>", "ref": "<service-side id, e.g. U1>"}`.
- Any client may still edit an owned item. That edit marks it
  `"origin": {..., "override": true}`, and `link.update` does not overwrite an
  overridden item. Instead it reports the item in `skipped_overrides`.
  `link.reset_override {link, item}` clears the flag; the next update
  rewrites the item.
- `part.delete` or deleting a parameter that a link owns removes it from the
  link's `parts`/`parameters` and is recorded as an override. A later
  update does not resurrect it.
- Locks (section 23.2) apply to owned items like any other.

**Methods.**

| Method | Reply / behaviour |
|---|---|
| `link.put {link}` | Creates or replaces the record (not the items). Returns `{id}`. One history entry. |
| `link.get {id}` / `link.list` | `{link}` / `{links}` |
| `link.update {id, source: {hash, label?}, parts: [{id, material, features, origin}], parameters: {name: {value, source, origin}}, basis?}` | Replaces the link's owned parts and parameters with the ones given, in **one history entry** labelled `Update link <id>`, and sets `status: fresh` and `updated`. Parts and parameters the link owned before and that are absent now are deleted, unless overridden. Overridden items are left alone and listed. Reply: `{revision, added, changed, removed, skipped_overrides}`. Idempotent: the same payload twice yields no change on the second call. |
| `link.mark_stale {id, source_hash, detail?}` | Sets `status: stale` (or `broken` with `detail`) when the service sees its source change. It is not a history entry, since it changes no geometry, but it is saved with the document. |
| `link.delete {id, keep_items: bool}` | Removes the record. With `keep_items: false` it also deletes owned, non-overridden items. One history entry. |
| `link.reset_override {id, item: "part:<id>" \| "param:<name>"}` | Clears `override`. |

Notification: `link.changed {id, status, revision?}`.

**Staleness propagation.**
- A study whose equations, boundary conditions or interfaces use a parameter
  owned by a `stale` or `broken` link, or whose regions include an owned part
  of such a link, reports `stale_links: [ids]` in `study.get` and its
  result. The results stay visible and are drawn with the stale marking that
  the UI already uses.
- `link.update` changes parameters and geometry through the same paths as
  `param.set` and `feature.*`, so dependent results go stale by the existing
  rules. The link adds nothing new there.
- A performance requirement evaluated on such a result reports
  `status: warn` with `detail: "uses stale link <id>"` instead of `pass`.

**Parameter sources.** A parameter owned by a link may use
`"source": "<service>:<link id>#<ref>"`, e.g. `"anvil-circuits:blinky#U1"`.
This satisfies the rule that every constant with a physical value carries a
source (section 4). The engine does not resolve it; the UI shows it as
a citation and can ask the named service for details.

**Who calls what.**
- The service calls `link.put`, `link.mark_stale` and `link.update` with
  `engine.hello {client: "<service name>"}`, e.g. `anvil-circuits`. History
  shows the service as the source.
- `link.update` is called only when the user presses "Update" on the link's
  layer, or when an agent asks the service to update it. It never runs
  automatically on a file save, because silent geometry changes under a
  model the user is working on are worse than a visible stale badge.
- The app shows links as layers, with a link badge (`fresh`, `stale`,
  `broken`, override count). The layer's actions are Update, Open in
  Electronics, Detach (`link.delete keep_items: true`) and Delete.

**Not in scope.** Importing geometry files (STEP) is a separate, optional
CR. Two-way automatic sync is out of scope: the user decides when a link
updates.

Change log line: `- v0 rNN (2026-11-24): section 40, links to external services: links[], origin/override on owned items, link.* methods, stale propagation, service parameter sources (CR-circuits-1).`
