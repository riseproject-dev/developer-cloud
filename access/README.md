# RISC-V Developer Cloud SSH Access Registry

This directory is the Git-managed source of truth for who gets SSH access to RISC-V Developer Cloud hosts and boards. Human public keys are fetched from `https://github.com/<handle>.keys` when `fetch-keys.sh` runs. Only non-human service account public keys are stored here.

![RISC-V Developer Cloud access management](../assets/ssh-access-overview.svg)

Global maintainer keys apply at every site. Each site adds its own operator keys for both infrastructure hosts and boards. Site service account keys are added on boards only (kept off infrastructure hosts). A timed guest's keys reach one board only.

## Access Tiers

| Path | Who | Format | Emitted by |
| :--- | :--- | :--- | :--- |
| [`global-maintainers.txt`](global-maintainers.txt) | Maintainers with access at every site | GitHub handles | Every mode |
| [`sites/<site>.txt`](sites/) | Operators scoped to one site (empty by default) | GitHub handles | Every `<site>` mode |
| [`service-accounts/<site>.keys`](service-accounts/) | Board automation at one site (e.g. `rise-dashboard`) | OpenSSH public keys | `<site> --boards`, `<site> --board <board>` |
| [`timed-ssh-guests.yaml`](timed-ssh-guests.yaml) | Guests with a time-limited grant on one board | Grant entries | `<site> --board <board>`, while active |

## Usage

Run from a checkout of this repository.

```bash
# Infrastructure hosts at a site (humans only)
./access/fetch-keys.sh <site>

# Base board OS images at a site (humans plus site service accounts)
./access/fetch-keys.sh <site> --boards

# One board that has a timed guest grant (adds guests active now)
./access/fetch-keys.sh <site> --board <board>

# Global maintainers only
./access/fetch-keys.sh --global-only
```

The script prints nothing unless every fetch and check succeeds. Write to a temporary file in `/root/.ssh/` and move it into place so the replacement is atomic and a failed run keeps the last good key list:

```bash
# Add --boards when updating a base board OS image.
tmp="$(mktemp /root/.ssh/authorized_keys.XXXXXX)"
./access/fetch-keys.sh <site> > "$tmp" && chmod 0600 "$tmp" && mv "$tmp" /root/.ssh/authorized_keys
rm -f "$tmp"
```

Keys are read when the script runs. Removing someone from a roster or from GitHub takes effect on a host or board only after its key list is regenerated.

## Common Changes

- **Add or remove a global maintainer:** edit `global-maintainers.txt` and `.github/CODEOWNERS` together, keeping both sorted.
- **Add a site:** create `sites/<site>.txt`, even if it has no handles. Add `service-accounts/<site>.keys` if the site runs automation.
- **Add a service account:** generate the key pair on the host that runs the service and add only the public key line to `service-accounts/<site>.keys`.
- **Grant timed guest access:** add an entry to `timed-ssh-guests.yaml` with UTC `starts_at` and `expires_at`.

## Governance Rules

1. **Hosting providers do not receive logical access by default.**
   Per the RISC-V Developer Cloud Hosting Provider Requirements, physical custody is not operational control. Files under `sites/` start empty and are filled only through an explicit, scoped, PR-reviewed delegation from RISE global maintainers.
2. **Service account keys stay on boards and their private keys stay on their host.**
   Service account keys are emitted only with `--boards` or `--board`, so they stay off infrastructure hosts. Only public keys are committed under `service-accounts/`. Private keys are generated on the host where the service runs and are never committed or copied elsewhere.
3. **Timed guest keys go to one board only.**
   Guest keys are emitted only with `--board`, so they never reach base board OS images or other boards. The script leaves out grants that have not started or have expired, and stamps each guest key with an OpenSSH `expiry-time` in UTC. Both stop new logins only. Re-image the board at expiry to end any open session.
