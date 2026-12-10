# policy-as-code data

| Folder | Contents |
|--------|----------|
| `raw-system-policies/` | Central `save-as-zip` output as emitted (module-owned; wiped on `--run`) |
| `system-policies/` | After the owned-clone recipe - **module apply source** (module-owned; wiped then rebuilt on `--run`) |

These YAML dirs are **not** a user workspace. Module **`--run`** deletes their contents first, then writes a fresh Central snapshot before apply.

Full transformation rules and talk track:

https://github.com/boazmichaely/acs-demo-setup/blob/main/modules/policy-as-code/policy-as-code.md

Refresh (as part of install):

```bash
./modules/policy-as-code/policy-as-code.sh --run
```

YAML trees are gitignored; this README is tracked.
