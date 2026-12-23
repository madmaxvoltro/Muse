# Install the digger (Muse's music downloader) on its own server

This file is a prompt. On the **download server**, start Claude Code and paste everything below the
line, or say: *"Follow docs/digger-install-prompt.md"* in a clone of this repo. It also works as a
manual: every step is a command you can run yourself.

Do these three things first; the assistant on the download server can't.

**1. On the Muse server**, get the connection details:

```bash
./muse digger
```

It prints `DIGGER_MUSE_URL`, `DIGGER_MUSE_KEY` and `DIGGER_MUSE_CA_SHA256`. The key opens the wanted
list and nothing else in Muse.

**2. On the S3 (MinIO) server**, make two keys, so that neither side holds a key to your whole
library. `BUCKET` is the bucket Mono uses. Copy the two policy files from `deploy/digger/` there and:

```bash
sed -i 's/BUCKET/<your bucket>/' inbox-policy.json importer-policy.json
mc admin policy create <alias> digger-inbox inbox-policy.json
mc admin policy create <alias> digger-importer importer-policy.json
mc admin user add <alias> digger            # asks for a secret; for the download server
mc admin user add <alias> digger-importer   # asks for a secret; for the Muse server
mc admin policy attach <alias> digger-inbox --user digger
mc admin policy attach <alias> digger-importer --user digger-importer
```

The download server can then add files under `inbox/` and do nothing else: not list, read, change
or delete your music.

**3. At Mullvad**, make a WireGuard configuration for this server only. The same key on two machines
makes both connections drop.

You also need a Soulseek username and password. There is no sign-up: a name that isn't taken yet is
registered the first time you log in with it. Use a password you use nowhere else, because the
Soulseek protocol doesn't protect it well.

---

You are installing the "digger", Muse's music downloader, on this machine. Muse runs on another
machine. Work through the steps in order, check each one before the next, and ask me for the values
you need.

**How it fits together**

```
 this server                                          at home
 ┌────────────────────────────────┐                   ┌──────────────────────────────────┐
 │ digger ── wanted list, status ─┼──── HTTPS ───────►│ Muse (query API)                 │
 │   │                            │                   │   ▲                              │
 │   ├─► slskd (Soulseek)         │                   │ digger-import ──► Mono ──► S3    │
 │   │    inside the VPN          │                   │   ▲               (library)      │
 │   └─► finished albums ─────────┼──── S3 inbox/ ────┼───┘                              │
 └────────────────────────────────┘                   └──────────────────────────────────┘
```

**Rules**

- Never print a secret, put one in a command's arguments, in `.env`, in git or in a log. When you
  need one, let me type it into its file myself (step 3 has a way to do that).
- Don't publish any port and don't open the firewall. Nothing here needs incoming connections.
- slskd must only ever run inside the VPN container. If the VPN doesn't work, fix it or stop; never
  give slskd its own network "to test".
- Don't turn on sharing in slskd, and don't raise the limits without asking me.

**1. Check the machine.** Linux with Docker and Compose v2.24 or newer (`docker compose version`),
`/dev/net/tun`, and at least 40 GB free where Docker keeps its volumes. This machine must reach Muse
and S3; the usual way is Tailscale on both (`tailscale status`). Tell me what is missing before you
install anything.

**2. Get the code.**

```bash
git clone https://github.com/madmaxvoltro/Muse.git ~/muse
cd ~/muse/deploy/digger
```

If `deploy/digger` isn't there, it isn't merged to `main` yet: `git checkout onboarding-history`.

**3. Secrets.** Make the folder and the one secret that is ours to invent:

```bash
mkdir -p secrets && chmod 700 secrets
openssl rand -hex 32 > secrets/slskd_key
```

Have me fill in the others by running this myself, in my own terminal. Typing stays invisible:

```bash
cd ~/muse/deploy/digger
for s in muse_key s3_access_key s3_secret_key soulseek_username soulseek_password wireguard_private_key; do
  read -rsp "$s: " v && printf '%s' "$v" > "secrets/$s" && echo; done; unset v
chmod 644 secrets/*    # the containers' own user must read them; the folder keeps everyone else out
```

| file | value |
|---|---|
| `muse_key` | `DIGGER_MUSE_KEY` from `./muse digger` |
| `s3_access_key`, `s3_secret_key` | the `digger` S3 user and its secret |
| `soulseek_username`, `soulseek_password` | the Soulseek account |
| `wireguard_private_key` | `PrivateKey` from the Mullvad configuration |

**4. Muse's certificate.** Muse signs its own. Fetch its root and check that it is the right one:

```bash
curl -fsk https://<muse address>:8443/muse-ca.crt -o secrets/muse_ca
openssl x509 -in secrets/muse_ca -outform DER | sha256sum
```

The result must be exactly the `DIGGER_MUSE_CA_SHA256` I give you. If it isn't, stop and tell me.
Never turn certificate checking off.

**5. Settings.** `cp .env.example .env` and fill in the Muse URL (with `/query` at the end), the S3
endpoint and bucket, and the four `VPN_` values. The daily limit is 30 GB. Ask me whether I want
`DIGGER_TOTAL_GB` as well: without it the library can grow by up to 30 GB every day.

**6. VPN first, on its own.**

```bash
docker compose up -d vpn
docker compose ps vpn                                             # wait for "healthy"
docker compose exec vpn wget -qO- https://am.i.mullvad.net/json   # "mullvad_exit_ip": true
curl -s https://am.i.mullvad.net/json                             # this server itself: another address
```

Go on only when the first says `true` and the two addresses differ.

**7. Start the rest.**

```bash
docker compose up -d --build
docker compose exec digger python -m digger doctor
```

All four lines must say `ok`: Soulseek, MusicBrainz (through the VPN), Muse, S3.

**8. The other half, on the Muse server.** Ask me to run this there. It asks for the S3 endpoint and
bucket, the `digger-importer` S3 key and Mono's admin token, and starts the importer:

```bash
./muse digger setup
```

**9. See it work.** Muse's wanted list fills itself (new releases, discoveries, Mono wishlist). Watch
one album go all the way:

```bash
docker compose exec digger python -m digger status
docker compose logs -f digger          # "in the inbox (12 files)" = done on this side
```

Within two minutes after that, `./muse logs digger-import` on the Muse server says how many songs it
added to Mono, and they are in Mono's library. Report to me what was downloaded and how much of the
daily limit it used.

**Day to day**

- Update: `cd ~/muse && git pull && cd deploy/digger && docker compose up -d --build`
- Pause: `docker compose stop digger`. Running downloads finish in slskd and are picked up later.
- What it did: `docker compose exec digger python -m digger status`

**When something is wrong**

| what you see | what it is |
|---|---|
| `vpn` stays unhealthy | wrong key or endpoint, an IPv6 address in `VPN_ADDRESSES`, or the key is used on another machine too |
| `Soulseek: reachable, but not logged in` | wrong password, or the name is taken: `docker compose logs slskd` |
| slskd can't connect after the VPN container was recreated | it still uses the old container's network: `docker compose up -d --force-recreate slskd` |
| `Muse: ... CERTIFICATE_VERIFY_FAILED` | wrong `muse_ca`, or `DIGGER_MUSE_URL` doesn't use the exact address Muse has as `MUSE_TLS_HOST` |
| `Muse answered 401` | the key isn't the one `./muse digger` prints |
| `S3 ... AccessDenied` | the policy is for another bucket or prefix |
| containers can't reach a Tailscale address | a host firewall blocks Docker's forwarding; ask me before you change it |
| `nobody online has it complete` | normal; it tries again after 6 hours, then 1, 3, 7 and 7 days |
| finished here, but not in Mono | look at `./muse logs digger-import`; a refused album stays in S3 with a `rejected.json` |
