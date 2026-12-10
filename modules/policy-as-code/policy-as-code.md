# Policy as code (demo module guide)

This guide explains the implementation detail of this module, including the
recipe for how to build system policies as code.

Module entrypoint: `modules/policy-as-code/policy-as-code.sh`

## What Clone and Own does

1. **Export** Central's system (built-in) policies as `SecurityPolicy` YAML,
   rename them, and drop fields that only make sense on system policies.
2. **Disable** all system policies so they stop competing with the copies you own.
3. **Apply** the custom CRs on the Central cluster (in this demo with `oc apply`;
   in production that step is usually Argo CD or another GitOps tool).

```bash
./modules/policy-as-code/policy-as-code.sh --run
./modules/policy-as-code/policy-as-code.sh --run --dry-run
./modules/policy-as-code/policy-as-code.sh --status
./modules/policy-as-code/policy-as-code.sh --uninstall
```

`--run` always starts from a fresh export of the active lab. It replaces the
YAML under `modules/policy-as-code/data/` (those folders are module-owned, not
a place to keep hand edits).

## Export API (same as "Save as Custom Resource")

This is the same Central call the portal uses for **Save as Custom Resource**.
Note the path is under `/api/...`, not `/v1/...`.

```http
POST /api/policy/custom-resource/save-as-zip
Content-Type: application/json

{ "ids": ["<policy-uuid>", "..."] }
```

Response: a zip file with one `.yaml` per id.

How we pick the system-policy ids, download the zip, and unpack it is in
`modules/policy-as-code/policy_as_code.py`.

## Where the files live

| Path | Role |
|------|------|
| `data/raw-system-policies/` | Exact Central export (before rename / cleanup) |
| `data/system-policies/` | Ready-to-apply CRs - this is what `--run` applies |
| `data/README.md` | Short pointer back here |
| `.cache/policy-as-code/` | Install backup only (on/off state + CR allowlist for uninstall) |

Both YAML directories are gitignored and rebuilt on every `--run`.

## How the YAML is reshaped (the clone)

In the product UI, system policies are not edited as code until you **clone**
them. The export API still returns system-shaped YAML, so this module's post-
processing **is** that clone.

### New names (required)

| Field | Rule | Example |
|-------|------|---------|
| `spec.policyName` | `(As Code) <original name>` | `(As Code) Unauthorized Process Execution` |
| `metadata.name` | `as-code-<slug>` (DNS-1123) | `as-code-unauthorized-process-execution` |
| Filename | `as-code-<slug>.yaml` | same |

The system policy keeps its original name. Without a new name, it is not a clone.
In Policy Management the owned copies sort together under the `(As Code)` prefix.

### Fields we remove

These belong on system policies, not on the copy you own:

| Field | Why drop it |
|-------|-------------|
| `spec.isDefault` | Marks system vs custom; export copies `true` from OOTB |
| `spec.criteriaLocked` | Lock flag for defaults; unused on a CR |
| `spec.mitreVectorsLocked` | Lock flag for defaults; unused on a CR |

Also leave out Central noise that should not be in Git: policy `id`, `SORT*`
fields, `lastUpdated`, and `source` (the controller sets declarative source).

### Ownership label

```yaml
metadata:
  labels:
    acs-demo-setup/module: policy-as-code
```

Uninstall only deletes CRs that carry this label and appear on the install
backup allowlist.

### What we keep

After rename and cleanup, keep the exported behavior as-is: description,
rationale, remediation, categories, lifecycle stages, event source, severity,
sections, exclusions, scope, enforcement, MITRE vectors, evaluation filter, and
`disabled` (so the owned copy starts with the same on/off state the system
policy had).

### Notifiers

The zip export turns notifier ids into names. Keep names that exist on this
Central; drop UUID-looking values; omit the field if nothing remains.

## Install backup and uninstall

Before changing Central, `--run` writes a small JSON backup under
`.cache/policy-as-code/<labId>/<timestamp>/install-backup.json`:

- each system policy's id / name / previous `disabled` flag
- the list of CR names it is about to apply

`--uninstall` uses that file to delete only those CRs (and only if the ownership
label is still present) and to restore each system policy's previous on/off
state. It does not delete the backup or the on-disk YAML.

## Talk track

System policies are designed to provide a starting reference. RHACS ships some
of them as enabled so that a green deployment will provide immediate value.
However, for any sustainable deployment we recommend that customers take
ownership and use policy as code instead of the system defaults. We call this
"Clone and Own". You can do that in 3 steps:

1. **Export** Central's system (built-in) policies as `SecurityPolicy` YAML,
   rename them, and drop fields that only make sense on system policies. Store
   these custom CRs in a git repo.
2. **Disable** all system policies so they stop competing with the copies you own.
3. **Apply** the custom CRs on the Central cluster. In this demo we use
   `oc apply` directly. In production that step should use a GitOps tool like
   Argo CD.

Show the owned policies in Policy Management under the `(As Code)` name prefix.
