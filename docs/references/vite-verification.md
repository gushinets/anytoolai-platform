# Verify Vite development tooling

Run from a clean checkout of the commit under review. Record the SHA and tool versions.
Use the pnpm version in the root packageManager field (10.34.1 at 4f1c3a71).
If the system pnpm differs, Corepack can select the pinned version for shell commands.

On Windows, a Corepack `pnpm.cmd` shim can work in PowerShell while the Python
runner fails to launch `pnpm`. Put the matching native `pnpm.exe` on PATH before
the shims. For Windows x64, the executable is in `@pnpm/win-x64` at the same
version as the root pin. Verify that Python prints the pinned version from the
repository root before continuing.

```powershell
python -c "import subprocess; subprocess.run(['pnpm', '--version'], check=True)"
```

## Trace every resolution

```sh
git rev-parse HEAD
node --version
pnpm --version
pnpm install --frozen-lockfile
pnpm -r why vite
pnpm -r why rolldown
git grep -E '^  (vite|rolldown)@' -- pnpm-lock.yaml
```

Check every packages entry and snapshots peer variant against the
[Vite advisory for CVE-2026-140097](https://github.com/vitejs/vite/security/advisories/GHSA-p4f5-76q4-ffq7).
Follow each snapshot to its actual Rolldown dependency. For the 8.1 line the fix
requires Vite 8.1.7 and the Rolldown 1.1.7 fix. Check other release lines separately.
Investigate missing paths or affected copies even if installation succeeds.

At 4f1c3a71 all paths below share Vite 8.1.7 and Rolldown 1.1.8.

| Workspace | Routes to Vite |
| --- | --- |
| kernel-demo-ce | Direct dev dependency and WXT 0.21.4 |
| web-mirror and shared-ui | @vitejs/plugin-react 6.1.0 and Vitest 4.1.12 including @vitest/mocker 4.1.12 |
| ce-kit | Vitest 4.1.12 including @vitest/mocker 4.1.12 |

## Assess reachability separately

Inspect extension scripts, WXT configuration, launch overrides, forwarded ports and
reverse proxies for a network-accessible Vite development server. The checked-in
extension has no explicit host binding. Chrome host permissions govern outgoing
requests. The [production web image](../../infra/docker/web-mirror.Dockerfile)
starts Next.js on port 3000. Running Vitest or building the extension alone does
not establish that a Vite server was reachable.

For historical exposure, compare affected installation dates with actual launch
arguments, listening interfaces and network logs. Record unknowns when logs are
unavailable. A clean dependency scan cannot establish past exploitation or rule it out.

## Collect evidence on the same commit

After the frozen install, install Chromium for the [Atom Lab browser tests](../../tests/e2e/atom-lab-browser/README.md).
Both frontend-check and full-check run this suite. On Linux hosts that also need
system libraries, use `playwright install --with-deps chromium` in the command
below, as CI does.

```sh
pnpm --filter @anytoolai/atom-lab-browser-tests exec playwright install chromium
pnpm --filter @anytoolai/kernel-demo-ce build
pnpm --filter @anytoolai/web-mirror --filter @anytoolai/shared-ui --filter @anytoolai/ce-kit test
python scripts/agent/runner.py frontend-check
python scripts/agent/runner.py full-check
git diff --exit-code -- pnpm-lock.yaml
```

Use a fresh Trivy cache with network access or inspect the corresponding
[CI scan](../../.github/workflows/trivy.yml). Check the database update succeeded.

```sh
trivy fs --scanners vuln --include-dev-deps --severity HIGH,CRITICAL --exit-code 1 .
trivy --version
```

Record database timestamp, scan target (including pnpm-lock.yaml), CVE result and
gate exit status. Any High or Critical finding fails the gate. Preserve unrelated
failures and scanner errors. Attach the WXT build result, per-workspace test totals
and links to both Trivy and full-check jobs. Local full-check alone does not run
the CI dependency gate. Distinguish a PR merge commit from its branch head.
