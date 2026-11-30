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

## Workflow and approvals

Products with a workflow show their state, the possible transitions and — for a transition that is not
possible — the reasons. A transition re-evaluates the configuration against the active catalog right
before the state changes.

An approval is recorded for the configuration as it is at that moment. If a covered value changes, the
approval becomes stale; after its validity it expires. Approvals that document a decision taken
elsewhere need an evidence reference.

## Catalog administration

Under **Settings** (permission `server_manager:admin`): the active catalog (source, version, hash), its
warnings, reload, a dry run for a candidate catalog with its tests and the effect on stored servers, and
the stored releases.

See the [catalog documentation](catalog/index.md) and the [API reference](catalog/api.md).
