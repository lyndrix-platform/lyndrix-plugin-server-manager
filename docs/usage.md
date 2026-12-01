# Usage

## Inventory

The list shows every server. Its columns, filters and search fields are declared in the catalog
(`views`). Servers pushed in by other systems are read-only unless their source accepts write-back.

## Configuring a server

**New server** opens the product selection and then the configurator. Steps, groups, fields, widgets and
their order come from the catalog's `forms`. While you type, the server evaluates the input:

- choices that are not possible are greyed out and say why;
- messages appear at the field they concern;
- the last step shows the checks, what is still missing, derived changes that need a confirmation, the
  order positions, the price estimate and the approvals the configuration needs.

A draft can be saved while it is incomplete. Saving states the revision the edit is based on; if someone
else saved in between, the save is refused and nothing is overwritten.

A saved request of a product with a workflow is not "in operation": it gets the status the catalog
marks as `initial` (in the demo catalog *Planned*), and the workflow sets the following statuses
(*Ordered*, *In operation*, *Decommissioned*).

## Workflow and approvals

Products with a workflow show their state, the possible transitions and — for a transition that is not
possible — the reasons. A transition re-evaluates the configuration against the active catalog right
before the state changes.

Each operation walks its own path through the workflow, and only the steps of the current operation are
offered. In the demo catalog a new server goes draft → review → reserved → ordered → in operation, a
change draft → review → in operation, a decommissioning draft → review → decommissioned. Once an
operation is finished (the server went live, a change was applied, a decommissioning was withdrawn),
opening the server starts the next operation its state allows — a change, or the decommissioning.

Deadlines show whether they are running, overdue or settled: the delivery period of the demo catalog
starts with the binding order and is *met* or *missed* once the provisioning is confirmed.

An approval is recorded for the configuration as it is at that moment. If a covered value changes, the
approval becomes stale; after its validity it expires. Approvals that document a decision taken
elsewhere need an evidence reference.

## Catalog administration

Under **Settings** (permission `server_manager:admin`): the active catalog (source, version, hash), its
warnings, reload, a dry run for a candidate catalog with its tests and the effect on stored servers, and
the stored releases.

See the [catalog documentation](catalog/index.md) and the [API reference](catalog/api.md).
