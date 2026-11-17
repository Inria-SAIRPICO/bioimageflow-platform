# BioImageFlow Platform Specification v2

This document is normative for the implemented v2 platform.
It extends the interaction and workspace foundations in [`platform_specs_v1.md`](platform_specs_v1.md) with recursive workflows, durable editing, explicit provenance, and trusted Python authoring.

## 1. One Recursive Workflow Model

A workflow has the same meaning at the workspace root and when used as a node inside another workflow.
Every workflow is represented by a recursive `GraphState`, has an explicit interface, and may contain tool nodes and workflow nodes.

Root and nested editors use the same canvas, node model, edge model, validation rules, and interface controls.
They differ only in persistence context: a root canvas owns a workspace draft, while a nested canvas owns a private durable editor snapshot that is explicitly applied to its parent node.

The platform does not use a sentinel tool, a second child graph language, duplicated interface arrays, or a derived persisted library document.

## 2. Canonical Graph Document

`GraphState` is the single editable and persisted workflow definition:

```json
{
  "schema_version": 2,
  "name": "measure_cells",
  "display_name": "Measure cells",
  "nodes": [],
  "edges": [],
  "interface": {"inputs": [], "outputs": []},
  "config": {
    "engine": "wetlands",
    "execution": "parallel"
  }
}
```

`schema_version`, `name`, `display_name`, `interface`, and `config` are required at every depth.
The graph owns layout, collapsed state, enabled state, parameter values, resource overrides, and output templates exactly once.
The portable BioImageFlow grammar does not carry GUI coordinates.
When the platform first materializes a portable or Python-authored graph, it recursively assigns deterministic left-to-right dependency layers, vertically separates parallel branches, and stacks disconnected components.
Those generated positions immediately become ordinary canonical `GraphState` content; reopening, validating, executing, importing an already materialized platform document, and ordinary graph mutation do not automatically re-layout them.
Processing-tool resources are typed portable per-node overrides for CPU, GPU, memory, GPU memory, and maximum concurrency.
Canvas serialization emits explicit nulls for inherited processing-resource fields at every graph depth, matching backend responses so a persistence roundtrip does not create a newer edit or keep a successfully saved canvas dirty.
They describe worker requirements rather than guaranteed limits, inherit the tool declaration when absent, and do not affect cache identity.
Missing or null fields both mean inheritance; Reset all clears explicit overrides and is disabled when there are none, while numeric zero remains an explicit override subject to normal declaration validation.
`GraphState.config.execution` owns sequential or parallel scheduling; application settings only choose the default for a new workflow.
Execution target profiles and durable remote-run state never enter `GraphState`.

The workspace `workflow.json` is a version-2 `WorkflowDocument` envelope containing an immutable platform workflow UUID outside the portable graph and artifact hash, the canonical graph, workspace metadata, the artifact hash, optional Python authoring provenance, and owned workflow-local source identifiers.
Runtime translation to the BioImageFlow library happens in memory from the accepted graph snapshot.
Canonical platform output is schema version 2 at every recursive depth.
Schema-version-1 input is accepted only through explicit recursive normalization that adds no viewer declarations; schema-v1 input carrying schema-v2 viewer fields and every unknown field are rejected instead of dropped.
Portable output schemas use the strict library-owned `ViewerSpec` wire, tool/workflow nodes may carry output-keyed `viewer_additions`, and public workflow outputs may carry a `viewer_addition`.
Public workflow outputs with an absent or null optional schema inherit the accepted source declaration through the library, including named known ports within dynamic sources and recursively materialized child interfaces.
A non-null carried schema remains explicit interface authority after source endpoint validation; genuinely unknown dynamic outputs remain unknown.

## 3. Node Types

Nodes use an explicit discriminator.
A tool node has `type: "tool"`, a tool identity, parameters, resources, output templates, position, and GUI state.

A workflow node has `type: "workflow"`, an embedded canonical `GraphState`, parent-instance bindings, optional workspace source provenance, position, and GUI state:

```json
{
  "type": "workflow",
  "id": "segment_and_measure",
  "name": "Segment and measure",
  "position": [420, 180],
  "enabled": true,
  "collapsed": false,
  "workflow": {
    "schema_version": 2,
    "name": "segment_and_measure",
    "display_name": "Segment and measure",
    "nodes": [],
    "edges": [],
    "interface": {"inputs": [], "outputs": []},
    "config": {
      "engine": "wetlands",
      "execution": "parallel"
    }
  },
  "bindings": {},
  "source": null
}
```

The embedded graph is execution authority; optional `source` data is provenance only.
Workflow nodes use a thick border and derive all visible pins from `workflow.interface`.
Double-clicking a workflow node or selecting **Open workflow** opens its graph in a nested editor tab.

## 4. Edges And Endpoint Handles

Edges are discriminated as `column` or `dataframe`.
A column edge connects one named output field to one named tool input or stable workflow input ID.
A DataFrame edge connects a whole DataFrame to either a positional input or a named DataFrame input.
DataFrameTool keyword parameters accept constants, not column edges or node shorthand, and their serialized input metadata reports `connectable="never"`.
Published field ports may supply constant values to these parameters; a column binding through a workflow field port is rejected when its ultimate target is a DataFrameTool parameter.

The frontend uses a versioned endpoint-handle codec.
Handles distinguish DataFrame output, tool input, tool output, DataFrame position, named DataFrame input, workflow input ID, and workflow output ID.
Display labels are never structural endpoint identities.

## 5. Workflow Interfaces

Every graph has one `WorkflowInterface` with `inputs` and `outputs`.
Each port has an immutable `id` and an editable `name`.

Workflow inputs are either field inputs with one or more internal targets or DataFrame inputs with one or more internal targets.
Workflow outputs map a stable port ID to an internal node and output.

The Node Panel uses **Expose as workflow input**, **Expose as workflow output**, **Workflow input name**, and **Workflow output name**.
For a `DataFrameTool` with `accepts_upstream=true`, the Nodes panel has a separate **Published DataFrame inputs** section with **Publish DataFrame input**.
Each click directly publishes the next unoccupied positional DataFrame slot, with no separate add-input step and no UI-imposed maximum.
Each row contains an editable **Workflow input name**, its one-based target label (for example, **DataFrame 1**), and **Unpublish**.
Publications reserve slots alongside internal DataFrame connections; the canvas shows those slots plus the next free slot and prevents an internal edge from also targeting a published slot.
Removing a publication or an internal connection compacts the remaining positional targets and edges together without changing surviving public port IDs or names.
Source tools that do not accept upstream DataFrames do not offer positional publication.
For a selected workflow node, the same section can publish each unconnected child DataFrame port through the enclosing interface, targeting the child's stable port ID rather than inventing positional inputs on the workflow node.
For a selected workflow node, the Parameters section renders all exposed field inputs using the same typed controls as ordinary tool parameters and edits instance bindings using the child's stable input IDs.
Connected fields show their source instead of a value editor and disable value, Reset and None actions; disconnected fields expose the applicable numeric, choice, boolean, path, sequence and text editors, help and validation feedback.
Explicit instance values override public interface defaults, which override local child defaults.
Reset removes the instance binding; without a public default, the editor shows inheritance rather than fabricating a value or selecting one of several local defaults.
An explicit typed null is distinct from an absent binding.
The platform-to-library boundary uses the library's public constant codec for bindings and interface defaults, including recursive list and tuple children and integer JSON payloads under an explicit float tag.
Accepted platform graph values are not rewritten merely by reading them; established string bindings continue to represent path-widget values.
For historical raw sequence values, an exact two-key `__type__`/`value` map in a serialized sequence position is reserved as a typed envelope, while other literal JSON maps remain data; malformed reserved envelopes are rejected rather than stringified or dropped.
An incoming edge and an instance constant cannot coexist for the same workflow input: connecting atomically removes that binding, disconnecting returns to public or child defaults, and Undo restores the previous graph including its binding.
Public interface names, schemas and defaults remain canonical graph facts; optional editor hints are derived from the same accepted graph's scoped target metadata without persisting another schema or issuing per-field requests.
Conflicting or unavailable hints use a conservative editor rather than inventing validation constraints or borrowing a same-named explicitly bound class from the catalog.
The same field-publication action can forward a child workflow field through its enclosing interface with a workflow-port target carrying the stable child port ID.
Publication is independent of column-connectability: constant-only DataFrameTool parameters may be published while remaining unavailable as column pins.
Pin visibility is transient presentation and cannot disconnect an edge, clear a binding or unpublish a port; connected pins remain visible.
These actions use the ordinary graph mutation lock, undo/redo, draft persistence, and nested-save reconciliation paths.
Renaming a port changes its label while preserving its ID and parent connections.
Removing or changing a connected port requires explicit confirmation and atomically removes affected bindings and edges.

## 6. Creating And Reusing Workflows

### 6.1 Group Into Workflow

**Group into workflow** replaces the selected nodes with one workflow node in a single undo transition.
The operation moves selected nodes and internal edges into an embedded graph, converts each incoming column or DataFrame edge into an independent workflow input, converts outgoing column edges into workflow outputs, and rewires parent edges through stable port IDs.
Selections with no interface remain valid, and detached or otherwise unexposed internal branches are preserved.

### 6.2 Saved Workflow Drag And Drop

Dragging a saved workflow from the Workflows panel embeds its exact saved graph and all required workflow-local tool sources.
The node records workspace provenance with the saved workflow ID and artifact hash.
`POST /api/v1/workflows/{destination}/prepare-embedding` captures the source graph and saved files under source/destination identity locks, checks the destination generation and containment, and materializes fresh destination-owned source identities before returning the insertable graph.
The canvas then inserts that graph through its normal draft persistence flow; the preparation operation does not modify the destination graph.
Preparation only adds fresh, unreferenced files, so it does not take an execution mutation lease; the eventual graph insertion remains execution-guarded.
If owned-source publication fails, roll back the files newly published by that attempt and its remaining staged temporaries, without changing pre-existing source records or the destination graph.
Cleanup attempts continue independently; a cleanup failure logs its residual path while the original publication error remains the reported failure.
This is in-process rollback under cooperating workflow ownership, not an arbitrary external-writer or power-loss atomicity guarantee.

Workflow-local sources are ordinary editable files in destination-owned `tools/<source-id>/` directories.
Source filenames and package members must be relative and unanchored on both POSIX and Windows: rooted paths, drive-relative paths, UNC paths, parent traversal and backslash paths are rejected before ancestor or symlink checks.
Each directory contains a `module.json` identity/layout manifest, with no executable source text, and the original Python files and package assets.
Source identifiers bind nodes to working directories and remain stable across source saves; they are not mutable content hashes.
Package tools remain versioned package dependencies selected from the exact canonical tool-store root.
Installed files belong to an immutable admitted generation, so ordinary file changes do not trigger automatic reload; editable workflow sources retain fresh operation-local capture.
Controlled refresh, uninstall and actual store-root changes use the generation retirement contract in [v1 Section 2.3](platform_specs_v1.md#23-tool-discovery-and-the-tool-store), including atomic refusal while admitted operations own affected code.
Same-named local tools with different content must coexist without registry shadowing.
Hot reload observes editable source directories and triggers canvas validation even for implementation-only changes.
Validation includes `node_tools`, keyed by scoped node identity, so a successfully compiled source-bound or explicitly module/class-bound node's schemas come from its actual class rather than a same-named catalog entry.
Saved-workflow dependency diagnostics resolve that carried executable identity through the same public class-resolution authority without compiling, planning or provisioning the workflow; a same-named catalog entry cannot rescue an unavailable carried binding.
Workflow-local presence diagnostics first capture the same owned source bytes used by compilation and export, without modifying the saved graph.
An explicit flat `tools.<module>` binding resolves its contained workflow-relative file before any catalog decision; another package or module binding cannot borrow a same-named local class.
Missing explicitly bound local files retain the typed source-missing refusal, while present syntax-invalid source bytes remain available to Open for repair and are rejected by validation.
The class-definition scan for genuinely unbound local nodes ignores unrelated syntax-invalid files and still refuses ambiguous class definitions.
Installed bindings retain package/version and read-only package provenance; owned sources retain editable custom provenance.
Canvas construction uses the node-addressed metadata captured for the same accepted graph and owning root workflow or nested session; a different graph or session cannot reuse that projection.
Authored parameters and output templates remain graph facts when metadata is unavailable, and an explicit unavailable bound class cannot borrow a same-named catalog schema.
Later reconciliation uses settled validation for the displayed graph; pending validation or a global compilation diagnostic without node-specific refusal retains that bound node’s prior captured presentation metadata, which is never execution authority.
Graph replacement, including Undo/Redo, preserves the accepted snapshot's edges when metadata is missing or validation reports errors; restoring a graph is not a new connection gesture.
Interactive connection creation and endpoint updates retain compatibility and cycle checks, and backend validation remains authoritative for execution.
Invalid edits remain visible on disk and invalidate execution; keeping previous catalog metadata must never cause Run to execute old code.

Portable archives are transport artifacts only.
Import validates and unpacks all custom source files, stages the ordinary workspace document and files together, and publishes the workflow directory only after preparation succeeds.
When import receives an explicit `name_override`, it uses the destination path as the workspace ID and its leaf name as both root graph `name` and `display_name`, before calculating the artifact hash and persisting the document.
Imports without an override preserve the archive's graph names, and renaming an import does not rename embedded workflows or alter the existing workflow that caused a collision.
There is no special opened-bundle workflow mode and no reader or migration for the previous `.bioimageflow/dependencies/*/source.json` storage layout.
Previously imported workflows using that layout must be imported again from their portable archives.
Export captures the current editable files, including package helpers and assets, and packages them through the public library archive API.

The backend rejects direct or transitive containment cycles on embed, paste, import, duplicate, source update, save, and move.
Frontend cycle checks are advisory only.

### 6.3 Clipboard

Copying a workflow node includes the complete recursive graph.
Pasting preserves all child interface IDs while assigning new parent node and edge IDs.
Cross-workflow paste stages required local sources atomically in the destination workspace.

## 7. Nested Editing Sessions

Opening a workflow node resolves or creates a private durable snapshot before mounting its editor.
A root-owned snapshot is bound to the canonical workflow ID, root canvas identity, and workflow identity generation.
A deeper snapshot is owned by its parent snapshot session UUID.

The nested editor uses the standard canvas and panels.
Edits remain private until Save explicitly applies the accepted snapshot to the parent workflow node.
Closing a dirty nested tab requires discard confirmation.
Closing a nested tab whose durable snapshot still owns an open descendant is refused until the descendant closes; a failed snapshot deletion keeps the tab and private state available for an explicit retry and shows the failure reason.
Opening a custom node source in a nested editor creates and binds a private editable copy of that source under a new identity, using the snapshot revision guard.
All references to that source within the private graph share the copy; other workflow instances retain their existing files.
Reopening the source returns the same working file, and applying the graph preserves its new source binding.
From the nested source-Open persistence barrier through acceptance of its returned snapshot, an unchanged hydration queue does not submit another write against the old revision.
Actual graph edits still queue and prevent the returned source snapshot from replacing local changes; ordinary same-graph revalidation resumes outside that operation.

Saving preserves compatible parent bindings and edges by stable port ID.
Removed or incompatible connected ports require confirmation.
If the parent node changed or disappeared since the editor opened, apply reports a conflict and changes nothing.
During attached local execution, root and nested editors are mutation-locked uniformly.
Durable managed remote runs own immutable submissions and allow later graph editing under [distributed execution Section 10](platform_specs_distributed_execution.md#10-execution-panel-and-target-selection).
If a node context-menu Delete or Group action is invoked while execution owns the canvas, the graph and history remain unchanged and the editor reports the lock visibly.
Outside execution, ordinary root, draft, and nested mutations serialize through the same execution-admission gate: an admitted mutation blocks Run, concurrent mutations wait, and only an actually starting or running execution rejects a mutation as locked.

## 8. Validation And Translation

All accepted root drafts, nested snapshots, execution requests, cache operations, import, and export use the same recursive graph translator and library compiler.

Validation covers recursive graph structure, discriminator correctness, unique node/edge/interface IDs, field and DataFrame interface targets, binding and edge compatibility, recursive tool availability, workflow-local source ownership, workspace containment, source-update preconditions, and execution mutation locking.
It also validates ProcessingTool-only resource overrides, tool-declared resource floors, concurrency caps, exact execution intent, target availability, and invocation-only remote path choices.
A complete carried module/class binding, including its package/version when present, precedes catalog-name discovery; an unavailable binding produces the public loader's scoped diagnostic rather than executing a same-named active tool.
Explicit owned-source or custom-package bindings own locality, explicit package references own dependency requirements, and module/class-only references do not acquire a package from unrelated catalog metadata.
Only genuinely unbound nodes use catalog discovery; explicit version rebind changes package versions recursively while preserving graph presentation and other bindings.
Rebind uses the carried package's own active version, or metadata from that same package; absent either authority, it preserves the carried version rather than borrowing an unrelated same-named tool's version.
The dependency-dialog action confirms through PrimeVue and transforms the accepted root draft directly under its expected revision, preserving every field other than the selected package identity.
Its response carries validation and bound node metadata for the same new revision; it remains a draft edit until explicit Save and invalidates prior-binding viewing guidance.
Serialization preserves accepted root and child configuration without loading carried packages.
Compilation resolves enabled recursive capabilities, supplies one derived root engine to one public materialization, and does not install missing dependencies.
Bound resource overrides survive serialization; actual Processing declarations enforce floors/caps, while actual DataFrame overrides are refused through the public node resource setter, including before actual archive export can publish content.
Errors use scoped paths such as `segment_and_measure/cellpose_segmenter`.

Full Run rejects every diagnostic from complete-graph compilation. Run Selected derives its requested root nodes and transitive upstream root nodes from the accepted graph edges and ignores only diagnostics whose scoped node path proves ownership by an unrelated root node. Descendant diagnostics within a selected or upstream workflow boundary, global or unattributable diagnostics, unknown or unresolved requested targets, and a missing compiled workflow remain blocking.

The stateless graph endpoint validates the same canonical graph shape but does not retain editor state.
Dynamic output-schema requests accept either a bare GraphState or the existing graph/workflow_name request envelope.
Saved root and nested canvases send their originating root workflow name with the serialized graph, and downstream refreshes retain that captured owner independently of active-tab changes.
The backend resolves workflow-owned sources in that named storage context and rechecks its identity and storage after compilation; missing workflows return 404, while failed materialization or an unavailable target returns resolved: false with empty columns, including when the builder returns no workflow.

## 9. Execution And Status

Local processing exact-output planning uses the public library's `FileGroup` ownership contract before affected scientific callbacks.
`Template` declares an exact destination, `PathBase` a generated naming base, and bare Path outputs returned references; template edits cannot change those roles or owner groups.
Template controls and reconciliation follow the library's declared role, including outputs with a Path/array union annotation, rather than matching a displayed type name.
Authored overrides on returned references remain available for an explicit backend compatibility diagnostic instead of being silently erased.
Per-row, once and keyed file ownership remain independent of mapped/collective record consumption and DataFrame lineage.
Reports distinguish `output_path_collision` from `output_group_destination_mismatch` and retain effective patterns, group identity, accurate counts, bounded expansion examples and verified correction suggestions.
Completion events, status snapshots and retained local diagnostics preserve the typed report without parsing exception strings; incomplete or expired correction evidence retains explanation without claiming full revalidation.
The correction flow waits for ordinary run settlement, checks exact current draft/run/source authority, applies a normal accepted graph edit without automatic Save, and starts a new run with the original full/selected targets.
Nested corrections address the embedded graph's scoped node and respect private snapshot ownership rather than modifying saved-source provenance or silently overwriting an open editor.
Proven editing warnings use the same public checker; unknown cases remain silent.
Unexpected occupied files and dynamic generated file families retain their separate lower-level safeguards and are not automatically labelled template collisions.
The versioned output/declaration contract prevents reuse of previously unsafe processing cache selections without deleting historical records or changing their read/export authority.

Execution compiles the accepted recursive graph to one flat plan.
Attached progress callbacks are fenced to the active running execution context; a delayed event from an earlier run cannot change a later run's status or emitted progress.
Worker preparation and provision logs carry the public SDK call's explicit executable `scoped_node_path` with immutable run context, never a scope inferred from environment names, shared receipts or the last started node.
A waiting job can display setup before scientific start without a fabricated start timestamp or numeric progress.
Explicit public failure diagnostics own node details; unscoped exceptions remain run-level, and unsuccessful completion settles known running node and retained job presentations while preserving recorded progress and explicit terminal or disabled states, without claiming physical worker termination.
Internal nodes receive scoped structural IDs.
Caching remains per internal tool node, and logs, progress, validation, cache clearing, and output lookup retain scoped paths.
The attached run retains the fixed scoped executable leaf-node plan and its display names across start response, status snapshots, and completion, including selected-run dependencies and cached nodes while excluding disabled nodes and aggregate workflow boundaries. The execution banner counts unique completed or cached planned nodes, never nodes on the currently visible canvas, so nested workflows, tab changes, and Run Selected cannot alter its denominator. Row events preserve their zero-based row index and total separately from `row_progress` task current/maximum, and the browser labels each measurement according to its event kind. The banner presents one progress bar with completed-node and current-work text, reaches 100% on success, and leaves partial progress visible for failures and cancellations.
Clearing selected outputs updates the matching workflow's retained live node-status snapshot without changing the completed run's historical result; a reconnect therefore preserves the cleared and downstream out-of-date presentation.
An authoritative root-draft GET also recomputes cache-derived statuses and `cache_corrupt` diagnostics for its accepted graph against the workflow's current storage, so a backend restart does not revive pre-Clear badges or conceal newly corrupt selections. It retains accepted non-cache errors and cache errors for nodes unavailable to fresh planning, then derives response validity from the resulting errors. This is a response-only projection: it does not change persisted draft validation, graph/revision, or other durable metadata. A `pending_upstream` node is `out_of_date` only if its latest output remains published, and `unexecuted` otherwise. The accepted draft, workflow identity generation, and storage path are fenced against Clear and concurrent workflow mutations before the final plan and latest-output read.
When no durable root draft exists, each locked synthesis phase derives its graph, base saved hash and timestamp from one captured saved workflow.
The capture is not reused as current saved authority across released locks or requests: fresh saved/draft, workflow generation and storage checks retain their existing precedence, and format admission, validation, compilation and agent-context publication remain authoritative.
Each stable projected GET attempt uses one public compilation for definition validation and live cache projection, with at most one plan under the final authority/Clear fence; the compilation is request-local.
A synthesized response adopts the full compiled validation, including definition errors and tool schemas; persisted accepted drafts retain their non-cache diagnostic/schema authority, and execution authority readers remain strictly validated.
While execution is idle, a failed status in that accepted validation with an owned `cache_corrupt` diagnostic overrides a matching retained execution badge, including an aggregate workflow node with a corrupt descendant. Semantic edits, active execution states, and ordinary terminal execution badges retain their existing precedence; the exception ends when Clear removes the diagnostic.
Each compilation captures current editable and workflow-owned source bytes before loading the library workflow, without waiting for filesystem notifications.
Installed package and inherited installed-owner facts are reused from the held admitted generation rather than rescanned on every compilation or plan.
This reuse does not retain compiled workflows across requests or bypass per-invocation declarations, parameters, inputs, runtime readiness, result-record integrity, or the saved/draft and Clear fences.
Source-bound nodes select the worker-capable engine without consulting a same-named global catalog class.
The captured library payload assigns content-derived source-module identities, including helper and asset contents, to isolate Python imports between source versions.
An execution retains its captured code while later source saves affect subsequent runs.

Selecting a workflow node for Run Selected targets that workflow boundary and schedules its enabled internal completion dependencies.
Run Selected first compiles the same complete accepted graph as full Run and ignores only diagnostics proven to belong to unrelated root branches, after resolving every requested target.
When unrelated diagnostics were ignored, it publicly compiles and validates the selected-plus-upstream execution projection, preserving configuration, stable scoped identities, complete nested workflow boundaries, and relevant interface ports and edges.
Every projection diagnostic remains blocking, and accepted draft authority is rechecked after compilation before execution; diagnostic library workflows are never passed to compute.
Clean selected graphs retain one compilation, and empty, unknown, unresolved, or mixed target lists never become untargeted computations.

A workflow node projects aggregate status from its descendants while preserving the failing or cancelled scoped path.
Detached internal failures still make the workflow node fail and block its downstream consumers.

The target selector beside Run offers the built-in **Local** target and available managed remote profiles.
Local execution preserves Direct and Wetlands behavior.
The current platform compiler selects Direct for ordinary DataFrame-only graphs and Wetlands for enabled ProcessingTools, source-bound tools, or recursive graphs requiring those capabilities.
DataFrameTools run in the orchestrator with either backend; worker acceptance requires executing an actual ProcessingTool and checking its process identity and outputs.
Successful attached local runs install the verified result bundle through public `WorkflowExecutionContext.export_result_bundle`, then archive and retain its digest before engine and exact result-group cleanup, without materializing an unused returned array owner.
Managed remote execution uses the public `bioimageflow.cluster.RemoteCluster` lifecycle and follows `describe cluster → build workflow → submit → save run ID → reconnect → download result`.
Changing the target is application state and never changes the workflow graph.

The Execution panel is the engine-neutral authority for current and retained runs.
An `ExecutionSnapshot` identifies the workflow and accepted draft, target, engine and scheduling policy, normalized and backend states, timestamps, job counts, backend allocation when available, scoped job snapshots, structured diagnostics, action availability, retry relationships, result state, and a monotonically increasing revision.
Direct, Wetlands, and managed remote runs use the same snapshot presentation.
Each job is one compiled scoped node attempt; a scheduler allocation or Parsl worker task is not presented as a workflow job.

Managed runs are monitored only through public snapshots, sequence-based progress, and structured diagnostics.
They do not expose a managed-run log action.
Cancellation, retry planning and start, result download, and cleanup delegate to the public run or cluster methods, and UI availability is derived from capability and diagnostic reports.
Public run observations are projected through a strict known-field allowlist before persistence, and structured public diagnostics replace arbitrary exception text wherever the library supplies them.

A managed run persists the durable run ID plus host, cluster root, and progress sequence so restart attachment does not require the original workflow or trusted configuration files.
It also persists the deterministic workspace-owned result-bundle path so a verified local result can be reused after restart or remote cleanup.
Retry recovery persists the exact public retry plan and planned child ID, attempts child attachment first, and repeats `start_retry()` only after the public API definitively reports that the child is absent.

## 10. Saved-Source Provenance

Workspace provenance has exactly this shape:

```json
{
  "kind": "workspace",
  "workflow_id": "f6d0fc20-6461-4a69-9265-09eb0c42e57b",
  "artifact_hash": "sha256:..."
}
```

Editing an embedded workflow changes only that snapshot.
Changing or deleting the saved source never mutates or breaks an existing parent automatically.

When provenance exists, the context menu offers **Open source workflow**, **Update from source**, and **Detach from source**.

Update uses a preview/apply protocol.
Preview captures the destination identity, target workflow-node path, parent and source artifact hashes, incompatible or removed stable ports, affected edges and bindings, and workflow-local source changes.
Apply requires the immutable token and exact destructive-effect confirmation, rechecks every captured value under the mutation gate, stages sources, and commits atomically.
A conflict changes nothing.

An open editor at or below the replacement target blocks update or detach until it is applied or discarded.
Detach checks the exact invoking canvas owner and target node before changing provenance or queuing a draft write; an unrelated editor with the same node ID does not block it.
The refusal keeps the parent graph and private snapshot unchanged and explains that the editor must be applied or discarded and closed first.
Moves preserve workflow UUIDs and therefore retain source provenance without rewriting its identity or changing embedded content and artifact hashes.
Confirmed migration preserves ambiguous legacy provenance as unresolved rather than redirecting a source reference to a different workflow that reused its path.

The artifact hash is a deterministic digest of canonical recursive graph content and referenced owned sources.
It excludes timestamps, workspace paths, runtime state, provenance labels, and Python authoring provenance.
Layout is included because it is part of the editable embedded snapshot.

## 11. Python Authoring

A workflow directory may contain a trusted `workflow.py` authoring source.
It must export `build_workflow`, which is invoked exactly once and must return a standalone BioImageFlow `Workflow`.

Python is an authoring input, never a persisted execution model.
The build operation materializes the returned workflow into the same canonical `GraphState`, validates it, stages its documented runtime-source bundle, and saves only after preview and confirmation.
Preview retains every runtime-source record from the strictly validated library archive, including envelopes carrying viewing metadata; Apply stages those captured bytes without reimporting the authoring entry.

The GUI exposes **Build from Python source** in trusted desktop mode.
It first saves the current canvas to establish preview authority; cancelling the build preserves that post-save graph without applying the materialized replacement.
An accepted replacement updates the owning root canvas and its visible title from the materialized graph while preserving the addressed workspace workflow identity.
The request never accepts an arbitrary path or module string.
The backend resolves only the addressed workflow's allowed authoring source, rejects path or symlink escapes, and disables the operation in ordinary webapp mode.

The authoring hash covers a canonical manifest of all allowed Python files under the authoring root, including imported local helpers.
Preview captures immutable bytes and apply conflicts if the live manifest changed.
Each build uses a fresh import context.

Run, nest, copy, reopen, and export operations use only the materialized graph and never import the Python authoring source.

## 12. Persistence, Drafts, And Lifecycle

Opening an existing workflow with a missing owned-source manifest or Python file returns HTTP 409 with the stable code `workflow_source_missing` and actionable workflow-relative file details.
When an older `.bioimageflow/dependencies/<source-id>/source.json` record exists, the message identifies the unsupported layout and directs the user to reimport an archive or manually convert the records; opening does not perform conversion.
HTTP 404 remains reserved for an absent workflow on this read path.

Root drafts use revision compare-and-swap, a saved-artifact baseline, validation, dirty state, and writer metadata.
The canonical root persistence resource distinguishes locally authored semantic changes and pending draft writes from saved-artifact dirty presentation and recovery-only persistence.
Accepted external graphs can remain unsaved while receiving newer revisions, including notices received during an earlier fetch or install, when no local semantic edit or draft write intervenes.
Same-graph validation preserves origin; Keep my canvas retains local ownership, while explicit external resolution and clean accepted Save clear it.
A remounted dirty frontend draft remains conservatively protected because writer metadata cannot recover its earlier semantic origin.
Nested snapshots use their own revision compare-and-swap and ownership chain.
Save and Run operate on exact accepted snapshots.
Remote draft changes are resolved explicitly before destructive or execution operations.
**Save agent version as copy** preserves the fetched agent graph and all recursively referenced workflow-local sources, including sources absent from the saved baseline.
It copies editable `tools/` files, excludes results and draft/runtime state, and leaves both the original saved workflow and its current draft unchanged.
The destination becomes visible only after its graph and sources are prepared successfully; failures do not leave an empty workflow.
The copy request carries the captured source identity generation to reject a deleted and recreated source.

Workflow identities are persistent UUIDs stored outside portable graphs; paths are mutable locations exposed separately as `relative_path`.
Creation, import and duplication allocate fresh UUIDs; moves preserve UUIDs, identity generations, draft/snapshot revisions and dirty baselines.
New workflow creation loads the accepted backend graph, retaining its slash-free definition name and configuration.
Every New entry point follows the Workflows panel selection until Create submission; a workflow row selects its parent and no selection selects the root.
Submission captures workspace and parent path through completion and conflict retry; an absent or changed destination is refused rather than recreated or silently replaced with the root.
The confirmed, byte-backed-up format migration assigns UUIDs once and remaps mutable saved, draft, nested, preference and registry references using captured old-path/generation ownership.
Format notices describe saved-document and editing-state upgrades, including persistent identity, rather than asserting that every affected graph is schema v1.
Migration validates every proposed payload and its planned saved/draft ownership before creating the recovery journal or replacing any authority; replay also validates all remaining targets before publication.
Required nullable tool metadata, including DataFrame-tool `row_consumption: null`, survives compact serialization of draft and nested validation results without weakening input validation.
Recovery of an already-confirmed journal written by the former null-omitting serializer may restore only missing DataFrame-tool `row_consumption` nulls proven by the digest-verified original backup.
That deterministic repair preserves the confirmed journal, exact backups, graph, draft revisions and dirty baseline, accepts its already-repaired bytes after another interruption, and never infers processing-tool row semantics or repairs unrelated validation failures.
Invalid-payload errors report the authority, target path, validation fields, plan and original location with a retained backend traceback and the distinct `workflow_format_recovery_required` code.
A migration-only receipt supports browser recovery reconciliation; unattributable or reused-path recovery remains an explicit conflict and is never attached by current path alone.
The receipt is retired after reconciliation and never enables path-addressed workflow requests.
Browser recovery storage uses canonical workspace path, workflow UUID and generation as its durable key; legacy unscoped records remain unresolved until ownership is proven or the user explicitly selects a destination.
Acknowledgment and cleanup retain the captured workspace and exact recovery owner across asynchronous waits.
UUIDs do not enter portable archives or scientific identity, and immutable run artifacts are not rewritten.
Catalog read freshness also includes accepted same-ID metadata updates such as Save and dependency refresh; these are not identity-generation changes.
Backend listing and format scans discover current workspace folders without descending into a workflow directory after its workflow.json boundary; workflow-owned results and sources are not catalog folders.
Any shared path snapshot expires with that operation rather than hiding subsequent external filesystem changes.
Pending tree reuse is limited to that current catalog authority and captured workspace-selection revision, and a caller retries a stale catalog read at most once without joining its own expired request.
Move, rename, delete, duplicate, and save operations bind to captured identities so delayed responses cannot mutate a recreated same-ID workflow.
Delete confirmation captures canonical workspace and selection revision before any freshness barrier, including demo removal; workspace changes withdraw the request and late responses cannot dispose a new owner or erase its scoped recovery.
Moves coordinate physical locations and path metadata under the mutation gate and recovery journal.
Idle affected canvases flush root drafts and private nested snapshots without Save or apply and retain their registrations, unsaved state and undo history.
Writes recheck UUID and storage independently of Refresh, reject duplicate or missing identities, and never recreate an old directory after an external move.
The optional `X-BioImageFlow-Workspace` owner header binds pending canvas, editor and agent requests to their captured canonical workspace and refuses a same-UUID workflow in a newly selected workspace; asynchronous request work retains the selected store.
Workflow draft, tree and active-workflow notifications carry their workspace captured before scheduling; clients compare against the backend-resolved workspace reported by Settings, reject a different selected owner and guard active-workflow completion after catalog refresh.
The resolved workspace is independent of the nullable configured preference; a pending workspace selection withdraws the prior resolved owner, and delayed settings hydration cannot restore it.
Catalog and structural responses from a previously selected workspace cannot update the new workspace's workflow metadata, folder selection or active canvas, including copies sharing UUIDs and generations.
Duplicate UUIDs remain unavailable until explicit copy resolution selects an exact relative path, UUID and saved-document digest.
That operation uses synchronized backups and a forward-recoverable journal to assign the selected directory a fresh UUID, preserving its content, results and root draft revision/baseline; other copies remain unchanged.
The Review copies UI requires affected editors to close, and backend active-run guards remain authoritative.
Moves are refused while affected local or managed execution owns storage; external movement during an active run reports unavailable storage without retargeting the engine.
Before copy-identity resolution, workflow/folder moves or deletion consult the storage-owner veto, the backend holds local execution admission and refreshes affected nonterminal Direct/Wetlands entries through their existing live adapters.
This refresh runs outside workflow/snapshot filesystem locks and uses the coordinator's ordinary per-execution observation lock and revisioned persistence, so a completed local run need not wait for the background polling interval before an idle mutation can proceed.
Unrelated workflows and managed runs are not refreshed by this local mutation path; absent adapters, active observations and observation failures retain the storage veto rather than inferring completion from an idle manager.

The platform keeps an atomic, revisioned execution registry under the active workspace, separate from graphs and cache storage.
The registry is an index and presentation cache rather than authority for managed run state.
It stores only non-secret profile attribution, accepted snapshot identity, durable run identity, managed attachment tuple, progress cursor, retry and cleanup journals, managed result-bundle identity, allowlisted observation fields, and normalized presentation state.
Listings, startup recovery, and new runs use the current workspace; an already loaded or created execution remains bound to its original workspace for registry, journal, poller, and result writes after a workspace switch.
On restart, managed entries attach through `RemoteCluster(host=..., root=...).attach(run_id)` and converge from public run observations without importing the original cluster script or resubmitting.
For a succeeded run with a verified retained archive, result access uses the local bundle before attempting remote attachment.

Every named workflow derives its BioImageFlow runtime storage as `<workflow-directory>/results`.
This path is not configurable or persisted in `GraphState` or workspace metadata.
Moving and deleting a workflow naturally carry or remove its results, while duplication copies only the reusable workflow definition and workflow-local tools.

Every direct or merged result-table response pins each displayed source to the library's public `(run_id, node_key, result_key, record_id)` identity captured before the page or projection is built.
Modern Node Data and CSV validate the latest link schema and contained relative target, require the canonical retained run/node view named by its provenance, and validate that retained identity and its immutable record before serving rows; malformed latest or run-node provenance and corrupted Parquet return HTTP 409 without a raw-file or companion-CSV fallback. Only a latest view with absent `result.json` uses the legacy unpinned reader; a malformed present file is not legacy.
Node-image, thumbnail, and Reveal requests capture their requested node's current result before reading its DataFrame and resolve relative owned-asset values through that exact record's library manifest; absolute external-path values remain absolute, and legacy unpinned values retain their existing lookup rules.
For each displayed structural column, the same response carries the viewer declaration captured by that exact retained identity; a captured `null` declaration is distinct from legacy unpinned metadata whose viewer status is explicitly unknown.
Individual and merged modern tables derive column types and viewers from the same request-local producer snapshot already admitted for that record, without another storage read or a cross-request metadata cache.
Concrete carried output declarations remain authoritative for empty and all-null columns and never borrow a same-named current catalog schema; missing or dynamic declarations and columns not declared by a passthrough model use DataFrame type inference without catalog substitution.
A malformed present output descriptor or mismatched carried metadata identity returns HTTP 409; legacy unpinned tables retain their separately qualified current-tool declaration and DataFrame inference behavior.
Pagination and selected-cell viewer requests reuse that exact identity and never resolve `latest` again; displayed row offsets select only a cell within the pinned artifact and never participate in preference identity.
Legacy retained views with absent result provenance remain readable as explicitly unpinned tables, but they cannot use exact selected-cell viewer resolution or modern retained-identity guarantees.
Effective viewer requirements for retained output come from that run-node result's stored viewer metadata, including cache hits, rather than from a mutable current tool schema.

Per-output napari favorites are local state in the separate atomic `viewer-preferences.json` authority described by `platform_specs_napari_environments.md`.
They use a durable workspace UUID plus workflow generation, structural node path, and output key; they never enter graph/archive bytes, execution dependencies, or cache identity.
Workflow UUIDs and generations remain unchanged by moves, so persistent viewer preference keys survive relocation; deletion and duplication retain their distinct lifecycle rules.
Stateless graph services use the private workspace fallback `<workspace>/.bioimageflow/runtime`.

The platform publishes a disposable, human-facing view at `<workflow-directory>/results/outputs/latest`.
This view resolves the latest successful result independently for each node and may therefore combine outputs from different workflow runs.
It uses symbolic links when the workflow filesystem supports them and otherwise falls back to portable BioImageFlow pointer files.
Copying is not a publication preference because `latest` is a lightweight projection rather than an independent backup.
Preferences reports the effective publication mode and warning, if any, but does not expose a mode selector.

Workflow export uses one dialog with these platform-owned choices:

- **Workflow only** saves an unsaved addressed root workflow when necessary and downloads the BioImageFlow recursive workflow archive, including owned workflow-local sources but no results.
- **Workflow with results from the latest successful run** saves when necessary and downloads a platform results bundle containing the current workflow archive plus copied outputs and provenance from exactly one pinned latest successful run.
- **Latest result from each node** downloads materialized copies of the current per-node latest projection; its files may come from different runs.
- **Results from the latest successful run** downloads copied outputs and provenance from exactly one pinned latest successful run, without compiling, saving, or archiving the workflow definition.
- **Latest result from each node → folder** is an additional desktop-only destination action and materializes the per-node latest projection as ordinary files in a generated child directory of the selected parent.

The first four choices appear in this order and download ZIP archives.
Descriptions distinguish per-node mixed-run results from a single successful run; a successful selected-node run is eligible and does not imply whole-workflow coverage.
A workflow-containing bundle carries the current saved definition, which may have changed since the selected run.

Results-only exports do not save or mutate the workflow definition and remain available while graph mutation is locked.
Workflow-containing exports use the normal save and mutation barriers.
An empty latest projection or absent successful run is reported as unavailable rather than producing an empty archive.

The desktop folder export writes `.bioimageflow-output-export.json` with schema `bioimageflow.platform.output-export.v1`.
Replacement is allowed only for a directory carrying a valid marker for the same workflow.
Materialization and marker creation complete in a sibling staging directory before an atomic install, and a failed replacement restores the previous marked export.
The selected parent directory and unrelated existing directories are never replaced.

The workflow-and-results bundle writes the top-level manifest `bioimageflow-results-bundle.json` with schema `bioimageflow-results-bundle/v1`.
The manifest identifies the workflow, nested workflow archive and its SHA-256 digest, pinned successful run ID, and copied run-results path.
It is a self-contained export artifact, not a portable workflow archive, and workflow import rejects it with an explicit unsupported-media response.
Only the nested workflow archive inside the bundle is importable.
The successful-run results-only bundle uses the same manifest schema with `kind: "results-only"`, omits the `workflow` member and archive directory, and retains workflow ID, pinned run ID, and result path.

A workspace-document backup, when provided, remains a separate platform artifact and is not accepted as a BioImageFlow workflow archive.

### Bundled demo workflows

The application loads demo bundle version 7 from a single unversioned `demo_workflows/` directory, whose root graph and every recursively embedded graph use canonical schema version 2.
All packaged-tool bindings pin the Core 0.6 output-ownership cohort: common/I/O/spot tools 0.3.0 and segmentation tools 0.4.0; the maintainer exporter retains those release pins independently of source-checkout package versions.
New Fish Analysis installations label the two embedded instances FOLS2 Marker Spot Analysis and CSF1R Marker Spot Analysis; existing installed copies are not replaced.
The Fish Analysis overlap tables carry the source image filename on every row. Its final statistics table contains one row per image and a final Global average row, with aggregate spot counts divided by the total number of nuclei across images.
The bundled Fish Analysis marker branches use distinct internal node IDs and parallel execution with the locked published BioImageFlow runtime, whose parallel branch workers retain scoped names and result views. The final tool groups mapped overlap rows by their immediate parent image row index, yielding one row per input image and a weighted Global average row.
The platform templates are generated deterministically from the maintained Python examples for **Fish Analysis** and **Parameters Space Exploration**, with platform-owned Fish Analysis overlap and summary tools and separate parameter-exploration processing and DataFrame tool modules; generation fails if any bundled graph is not recursively schema v2.
The parameter-exploration template gives each ATLAS parameter row a distinct mask output path using its row index, so parallel detections cannot overwrite one another.
The examples are self-contained definitions that download their public input data into workflow-managed run assets and do not reference repository-local datasets.

Initialization installs both templates under `Demo/` only when the active workflow root did not exist before initialization.
An existing workflow root is not seeded merely because it is empty, and a workspace change applies the same new-root rule.
No launcher post-install hook, user-home marker, or demo-folder filesystem watcher participates in this decision.

Demo status is derived from each canonical path and `metadata.bundled_template` identity.
A matching template identity is installed regardless of its recorded bundle version and is never overwritten by restart, application upgrade, bundle version change, or an explicit install call; an absent identity is missing; an occupied canonical path without matching provenance is a conflict.
Moving or renaming a demo detaches it from canonical status, so a later install may create a fresh copy at the canonical path.

Settings exposes explicit install and remove actions.
Install is idempotent, installs only missing templates, refuses canonical conflicts, and remains locked during execution.
Remove deletes only recognized canonical demo workflows through the normal generation-aware deletion coordinator, preserves unrelated `Demo` children, and removes the folder only if it is empty.
Before publishing missing demos, both automatic initialization and explicit installation recursively collect their bundled package/version pins and install missing or load-failed versions through the normal package installer.
Healthy exact installed versions are reused; alternative installed versions and active-version selections remain unchanged.
Canonical conflicts and incomplete pins refuse before package installation, and canonical collisions are checked again before publishing the captured missing templates.
No new demo is published until every required package succeeds; concurrent API reads after a workspace switch wait for this same setup gate.
Desktop startup allows up to five minutes for readiness, including cold package downloads, emits a setup notice after ten seconds, and still fails immediately if the backend thread exits.
Existing or edited installed demos never trigger dependency installation or replacement, and ordinary workflow opening keeps its existing missing-dependency diagnostics without installing packages.
Automatic setup failure logs actionable retry guidance and leaves the application usable with an existing empty root, preventing automatic retries on later requests or restarts; Storage's explicit install action retries setup.
Successful shared package installations survive a later failure and are reused on retry; explicit attempts preserve the primary package error even if catalog refresh also fails.
Demo removal does not uninstall shared tool packages.
Execution environments and public input data remain lazily prepared when the workflows run.

## 13. Node Data Inspection

The v1 Data Table panel is named **Node Data** in v2 because it inspects the output DataFrames owned by selected nodes rather than arbitrary datasets.
For a workflow node, exposed outputs resolve recursively to their scoped internal data nodes while preserving workflow output aliases.
Related selected nodes and requested upstream context use the consolidated projection service when their stable indices have an obvious lossless alignment; otherwise their DataFrames remain vertically stacked with independent query state.

Filtering, sorting, pagination, totals, and CSV export operate on the same immutable result snapshot and scoped node identities.
Filtering precedes sorting and pagination, and CSV applies the same active filter and sort contract.
The default page size is the persisted user preference, initially 250, in Paginated browsing mode.
Preferences → Display also offers Continuous scrolling; both modes use the same bounded virtual row viewport, while continuous mode fetches and evicts blocks against a fixed per-source result-identity vector.
Legitimate mixed-run source vectors remain valid; no source identity may change between blocks, and snapshot metadata outlives evicted row payloads.
Sorting/filtering and mode changes reset the row window without replacing its selected results; Refresh or accepted replacement data starts a new inspection atomically, and prior responses cannot populate it.
Stacked fallback retains its captured identities for each individual table and CSV; unpinned legacy tables retain paginated behavior with an explanation.
Individual and merged tables share the column-sizing contract in v1 Section 3.6: bounded initial content sizing, stable widths across data-page updates, independent resizing through visible separators, and one **Reset column widths** action.
Width persistence stores only explicit user choices by workflow/table and stable column identity, not measured component-update snapshots.

Node Data is a read-only inspection surface during execution.
A result_pending HTTP 409 permits bounded publication retries; result_unavailable and unclassified conflicts are surfaced immediately without polling in individual and consolidated tables.
Rejected immutable records, unsupported cache schemas and mismatched captured identities remain unavailable without raw-file fallback or automatic conversion, and their diagnostic retains the validation cause and recovery guidance.
Thumbnail requests are initiated only when their rendered row enters the visible table viewport, and nested canvases use their own canvas-scoped Node Data query state.
Repeated selections share service-owned thumbnail setup and rendering by source fingerprint, and concurrent cells share in-flight requests without letting one departing subscriber cancel another.
The frontend owns one polling chain and a bounded completed-Blob cache per exact source address within an accepted inspection; Refresh revalidates even unchanged retained IDs, including mutable external files.
Thumbnail/image/offset/Reveal requests and individual CSV carry the displayed exact result, independently of later latest-pointer changes.
Viewer environment resolution occurs only on an explicit primary/menu action, never for each mounted or scrolled image cell; every action retains its captured artifact and explains an unavailable saved preference before a fallback open.
Pending work survives cold installation without a fixed client retry-count failure; terminal statuses stop polling, and actual installation shows the preparation notice defined in v1 Section 2.6.
After the initial progress response, bounded server completion waits replace increasing client backoff; thumbnail result I/O runs off the event loop and BioIO selects the preview plane lazily across installed reader formats, including directory stores.
The backend disk cache remains fingerprint-authoritative, ready PNG publication is atomic, and row-addressed HTTP responses do not retain stale browser images.
In an opened nested canvas, selecting an internal node queries its own result using the full root-relative instance path and root workflow storage identity.
Focusing an already visible Node Data dock preserves the projection and in-progress cell gesture; revealing a previously hidden dock refreshes its projection.
Node Data dock focus preserves that canvas selection; pending startup restoration cannot reactivate the root after an accepted Open and subsequent nested inspection (v1 Section 3.8).
The Workflows panel separately owns explicit row/folder browsing: automatic startup loading and canonical activation preserve that choice, while a later deliberate presentation or canvas activation follows its named workflow (v1 Section 3.8).
Nested node status and progress are projected from the same scoped root execution when that editor still presents the applied instance; private edits retain the ordinary validation and cached-result behavior until applied and rerun.

## 14. API Surface

The v2 API includes canonical workflow lifecycle routes; root workflow-draft routes; nested workflow-snapshot routes; recursive validation, execution, output-schema, cache, package, and tool routes; source-update preview and apply routes; trusted Python-source preview using the same apply route; and explicit workflow and result exports.

Execution APIs include strict profile and target models, sanitized cluster and connection descriptions, typed remote path plans, exact run preflight without a root-input field, plural execution snapshots, reload of retained observations, ID-specific cancellation, persisted retry preview and confirmation, managed result download, and typed plan-based cleanup.
Managed profile records select a trusted desktop Python script whose top level defines `cluster = RemoteCluster(...)`; their persistence contains identity, revision, name, enabled state, script path, observed digest, and non-secret cluster host/root observations.
Target listing reads those saved observations and capability support without executing the selected scripts; script execution occurs only during profile validation, explicit describe, and submission.
Version-1 low-level Parsl and transport profiles are dropped without archive or conversion.
If the saved default target no longer names Local or an enabled current profile after that load, the setting is durably repaired to Local.

The export routes are:

- `POST /api/v1/workflows/{name}/export` for the portable workflow-only archive;
- `POST /api/v1/workflows/{name}/exports/latest-results` for the copied latest-results ZIP;
- `POST /api/v1/workflows/{name}/exports/latest-results-folder` for the desktop copied-folder export;
- `POST /api/v1/workflows/{name}/exports/successful-run-results` for the pinned successful-run results without a workflow archive;
- `POST /api/v1/workflows/{name}/exports/workflow-run-bundle` for the workflow and pinned successful-run bundle.

Download routes complete their temporary materialization before returning a streamed file response and remove temporary state after the response.
The desktop folder route accepts an absolute existing parent directory and a replacement flag, derives the export child name itself, and is forbidden outside desktop mode.
Expected export failures use stable status categories for missing workflows, forbidden or unsafe destinations, existing destinations, unavailable results, invalid requests, and internal materialization failures.

OpenAPI is the sole normative frontend API type source.
Generated discriminated graph, interface, edge, provenance, and source-operation types are consumed directly without handwritten compatibility aliases.
Workflow-draft routes and response models are also generated; the remaining handwritten draft response/conflict shapes in `frontend/src/api/workflowDrafts.ts` are transitional debt to remove, not an additional contract authority.
`POST /api/v1/napari/viewing-readiness` accepts a `ViewingRequirementsManifest` directly, including the exact manifest returned after import, and returns the backend-authoritative desktop-only passive compatibility report without rereading workflow state.
Unknown manifest metadata remains a separate diagnostic category and does not contribute to outputs_needing_setup; unknown inventory for a known requirement group still requires viewer verification.
Saved viewing inspection derives the manifest through the normal source-aware graph compiler and preserves actual construction diagnostics instead of treating an empty failed construction as complete metadata.
The report preserves every structural output identity and declaration or unknown reason, shares registered-inventory candidate evaluation with retained-artifact resolution, and returns independent normalized requirement groups with managed-create prefill rather than unioning incompatible output needs.
`POST /api/v1/editor/open-node` identifies the workflow ID and identity generation, the accepted revision, the node ID, and an optional nested session UUID.
It resolves the addressed node's actual source and rejects stale or missing identities instead of falling back to the global registry for bound local sources.
Nested source preparation returns the updated accepted snapshot along with the editor response.

### 14.1 Platform-Owned Integration Settings

Application-wide integration settings are platform-owned and are not contributed by installed tool packages through schemas, HTML, Vue components, or other executable frontend extensions.
An integration that needs global configuration is added to the platform core with its storage, validation, secret handling, UI, tests, and compatibility behavior.

Integration consumers use the captured process deployment mode, including when a reused settings file or mutable fallback metadata names another mode.
The generic settings API cannot switch deployment mode or a webapp administrator workspace root; these policy refusals precede credential access and persistence.
Trusted startup administrator roots, desktop workspace editing, live development preferences and the explicit file-only unsafe-webapp debug switch retain their existing authority; this introduces no authentication or administrator-role framework.

Managed remote profiles are platform-owned integration settings.
Desktop users select and explicitly trust a local configuration script, while webapp profiles are provisioned out of band and remain read-only without introducing a new administrator role.
SSH host, scheduler, project or account, queue, writable root, and optional Modules or Spack initialization remain genuine site facts in the selected script and reusable templates rather than duplicated platform form state.
Resolved secrets are never stored or returned.

OMERO remains a platform-owned integration consumed by dedicated tool packages.
The OMERO settings UI renders each named server instance as a separate responsive form card with individually labelled fields and card-local Save, Duplicate, and Remove actions.
Cards use multiple field columns when space permits, collapse to one column in narrow windows, and do not require horizontal scrolling to reach fields or actions.
Saved cards offer **Download** and **Upload** from the independent `bioimageflow_omero_tools` package through the active canvas command facade.
Each action captures the saved non-secret connection fields and exact installed package/version/module/class binding; changing settings or the catalog does not alter existing node targets.
Unsaved connection or password edits, a missing writable canvas, and unavailable matching package tools disable these actions; package installation remains the normal Tools flow.


Fiji is also a platform-owned desktop integration, but the Fiji application remains user-installed and user-managed. The platform stores and validates the selected installation directory, resolves result images from their workflow-scoped identities, and never exposes this local-launch capability in webapp mode.

Named napari environment registrations, managed recipes and operations, inventories, defaults, filename rules, and output favorites are likewise platform-owned local integration state.
They never enter recursive `GraphState`, artifact hashes, workflow archives, retained result snapshots, or processing dependency resolution.
Managed creation, copy, retry, cancellation, and deletion therefore do not acquire a workflow graph mutation lock; their own environment UUID and registry revision contracts prevent them from targeting a replaced local installation.
A pristine desktop Napari registry receives a metadata-only setup-needed default without runtime access; explicit Setup/retry retains its UUID, while Forget of that never-installed declaration prevents automatic recreation through the registry revision.

## 15. Keyboard And Context Actions

In the main Tools catalog, a single row click toggles the tool documentation panel, a double-click adds the tool to the active canvas at its default position, and drag-and-drop adds it at the requested position.
The catalog has no separate information button, and its script, rename, delete, and environment actions do not trigger either row interaction.

Ctrl/Cmd+S saves the active persistence context.
In a root tab it saves the workspace workflow; in a nested tab it applies the accepted nested snapshot to its parent.

The workflow-node context actions are **Open workflow**, source actions when provenance exists, Rename, Enable/Disable, and Delete.
The selection action is **Group into workflow**.

The Run toolbar includes an execution-target selector whose visible value applies to every run command.
**View → Execution** opens the retained run monitor.
Run actions address one execution ID for cancellation, retry, result download, retained-observation reload, and cleanup; managed retry confirmation always names its captured target and planned child run.

## 16. Files Source Selection

The Files source tool accepts either one filesystem Directory or an explicit ordered Files list.
Directory remains singular because its Glob pattern and Recursive settings describe one directory scan.
The two source parameters are mutually exclusive.

In desktop mode, Directory provides **Select folder** and Files provides **Select files**.
Selecting one source replaces its value and clears the other source in one graph edit.
Cancelling a native dialog changes nothing.
The Datasets panel is absent from the desktop dock and View menu because desktop inputs remain ordinary local filesystem references.
Dropped desktop files are neither uploaded nor copied.
Dropping local files or folders on the canvas creates a Files node at the drop position.
A single dropped folder populates Directory; a compound drop expands each folder's immediate files into the explicit ordered Files list so that list never contains invalid directory paths.

In webapp mode, the Files source controls provide one shared **Select in Datasets panel** action instead of native filesystem actions.
The action reveals and activates the Datasets panel without changing parameters or entering the single-file parameter picker.
Users may select managed files or multiple managed folders there; **Set files on “node name”** resolves the selection to an explicit ordered Files list and clears Directory in one graph edit.
Managed folders do not populate Directory because they are logical dataset groups rather than server filesystem paths.

The Datasets panel selection summary occupies its own footer row.
Footer actions appear below it with visible spacing and wrap without touching at narrow panel widths.
This section overrides the Files-source-specific browser folder behavior inherited from v1 Section 3.5.3; other path parameters retain the v1 picker behavior.
